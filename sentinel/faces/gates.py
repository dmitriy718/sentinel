"""Evaluate the face compliance gate for every camera from the database (read-only)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.compliance.gate import (
    ONBOARDING_NOT_STARTED,
    CameraGateInput,
    GateDecision,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.models.camera import Camera
from sentinel.models.face import FaceSettings, Site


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
) -> dict[int, GateDecision]:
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
        sites = {s.id: s for s in (await session.execute(select(Site).where(Site.id.in_(site_ids)))).scalars()}
    decisions = {}
    for camera in cameras:
        site = sites.get(camera.site_id) if camera.site_id else None
        if site is not None and site.tenant_id != camera.tenant_id:
            site = None  # never evaluate a camera against another tenant's site
        decisions[camera.id] = evaluate_camera_gate(
            gate_input_for(camera, settings.get(camera.tenant_id), site, faces_enabled=faces_enabled)
        )
    return decisions
