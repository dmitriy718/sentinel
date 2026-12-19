"""Early Warning policy: jurisdiction/audience/venue gating -> effective state.

Plan §5 R3 and §6 F8 (fail closed everywhere):

* **EU/EEA/UK.** Workplace = ``site_type == office`` or camera audience
  ``employee_only``; education = ``site_type == k12_school``; ``site_type``
  null/``other`` is treated as restricted. At a restricted site the
  confrontation patterns are disabled and **not enable-able**. Everything else
  defaults **off**, and enabling any pattern needs an uploaded DPIA for the
  site.
* **US.** Default on (where the catalog says so), except ``site_type ==
  office`` (default off, owner may enable). An ``employee_only`` camera in a
  state on ``patterns.employee_notice_states`` is off and not enable-able until
  the owner acknowledges the employee-monitoring notice (audited, user +
  notice version). A US site without a state is "location incomplete" (off).
* **Anything else** (other countries, no site, a site of another tenant, the
  config kill switch) -> off.

The inference runtime calls :func:`load_pattern_settings`; the API and the
alert worker call :func:`load_camera_policies` (the worker re-checks policy
before persisting, defence in depth).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.compliance.jurisdictions import EEA_COUNTRIES, normalize_country, normalize_region
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternDpiaDocument,
)
from sentinel.models.zone import Zone
from sentinel.patterns import catalog
from sentinel.patterns.settings import (
    CalibrationParams,
    EffectivePatternSettings,
    ZoneSpec,
    disabled,
)

logger = logging.getLogger("sentinel.patterns.policy")

EU_UK_COUNTRIES = frozenset(EEA_COUNTRIES | {"GB"})

JURISDICTION_US = "us"
JURISDICTION_EU_UK = "eu_uk"
JURISDICTION_OTHER = "other"
JURISDICTION_UNKNOWN = "unknown"

#: Version of the employee-monitoring notice an owner acknowledges per camera.
NOTICE_VERSION = "2026-12-15"
NOTICE_TEXT = (
    "Employee monitoring notice (Early Warning). This camera views an employee-only area. "
    "Sentinel analyses body movement on this camera to flag observable physical events "
    "(for example a fall or a push) for a person to review. It does not identify anyone, "
    "does not score work performance, and no action is taken against an individual on an "
    "alert alone. Employees must be given written notice before monitoring starts, as your "
    "state requires (verify with counsel)."
)
#: Art. 50-style transparency text for the EU/EEA/UK notice kit.
EU_NOTICE_TEXT = (
    "This area is covered by video analysis that flags observable physical events (such as "
    "a person falling or an object resembling a knife near a hand) for review by staff. The "
    "system does not recognise faces or identify people and does not infer emotions. Alerts "
    "are reviewed by a person; no decision is taken about anyone automatically. Contact the "
    "site operator for details of the processing and your rights."
)

#: Cites for the config-driven employee-notice state list (verify with counsel).
EMPLOYEE_NOTICE_CITES: dict[str, str] = {
    "NY": "NY Civ. Rights Law §52-c (electronic monitoring notice; verify with counsel)",
    "CT": "CT Gen. Stat. §31-48d (electronic monitoring incl. video; verify with counsel)",
    "DE": "DE Code tit. 19 §705 (electronic monitoring notice; verify with counsel)",
    "CA": "CCPA notice at collection (business-wide duty; verify with counsel)",
}

ZONE_EXCLUSION = "pattern_exclusion"
ZONE_DWELL = "pattern_dwell"
ZONE_ENTRY_LINE = "entry_line"
ZONE_EXIT = "exit_zone"
ZONE_MERCHANDISE = "merchandise"
ZONE_RESTRICTED = "restricted"
#: Pattern-overlay zone types managed by ``sentinel/api/zones.py`` and ``profiles.py``.
PATTERN_ZONE_TYPES = frozenset({ZONE_EXCLUSION, ZONE_DWELL})
#: All zone types passed through to ``EffectivePatternSettings.zones`` for policy & gating.
POLICY_ZONE_TYPES = frozenset(
    {ZONE_EXCLUSION, ZONE_DWELL, ZONE_ENTRY_LINE, ZONE_EXIT, ZONE_MERCHANDISE, ZONE_RESTRICTED}
)
_ZONE_KIND = {
    ZONE_EXCLUSION: "pattern_exclusion",
    ZONE_DWELL: "dwell",
    ZONE_ENTRY_LINE: "entry_line",
    ZONE_EXIT: "exit_zone",
    ZONE_MERCHANDISE: "merchandise",
    ZONE_RESTRICTED: "restricted",
}

# ── reason codes ─────────────────────────────────────────────────────────

R_KILL_SWITCH = "kill_switch"
R_SITE_UNKNOWN = "site_unknown"
R_LOCATION_INCOMPLETE = "location_incomplete"
R_JURISDICTION_UNSUPPORTED = "jurisdiction_unsupported"
R_EU_RESTRICTED = "eu_uk_restricted_site"
R_DPIA_REQUIRED = "dpia_required"
R_NOTICE_REQUIRED = "employee_notice_required"
R_VENUE_FLAG = "venue_flag_required"
R_DWELL_ZONES = "dwell_zones_required"
R_ENTRY_EXIT_ZONES = "entry_exit_zones_required"

REASON_TEXT: dict[str, str] = {
    R_KILL_SWITCH: "Early Warning is turned off for this installation.",
    R_SITE_UNKNOWN: "Set the camera's site and country first.",
    R_LOCATION_INCOMPLETE: "Add the site's state to use Early Warning in the US.",
    R_JURISDICTION_UNSUPPORTED: "Early Warning is not available in this site's country yet.",
    R_EU_RESTRICTED: (
        "Not available at workplace, school or unclassified sites in the EU/EEA/UK "
        "(set the site type if this is not a workplace or school)."
    ),
    R_DPIA_REQUIRED: "Upload a DPIA for this site before turning this on (EU/EEA/UK).",
    R_NOTICE_REQUIRED: "Acknowledge the employee-monitoring notice for this camera first.",
    R_VENUE_FLAG: "Turn on the venue crowd option for this camera first.",
    R_DWELL_ZONES: "Draw at least one dwell zone on this camera first.",
    R_ENTRY_EXIT_ZONES: "Draw at least one entry line or exit zone on this camera first.",
}

SENSITIVITY_RANK = {"low": 0, "standard": 1, "high": 2}


def reason_text(code: str | None) -> str | None:
    return REASON_TEXT.get(code, code) if code else None


@dataclass(frozen=True)
class PatternPolicy:
    """What policy allows for one pattern on one camera."""

    key: str
    enableable: bool
    default_on: bool
    reason: str | None = None


@dataclass(frozen=True)
class CameraPolicy:
    camera_id: int
    tenant_id: int
    site_id: int | None
    jurisdiction: str
    restricted: bool
    notice_required: bool
    notice_acknowledged: bool
    dpia_on_file: bool
    patterns: dict[str, PatternPolicy]
    settings: EffectivePatternSettings
    #: Owner choices (after defaults) for the settings panel.
    owner: dict[str, Any] = field(default_factory=dict)
    stale_calibrations: tuple[str, ...] = ()

    def can_enable(self, key: str) -> tuple[bool, str | None]:
        pp = self.patterns[key]
        return pp.enableable, pp.reason

    def pattern_state(self, key: str) -> dict[str, Any]:
        pp = self.patterns[key]
        reason = self.settings.disabled_reasons.get(key) or (None if pp.enableable else pp.reason)
        return {
            "label": catalog.display_label(key),
            "owner_on": bool(self.owner.get("patterns", {}).get(key, pp.default_on)),
            "effective": self.settings.pattern_on(key),
            "enableable": pp.enableable,
            "default_on": pp.default_on,
            "reason_code": reason,
            "reason": reason_text(reason),
            "calibrated": self.settings.calibrated(key),
            "calibration_stale": key in self.stale_calibrations,
        }


def classify_site(site: Site | None, camera: Camera) -> tuple[str, bool, str | None]:
    """(jurisdiction, restricted, region) for a camera's site."""
    if site is None or site.tenant_id != camera.tenant_id:
        return JURISDICTION_UNKNOWN, True, None
    country = normalize_country(site.country)
    if not country:
        return JURISDICTION_UNKNOWN, True, None
    if country in EU_UK_COUNTRIES:
        site_type = (site.site_type or "").strip().lower()
        restricted = (
            site_type in {"office", "k12_school", "other", ""}
            or (camera.audience or "") == "employee_only"
        )
        return JURISDICTION_EU_UK, restricted, None
    if country == "US":
        region = normalize_region("US", site.region)
        return JURISDICTION_US, (site.site_type or "") == "office", region
    return JURISDICTION_OTHER, True, None


def _pattern_policies(
    jurisdiction: str,
    *,
    camera: Camera,
    site: Site | None,
    region: str | None,
    restricted: bool,
    dpia_on_file: bool,
    notice_required: bool,
    notice_acknowledged: bool,
) -> dict[str, PatternPolicy]:
    out: dict[str, PatternPolicy] = {}
    for key, spec in catalog.PATTERNS.items():
        if jurisdiction == JURISDICTION_UNKNOWN:
            out[key] = PatternPolicy(key, False, False, R_SITE_UNKNOWN)
        elif jurisdiction == JURISDICTION_OTHER:
            out[key] = PatternPolicy(key, False, False, R_JURISDICTION_UNSUPPORTED)
        elif jurisdiction == JURISDICTION_EU_UK:
            if restricted and spec.confrontation:
                out[key] = PatternPolicy(key, False, False, R_EU_RESTRICTED)
            elif not dpia_on_file:
                out[key] = PatternPolicy(key, False, False, R_DPIA_REQUIRED)
            else:
                out[key] = PatternPolicy(key, True, False, None)
        else:  # US
            if region is None:
                out[key] = PatternPolicy(key, False, False, R_LOCATION_INCOMPLETE)
            elif notice_required and not notice_acknowledged:
                out[key] = PatternPolicy(key, False, False, R_NOTICE_REQUIRED)
            else:
                office = (site.site_type or "") == "office" if site else False
                default_on = spec.default_on and not spec.opt_in and not office
                out[key] = PatternPolicy(key, True, default_on, None)
    return out


def _weapon_classes(row: PatternCameraSettings | None) -> tuple[frozenset[str], dict[str, bool]]:
    choices = {key: catalog.WEAPON_CLASSES[coco] for key, coco in catalog.WEAPON_CLASS_KEYS.items()}
    if row is not None and isinstance(row.weapon_classes_json, dict):
        for key, value in row.weapon_classes_json.items():
            if key in choices:
                choices[key] = bool(value)
    return frozenset(catalog.WEAPON_CLASS_KEYS[k] for k, v in choices.items() if v), choices


def _zone_specs(zones: Iterable[Zone]) -> tuple[ZoneSpec, ...]:
    specs = []
    for zone in zones:
        if zone.zone_type not in POLICY_ZONE_TYPES or not zone.is_enabled:
            continue
        try:
            polygon = tuple((float(p[0]), float(p[1])) for p in zone.polygon)
        except (TypeError, ValueError, IndexError):
            continue
        min_pts = 2 if zone.zone_type == ZONE_ENTRY_LINE else 3
        if len(polygon) < min_pts:
            continue
        config = zone.config or {}
        patterns = frozenset(p for p in (config.get("patterns") or ()) if p in catalog.PATTERNS)
        dwell_s = config.get("dwell_s")
        specs.append(
            ZoneSpec(
                zone_id=zone.id,
                polygon=polygon,
                kind=_ZONE_KIND[zone.zone_type],
                patterns=patterns,
                dwell_s=float(dwell_s) if isinstance(dwell_s, (int, float)) else None,
            )
        )
    return tuple(specs)


def calibration_is_current(row: PatternCalibration) -> bool:
    return row.model == catalog.MODEL_ID and row.scorer_version == catalog.SCORER_VERSION


def resolve_camera_policy(
    camera: Camera,
    site: Site | None,
    row: PatternCameraSettings | None,
    *,
    patterns_enabled: bool,
    dpia_on_file: bool = False,
    calibrations: Iterable[PatternCalibration] = (),
    zones: Iterable[Zone] = (),
    notice_states: Iterable[str] = ("CT", "NY", "DE", "CA"),
) -> CameraPolicy:
    """Pure policy resolution for one camera (no I/O)."""
    if site is not None and site.tenant_id != camera.tenant_id:
        site = None  # never evaluate a camera against another tenant's site
    jurisdiction, restricted, region = classify_site(site, camera)
    states = {s.strip().upper() for s in notice_states}
    notice_required = (
        jurisdiction == JURISDICTION_US
        and (camera.audience or "") == "employee_only"
        and region is not None
        and region in states
    )
    notice_acknowledged = bool(
        row is not None and row.notice_ack_at is not None and row.notice_version == NOTICE_VERSION
    )
    policies = _pattern_policies(
        jurisdiction,
        camera=camera,
        site=site,
        region=region,
        restricted=restricted,
        dpia_on_file=dpia_on_file,
        notice_required=notice_required,
        notice_acknowledged=notice_acknowledged,
    )
    weapon_set, weapon_choices = _weapon_classes(row)
    zone_specs = _zone_specs(zones)
    owner_patterns = {}
    stored = row.patterns_json if row is not None and isinstance(row.patterns_json, dict) else {}
    for key, pp in policies.items():
        owner_patterns[key] = bool(stored[key]) if key in stored else pp.default_on
    owner = {
        "enabled": bool(row.enabled) if row is not None else True,
        "shadow": bool(row.shadow) if row is not None else False,
        "sensitivity": row.sensitivity if row is not None and row.sensitivity in catalog.SENSITIVITIES
        else "standard",
        "patterns": owner_patterns,
        "weapon_classes": weapon_choices,
        "venue_crowd": bool(row.venue_crowd) if row is not None else False,
    }

    calibration: dict[str, CalibrationParams] = {}
    stale: list[str] = []
    for cal in calibrations:
        if cal.status != "active" or cal.pattern not in catalog.PATTERNS:
            continue
        if site is None or cal.site_id != site.id or cal.tenant_id != camera.tenant_id:
            continue
        if not calibration_is_current(cal):
            stale.append(cal.pattern)
            continue
        weights = cal.weights_json if cal.kind == "full" and isinstance(cal.weights_json, dict) else None
        hessian_diag = cal.hessian_diag_json if isinstance(cal.hessian_diag_json, dict) else None
        conformal_q = cal.conformal_q_json if isinstance(cal.conformal_q_json, dict) else None
        eprocess_cfg = cal.eprocess_cfg_json if isinstance(cal.eprocess_cfg_json, dict) else None
        calibration[cal.pattern] = CalibrationParams(
            calibration_id=cal.id,
            kind=cal.kind,
            bias=float(cal.bias),
            scale=float(cal.scale or 1.0),
            weights={k: float(v) for k, v in weights.items()} if weights else None,
            hessian_diag=hessian_diag,
            conformal_q=conformal_q,
            eprocess_cfg=eprocess_cfg,
        )

    if not patterns_enabled:
        effective = disabled(camera.id, R_KILL_SWITCH)
    else:
        effective_patterns: dict[str, bool] = {}
        reasons: dict[str, str] = {}
        has_dwell_zone = any(z.kind == "dwell" for z in zone_specs)
        has_entry_exit_zone = any(z.kind in {"entry_line", "exit_zone"} for z in zone_specs)
        for key, pp in policies.items():
            on = owner_patterns[key] and pp.enableable
            if not pp.enableable:
                reasons[key] = pp.reason or R_JURISDICTION_UNSUPPORTED
            elif key == "crowd_convergence" and not owner["venue_crowd"]:
                on = False
                reasons[key] = R_VENUE_FLAG
            elif key == "extended_dwell" and not has_dwell_zone:
                on = False
                reasons[key] = R_DWELL_ZONES
            elif key == "tailgating_bypass" and not has_entry_exit_zone:
                on = False
                reasons[key] = R_ENTRY_EXIT_ZONES
            effective_patterns[key] = on
        effective = EffectivePatternSettings(
            camera_id=camera.id,
            enabled=owner["enabled"] and any(effective_patterns.values()),
            shadow=owner["shadow"],
            sensitivity=owner["sensitivity"],
            patterns=effective_patterns,
            disabled_reasons=reasons,
            weapon_classes=weapon_set,
            venue_crowd=owner["venue_crowd"],
            calibration=calibration,
            zones=zone_specs,
        )
    return CameraPolicy(
        camera_id=camera.id,
        tenant_id=camera.tenant_id,
        site_id=site.id if site is not None else None,
        jurisdiction=jurisdiction,
        restricted=restricted,
        notice_required=notice_required,
        notice_acknowledged=notice_acknowledged,
        dpia_on_file=dpia_on_file,
        patterns=policies,
        settings=effective,
        owner=owner,
        stale_calibrations=tuple(sorted(set(stale))),
    )


def _notice_states() -> list[str]:
    try:
        from sentinel.config import load_config  # noqa: PLC0415

        return list(load_config().patterns.employee_notice_states)
    except Exception:  # pragma: no cover - config is validated at startup
        return ["CT", "NY", "DE", "CA"]


async def load_camera_policies(
    session: AsyncSession,
    *,
    patterns_enabled: bool,
    camera_ids: set[int] | None = None,
    tenant_id: int | None = None,
    notice_states: Iterable[str] | None = None,
) -> dict[int, CameraPolicy]:
    """Resolve policy for live (not deleted) cameras, optionally tenant-scoped."""
    query = select(Camera).where(Camera.deleted_at.is_(None))
    if camera_ids is not None:
        if not camera_ids:
            return {}
        query = query.where(Camera.id.in_(camera_ids))
    if tenant_id is not None:
        query = query.where(Camera.tenant_id == tenant_id)
    cameras = list((await session.execute(query)).scalars())
    if not cameras:
        return {}
    ids = [c.id for c in cameras]
    rows = {
        r.camera_id: r
        for r in (
            await session.execute(select(PatternCameraSettings).where(PatternCameraSettings.camera_id.in_(ids)))
        ).scalars()
    }
    site_ids = {c.site_id for c in cameras if c.site_id}
    sites: dict[int, Site] = {}
    dpia_sites: set[int] = set()
    calibrations: dict[int, list[PatternCalibration]] = {}
    if site_ids:
        sites = {s.id: s for s in (await session.execute(select(Site).where(Site.id.in_(site_ids)))).scalars()}
        dpia_sites = {
            (site_id, tenant)
            for site_id, tenant in (
                await session.execute(
                    select(PatternDpiaDocument.site_id, PatternDpiaDocument.tenant_id).where(
                        PatternDpiaDocument.site_id.in_(site_ids)
                    )
                )
            ).all()
        }
        for cal in (
            await session.execute(
                select(PatternCalibration).where(
                    PatternCalibration.site_id.in_(site_ids), PatternCalibration.status == "active"
                )
            )
        ).scalars():
            calibrations.setdefault(cal.site_id, []).append(cal)
    zones: dict[int, list[Zone]] = {}
    zone_rows = await session.execute(
        select(Zone, CameraProfile.is_active)
        .outerjoin(CameraProfile, CameraProfile.id == Zone.profile_id)
        .where(Zone.camera_id.in_(ids), Zone.zone_type.in_(POLICY_ZONE_TYPES))
    )
    for zone, profile_active in zone_rows.all():
        if zone.profile_id is not None and not profile_active:
            continue
        zones.setdefault(zone.camera_id, []).append(zone)
    states = list(notice_states) if notice_states is not None else _notice_states()
    out: dict[int, CameraPolicy] = {}
    for camera in cameras:
        site = sites.get(camera.site_id) if camera.site_id else None
        out[camera.id] = resolve_camera_policy(
            camera,
            site,
            rows.get(camera.id),
            patterns_enabled=patterns_enabled,
            dpia_on_file=site is not None and (site.id, camera.tenant_id) in dpia_sites,
            calibrations=calibrations.get(camera.site_id, ()) if camera.site_id else (),
            zones=zones.get(camera.id, ()),
            notice_states=states,
        )
    return out


async def load_pattern_settings(
    session: AsyncSession,
    *,
    patterns_enabled: bool,
    camera_ids: set[int],
) -> dict[int, EffectivePatternSettings]:
    """Effective settings for the inference stage (cameras absent = off)."""
    policies = await load_camera_policies(session, patterns_enabled=patterns_enabled, camera_ids=set(camera_ids))
    return {camera_id: policy.settings for camera_id, policy in policies.items()}


def is_downgrade(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """True when a settings change only reduces what is scored or notified."""
    return not is_upgrade(before, after)


def is_upgrade(before: dict[str, Any], after: dict[str, Any]) -> bool:
    if after["enabled"] and not before["enabled"]:
        return True
    if before["shadow"] and not after["shadow"]:
        return True
    if SENSITIVITY_RANK[after["sensitivity"]] > SENSITIVITY_RANK[before["sensitivity"]]:
        return True
    if after["venue_crowd"] and not before["venue_crowd"]:
        return True
    for key, value in after["patterns"].items():
        if value and not before["patterns"].get(key, False):
            return True
    for key, value in after["weapon_classes"].items():
        if value and not before["weapon_classes"].get(key, False):
            return True
    return False
