"""Worker-side handlers for approved footage change requests.

Each handler runs inside the executor's transaction and returns a JSON-safe
result. Handlers must not commit unless documented (the wipe commits because it
coordinates media staging with the database transaction).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import SentinelConfig
from sentinel.footage.policy import RETENTION_MIN_DAYS, active_owner_ids
from sentinel.footage.wipe import wipe_tenant_footage
from sentinel.models.camera import Camera
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.incident import Incident
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.storage.s3_archiver import global_s3_archiver
from sentinel.utils.audit import log_audit
from sentinel.utils.runtime_flags import set_runtime_flag

Handler = Callable[[AsyncSession, FootageChangeRequest, SentinelConfig], Awaitable[dict[str, Any]]]


async def _retention_decrease(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    tenant = await session.get(Tenant, request.tenant_id)
    if tenant is None:
        raise RuntimeError("Tenant not found")
    previous = tenant.retention_days
    tenant.retention_days = max(int(request.params["retention_days"]), RETENTION_MIN_DAYS)
    await log_audit(
        session, request.tenant_id, None,
        action="footage.retention_changed", resource_type="tenant",
        resource_id=str(request.tenant_id),
        details={"from": previous, "to": tenant.retention_days, "change_request_id": request.id},
    )
    return {"previous_retention_days": previous, "retention_days": tenant.retention_days}


async def _disable_clip_saving(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    await set_runtime_flag(config, request.tenant_id, "save_clips", False)
    await log_audit(
        session, request.tenant_id, None,
        action="footage.clip_saving_disabled", resource_type="settings",
        details={"change_request_id": request.id},
    )
    return {"clip_saving": False}


async def _wipe(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    return await wipe_tenant_footage(session, request.tenant_id, config)


async def _delete_incident(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    incident_id = int(request.params["incident_id"])
    result = await session.execute(
        select(Incident).where(
            Incident.id == incident_id, Incident.tenant_id == request.tenant_id
        )
    )
    incident = result.scalar_one_or_none()
    if incident is None:
        return {"incident_id": incident_id, "deleted": False, "reason": "not found"}
    await log_audit(
        session, request.tenant_id, None,
        action="incident.delete", resource_type="incident",
        resource_id=str(incident_id),
        details={"title": incident.title, "change_request_id": request.id},
    )
    await session.delete(incident)
    return {"incident_id": incident_id, "deleted": True}


async def _purge_cameras(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    result = await session.execute(
        select(Camera).where(
            Camera.tenant_id == request.tenant_id, Camera.deleted_at.isnot(None)
        )
    )
    cameras = result.scalars().all()
    for camera in cameras:
        await log_audit(
            session, request.tenant_id, None,
            action="camera.purge", resource_type="camera",
            resource_id=str(camera.id),
            details={"name": camera.name, "change_request_id": request.id},
        )
        await session.delete(camera)
    return {"purged": len(cameras)}


async def _reclaim_archived(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    reclaimed = await global_s3_archiver.reclaim_local_storage(
        session,
        request.tenant_id,
        older_than_days=int(request.params["older_than_days"]),
        clips_dir=config.storage.clips_dir,
    )
    return {"reclaimed_count": len(reclaimed), "reclaimed_files": reclaimed[:100]}


async def _promote_owner(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    user = await session.get(User, int(request.params["user_id"]))
    if user is None or user.tenant_id != request.tenant_id or not user.is_active:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_platform_admin:
        raise HTTPException(status_code=409, detail="Platform administrators cannot be owners")
    previous = user.role
    user.role = "owner"
    user.token_version += 1
    await log_audit(
        session, request.tenant_id, None,
        action="owner.promoted", resource_type="user", resource_id=str(user.id),
        details={"from": previous, "change_request_id": request.id},
    )
    return {"response": {"user_id": user.id, "role": "owner"}, "status_code": 200}


async def _remove_owner(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    user = await session.get(User, int(request.params["user_id"]))
    if user is None or user.tenant_id != request.tenant_id or user.role != "owner":
        raise HTTPException(status_code=404, detail="Owner not found")
    remaining = await active_owner_ids(session, request.tenant_id)
    remaining.discard(user.id)
    if not remaining:
        raise HTTPException(status_code=409, detail="A tenant must keep at least one owner")
    # The former owner keeps read-only access; sessions are revoked so the
    # role change takes effect immediately.
    user.role = "viewer"
    user.token_version += 1
    await log_audit(
        session, request.tenant_id, None,
        action="owner.removed", resource_type="user", resource_id=str(user.id),
        details={"change_request_id": request.id},
    )
    return {"response": {"user_id": user.id, "role": "viewer"}, "status_code": 200}


async def _disable_detect_all(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    await set_runtime_flag(config, request.tenant_id, "detect_all", False)
    await log_audit(
        session, request.tenant_id, None,
        action="footage.detect_all_disabled", resource_type="settings",
        details={"change_request_id": request.id},
    )
    return {"response": {"detect_all": False}, "status_code": 200}


async def _coverage(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    from sentinel.footage.coverage import apply_coverage_change

    return await apply_coverage_change(session, request)


HANDLERS: dict[str, Handler] = {
    "owner.promote": _promote_owner,
    "owner.remove": _remove_owner,
    "detect_all.disable": _disable_detect_all,
    "retention.decrease": _retention_decrease,
    "recording.disable_clip_saving": _disable_clip_saving,
    "tenant.wipe_footage": _wipe,
    "incident.delete": _delete_incident,
    "camera.purge_deleted": _purge_cameras,
    "storage.reclaim_archived": _reclaim_archived,
}
for _action in (
    "zone.update", "zone.delete", "profile.update", "profile.activate", "profile.apply",
    "profile.replace_zones", "profile.delete", "schedule.create", "schedule.update",
    "schedule.delete", "camera.delete", "motion.update_config", "hotkey.trigger",
):
    HANDLERS[_action] = _coverage
