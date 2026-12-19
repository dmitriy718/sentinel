"""Evaluate the face compliance gate for every camera from the database (read-only)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    ONBOARDING_NOT_STARTED,
    CameraGateInput,
    GateDecision,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.models.camera import Camera
from sentinel.models.face import FaceSettings, Site
from sentinel.utils.tenant_scope import (
    assert_tenant_match,
    get_tenant_entity,
    tenant_select,
)


def _attestations(settings: FaceSettings | None) -> frozenset[str]:
    raw = (settings.attestations if settings else None) or {}
    if isinstance(raw, dict):
        return frozenset(key for key, value in raw.items() if value)
    if isinstance(raw, list):
        return frozenset(str(item) for item in raw)
    return frozenset()


def gate_input_for(
    camera: Camera,
    settings: FaceSettings | None,
    site: Site | None,
    *,
    faces_enabled: bool,
) -> CameraGateInput:
    return CameraGateInput(
        face_recognition_enabled=bool(camera.face_recognition_enabled),
        faces_enabled=faces_enabled,
        onboarding_state=settings.onboarding_state if settings else ONBOARDING_NOT_STARTED,
        acknowledged_policy_hash=settings.acknowledged_policy_hash if settings else None,
        current_policy_hash=current_policy_hash(),
        country=site.country if site else None,
        region=site.region if site else None,
        city=site.city if site else None,
        site_type=site.site_type if site else None,
        audience=camera.audience or "public_facing",
        attestations=_attestations(settings),
    )


async def load_camera_gates(
    session: AsyncSession,
    *,
    faces_enabled: bool,
    camera_ids: set[int] | None = None,
    tenant_id: int | None = None,
) -> dict[int, GateDecision]:
    if tenant_id is not None:
        query = tenant_select(Camera, tenant_id, Camera.deleted_at.is_(None))
    else:
        query = select(Camera).where(Camera.deleted_at.is_(None))
    if camera_ids is not None:
        query = query.where(Camera.id.in_(camera_ids))
    cameras = list((await session.execute(query)).scalars())
    if not cameras:
        return {}
    tenant_ids = {c.tenant_id for c in cameras}
    settings = {
        s.tenant_id: s
        for s in (
            await session.execute(select(FaceSettings).where(FaceSettings.tenant_id.in_(tenant_ids)))
        ).scalars()
    }
    site_ids = {c.site_id for c in cameras if c.site_id}
    sites = {}
    if site_ids:
        sites = {
            s.id: s
            for s in (
                await session.execute(
                    select(Site).where(Site.id.in_(site_ids), Site.tenant_id.in_(tenant_ids))
                )
            ).scalars()
        }
    decisions = {}
    for camera in cameras:
        site = sites.get(camera.site_id) if camera.site_id else None
        if site is not None:
            try:
                assert_tenant_match(site, camera.tenant_id, resource="site")
            except (PermissionError, ValueError):
                site = None  # never evaluate a camera against another tenant's site
        decisions[camera.id] = evaluate_camera_gate(
            gate_input_for(camera, settings.get(camera.tenant_id), site, faces_enabled=faces_enabled)
        )
    return decisions


# ── automatic enrollment (identify-and-store at consented sites) ─────────

AUTO_ENROLL_ATTESTATION_VERSION = "2026-12-14"
AUTO_ENROLL_ATTESTATION_TEXT = (
    "I attest that: (1) every person who can appear on the cameras set to "
    "'consented population' has signed a written biometric release that discloses "
    "automatic enrollment, its purpose, and its retention term; (2) those cameras "
    "do not view any public area, window, or door, or that area is privacy-masked; "
    "and (3) every minor who can appear has a verified parental release."
)
AUTO_ENROLL_COUNTRIES = frozenset({"US"})


@dataclass(frozen=True)
class CameraFaceContext:
    camera_id: int
    tenant_id: int
    gate: GateDecision
    auto_enroll: bool
    auto_enroll_reason: str
    recognized_threshold: float | None = None
    auto_enroll_min_iod: float | None = None
    auto_enroll_max_yaw: float | None = None
    auto_enroll_min_score: float | None = None
    pad_policy: str | None = None
    pad_ir_policy: str | None = None


def _opt_float(value: float | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _context_for(
    camera: Camera,
    settings: FaceSettings | None,
    site: Site | None,
    *,
    faces_enabled: bool,
) -> CameraFaceContext:
    if site is not None:
        try:
            assert_tenant_match(site, camera.tenant_id, resource="site")
        except (PermissionError, ValueError):
            site = None
    gate = evaluate_camera_gate(gate_input_for(camera, settings, site, faces_enabled=faces_enabled))
    allowed, reason = auto_enroll_decision(camera, settings, site, gate)
    return CameraFaceContext(
        camera.id,
        camera.tenant_id,
        gate,
        allowed,
        reason,
        recognized_threshold=_opt_float(settings.recognized_threshold) if settings is not None else None,
        auto_enroll_min_iod=_opt_float(settings.auto_enroll_min_iod) if settings is not None else None,
        auto_enroll_max_yaw=_opt_float(settings.auto_enroll_max_yaw) if settings is not None else None,
        auto_enroll_min_score=_opt_float(settings.auto_enroll_min_score) if settings is not None else None,
        pad_policy=settings.pad_policy if settings is not None else None,
        pad_ir_policy=settings.pad_ir_policy if settings is not None else None,
    )


def auto_enroll_decision(
    camera: Camera,
    settings: FaceSettings | None,
    site: Site | None,
    gate: GateDecision,
    *,
    now: datetime | None = None,
) -> tuple[bool, str]:
    now = now or datetime.now(timezone.utc)
    if not gate.open:
        return False, "face recognition is off for this camera"
    if camera.audience != AUDIENCE_CONSENTED_POPULATION:
        return False, "automatic enrollment only runs on consented-population cameras"
    if settings is None or not settings.auto_enroll_consented:
        return False, "automatic enrollment is not enabled"
    if settings.auto_enroll_attestation_version != AUTO_ENROLL_ATTESTATION_VERSION:
        return False, "the automatic-enrollment attestation must be renewed"
    if site is None or (site.country or "").upper() not in AUTO_ENROLL_COUNTRIES:
        return False, "automatic enrollment is only available at US sites"
    paused = settings.auto_enroll_paused_until
    if paused is not None:
        paused_aware = paused if paused.tzinfo else paused.replace(tzinfo=timezone.utc)
        if paused_aware > now:
            return False, "automatic enrollment is paused (daily cap reached)"
    return True, "automatic enrollment is on"


async def load_camera_context(
    session: AsyncSession,
    camera_id: int,
    *,
    faces_enabled: bool,
    tenant_id: int | None = None,
) -> CameraFaceContext | None:
    if tenant_id is not None:
        camera = await get_tenant_entity(
            session, Camera, camera_id, tenant_id, not_deleted=True
        )
    else:
        camera = (
            await session.execute(
                select(Camera).where(Camera.id == camera_id, Camera.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
    if camera is None:
        return None
    settings = await get_tenant_entity(session, FaceSettings, camera.tenant_id, camera.tenant_id)
    site = (
        await get_tenant_entity(session, Site, camera.site_id, camera.tenant_id)
        if camera.site_id
        else None
    )
    return _context_for(camera, settings, site, faces_enabled=faces_enabled)


async def load_camera_contexts(
    session: AsyncSession,
    *,
    faces_enabled: bool,
    camera_ids: set[int] | None = None,
    tenant_id: int | None = None,
) -> dict[int, CameraFaceContext]:
    if tenant_id is not None:
        query = tenant_select(Camera, tenant_id, Camera.deleted_at.is_(None))
    else:
        query = select(Camera).where(Camera.deleted_at.is_(None))
    if camera_ids is not None:
        query = query.where(Camera.id.in_(camera_ids))
    cameras = list((await session.execute(query)).scalars())
    if not cameras:
        return {}
    tenant_ids = {c.tenant_id for c in cameras}
    settings = {
        s.tenant_id: s
        for s in (
            await session.execute(select(FaceSettings).where(FaceSettings.tenant_id.in_(tenant_ids)))
        ).scalars()
    }
    site_ids = {c.site_id for c in cameras if c.site_id}
    sites = {}
    if site_ids:
        sites = {
            s.id: s
            for s in (
                await session.execute(
                    select(Site).where(Site.id.in_(site_ids), Site.tenant_id.in_(tenant_ids))
                )
            ).scalars()
        }
    return {
        camera.id: _context_for(
            camera,
            settings.get(camera.tenant_id),
            sites.get(camera.site_id) if camera.site_id else None,
            faces_enabled=faces_enabled,
        )
        for camera in cameras
    }
