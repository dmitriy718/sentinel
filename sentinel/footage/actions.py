"""Worker-side handlers for approved footage change requests.

Each handler runs inside the executor's transaction and returns a JSON-safe
result. Handlers must not commit unless documented (the wipe commits because it
coordinates media staging with the database transaction).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import SentinelConfig
from sentinel.footage.policy import RETENTION_MIN_DAYS, active_owner_ids
from sentinel.footage.wipe import wipe_tenant_footage
from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.cellular import DeferredClipRequest
from sentinel.models.face import FaceRecognitionLog
from sentinel.models.floor_plan import CameraCalibration
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.mesh import MeshStreamLease
from sentinel.models.motion_proposal import MotionProposalConfig
from sentinel.models.pattern import (
    PatternCameraSettings,
    PatternEvent,
    PatternEventClip,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.models.plate_read import PlateRead
from sentinel.models.reid import CameraHandover, CameraTopologyEdge, GlobalTrack
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.storage.cleanup_outbox import (
    cleanup_summary_for_action,
    enqueue_cleanup_items,
    process_cleanup_outbox,
    summarize_cleanup_items,
)
from sentinel.storage.s3_archiver import global_s3_archiver
from sentinel.utils.audit import log_audit
from sentinel.utils.runtime_flags import set_runtime_flag
from sentinel.utils.tenant_scope import get_tenant_entity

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
    from sentinel.footage.executor import current_executor_tx_context  # noqa: PLC0415

    tx_ctx = current_executor_tx_context()
    if tx_ctx is not None and tx_ctx.request_id == request.id:
        return await wipe_tenant_footage(
            session,
            request.tenant_id,
            config,
            action_request_id=request.id,
            on_before_commit=tx_ctx.before_commit,
            process_outbox=False,
        )
    return await wipe_tenant_footage(
        session, request.tenant_id, config, action_request_id=request.id
    )


async def _delete_incident(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    incident_id = int(request.params["incident_id"])
    incident = await get_tenant_entity(session, Incident, incident_id, request.tenant_id)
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
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    # Preserve soft-deleted cameras that still carry legal-hold biometric log evidence
    # or PatternEvents linked to protected / incident-linked alerts.
    protected_alert_subq = select(Alert.id).where(
        Alert.tenant_id == request.tenant_id,
        or_(
            Alert.id.in_(select(IncidentAlert.alert_id)),
            Alert.status == "escalated",
            Alert.evidence_protected_at.isnot(None),
        ),
    )
    held_face_cam_ids = set(
        (
            await session.execute(
                select(FaceRecognitionLog.camera_id)
                .join(Camera, Camera.id == FaceRecognitionLog.camera_id)
                .where(
                    Camera.tenant_id == request.tenant_id,
                    Camera.deleted_at.isnot(None),
                    FaceRecognitionLog.legal_hold.is_(True),
                )
                .distinct()
            )
        ).scalars().all()
    )
    held_pattern_cam_ids = set(
        (
            await session.execute(
                select(PatternEvent.camera_id)
                .join(Camera, Camera.id == PatternEvent.camera_id)
                .where(
                    Camera.tenant_id == request.tenant_id,
                    Camera.deleted_at.isnot(None),
                    PatternEvent.alert_id.in_(protected_alert_subq),
                )
                .distinct()
            )
        ).scalars().all()
    )
    held_cam_ids = held_face_cam_ids | held_pattern_cam_ids
    rows = (
        await session.execute(
            select(Camera.id, Camera.name).where(
                Camera.tenant_id == request.tenant_id,
                Camera.deleted_at.isnot(None),
                *([Camera.id.notin_(held_cam_ids)] if held_cam_ids else []),
            )
        )
    ).all()
    if not rows:
        return {
            "purged": 0,
            "skipped_legal_hold": len(held_cam_ids),
            "media_cleanup_total": 0,
            "media_cleanup_completed": 0,
            "media_cleanup_pending": 0,
            "media_cleanup_failed": 0,
            "media_cleanup_dead_letter": 0,
            "media_removed": True,
        }

    for cam_id, cam_name in rows:
        await log_audit(
            session, request.tenant_id, None,
            action="camera.purge", resource_type="camera",
            resource_id=str(cam_id),
            details={"name": cam_name, "change_request_id": request.id},
        )

    purge_cam_ids = [r[0] for r in rows]
    cam_id_subq = select(Camera.id).where(
        Camera.tenant_id == request.tenant_id,
        Camera.deleted_at.isnot(None),
        Camera.id.in_(purge_cam_ids),
    )
    zone_id_subq = select(Zone.id).where(Zone.camera_id.in_(cam_id_subq))
    pattern_event_subq = select(PatternEvent.id).where(
        PatternEvent.camera_id.in_(cam_id_subq),
        or_(
            PatternEvent.alert_id.is_(None),
            PatternEvent.alert_id.notin_(protected_alert_subq),
        ),
    )

    # Detach preserved alerts (including evidence-protected alerts) from purged cameras/zones.
    await session.execute(
        update(Alert)
        .where(
            Alert.tenant_id == request.tenant_id,
            or_(Alert.camera_id.in_(cam_id_subq), Alert.zone_id.in_(zone_id_subq)),
        )
        .values(camera_id=None, zone_id=None)
    )

    # Remove non-nullable camera-dependent FK rows before deleting Camera rows.
    await session.execute(
        delete(DeferredClipRequest).where(
            DeferredClipRequest.tenant_id == request.tenant_id,
            DeferredClipRequest.camera_id.in_(cam_id_subq),
        )
    )
    tenant_clips_root = (
        Path(config.storage.clips_dir).resolve() / str(request.tenant_id)
    ).resolve()
    raw_pattern_clip_paths = [
        path
        for path in (
            await session.execute(
                select(PatternEventClip.path).where(
                    PatternEventClip.tenant_id == request.tenant_id,
                    PatternEventClip.event_id.in_(pattern_event_subq),
                    PatternEventClip.path.isnot(None),
                )
            )
        ).scalars().all()
        if path
    ]
    scoped_pattern_clip_paths: list[str] = []
    for raw_clip_path in raw_pattern_clip_paths:
        p = Path(raw_clip_path)
        if p.is_symlink() or ".." in p.parts:
            continue
        try:
            resolved_clip = p.resolve()
        except OSError:
            continue
        if resolved_clip != tenant_clips_root and resolved_clip.is_relative_to(
            tenant_clips_root
        ):
            scoped_pattern_clip_paths.append(str(resolved_clip))

    await session.execute(
        delete(PatternEventClip).where(PatternEventClip.event_id.in_(pattern_event_subq))
    )
    await session.execute(
        delete(PatternFeedback).where(PatternFeedback.event_id.in_(pattern_event_subq))
    )
    await session.execute(
        delete(PatternEvent).where(PatternEvent.id.in_(pattern_event_subq))
    )
    await session.execute(
        delete(PatternFeatureSample).where(PatternFeatureSample.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(PatternCameraSettings).where(PatternCameraSettings.camera_id.in_(cam_id_subq))
    )
    face_thumb_refs = [
        ref
        for ref in (
            await session.execute(
                select(FaceRecognitionLog.thumbnail_path).where(
                    FaceRecognitionLog.tenant_id == request.tenant_id,
                    FaceRecognitionLog.camera_id.in_(cam_id_subq),
                    FaceRecognitionLog.legal_hold.is_(False),
                    FaceRecognitionLog.thumbnail_path.isnot(None),
                )
            )
        ).scalars().all()
        if ref
    ]
    await session.execute(
        delete(FaceRecognitionLog).where(
            FaceRecognitionLog.tenant_id == request.tenant_id,
            FaceRecognitionLog.camera_id.in_(cam_id_subq),
            FaceRecognitionLog.legal_hold.is_(False),
        )
    )
    await session.execute(
        delete(CameraCalibration).where(CameraCalibration.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(VirtualStreamConfig).where(VirtualStreamConfig.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(MotionProposalConfig).where(MotionProposalConfig.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(AcousticEventLog).where(AcousticEventLog.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(AcousticConfig).where(AcousticConfig.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(VisualRuleGraph).where(VisualRuleGraph.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(MeshStreamLease).where(MeshStreamLease.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(CameraHandover).where(
            or_(
                CameraHandover.from_camera_id.in_(cam_id_subq),
                CameraHandover.to_camera_id.in_(cam_id_subq),
            )
        )
    )
    await session.execute(
        delete(CameraTopologyEdge).where(
            or_(
                CameraTopologyEdge.from_camera_id.in_(cam_id_subq),
                CameraTopologyEdge.to_camera_id.in_(cam_id_subq),
            )
        )
    )
    await session.execute(
        delete(GlobalTrack).where(
            or_(
                GlobalTrack.first_seen_camera_id.in_(cam_id_subq),
                GlobalTrack.last_seen_camera_id.in_(cam_id_subq),
            )
        )
    )
    await session.execute(
        delete(FrameEmbedding).where(FrameEmbedding.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(HeatmapData).where(HeatmapData.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(PlateRead).where(PlateRead.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(HotkeyBinding).where(HotkeyBinding.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(ProfileSchedule).where(ProfileSchedule.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(Zone).where(Zone.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(CameraProfile).where(CameraProfile.camera_id.in_(cam_id_subq))
    )
    await session.execute(
        delete(Camera).where(
            Camera.tenant_id == request.tenant_id,
            Camera.deleted_at.isnot(None),
            Camera.id.in_(purge_cam_ids),
        )
    )
    cleanup_items: list[dict[str, Any]] = [
        {
            "media_kind": "face_log",
            "target_ref": ref,
            "payload_json": {"faces_dir": config.storage.faces_dir},
        }
        for ref in face_thumb_refs
        if not ref.startswith("enroll:")
    ]
    for clip_path in scoped_pattern_clip_paths:
        cleanup_items.append(
            {
                "media_kind": "clip",
                "target_ref": clip_path,
                "payload_json": {"clips_dir": config.storage.clips_dir},
            }
        )

    enqueued = (
        await enqueue_cleanup_items(
            session,
            tenant_id=request.tenant_id,
            items=cleanup_items,
            action_request_id=request.id,
        )
        if cleanup_items
        else []
    )
    from sentinel.footage.executor import current_executor_tx_context  # noqa: PLC0415

    tx_ctx = current_executor_tx_context()
    if tx_ctx is not None and tx_ctx.request_id == request.id:
        # Leave commit and outbox execution to executor.py so DB removals,
        # cleanup outbox items, merkle_append, and EXECUTED_PENDING_FINALIZATION
        # commit in one atomic DB transaction.
        result: dict[str, Any] = {
            "purged": len(rows),
            "media_cleanup_total": len(enqueued),
            "media_cleanup_completed": 0,
            "media_cleanup_pending": len(enqueued),
            "media_cleanup_failed": 0,
            "media_cleanup_dead_letter": 0,
            "media_removed": len(enqueued) == 0,
        }
        if held_cam_ids:
            result["skipped_legal_hold"] = len(held_cam_ids)
        return result

    # Commit DB row removals and durable cleanup outbox intents atomically
    # before touching files on disk so a crash leaves retryable outbox state.
    await session.commit()

    if enqueued:
        await process_cleanup_outbox(
            session,
            config=config,
            action_request_id=request.id,
            item_ids=[row.id for row in enqueued] if request.id is None else None,
            limit=max(100, len(enqueued) + 10),
        )
        await session.commit()

    summary = (
        await cleanup_summary_for_action(session, request.id)
        if request.id is not None
        else summarize_cleanup_items(enqueued)
    )
    result: dict[str, Any] = {
        "purged": len(rows),
        "media_cleanup_total": summary["total"],
        "media_cleanup_completed": summary["completed"],
        "media_cleanup_pending": summary["pending"],
        "media_cleanup_failed": summary["failed"],
        "media_cleanup_dead_letter": summary["dead_letter"],
        "media_removed": summary["all_completed"],
    }
    if held_cam_ids:
        result["skipped_legal_hold"] = len(held_cam_ids)
    return result


async def _reclaim_archived(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig
) -> dict[str, Any]:
    from sentinel.footage.executor import current_executor_tx_context

    tx_ctx = current_executor_tx_context()
    if tx_ctx is not None and tx_ctx.request_id == request.id:
        # Leave commit and outbox execution to executor.py so DB state,
        # cleanup outbox items, merkle_append, and EXECUTED_PENDING_FINALIZATION
        # commit atomically before any local clip file is unlinked.
        deferred = await global_s3_archiver.reclaim_local_storage(
            session,
            request.tenant_id,
            older_than_days=int(request.params["older_than_days"]),
            clips_dir=config.storage.clips_dir,
            action_request_id=request.id,
            process_outbox=False,
        )
        assert isinstance(deferred, dict)
        queued_count = int(deferred["queued_count"])
        queued_files = list(deferred["queued_files"])
        return {
            "reclaimed_count": queued_count,
            "reclaimed_files": queued_files[:100],
            "queued_count": queued_count,
            "media_cleanup_deferred": True,
            "media_cleanup_total": queued_count,
            "media_cleanup_completed": 0,
            "media_cleanup_pending": queued_count,
            "media_cleanup_failed": 0,
            "media_cleanup_dead_letter": 0,
            "media_removed": queued_count == 0,
        }

    reclaimed = await global_s3_archiver.reclaim_local_storage(
        session,
        request.tenant_id,
        older_than_days=int(request.params["older_than_days"]),
        clips_dir=config.storage.clips_dir,
        action_request_id=request.id,
        process_outbox=True,
    )
    assert isinstance(reclaimed, list)
    summary = (
        await cleanup_summary_for_action(session, request.id)
        if request.id is not None
        else summarize_cleanup_items([])
    )
    return {
        "reclaimed_count": len(reclaimed),
        "reclaimed_files": reclaimed[:100],
        "media_cleanup_total": summary["total"],
        "media_cleanup_completed": summary["completed"],
        "media_cleanup_pending": summary["pending"],
        "media_cleanup_failed": summary["failed"],
        "media_cleanup_dead_letter": summary["dead_letter"],
        "media_removed": summary["all_completed"],
    }


async def _promote_owner(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    user = await get_tenant_entity(
        session, User, int(request.params["user_id"]), request.tenant_id
    )
    if user is None or not user.is_active:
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
    user = await get_tenant_entity(
        session, User, int(request.params["user_id"]), request.tenant_id
    )
    if user is None or user.role != "owner":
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


async def _enable_auto_enroll(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    from datetime import datetime, timezone  # noqa: PLC0415

    from sentinel.models.face import FaceSettings  # noqa: PLC0415

    settings = await session.get(FaceSettings, request.tenant_id)
    if settings is None:
        settings = FaceSettings(tenant_id=request.tenant_id)
        session.add(settings)
    settings.auto_enroll_consented = True
    settings.auto_enroll_attestation_version = request.params["attestation_version"]
    settings.auto_enroll_daily_cap = int(request.params.get("daily_cap", 50))
    settings.auto_enroll_enabled_at = datetime.now(timezone.utc).replace(tzinfo=None)
    settings.auto_enroll_paused_until = None
    await log_audit(
        session, request.tenant_id, None,
        action="faces.auto_enroll_enabled", resource_type="face_settings",
        details={"change_request_id": request.id, "attestation_version": request.params["attestation_version"]},
    )
    return {"response": {"auto_enroll_consented": True}, "status_code": 200}


async def _tenant_camera(session: AsyncSession, request: FootageChangeRequest) -> Camera:
    camera = await get_tenant_entity(
        session, Camera, int(request.params["camera_id"]), request.tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


async def _set_camera_audience(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    camera = await _tenant_camera(session, request)
    camera.audience = request.params["audience"]
    await log_audit(
        session, request.tenant_id, None,
        action="faces.camera_audience_changed", resource_type="camera", resource_id=str(camera.id),
        details={"change_request_id": request.id, "audience": camera.audience},
    )
    return {"response": {"camera_id": camera.id, "audience": camera.audience}, "status_code": 200}


async def _enable_camera_faces(
    session: AsyncSession, request: FootageChangeRequest, _config: SentinelConfig
) -> dict[str, Any]:
    camera = await _tenant_camera(session, request)
    camera.face_recognition_enabled = True
    await log_audit(
        session, request.tenant_id, None,
        action="faces.camera_enabled", resource_type="camera", resource_id=str(camera.id),
        details={"change_request_id": request.id},
    )
    return {"response": {"camera_id": camera.id, "face_recognition_enabled": True}, "status_code": 200}


HANDLERS: dict[str, Handler] = {
    "faces.auto_enroll.enable": _enable_auto_enroll,
    "faces.camera.audience": _set_camera_audience,
    "faces.camera.enable": _enable_camera_faces,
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
    "zone.create", "zone.update", "zone.delete", "profile.update", "profile.activate",
    "profile.apply", "profile.replace_zones", "profile.delete", "schedule.create",
    "schedule.update", "schedule.delete", "camera.delete", "motion.update_config",
    "hotkey.trigger", "acoustic.update_config", "s3.update_config",
):
    HANDLERS[_action] = _coverage
