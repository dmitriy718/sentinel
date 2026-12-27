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
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import redis.asyncio as redis_async
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import SentinelConfig
from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.cellular import CellularModeConfig, DeferredClipRequest
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSubjectRequest,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.fleet import E2EEKeyEnvelope
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.mesh import MeshStreamLease
from sentinel.models.motion_proposal import MotionProposalConfig
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternDpiaDocument,
    PatternEvent,
    PatternEventClip,
    PatternFeatureSample,
    PatternFeedback,
    PatternSiteSettings,
)
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.reid import CameraHandover, CameraTopologyEdge, GlobalTrack
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.models.sso import SSOIdentityLink, SSOProvider
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.sensor import DigitalTwinAsset, RadarSensor, TamperEvent, ThermalConfig
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.patterns.storage import dpia_root
from sentinel.provenance.key_vault import crypto_shred_tenant_kek
from sentinel.provenance.models import (
    OwnerApprovalKey,
    ProvenanceReceipt,
    ensure_provenance_tables,
)
from sentinel.services import session_revocation
from sentinel.storage.cleanup_outbox import (
    STATUS_COMPLETED,
    cleanup_summary_for_action,
    cleanup_summary_for_items,
    enqueue_cleanup_items,
    process_cleanup_outbox,
)

logger = logging.getLogger("sentinel.footage.wipe")


async def wipe_tenant_footage(
    session: AsyncSession,
    tenant_id: int,
    config: SentinelConfig,
    *,
    action_request_id: int | None = None,
    redis_client: Any = None,
    on_before_commit: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]] | None = None,
    process_outbox: bool = True,
) -> dict[str, Any]:
    """Delete all tenant footage and footage-derived data. Commits."""

    await ensure_provenance_tables(session)
    alerts_deleted = int(
        await session.scalar(
            select(func.count()).select_from(Alert).where(Alert.tenant_id == tenant_id)
        )
        or 0
    )

    cam_ids_result = await session.execute(
        select(Camera.id).where(Camera.tenant_id == tenant_id)
    )
    cam_ids = [row[0] for row in cam_ids_result.all()]

    user_ids_result = await session.execute(
        select(User.id).where(User.tenant_id == tenant_id)
    )
    affected_user_ids = [int(row[0]) for row in user_ids_result.all()]

    alert_id_subq = select(Alert.id).where(Alert.tenant_id == tenant_id)
    cam_id_subq = select(Camera.id).where(Camera.tenant_id == tenant_id)
    user_id_subq = select(User.id).where(User.tenant_id == tenant_id)
    incident_id_subq = select(Incident.id).where(Incident.tenant_id == tenant_id)
    pattern_event_subq = select(PatternEvent.id).where(PatternEvent.tenant_id == tenant_id)

    disclosure_paths = [
        p
        for p in (
            await session.execute(
                select(DisclosurePack.redacted_archive_path).where(
                    DisclosurePack.tenant_id == tenant_id,
                    DisclosurePack.redacted_archive_path.isnot(None),
                )
            )
        ).scalars().all()
        if p
    ]

    # Move tenant media aside before changing the database. A database failure
    # can then restore the original directories; a process crash leaves a
    # clearly named deletion staging directory rather than silently orphaning
    # personal data.
    staged_paths = await asyncio.to_thread(
        _stage_tenant_media, config, tenant_id, disclosure_paths
    )
    try:
        # O(1) tenant KEK crypto-shredding: zeroize and rotate salt_{tenant,v}
        # before media unlinking while preserving MerkleAuditBlock hash chains.
        shred_summary = await crypto_shred_tenant_kek(session, tenant_id)
        await session.execute(
            delete(ProvenanceReceipt).where(ProvenanceReceipt.tenant_id == tenant_id)
        )

        # 1. Alert & clip & pattern-event dependents (SQL subqueries — no unbounded Python lists)
        await session.execute(
            delete(AlertNotification).where(AlertNotification.alert_id.in_(alert_id_subq))
        )
        await session.execute(
            delete(AlertClip).where(AlertClip.alert_id.in_(alert_id_subq))
        )
        await session.execute(
            delete(IncidentAlert).where(
                or_(
                    IncidentAlert.alert_id.in_(alert_id_subq),
                    IncidentAlert.incident_id.in_(incident_id_subq),
                )
            )
        )
        await session.execute(
            delete(DeferredClipRequest).where(DeferredClipRequest.tenant_id == tenant_id)
        )
        await session.execute(
            delete(ArchivedClipMetadata).where(ArchivedClipMetadata.tenant_id == tenant_id)
        )
        await session.execute(
            delete(PatternEventClip).where(
                or_(
                    PatternEventClip.tenant_id == tenant_id,
                    PatternEventClip.event_id.in_(pattern_event_subq),
                )
            )
        )
        await session.execute(
            delete(PatternFeedback).where(
                or_(
                    PatternFeedback.tenant_id == tenant_id,
                    PatternFeedback.event_id.in_(pattern_event_subq),
                )
            )
        )
        await session.execute(
            delete(PatternEvent).where(PatternEvent.tenant_id == tenant_id)
        )
        await session.execute(
            delete(FaceRecognitionLog).where(
                FaceRecognitionLog.tenant_id == tenant_id
            )
        )
        await session.execute(
            delete(DisclosurePack).where(DisclosurePack.tenant_id == tenant_id)
        )
        await session.execute(delete(Incident).where(Incident.tenant_id == tenant_id))
        await session.execute(delete(Alert).where(Alert.tenant_id == tenant_id))

        # 2. Face & consent records (children before FaceRelease)
        await session.execute(
            delete(KnownFaceSample).where(KnownFaceSample.tenant_id == tenant_id)
        )
        await session.execute(
            delete(FaceSuppressionTemplate).where(
                FaceSuppressionTemplate.tenant_id == tenant_id
            )
        )
        await session.execute(delete(KnownFace).where(KnownFace.tenant_id == tenant_id))
        await session.execute(
            delete(FaceRelease).where(FaceRelease.tenant_id == tenant_id)
        )
        await session.execute(
            delete(FaceSubjectRequest).where(FaceSubjectRequest.tenant_id == tenant_id)
        )
        await session.execute(
            delete(FaceSettings).where(FaceSettings.tenant_id == tenant_id)
        )

        # 3. Pattern & camera & site dependents (children before FloorPlan, CameraProfile, Camera, Site)
        await session.execute(
            delete(PatternFeatureSample).where(PatternFeatureSample.tenant_id == tenant_id)
        )
        await session.execute(
            delete(PatternCameraSettings).where(PatternCameraSettings.tenant_id == tenant_id)
        )
        await session.execute(
            delete(PatternDpiaDocument).where(PatternDpiaDocument.tenant_id == tenant_id)
        )
        await session.execute(
            delete(PatternCalibration).where(PatternCalibration.tenant_id == tenant_id)
        )
        await session.execute(
            delete(PatternSiteSettings).where(PatternSiteSettings.tenant_id == tenant_id)
        )
        await session.execute(
            delete(CameraCalibration).where(
                or_(
                    CameraCalibration.tenant_id == tenant_id,
                    CameraCalibration.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(RadarSensor).where(RadarSensor.tenant_id == tenant_id)
        )
        await session.execute(
            delete(FloorPlan).where(FloorPlan.tenant_id == tenant_id)
        )
        await session.execute(
            delete(DigitalTwinAsset).where(DigitalTwinAsset.tenant_id == tenant_id)
        )
        await session.execute(
            delete(E2EEKeyEnvelope).where(E2EEKeyEnvelope.tenant_id == tenant_id)
        )
        await session.execute(
            delete(TamperEvent).where(
                or_(
                    TamperEvent.tenant_id == tenant_id,
                    TamperEvent.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(ThermalConfig).where(
                or_(
                    ThermalConfig.tenant_id == tenant_id,
                    ThermalConfig.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(VirtualStreamConfig).where(
                or_(
                    VirtualStreamConfig.tenant_id == tenant_id,
                    VirtualStreamConfig.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(MotionProposalConfig).where(
                or_(
                    MotionProposalConfig.tenant_id == tenant_id,
                    MotionProposalConfig.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(AcousticEventLog).where(
                or_(
                    AcousticEventLog.tenant_id == tenant_id,
                    AcousticEventLog.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(AcousticConfig).where(
                or_(
                    AcousticConfig.tenant_id == tenant_id,
                    AcousticConfig.camera_id.in_(cam_id_subq),
                )
            )
        )
        await session.execute(
            delete(VisualRuleGraph).where(VisualRuleGraph.tenant_id == tenant_id)
        )
        await session.execute(
            delete(MeshStreamLease).where(MeshStreamLease.tenant_id == tenant_id)
        )
        await session.execute(
            delete(CameraHandover).where(CameraHandover.tenant_id == tenant_id)
        )
        await session.execute(
            delete(CameraTopologyEdge).where(CameraTopologyEdge.tenant_id == tenant_id)
        )
        await session.execute(
            delete(GlobalTrack).where(GlobalTrack.tenant_id == tenant_id)
        )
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
            delete(WebhookDelivery).where(WebhookDelivery.tenant_id == tenant_id)
        )
        await session.execute(delete(Webhook).where(Webhook.tenant_id == tenant_id))
        await session.execute(
            delete(HotkeyBinding).where(HotkeyBinding.tenant_id == tenant_id)
        )
        await session.execute(
            delete(ProfileSchedule).where(ProfileSchedule.tenant_id == tenant_id)
        )
        await session.execute(delete(Zone).where(Zone.camera_id.in_(cam_id_subq)))
        await session.execute(
            delete(CameraProfile).where(CameraProfile.camera_id.in_(cam_id_subq))
        )
        await session.execute(
            delete(ArchivedClipMetadata).where(ArchivedClipMetadata.tenant_id == tenant_id)
        )
        await session.execute(
            delete(S3ArchiveConfig).where(S3ArchiveConfig.tenant_id == tenant_id)
        )
        await session.execute(
            delete(HABridgeConfig).where(HABridgeConfig.tenant_id == tenant_id)
        )
        await session.execute(
            delete(CellularModeConfig).where(CellularModeConfig.tenant_id == tenant_id)
        )
        sso_provider_subq = select(SSOProvider.id).where(SSOProvider.tenant_id == tenant_id)
        await session.execute(
            delete(SSOIdentityLink).where(
                or_(
                    SSOIdentityLink.user_id.in_(user_id_subq),
                    SSOIdentityLink.provider_id.in_(sso_provider_subq),
                )
            )
        )
        await session.execute(delete(SSOProvider).where(SSOProvider.tenant_id == tenant_id))
        await session.execute(
            delete(OwnerApprovalKey).where(OwnerApprovalKey.tenant_id == tenant_id)
        )
        await session.execute(delete(Camera).where(Camera.tenant_id == tenant_id))
        await session.execute(delete(Site).where(Site.tenant_id == tenant_id))

        # Tenant accounts remain usable, but personal notification settings and
        # every existing login session are removed.
        await session.execute(
            delete(AuthSession).where(AuthSession.user_id.in_(user_id_subq))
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
        cleanup_items: list[dict[str, Any]] = [
            {
                "media_kind": "staged_dir",
                "target_ref": str(target),
                "payload_json": {"source": str(source)},
            }
            for source, target in staged_paths
        ]
        cleanup_items.append(
            {
                "media_kind": "redis_tenant",
                "target_ref": f"tenant:{tenant_id}",
                "payload_json": {
                    "camera_ids": cam_ids,
                },
            }
        )
        enqueued_rows = await enqueue_cleanup_items(
            session,
            tenant_id=tenant_id,
            items=cleanup_items,
            action_request_id=action_request_id,
        )
        enqueued_ids = [row.id for row in enqueued_rows]
        base_result: dict[str, Any] = {
            "alerts_deleted": alerts_deleted,
            "cameras_deleted": len(cam_ids),
            "media_removed": False,
            "redis_purged": False,
            "media_cleanup_total": len(enqueued_ids),
            "media_cleanup_completed": 0,
            "media_cleanup_pending": len(enqueued_ids),
            "media_cleanup_failed": 0,
            "media_cleanup_dead_letter": 0,
            "cleanup_all_completed": False,
            "audit_log_preserved": True,
            "kek_shredded": True,
            "new_key_version": shred_summary["new_key_version"],
        }
        if on_before_commit is not None:
            await on_before_commit(session, base_result)
        await session.commit()
    except Exception:
        await session.rollback()
        await asyncio.to_thread(_restore_staged_media, staged_paths)
        raise

    # Bulk SQL User/AuthSession updates above bypass SQLAlchemy ORM before_flush
    # hooks; broadcast explicit revocations immediately so active WS/MJPEG streams
    # terminate across all workers without waiting for periodic revalidation.
    if affected_user_ids:
        await session_revocation.publish_revocations_async(affected_user_ids)

    if not process_outbox:
        recreated_live = await asyncio.to_thread(
            lambda: [p for p in _tenant_media_paths(config, tenant_id) if p.exists()]
        )
        if recreated_live:
            live_rows = await enqueue_cleanup_items(
                session,
                tenant_id=tenant_id,
                items=[
                    {
                        "media_kind": "staged_dir",
                        "target_ref": str(path),
                        "payload_json": {"mode": "live_tenant_dir"},
                    }
                    for path in recreated_live
                ],
                action_request_id=action_request_id,
            )
            enqueued_ids.extend(row.id for row in live_rows)
            base_result["media_cleanup_total"] = len(enqueued_ids)
            base_result["media_cleanup_pending"] = len(enqueued_ids)
            await session.commit()
        return base_result

    # The database deletion and cleanup outbox intents are committed and
    # irreversible. Run an immediate outbox processing pass; any transient
    # disk or Redis error stays durably recorded for maintenance retries.
    await process_cleanup_outbox(
        session,
        config=config,
        redis_client=redis_client,
        action_request_id=action_request_id,
        item_ids=enqueued_ids if action_request_id is None else None,
        limit=max(100, len(enqueued_ids) + 10),
    )
    # A still-running capture process can recreate a tenant directory during
    # deletion. Sweep any recreated directories through the durable outbox too.
    recreated_live = await asyncio.to_thread(
        lambda: [p for p in _tenant_media_paths(config, tenant_id) if p.exists()]
    )
    if recreated_live:
        live_rows = await enqueue_cleanup_items(
            session,
            tenant_id=tenant_id,
            items=[
                {
                    "media_kind": "staged_dir",
                    "target_ref": str(path),
                    "payload_json": {"mode": "live_tenant_dir"},
                }
                for path in recreated_live
            ],
            action_request_id=action_request_id,
        )
        live_ids = [row.id for row in live_rows]
        enqueued_ids.extend(live_ids)
        await session.commit()
        await process_cleanup_outbox(
            session,
            config=config,
            redis_client=redis_client,
            item_ids=live_ids,
            limit=max(100, len(live_ids) + 10),
        )
    await session.commit()

    summary = (
        await cleanup_summary_for_action(session, action_request_id)
        if action_request_id is not None
        else await cleanup_summary_for_items(session, enqueued_ids)
    )
    disk_items = [
        item for item in summary["items"] if item["media_kind"] == "staged_dir"
    ]
    redis_items = [
        item for item in summary["items"] if item["media_kind"] == "redis_tenant"
    ]
    media_removed = all(item["status"] == STATUS_COMPLETED for item in disk_items)
    redis_purged = all(item["status"] == STATUS_COMPLETED for item in redis_items)
    if not media_removed:
        logger.warning(
            "Tenant %s staged media cleanup incomplete after wipe; retry scheduled in cleanup outbox",
            tenant_id,
        )

    return {
        "alerts_deleted": alerts_deleted,
        "cameras_deleted": len(cam_ids),
        "media_removed": media_removed,
        "redis_purged": redis_purged,
        "media_cleanup_total": summary["total"],
        "media_cleanup_completed": summary["completed"],
        "media_cleanup_pending": summary["pending"],
        "media_cleanup_failed": summary["failed"],
        "media_cleanup_dead_letter": summary["dead_letter"],
        "cleanup_all_completed": summary["all_completed"],
        "audit_log_preserved": True,
        "kek_shredded": True,
        "new_key_version": shred_summary["new_key_version"],
    }


def _tenant_media_paths(
    config_or_clips_dir: SentinelConfig | str | Path, tenant_id: int
) -> list[Path]:
    if isinstance(config_or_clips_dir, SentinelConfig):
        clips_path = Path(config_or_clips_dir.storage.clips_dir).resolve()
        faces_path = Path(config_or_clips_dir.storage.faces_dir).resolve()
    else:
        clips_path = Path(config_or_clips_dir).resolve()
        faces_path = clips_path.parent / "faces"

    storage_root = clips_path.parent
    tid = str(tenant_id)
    candidates = [
        clips_path / tid,
        storage_root / "timelapses" / tid,
        storage_root / "false_positives" / tid,
        storage_root / "faces" / tid,
        storage_root / "pattern-dpia" / tid,
        faces_path / tid,
        faces_path.parent / "pattern-dpia" / tid,
        dpia_root().resolve() / tid,
    ]
    paths: list[Path] = []
    seen: set[Path] = set()
    for path in candidates:
        if path.name != tid:
            raise ValueError("Unsafe tenant media path")
        if path not in seen:
            seen.add(path)
            paths.append(path)
    return paths


def _tenant_disclosure_dir(config: SentinelConfig, tenant_id: int) -> Path:
    exports_root = Path(
        getattr(config.storage, "exports_dir", None)
        or Path(config.storage.clips_dir).parent / "exports"
    ).resolve()
    return (exports_root / f"tenant_{int(tenant_id)}" / "disclosure").resolve()


def _stage_tenant_media(
    config_or_clips_dir: SentinelConfig | str | Path,
    tenant_id: int,
    disclosure_paths: list[str] | None = None,
) -> list[tuple[Path, Path]]:
    staged: list[tuple[Path, Path]] = []
    try:
        candidates = list(_tenant_media_paths(config_or_clips_dir, tenant_id))
        if isinstance(config_or_clips_dir, SentinelConfig):
            disc_dir = _tenant_disclosure_dir(config_or_clips_dir, tenant_id)
            if os.path.lexists(disc_dir):
                candidates.append(disc_dir)
            for raw_path in disclosure_paths or []:
                p = Path(raw_path)
                if p.is_symlink() or ".." in p.parts:
                    continue
                try:
                    resolved = p.resolve()
                except OSError:
                    continue
                if (
                    resolved != disc_dir
                    and resolved.is_relative_to(disc_dir)
                    and os.path.lexists(resolved)
                    and resolved not in candidates
                ):
                    candidates.append(resolved)
        for source in candidates:
            if not os.path.lexists(source):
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
        if os.path.lexists(target) and not os.path.lexists(source):
            os.replace(target, source)


def _remove_path_safe(target: Path) -> None:
    if not os.path.lexists(target):
        return
    if target.is_symlink() or target.is_file():
        target.unlink()
    else:
        shutil.rmtree(target)


def _destroy_staged_media(staged: list[tuple[Path, Path]]) -> None:
    for _source, target in staged:
        _remove_path_safe(target)


def _remove_live_tenant_media(
    config_or_clips_dir: SentinelConfig | str | Path, tenant_id: int
) -> None:
    for path in _tenant_media_paths(config_or_clips_dir, tenant_id):
        _remove_path_safe(path)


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


async def purge_tenant_redis(
    redis_url: str,
    tenant_id: int,
    camera_ids: list[int],
    *,
    redis_client: Any = None,
) -> None:
    """Purge volatile tenant Redis keys and stream entries; raises on Redis errors."""
    owns_client = redis_client is None
    client = (
        redis_async.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        if owns_client
        else redis_client
    )
    try:
        keys: set[str] = set()
        patterns = [
            f"sentinel:tenant:{tenant_id}:*",
            f"sentinel:heatmap:{tenant_id}:*",
        ]
        for pattern in patterns:
            async for key in client.scan_iter(match=pattern, count=100):
                keys.add(key)
        keys.add(f"sentinel:faces:gallery:{tenant_id}:version")
        for camera_id in camera_ids:
            keys.update(
                {
                    f"sentinel:camera_tenant:{camera_id}",
                    f"sentinel:heartbeat:{camera_id}",
                    f"sentinel:preview:{camera_id}",
                    f"sentinel:trace:{camera_id}",
                }
            )
        if keys:
            await client.delete(*keys)
        await _clear_transient_camera_keys(camera_ids)

        # Clean volatile face & pattern streams for wiped cameras.
        cam_id_set = {int(cid) for cid in camera_ids}
        if cam_id_set:
            for stream_key in ("sentinel:faces:events", "sentinel:patterns"):
                last_sid = "-"
                while True:
                    s_entries = await client.xrange(stream_key, min=last_sid, max="+", count=250)
                    if last_sid != "-" and s_entries and s_entries[0][0] == last_sid:
                        s_entries = s_entries[1:]
                    if not s_entries:
                        break
                    del_sids = []
                    for sid, sfields in s_entries:
                        try:
                            scam = sfields.get("camera_id")
                            if scam is not None and int(scam) in cam_id_set:
                                del_sids.append(sid)
                        except (TypeError, ValueError):
                            pass
                    if del_sids:
                        await client.xdel(stream_key, *del_sids)
                    last_sid = s_entries[-1][0]
                    if len(s_entries) < 249:
                        break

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
    finally:
        if owns_client:
            try:
                await client.aclose()
            except Exception:
                pass


async def _purge_tenant_redis(
    redis_url: str, tenant_id: int, camera_ids: list[int]
) -> None:
    """Backward-compatible wrapper around :func:`purge_tenant_redis`."""
    await purge_tenant_redis(redis_url, tenant_id, camera_ids)
