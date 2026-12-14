"""Per-camera face-capture gate (design §1, v3 §A).

Inference produces no head crops for a camera whose gate is not open; the faces
service and the worker re-check before matching. Every closed state returns a
specific ``reason_code``, a one-line ``reason_text``, and an ``unlock_hint`` saying
what opens it.

Residential-private cameras: design §1 lists ``residential_private`` as an audience
but never as a matching audience. A private home's camera sees household members,
guests, and passers-by who have not consented, so the gate treats it as closed for
live 1:N everywhere. The owner unlocks it by reclassifying the camera as
``consented_population`` once every enrolled person has given a written release
(the same evidence bar as the consented tier).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sentinel.compliance.jurisdictions import (
    BASIS_INCIDENT,
    RULES_BY_KEY,
    EffectiveRules,
    resolve_rules,
)

ONBOARDING_NOT_STARTED = "not_started"
ONBOARDING_AWAITING_CONFIRMATION = "awaiting_confirmation"
ONBOARDING_ACTIVE = "active"
ONBOARDING_STATES = frozenset(
    {ONBOARDING_NOT_STARTED, ONBOARDING_AWAITING_CONFIRMATION, ONBOARDING_ACTIVE}
)

AUDIENCE_PUBLIC_FACING = "public_facing"
AUDIENCE_EMPLOYEE_ONLY = "employee_only"
AUDIENCE_CONSENTED_POPULATION = "consented_population"
AUDIENCE_RESIDENTIAL_PRIVATE = "residential_private"
AUDIENCES = frozenset(
    {
        AUDIENCE_PUBLIC_FACING,
        AUDIENCE_EMPLOYEE_ONLY,
        AUDIENCE_CONSENTED_POPULATION,
        AUDIENCE_RESIDENTIAL_PRIVATE,
    }
)

SITE_TYPES = frozenset(
    {"retail", "office", "k12_school", "residential", "venue", "other"}
)

# Reason codes, in evaluation order.
R_KILL_SWITCH = "kill_switch"
R_CAMERA_DISABLED = "camera_disabled"
R_ONBOARDING_NOT_STARTED = "onboarding_not_started"
R_AWAITING_CONFIRMATION = "awaiting_confirmation"
R_POLICY_NOT_ACKNOWLEDGED = "policy_not_acknowledged"
R_POLICY_CHANGED = "policy_changed"
R_JURISDICTION_INCOMPLETE = "jurisdiction_incomplete"
R_JURISDICTION_UNSUPPORTED = "jurisdiction_unsupported"
R_INVALID_AUDIENCE = "invalid_audience"
R_JURISDICTION_DISABLED = "jurisdiction_disabled"
R_PUBLIC_FACING_BLOCKED = "public_facing_blocked"
R_RESIDENTIAL_PRIVATE = "residential_private"
R_CONSENTED_TIER_AUDIENCE = "consented_tier_audience"
R_MISSING_ATTESTATIONS = "missing_attestations"
R_OPEN = "open"

ATTESTATION_LABELS = {
    "dpia_uploaded": "DPIA upload",
    "appropriate_policy_document": "appropriate policy document",
    "mhmda_attestation": "My Health My Data Act attestation",
    "substantial_public_interest": "substantial-public-interest condition",
    "security_purpose_only": "security-purpose-only attestation",
    "comprehensive_law_opt_in_consent": "state privacy law opt-in consent attestation",
}


@dataclass(frozen=True)
class CameraGateInput:
    """Everything the gate needs about one camera, its site, and its tenant."""

    face_recognition_enabled: bool
    #: Value of config ``faces.enabled``. ``False`` means the kill switch is engaged.
    faces_enabled: bool
    onboarding_state: str
    acknowledged_policy_hash: str | None
    current_policy_hash: str
    country: str | None
    region: str | None
    city: str | None
    site_type: str | None
    audience: str
    attestations: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class GateDecision:
    open: bool
    reason_code: str
    reason_text: str
    unlock_hint: str
    live_matching_allowed: bool
    watchlist_allowed: bool
    unknown_logging_allowed: bool
    jurisdiction_keys: tuple[str, ...] = ()


def _closed(
    code: str, text: str, hint: str, rules: EffectiveRules | None = None
) -> GateDecision:
    return GateDecision(
        open=False,
        reason_code=code,
        reason_text=text,
        unlock_hint=hint,
        live_matching_allowed=False,
        watchlist_allowed=False,
        unknown_logging_allowed=False,
        jurisdiction_keys=rules.rule_keys if rules else (),
    )


def _label(rules: EffectiveRules, source: str) -> tuple[str, str]:
    key = rules.sources.get(source)
    if key is None:
        return ("this jurisdiction", "local law")
    rule = RULES_BY_KEY[key]
    return (rule.display_name, rule.short_cite)


def evaluate_camera_gate(inp: CameraGateInput) -> GateDecision:
    """Decide whether face capture (and live 1:N matching) is allowed for a camera."""
    if not inp.faces_enabled:
        return _closed(
            R_KILL_SWITCH,
            "Off: face recognition kill switch is engaged (faces.enabled=false)",
            "Set faces.enabled=true in the configuration.",
        )
    if not inp.face_recognition_enabled:
        return _closed(
            R_CAMERA_DISABLED,
            "Off: face recognition is turned off for this camera",
            "An owner turns on face recognition for this camera (dual control if 2+ owners).",
        )
    if inp.onboarding_state == ONBOARDING_AWAITING_CONFIRMATION:
        return _closed(
            R_AWAITING_CONFIRMATION,
            "Waiting: upgraded install awaiting owner confirmation of face recognition onboarding",
            "The owner completes onboarding: confirm site location and acknowledge the notice kit.",
        )
    if inp.onboarding_state != ONBOARDING_ACTIVE:
        return _closed(
            R_ONBOARDING_NOT_STARTED,
            "Waiting: face recognition onboarding has not been completed",
            "The owner completes the ~60 s onboarding: site location, camera audiences, notice kit.",
        )
    if not inp.acknowledged_policy_hash:
        return _closed(
            R_POLICY_NOT_ACKNOWLEDGED,
            "Waiting: the biometric policy and notice kit have not been acknowledged",
            "The owner reviews and acknowledges the current biometric policy.",
        )
    if inp.acknowledged_policy_hash != inp.current_policy_hash:
        return _closed(
            R_POLICY_CHANGED,
            "Waiting: the biometric policy text changed since it was acknowledged",
            "The owner re-acknowledges the updated biometric policy.",
        )

    country = (inp.country or "").strip()
    if not country:
        return _closed(
            R_JURISDICTION_INCOMPLETE,
            "Waiting: site location is not set",
            "Set the site's country, state, and city in site settings.",
        )
    rules = resolve_rules(country, inp.region, inp.city, inp.site_type)
    if rules.country == "US" and not rules.region:
        return _closed(
            R_JURISDICTION_INCOMPLETE,
            "Waiting: site state is not set (US sites need a state)",
            "Set the site's state and city in site settings.",
            rules,
        )
    if not rules.supported:
        return _closed(
            R_JURISDICTION_UNSUPPORTED,
            f"Blocked: no face recognition rules for country {rules.country}",
            "Not available for this country yet; contact support if the location is wrong.",
            rules,
        )
    if inp.audience not in AUDIENCES:
        return _closed(
            R_INVALID_AUDIENCE,
            "Waiting: camera audience is not classified",
            "Classify the camera audience in camera settings.",
            rules,
        )

    if rules.disabled:
        name, cite = _label(rules, "disabled")
        return _closed(
            R_JURISDICTION_DISABLED,
            f"Blocked: live 1:N face matching is disabled in {name} — {cite}",
            "Not unlockable at this site; live matching is unavailable here.",
            rules,
        )
    if inp.audience == AUDIENCE_PUBLIC_FACING and rules.public_facing_blocked:
        name, cite = _label(rules, "public_block")
        if rules.consented_population_only:
            hint = (
                "Only cameras covering a consented population (every enrolled person "
                "signed a written release) can be enabled; reclassify if accurate."
            )
        else:
            hint = (
                "Public-facing cameras cannot be enabled here; employee-only or "
                "consented-population cameras can."
            )
        return _closed(
            R_PUBLIC_FACING_BLOCKED,
            f"Blocked: {name} public-facing camera — {cite}",
            hint,
            rules,
        )
    if inp.audience == AUDIENCE_RESIDENTIAL_PRIVATE:
        return _closed(
            R_RESIDENTIAL_PRIVATE,
            "Blocked: live 1:N matching is off for residential-private cameras",
            "Reclassify as consented_population once every enrolled person has signed "
            "a written release.",
            rules,
        )
    if (
        rules.consented_population_only
        and inp.audience != AUDIENCE_CONSENTED_POPULATION
    ):
        name, cite = _label(rules, "consent")
        return _closed(
            R_CONSENTED_TIER_AUDIENCE,
            f"Blocked: {name} allows matching only on consented-population cameras — {cite}",
            "Reclassify the camera as consented_population if every enrolled person seen "
            "by it has signed a written release.",
            rules,
        )

    present = frozenset(inp.attestations)
    missing = sorted(rules.required_attestations - present)
    if missing:
        names = ", ".join(ATTESTATION_LABELS.get(a, a) for a in missing)
        first = rules.sources.get(f"attest:{missing[0]}")
        where = RULES_BY_KEY[first].display_name if first else "this jurisdiction"
        return _closed(
            R_MISSING_ATTESTATIONS,
            f"Waiting: {where} requires {names}",
            f"The owner records: {names}.",
            rules,
        )

    watchlist_allowed = (
        BASIS_INCIDENT in rules.allowed_bases.get("watchlist", frozenset())
        and rules.incident_requires <= present
    )
    return GateDecision(
        open=True,
        reason_code=R_OPEN,
        reason_text="Open: face capture and live matching allowed",
        unlock_hint="",
        live_matching_allowed=True,
        watchlist_allowed=watchlist_allowed,
        unknown_logging_allowed=rules.unknown_logging_allowed,
        jurisdiction_keys=rules.rule_keys,
    )
