"""Tenant-wide footage and data wipe, executed only by the alert worker.

Moved from ``DELETE /api/privacy/delete-all``. That endpoint now records an
owner dual-control change request; this code runs after approval. Unlike the
previous implementation, the tenant's audit log and hash chain are preserved so
the wipe itself remains provable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

import redis.asyncio as redis_async
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import SentinelConfig
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
)
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.zone import Zone
from sentinel.provenance.key_vault import crypto_shred_tenant_kek
from sentinel.provenance.models import ProvenanceReceipt, ensure_provenance_tables

logger = logging.getLogger("sentinel.footage.wipe")


async def wipe_tenant_footage(
    session: AsyncSession, tenant_id: int, config: SentinelConfig
) -> dict[str, Any]:
    """Delete all tenant footage and footage-derived data. Commits."""

    await ensure_provenance_tables(session)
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
        # O(1) tenant KEK crypto-shredding: zeroize and rotate salt_{tenant,v}
        # before media unlinking while preserving MerkleAuditBlock hash chains.
        shred_summary = await crypto_shred_tenant_kek(session, tenant_id)
        await session.execute(
            delete(ProvenanceReceipt).where(ProvenanceReceipt.tenant_id == tenant_id)
        )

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
        await session.execute(delete(KnownFaceSample).where(KnownFaceSample.tenant_id == tenant_id))
        await session.execute(
            delete(FaceSuppressionTemplate).where(FaceSuppressionTemplate.tenant_id == tenant_id)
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
        await session.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(branding=None, s3_config_encrypted=None)
        )
        await session.commit()
    except Exception:
        await session.rollback()
        await asyncio.to_thread(_restore_staged_media, staged_paths)
        raise

    # The database deletion is committed and irreversible. Cleanup problems
    # are reported in the result instead of marking the request failed.
    media_removed = True
    try:
        await _purge_tenant_redis(config.redis.url, tenant_id, cam_ids)
        await asyncio.to_thread(_destroy_staged_media, staged_paths)
        # A still-running capture process can recreate a tenant directory during
        # deletion. Sweep it once more after the cameras and runtime keys are gone.
        await asyncio.to_thread(_remove_live_tenant_media, config.storage.clips_dir, tenant_id)
    except Exception:
        logger.exception("Tenant %s media cleanup incomplete after wipe", tenant_id)
        media_removed = False

    return {
        "alerts_deleted": len(alert_ids),
        "cameras_deleted": len(cam_ids),
        "media_removed": media_removed,
        "audit_log_preserved": True,
        "kek_shredded": True,
        "new_key_version": shred_summary["new_key_version"],
    }


def _tenant_media_paths(clips_dir: str, tenant_id: int) -> list[Path]:
    storage_root = Path(clips_dir).resolve().parent
    paths = [
        Path(clips_dir).resolve() / str(tenant_id),
        storage_root / "timelapses" / str(tenant_id),
        storage_root / "false_positives" / str(tenant_id),
        storage_root / "faces" / str(tenant_id),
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


async def _clear_transient_camera_keys(camera_ids: list[int]) -> None:
    """Remove live stills and demand keys from redis-transient (best effort)."""
    if not camera_ids:
        return
    from sentinel.utils.transient_redis import (
        get_transient_redis_async,
        legacy_frame_demand_key,
        legacy_frame_key,
        live_demand_key,
    )

    client = get_transient_redis_async()
    try:
        keys = []
        for camera_id in camera_ids:
            keys.append(legacy_frame_key(camera_id))
            keys.append(legacy_frame_demand_key(camera_id))
            keys.extend(live_demand_key(camera_id, level) for level in (0, 1, 2))
        await client.delete(*keys)
    except Exception:
        logger.warning("Could not clear live frames from redis-transient during wipe")
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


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
                    f"sentinel:heartbeat:{camera_id}",
                    f"sentinel:preview:{camera_id}",
                }
            )
        if keys:
            await client.delete(*keys)
        await _clear_transient_camera_keys(camera_ids)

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
