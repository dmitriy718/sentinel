"""Privacy endpoints — data export and data deletion for GDPR/privacy compliance."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.config import load_config
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit import AuditLog
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import FaceRecognitionLog, KnownFace
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone

router = APIRouter(prefix="/api/privacy", tags=["privacy"])


@router.get("/export")
async def export_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream a comprehensive tenant export with bounded server memory."""
    tenant_id = user.tenant_id
    queries = {
        "tenant": select(Tenant).where(Tenant.id == tenant_id),
        "users": select(User).where(User.tenant_id == tenant_id),
        "auth_sessions": (
            select(AuthSession)
            .join(User, User.id == AuthSession.user_id)
            .where(User.tenant_id == tenant_id)
        ),
        "cameras": select(Camera).where(Camera.tenant_id == tenant_id),
        "profiles": (
            select(CameraProfile)
            .join(Camera, Camera.id == CameraProfile.camera_id)
            .where(Camera.tenant_id == tenant_id)
        ),
        "zones": (
            select(Zone)
            .join(Camera, Camera.id == Zone.camera_id)
            .where(Camera.tenant_id == tenant_id)
        ),
        "alerts": select(Alert).where(Alert.tenant_id == tenant_id),
        "alert_clips": (
            select(AlertClip)
            .join(Alert, Alert.id == AlertClip.alert_id)
            .where(Alert.tenant_id == tenant_id)
        ),
        "alert_notifications": (
            select(AlertNotification)
            .join(Alert, Alert.id == AlertNotification.alert_id)
            .where(Alert.tenant_id == tenant_id)
        ),
        "incidents": select(Incident).where(Incident.tenant_id == tenant_id),
        "incident_alerts": (
            select(IncidentAlert)
            .join(Incident, Incident.id == IncidentAlert.incident_id)
            .where(Incident.tenant_id == tenant_id)
        ),
        "face_logs": select(FaceRecognitionLog).where(
            FaceRecognitionLog.tenant_id == tenant_id
        ),
        "known_faces": select(KnownFace).where(KnownFace.tenant_id == tenant_id),
        "frame_embeddings": select(FrameEmbedding).where(
            FrameEmbedding.tenant_id == tenant_id
        ),
        "heatmaps": select(HeatmapData).where(
            HeatmapData.tenant_id == tenant_id
        ),
        "plate_reads": select(PlateRead).where(PlateRead.tenant_id == tenant_id),
        "vehicles_of_interest": select(VehicleOfInterest).where(
            VehicleOfInterest.tenant_id == tenant_id
        ),
        "schedules": select(ProfileSchedule).where(
            ProfileSchedule.tenant_id == tenant_id
        ),
        "hotkeys": select(HotkeyBinding).where(
            HotkeyBinding.tenant_id == tenant_id
        ),
        "audit_log": select(AuditLog).where(AuditLog.tenant_id == tenant_id),
        "webhooks": select(Webhook).where(Webhook.tenant_id == tenant_id),
        "webhook_deliveries": select(WebhookDelivery).where(
            WebhookDelivery.tenant_id == tenant_id
        ),
    }

    async def generate():
        header = {
            "export_date": datetime.now(timezone.utc).isoformat(),
            "tenant_id": tenant_id,
            "user_email": user.email,
            "format": "sentinel-privacy-export-v2",
            "note": (
                "Media is referenced by authenticated on-device metadata and "
                "is not embedded in this JSON export."
            ),
        }
        yield json.dumps(header)[:-1] + ',"data":{'
        first_section = True
        for section, query in queries.items():
            if not first_section:
                yield ","
            first_section = False
            yield json.dumps(section) + ":["
            first_row = True
            result = await session.stream_scalars(
                query.execution_options(yield_per=100)
            )
            async for record in result:
                if not first_row:
                    yield ","
                first_row = False
                yield json.dumps(
                    _privacy_record(record),
                    separators=(",", ":"),
                    default=str,
                )
            yield "]"
        yield "}}"

    return StreamingResponse(
        generate(),
        media_type="application/json",
        headers={
            "Content-Disposition": f'attachment; filename="sentinel_export_{tenant_id}.json"'
            ,
            "Cache-Control": "private, no-store",
        },
    )


def _privacy_record(record) -> dict:
    """Serialize mapped columns while excluding reusable credentials."""
    hidden = {
        "password_hash",
        "refresh_token_hash",
        "secret",
        "s3_config_encrypted",
    }
    data = {}
    for attribute in record.__mapper__.column_attrs:
        key = attribute.key
        if key in hidden:
            data[key] = "[redacted]"
            continue
        value = getattr(record, key)
        if key == "notification_prefs":
            data[key] = "[configured]" if value else None
        elif isinstance(value, datetime):
            data[key] = value.isoformat()
        elif isinstance(value, bytes):
            data[key] = f"[binary:{len(value)} bytes]"
        else:
            data[key] = value
    return data


@router.delete("/delete-all")
async def delete_all_my_data(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Delete ALL data for the current user's tenant.

    This permanently removes: cameras, zones, alerts, clips, notifications.
    The user account itself is preserved (so they can log in and see the
    confirmation). To fully remove the account, contact the admin.

    This action is irreversible.
    """
    require_owner(user)
    tenant_id = user.tenant_id
    config = load_config()

    alert_ids_result = await session.execute(
        select(Alert.id).where(Alert.tenant_id == tenant_id)
    )
    alert_ids = [row[0] for row in alert_ids_result.all()]

    cam_ids_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == tenant_id)
    )
    cam_ids = [row[0] for row in cam_ids_result.all()]
    user_ids_result = await session.execute(
        select(User.id).where(User.tenant_id == tenant_id)
    )
    user_ids = [row[0] for row in user_ids_result.all()]

    # Move tenant media aside before changing the database. A database failure
    # can then restore the original directories; a process crash leaves a
    # clearly named deletion staging directory rather than silently orphaning
    # personal data.
    staged_paths = await asyncio.to_thread(
        _stage_tenant_media, config.storage.clips_dir, tenant_id
    )
    try:
        if alert_ids:
            await session.execute(
                delete(AlertNotification).where(
                    AlertNotification.alert_id.in_(alert_ids)
                )
            )
            await session.execute(
                delete(AlertClip).where(AlertClip.alert_id.in_(alert_ids))
            )
            await session.execute(
                delete(IncidentAlert).where(IncidentAlert.alert_id.in_(alert_ids))
            )

        await session.execute(delete(Incident).where(Incident.tenant_id == tenant_id))
        await session.execute(delete(Alert).where(Alert.tenant_id == tenant_id))
        await session.execute(
            delete(FaceRecognitionLog).where(
                FaceRecognitionLog.tenant_id == tenant_id
            )
        )
        await session.execute(delete(KnownFace).where(KnownFace.tenant_id == tenant_id))
        await session.execute(
            delete(FrameEmbedding).where(FrameEmbedding.tenant_id == tenant_id)
        )
        await session.execute(
            delete(HeatmapData).where(HeatmapData.tenant_id == tenant_id)
        )
        await session.execute(delete(PlateRead).where(PlateRead.tenant_id == tenant_id))
        await session.execute(
            delete(VehicleOfInterest).where(
                VehicleOfInterest.tenant_id == tenant_id
            )
        )
        await session.execute(
            delete(ProfileSchedule).where(ProfileSchedule.tenant_id == tenant_id)
        )
        await session.execute(
            delete(HotkeyBinding).where(HotkeyBinding.tenant_id == tenant_id)
        )
        await session.execute(delete(Webhook).where(Webhook.tenant_id == tenant_id))

        if cam_ids:
            await session.execute(delete(Zone).where(Zone.camera_id.in_(cam_ids)))
            await session.execute(
                delete(CameraProfile).where(CameraProfile.camera_id.in_(cam_ids))
            )
        await session.execute(delete(Camera).where(Camera.tenant_id == tenant_id))

        # Tenant accounts remain usable, but personal notification settings and
        # every existing login session are removed.
        if user_ids:
            await session.execute(
                delete(AuthSession).where(AuthSession.user_id.in_(user_ids))
            )
        await session.execute(
            update(User)
            .where(User.tenant_id == tenant_id)
            .values(notification_prefs=None, token_version=User.token_version + 1)
        )
        await session.execute(delete(AuditLog).where(AuditLog.tenant_id == tenant_id))
        await session.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(branding=None, s3_config_encrypted=None)
        )
        await session.commit()
    except Exception:
        await session.rollback()
        await asyncio.to_thread(_restore_staged_media, staged_paths)
        raise HTTPException(
            status_code=500,
            detail="Data deletion failed; no database data was removed",
        )

    await _purge_tenant_redis(config.redis.url, tenant_id, cam_ids)
    await asyncio.to_thread(_destroy_staged_media, staged_paths)
    # A still-running capture process can recreate a tenant directory during
    # deletion. Sweep it once more after the cameras and runtime keys are gone.
    await asyncio.to_thread(_remove_live_tenant_media, config.storage.clips_dir, tenant_id)

    return {
        "status": "deleted",
        "tenant_id": tenant_id,
        "deleted": {
            "alerts": len(alert_ids),
            "cameras": len(cam_ids),
            "media_removed": True,
        },
        "note": "User accounts are preserved; all sessions were revoked.",
    }


def _tenant_media_paths(clips_dir: str, tenant_id: int) -> list[Path]:
    storage_root = Path(clips_dir).resolve().parent
    paths = [
        Path(clips_dir).resolve() / str(tenant_id),
        storage_root / "timelapses" / str(tenant_id),
        storage_root / "false_positives" / str(tenant_id),
    ]
    for path in paths:
        expected_name = str(tenant_id)
        if path.name != expected_name:
            raise ValueError("Unsafe tenant media path")
    return paths


def _stage_tenant_media(
    clips_dir: str, tenant_id: int
) -> list[tuple[Path, Path]]:
    staged: list[tuple[Path, Path]] = []
    try:
        for source in _tenant_media_paths(clips_dir, tenant_id):
            if not source.exists():
                continue
            target = source.parent / (
                f".sentinel-deleting-{tenant_id}-{uuid.uuid4().hex}"
            )
            os.replace(source, target)
            staged.append((source, target))
    except Exception:
        _restore_staged_media(staged)
        raise
    return staged


def _restore_staged_media(staged: list[tuple[Path, Path]]) -> None:
    for source, target in reversed(staged):
        if target.exists() and not source.exists():
            os.replace(target, source)


def _destroy_staged_media(staged: list[tuple[Path, Path]]) -> None:
    for _source, target in staged:
        if target.exists():
            shutil.rmtree(target)


def _remove_live_tenant_media(clips_dir: str, tenant_id: int) -> None:
    for path in _tenant_media_paths(clips_dir, tenant_id):
        if path.exists():
            shutil.rmtree(path)


async def _purge_tenant_redis(
    redis_url: str, tenant_id: int, camera_ids: list[int]
) -> None:
    """Best-effort removal of volatile tenant data after the DB commit."""
    client = redis_async.from_url(redis_url, decode_responses=True)
    try:
        keys: set[str] = set()
        patterns = [
            f"sentinel:tenant:{tenant_id}:*",
            f"sentinel:heatmap:{tenant_id}:*",
        ]
        for pattern in patterns:
            async for key in client.scan_iter(match=pattern, count=100):
                keys.add(key)
        for camera_id in camera_ids:
            keys.update(
                {
                    f"sentinel:camera_tenant:{camera_id}",
                    f"sentinel:frame:{camera_id}",
                    f"sentinel:heartbeat:{camera_id}",
                    f"sentinel:preview:{camera_id}",
                }
            )
        if keys:
            await client.delete(*keys)

        # Remove queued events belonging to the tenant. Chunked reads avoid
        # loading a long-lived appliance stream into RAM.
        last_id = "-"
        while True:
            entries = await client.xrange(
                "sentinel:alerts", min=last_id, max="+", count=250
            )
            if last_id != "-" and entries and entries[0][0] == last_id:
                entries = entries[1:]
            if not entries:
                break
            delete_ids = []
            for event_id, fields in entries:
                try:
                    payload = json.loads(fields.get("payload", "{}"))
                except (TypeError, json.JSONDecodeError):
                    continue
                if payload.get("tenant_id") == tenant_id:
                    delete_ids.append(event_id)
            if delete_ids:
                await client.xdel("sentinel:alerts", *delete_ids)
            last_id = entries[-1][0]
            if len(entries) < 249:
                break
    except Exception:
        # Durable database/media deletion has completed. Redis entries expire
        # or become unresolvable after cameras are removed, so do not misreport
        # the irreversible operation as failed.
        pass
    finally:
        await client.aclose()
