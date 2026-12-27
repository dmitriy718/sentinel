"""Durable alert ingestion and database-backed notification delivery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import signal
import socket
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from redis.exceptions import RedisError
import redis.asyncio as async_redis
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sentinel.alert_engine import AlertEngine
from sentinel.config import SentinelConfig, load_config
from sentinel.license import validate_license
from sentinel.maintenance import MaintenanceState, run_due_maintenance
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.base import get_engine
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.notifications.dispatcher import NotificationDispatcher
from sentinel.notifications.preferences import decrypt_preferences
from sentinel.notifications.tasks import dispatch_with_tracking
from sentinel.patterns import notify as pattern_notify
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.startup_validation import validate_startup_config

logger = logging.getLogger("sentinel.alert_worker")

STREAM_NAME = "sentinel:alerts"
CONSUMER_GROUP = "sentinel-alert-workers"
DEAD_LETTER_STREAM = "sentinel:alerts:dead-letter"
RETRY_HASH = "sentinel:alerts:retry-count"
MAX_STREAM_RETRIES = 5
RECLAIM_INTERVAL_SECONDS = 30.0
VALID_SEVERITIES = Literal["critical", "high", "medium", "low", "info"]


class AlertEvent(BaseModel):
    source_event_id: str | None = Field(
        default=None, min_length=16, max_length=64
    )
    tenant_id: int = Field(gt=0)
    camera_id: int = Field(gt=0)
    zone_id: int | None = Field(default=None, gt=0)
    alert_type: str = Field(min_length=1, max_length=50)
    original_alert_type: str | None = Field(default=None, min_length=1, max_length=50)
    severity: VALID_SEVERITIES
    confidence: float = Field(ge=0.0, le=1.0)
    class_name: str | None = Field(default=None, max_length=100)
    bbox: dict | None = None
    clip_path: str | None = Field(default=None, max_length=500)
    thumbnail_path: str | None = Field(default=None, max_length=500)
    timestamp: datetime
    simulation: bool = False
    metadata: dict[str, Any] | None = None
    model_config = ConfigDict(extra="forbid")


class ClipProvenancePayload(BaseModel):
    remux_mode: str = Field(default="lossless_mp4_remux", min_length=1, max_length=64)
    gop_count: int = Field(default=0, ge=0, le=1_000_000)
    gop_merkle_root: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    sei_chain_head: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    sei_chain_valid: bool = True
    epoch_id: int = Field(default=0, ge=0)
    gop_forensic_score: float | None = Field(default=None, ge=0.0, le=1.0)
    model_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    trt_hmac: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    calibration_version: str | None = Field(default=None, max_length=64)
    model_config = ConfigDict(extra="forbid")


class ClipFinalizedEvent(BaseModel):
    event_kind: Literal["clip_finalized"]
    source_event_id: str = Field(min_length=16, max_length=64)
    tenant_id: int = Field(gt=0)
    camera_id: int = Field(gt=0)
    clip_path: str = Field(min_length=1, max_length=500)
    thumbnail_path: str | None = Field(default=None, max_length=500)
    duration_s: float = Field(gt=0, le=3600)
    size_bytes: int = Field(ge=0, le=10 * 1024 * 1024 * 1024)
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    error: str | None = Field(default=None, max_length=200)
    provenance: ClipProvenancePayload | None = None
    model_config = ConfigDict(extra="forbid")


def _safe_media_path(
    value: str | None,
    config: SentinelConfig,
    tenant_id: int,
    camera_id: int,
) -> str | None:
    if not value:
        return None
    camera_root = (
        Path(config.storage.clips_dir) / str(tenant_id) / str(camera_id)
    ).resolve()
    resolved = Path(value).resolve()
    if not resolved.is_relative_to(camera_root):
        raise ValueError("Alert media path is outside the camera storage directory")
    return str(resolved)


async def persist_alert(
    engine: AsyncEngine,
    alert_data: dict,
    source_event_id: str | None = None,
    config: SentinelConfig | None = None,
) -> tuple[int, bool] | None:
    """Validate and persist an event idempotently, including delivery outbox rows."""
    config = config or load_config()
    event = AlertEvent.model_validate(alert_data)
    event_id = event.source_event_id or source_event_id
    dispatcher = NotificationDispatcher()

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        if event_id:
            existing = await session.execute(
                select(Alert.id).where(Alert.source_event_id == event_id)
            )
            existing_id = existing.scalar_one_or_none()
            if existing_id is not None:
                return existing_id, False

        camera_result = await session.execute(
            select(Camera).where(
                Camera.id == event.camera_id,
                Camera.tenant_id == event.tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
        camera = camera_result.scalar_one_or_none()
        if camera is None:
            raise ValueError("Alert camera does not belong to the event tenant")
        if event.zone_id is not None:
            zone_result = await session.execute(
                select(Zone.id).where(
                    Zone.id == event.zone_id,
                    Zone.camera_id == event.camera_id,
                )
            )
            if zone_result.scalar_one_or_none() is None:
                raise ValueError("Alert zone does not belong to the event camera")

        original_type = event.original_alert_type or event.alert_type
        severity = AlertEngine().classify_severity(original_type)
        alert_metadata: dict[str, Any] = dict(event.metadata or {})
        alert_metadata.update(
            {
                "class_name": event.class_name,
                "original_alert_type": original_type,
                "simulation": event.simulation,
            }
        )
        event_ts = (
            event.timestamp
            if event.timestamp.tzinfo is not None
            else event.timestamp.replace(tzinfo=timezone.utc)
        )
        alert = Alert(
            source_event_id=event_id,
            tenant_id=event.tenant_id,
            camera_id=event.camera_id,
            zone_id=event.zone_id,
            alert_type=event.alert_type,
            severity=severity,
            confidence=event.confidence,
            bbox=event.bbox,
            metadata_=alert_metadata,
            created_at=event_ts.astimezone(timezone.utc),
        )
        session.add(alert)
        try:
            await session.flush()

            webhook_result = await session.execute(
                select(Webhook).where(
                    Webhook.tenant_id == event.tenant_id,
                    Webhook.active.is_(True),
                )
            )
            webhook_payload = {
                "alert_id": alert.id,
                "alert_type": alert.alert_type,
                "severity": alert.severity,
                "camera_id": alert.camera_id,
                "confidence": alert.confidence,
                "zone_id": alert.zone_id,
            }
            logical_delivery_id = event_id or uuid.uuid4().hex
            for webhook in webhook_result.scalars():
                if "alert.created" not in (webhook.events or []):
                    continue
                session.add(
                    WebhookDelivery(
                        tenant_id=event.tenant_id,
                        webhook_id=webhook.id,
                        event="alert.created",
                        delivery_id=logical_delivery_id,
                        payload=webhook_payload,
                        next_attempt_at=datetime.now(timezone.utc),
                    )
                )

            clip_path = _safe_media_path(
                event.clip_path,
                config,
                event.tenant_id,
                event.camera_id,
            )
            thumbnail_path = _safe_media_path(
                event.thumbnail_path,
                config,
                event.tenant_id,
                event.camera_id,
            )
            if clip_path:
                session.add(
                    AlertClip(
                        alert_id=alert.id,
                        file_path=clip_path,
                        thumbnail_path=thumbnail_path,
                        duration_s=15.0,
                        size_bytes=(
                            Path(clip_path).stat().st_size
                            if Path(clip_path).is_file()
                            else 0
                        ),
                        recording_status="pending",
                    )
                )

            license_info = validate_license()
            users_result = await session.execute(
                select(User).where(
                    User.tenant_id == event.tenant_id,
                    User.is_active.is_(True),
                )
            )
            users = users_result.scalars().all()
            user_ids = [candidate.id for candidate in users]
            recent_counts: dict[tuple[int, str], int] = {}
            if user_ids and severity != "critical":
                count_result = await session.execute(
                    select(
                        AlertNotification.user_id,
                        AlertNotification.channel,
                        func.count(AlertNotification.id),
                    )
                    .join(Alert, Alert.id == AlertNotification.alert_id)
                    .where(
                        AlertNotification.user_id.in_(user_ids),
                        Alert.created_at
                        >= datetime.now(timezone.utc) - timedelta(hours=1),
                        AlertNotification.delivery_status != "failed",
                    )
                    .group_by(
                        AlertNotification.user_id,
                        AlertNotification.channel,
                    )
                )
                recent_counts = {
                    (row[0], row[1]): int(row[2])
                    for row in count_result.all()
                }
            due_at = datetime.now(timezone.utc)
            if dispatcher.is_delayed(severity):
                due_at += timedelta(seconds=dispatcher.delay_seconds)
            for user in users:
                if not license_info.notifications_enabled:
                    continue
                preferences = decrypt_preferences(user.notification_prefs or {})
                for channel in dispatcher.get_channels(severity, preferences):
                    channel_config = preferences.get(channel, {})
                    configured_budget = (
                        channel_config.get("hourly_budget", 60)
                        if isinstance(channel_config, dict)
                        else 60
                    )
                    budget = (
                        configured_budget
                        if isinstance(configured_budget, int)
                        and not isinstance(configured_budget, bool)
                        else 60
                    )
                    if (
                        severity != "critical"
                        and recent_counts.get((user.id, channel), 0) >= budget
                    ):
                        logger.info(
                            "Notification alert budget reached for user=%s channel=%s",
                            user.id,
                            channel,
                        )
                        continue
                    session.add(
                        AlertNotification(
                            alert_id=alert.id,
                            user_id=user.id,
                            channel=channel,
                            status="queued",
                            delivery_status="pending",
                            next_attempt_at=due_at,
                        )
                    )

            await session.commit()
        except IntegrityError:
            await session.rollback()
            if event_id:
                existing = await session.execute(
                    select(Alert.id).where(Alert.source_event_id == event_id)
                )
                existing_id = existing.scalar_one_or_none()
                if existing_id is not None:
                    return existing_id, False
            raise
        logger.info(
            "Alert persisted: id=%s source=%s type=%s severity=%s",
            alert.id,
            event_id,
            alert.alert_type,
            severity,
        )
        return alert.id, True


async def finalize_clip(
    engine: AsyncEngine,
    data: dict,
    config: SentinelConfig,
) -> bool:
    """Finalize one pending clip only for its authenticated event/camera path."""
    event = ClipFinalizedEvent.model_validate(data)
    clip_path = _safe_media_path(
        event.clip_path,
        config,
        event.tenant_id,
        event.camera_id,
    )
    thumbnail_path = _safe_media_path(
        event.thumbnail_path,
        config,
        event.tenant_id,
        event.camera_id,
    )
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        result = await session.execute(
            select(AlertClip)
            .join(Alert, Alert.id == AlertClip.alert_id)
            .where(
                Alert.source_event_id == event.source_event_id,
                Alert.tenant_id == event.tenant_id,
                Alert.camera_id == event.camera_id,
                AlertClip.file_path == clip_path,
            )
        )
        clip = result.scalar_one_or_none()
        if clip is None:
            parent_alert_id = await session.scalar(
                select(Alert.id)
                .where(
                    Alert.source_event_id == event.source_event_id,
                    Alert.tenant_id == event.tenant_id,
                    Alert.camera_id == event.camera_id,
                )
                .limit(1)
            )
            if parent_alert_id is None:
                raise LookupError(
                    f"Parent Alert for source_event_id={event.source_event_id} not yet committed"
                )
            return False
        if clip.recording_status != "pending":
            return clip.recording_status == "ready"
        output = Path(clip_path)
        ready = (
            event.error is None
            and event.size_bytes > 0
            and not output.is_symlink()
            and output.is_file()
            and output.stat().st_size == event.size_bytes
        )
        clip.recording_status = "ready" if ready else "failed"
        clip.duration_s = event.duration_s
        clip.size_bytes = event.size_bytes if ready else 0
        clip.sha256 = (
            (event.sha256 or await asyncio.to_thread(_sha256_file, output))
            if ready
            else None
        )
        clip.thumbnail_path = thumbnail_path
        clip.failure_reason = None if ready else (
            event.error or "Clip output was not finalized correctly"
        )
        clip.finalized_at = datetime.now(timezone.utc)
        await session.commit()
        clip_id = int(clip.id)
        clip_alert_id = int(clip.alert_id)
        clip_sha256 = clip.sha256
        if ready:
            await _seal_clip(session, event.tenant_id, clip, (clip_path, thumbnail_path))
            if event.provenance is not None:
                try:
                    from sentinel.patterns.catalog import SCORER_VERSION  # noqa: PLC0415
                    from sentinel.provenance.models import (  # noqa: PLC0415
                        ProvenanceReceipt,
                        ensure_provenance_tables,
                    )
                    from sentinel.provenance.quorum_sig import (  # noqa: PLC0415
                        seal_provenance_receipt,
                    )

                    await ensure_provenance_tables(session)
                    existing_receipt = await session.scalar(
                        select(ProvenanceReceipt.id)
                        .where(
                            ProvenanceReceipt.tenant_id == event.tenant_id,
                            ProvenanceReceipt.source_event_id == event.source_event_id,
                            ProvenanceReceipt.clip_path == clip_path,
                        )
                        .limit(1)
                    )
                    if existing_receipt is None:
                        prov = event.provenance
                        await seal_provenance_receipt(
                            session,
                            tenant_id=event.tenant_id,
                            camera_id=event.camera_id,
                            clip_path=clip_path,
                            clip_sha256=clip_sha256 or await asyncio.to_thread(_sha256_file, output),
                            gop_count=prov.gop_count,
                            gop_merkle_root=prov.gop_merkle_root,
                            sei_chain_head=prov.sei_chain_head,
                            sei_chain_valid=prov.sei_chain_valid,
                            remux_mode=prov.remux_mode,
                            gop_forensic_score=prov.gop_forensic_score,
                            model_sha256=prov.model_sha256,
                            trt_hmac=prov.trt_hmac,
                            calibration_version=prov.calibration_version or SCORER_VERSION,
                            alert_id=clip_alert_id,
                            source_event_id=event.source_event_id,
                        )
                        await session.commit()
                except Exception as exc:
                    await session.rollback()
                    from sqlalchemy.exc import OperationalError  # noqa: PLC0415

                    if isinstance(exc, OperationalError):
                        raise
                    logger.exception(
                        "Could not seal provenance receipt for clip %s (event %s)",
                        clip_id,
                        event.source_event_id,
                    )
        return ready


async def deliver_pending_notifications(
    engine: AsyncEngine,
    limit: int = 1,
) -> int:
    """Deliver a small due batch so RAM and outbound concurrency remain bounded."""
    now = datetime.now(timezone.utc)
    dispatcher = NotificationDispatcher()
    delivered_count = 0
    pending_clip_exists = (
        select(AlertClip.id)
        .where(
            AlertClip.alert_id == Alert.id,
            AlertClip.recording_status == "pending",
        )
        .exists()
    )
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        stmt = (
            select(AlertNotification.id)
            .join(Alert, Alert.id == AlertNotification.alert_id)
            .join(User, User.id == AlertNotification.user_id)
            .where(
                AlertNotification.delivery_status == "pending",
                User.is_active.is_(True),
                ~pending_clip_exists,
                or_(
                    AlertNotification.next_attempt_at.is_(None),
                    AlertNotification.next_attempt_at <= now,
                ),
            )
            .order_by(AlertNotification.id)
            .limit(limit)
        )
        bind = session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True, of=AlertNotification)
        candidate_ids = list((await session.execute(stmt)).scalars().all())
        await session.commit()

        for notif_id in candidate_ids:
            claimed = await session.execute(
                update(AlertNotification)
                .where(
                    AlertNotification.id == notif_id,
                    AlertNotification.delivery_status == "pending",
                )
                .values(delivery_status="sending", status="sending")
            )
            await session.commit()
            if claimed.rowcount != 1:
                continue

            row = (
                await session.execute(
                    select(AlertNotification, Alert, User, Camera)
                    .join(Alert, Alert.id == AlertNotification.alert_id)
                    .join(User, User.id == AlertNotification.user_id)
                    .outerjoin(Camera, Camera.id == Alert.camera_id)
                    .where(AlertNotification.id == notif_id)
                )
            ).one_or_none()
            if row is None:
                continue
            notification, alert, user, camera = row
            if not user.is_active:
                notification.delivery_status = "failed"
                notification.status = "failed"
                notification.last_error = "Recipient user is inactive"
                notification.next_attempt_at = None
                await session.commit()
                continue

            clip = await session.scalar(
                select(AlertClip)
                .where(
                    AlertClip.alert_id == alert.id,
                    AlertClip.recording_status.in_(("ready", "failed")),
                )
                .order_by(
                    (AlertClip.recording_status == "ready").desc(),
                    AlertClip.id.desc(),
                )
                .limit(1)
            )
            preferences = decrypt_preferences(user.notification_prefs or {})
            channel_config = preferences.get(notification.channel)
            if not isinstance(channel_config, dict) or not channel_config.get("enabled"):
                notification.delivery_status = "failed"
                notification.status = "failed"
                notification.last_error = "Notification channel is disabled or invalid"
                notification.next_attempt_at = None
                await session.commit()
                continue

            if pattern_notify.handles(alert.alert_type):
                # Early Warning: display labels, no percentages, banned-word checked.
                camera_name = camera.name if camera else "Removed camera"
                message = pattern_notify.format_pattern_message(alert, camera_name)
                html = pattern_notify.format_pattern_html(
                    alert,
                    camera_name,
                    "alert-thumbnail" if clip and clip.thumbnail_path else None,
                )
            else:
                message = dispatcher.format_message(
                    alert_type=alert.alert_type,
                    severity=alert.severity,
                    camera_name=camera.name if camera else "Removed camera",
                    confidence=alert.confidence,
                    timestamp=alert.created_at,
                )
                html = dispatcher.format_html_email(
                    alert_type=alert.alert_type,
                    severity=alert.severity,
                    camera_name=camera.name if camera else "Removed camera",
                    confidence=alert.confidence,
                    timestamp=alert.created_at,
                    thumbnail_cid=(
                        "alert-thumbnail" if clip and clip.thumbnail_path else None
                    ),
                )
            try:
                outcome = await dispatch_with_tracking(
                    channel=notification.channel,
                    message=message,
                    channel_config=channel_config,
                    thumbnail_path=clip.thumbnail_path if clip else None,
                    clip_path=clip.file_path if clip else None,
                    html_body=html if notification.channel == "email" else None,
                    max_retries=0,
                    tenant_id=alert.tenant_id,
                )
            except Exception as exc:
                outcome = {
                    "delivery_status": "failed",
                    "last_error": f"provider_error:{type(exc).__name__}",
                }
            if outcome["delivery_status"] == "delivered":
                notification.delivery_status = "delivered"
                notification.status = "sent"
                notification.last_error = None
                notification.sent_at = datetime.now(timezone.utc)
                delivered_count += 1
            else:
                notification.retry_count += 1
                notification.last_error = outcome["last_error"]
                if notification.retry_count >= 4:
                    notification.delivery_status = "failed"
                    notification.status = "failed"
                    notification.next_attempt_at = None
                else:
                    notification.delivery_status = "pending"
                    notification.status = "queued"
                    notification.next_attempt_at = datetime.now(timezone.utc) + timedelta(
                        seconds=min(
                            300,
                            2 ** notification.retry_count * 5,
                        )
                    )
            await session.commit()
    return delivered_count


async def deliver_pending_webhooks(
    engine: AsyncEngine,
    limit: int = 1,
) -> int:
    """Attempt a bounded due webhook batch independently of ingestion."""
    from sentinel.notifications.webhook import deliver_webhook_attempt

    now = datetime.now(timezone.utc)
    delivered = 0
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        result = await session.execute(
            select(WebhookDelivery, Webhook)
            .join(Webhook, Webhook.id == WebhookDelivery.webhook_id)
            .where(
                WebhookDelivery.delivery_status == "pending",
                or_(
                    WebhookDelivery.next_attempt_at.is_(None),
                    WebhookDelivery.next_attempt_at <= now,
                ),
            )
            .order_by(WebhookDelivery.id)
            .limit(limit)
        )
        for delivery, webhook in result.all():
            if not webhook.active:
                delivery.delivery_status = "failed"
                delivery.last_error = "webhook_disabled"
                continue
            success, _status_code, error = await deliver_webhook_attempt(
                webhook,
                event=delivery.event,
                data=delivery.payload,
                delivery_id=delivery.delivery_id,
            )
            webhook.last_triggered_at = now
            if success:
                delivery.delivery_status = "delivered"
                delivery.delivered_at = now
                delivery.last_error = None
                webhook.failure_count = 0
                delivered += 1
            else:
                delivery.retry_count += 1
                delivery.last_error = error
                webhook.failure_count += 1
                if delivery.retry_count >= 5:
                    delivery.delivery_status = "failed"
                    delivery.next_attempt_at = None
                else:
                    delivery.next_attempt_at = now + timedelta(
                        seconds=min(600, 2 ** delivery.retry_count * 10)
                    )
                if webhook.failure_count >= 10:
                    webhook.active = False
        await session.commit()
    return delivered


async def _delivery_loop(engine: AsyncEngine) -> None:
    """Run slow outbound providers outside the Redis ingestion loop."""
    while True:
        try:
            await deliver_pending_notifications(engine)
            await deliver_pending_webhooks(engine)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Outbound delivery cycle failed")
        await asyncio.sleep(1)


async def _process_stream_message(
    redis_client,
    engine: AsyncEngine,
    message_id: bytes | str,
    fields: dict,
    config: SentinelConfig,
) -> None:
    event_id = message_id.decode() if isinstance(message_id, bytes) else message_id
    payload = fields.get(b"payload", fields.get("payload"))
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    if not isinstance(payload, str):
        raise ValueError("Alert stream message has no payload")
    alert_data = json.loads(payload)
    if not isinstance(alert_data, dict):
        raise ValueError("Alert stream payload must be an object")
    if alert_data.get("event_kind") == "clip_finalized":
        await finalize_clip(engine, alert_data, config)
        await redis_client.xack(
            STREAM_NAME,
            CONSUMER_GROUP,
            message_id,
        )
        await redis_client.hdel(RETRY_HASH, event_id)
        return
    await persist_alert(engine, alert_data, event_id, config)
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
    await redis_client.hdel(RETRY_HASH, event_id)


def _stream_payload(fields: dict) -> str:
    value = fields.get(b"payload", fields.get("payload", ""))
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


async def _dead_letter(
    redis_client,
    message_id: bytes | str,
    fields: dict,
    reason: str,
) -> None:
    """Quarantine one permanent failure before acknowledging its source."""
    event_id = (
        message_id.decode()
        if isinstance(message_id, bytes)
        else str(message_id)
    )
    await redis_client.xadd(
        DEAD_LETTER_STREAM,
        {
            "source_stream": STREAM_NAME,
            "source_message_id": event_id,
            "reason": reason[:500],
            "failed_at": datetime.now(timezone.utc).isoformat(),
            "payload": _stream_payload(fields)[:65_536],
        },
        maxlen=1_000,
        approximate=True,
    )
    await redis_client.xack(STREAM_NAME, CONSUMER_GROUP, message_id)
    await redis_client.hdel(RETRY_HASH, event_id)


async def _handle_stream_entry(
    redis_client,
    engine: AsyncEngine,
    message_id: bytes | str,
    fields: dict,
    config: SentinelConfig,
) -> None:
    """Process one stream entry with durable poison-message handling."""
    event_id = (
        message_id.decode()
        if isinstance(message_id, bytes)
        else str(message_id)
    )
    try:
        await _process_stream_message(
            redis_client,
            engine,
            message_id,
            fields,
            config,
        )
    except (ValidationError, ValueError, json.JSONDecodeError) as exc:
        logger.exception("Quarantining invalid alert event %s", message_id)
        await _dead_letter(
            redis_client,
            message_id,
            fields,
            f"{type(exc).__name__}: {exc}",
        )
    except Exception as exc:
        attempts = int(await redis_client.hincrby(RETRY_HASH, event_id, 1))
        if attempts >= MAX_STREAM_RETRIES:
            logger.exception(
                "Quarantining alert event %s after %s attempts",
                message_id,
                attempts,
            )
            await _dead_letter(
                redis_client,
                message_id,
                fields,
                f"Retry limit reached: {type(exc).__name__}",
            )
        else:
            logger.exception(
                "Alert event %s remains pending (attempt %s/%s)",
                message_id,
                attempts,
                MAX_STREAM_RETRIES,
            )


async def reconcile_pending_clips(
    engine: AsyncEngine,
    *,
    limit: int = 16,
    config: SentinelConfig | None = None,
) -> int:
    """Recover finalization events lost to a process crash without blocking."""
    cfg = config or load_config()
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(seconds=30)
    failed_cutoff = now - timedelta(minutes=2)
    updated = 0
    to_seal: list[tuple[int, AlertClip]] = []
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        result = await session.execute(
            select(AlertClip, Alert.tenant_id, Alert.camera_id)
            .join(Alert, Alert.id == AlertClip.alert_id)
            .where(
                AlertClip.recording_status == "pending",
                AlertClip.created_at <= cutoff,
            )
            .order_by(AlertClip.id)
            .limit(limit)
        )
        for clip, tenant_id, camera_id in result.all():
            created_at = clip.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            raw_path = Path(clip.file_path)
            if raw_path.is_symlink() or camera_id is None:
                clip.recording_status = "failed"
                clip.failure_reason = "Clip path rejected during reconciliation"
                clip.finalized_at = now
                updated += 1
                continue
            try:
                safe_path_str = _safe_media_path(
                    clip.file_path, cfg, int(tenant_id), int(camera_id)
                )
            except ValueError:
                clip.recording_status = "failed"
                clip.failure_reason = "Clip path outside camera storage directory"
                clip.finalized_at = now
                updated += 1
                continue
            if not safe_path_str:
                continue
            path = Path(safe_path_str)
            stat = await asyncio.to_thread(
                lambda candidate=path: (
                    candidate.stat()
                    if not candidate.is_symlink() and candidate.is_file()
                    else None
                )
            )
            if stat is not None and stat.st_size > 0:
                clip.recording_status = "ready"
                clip.size_bytes = stat.st_size
                clip.sha256 = await asyncio.to_thread(
                    _sha256_file,
                    path,
                )
                clip.finalized_at = now
                to_seal.append((int(tenant_id), clip))
                updated += 1
            elif created_at <= failed_cutoff:
                clip.recording_status = "failed"
                clip.failure_reason = (
                    "Clip file was empty before timeout"
                    if stat is not None
                    else "Recording did not finalize before timeout"
                )
                clip.finalized_at = now
                updated += 1
        if updated:
            await session.commit()
        for tenant_id, clip in to_seal:
            await _seal_clip(
                session, tenant_id, clip, (clip.file_path, clip.thumbnail_path)
            )
    return updated


_LOCKED_MEDIA_MODE = 0o440


def _lock_media_files(paths: tuple[str | None, ...]) -> None:
    """Make finalized footage read-only on disk (best effort)."""
    for value in paths:
        if not value:
            continue
        try:
            candidate = Path(value)
            if candidate.is_file() and not candidate.is_symlink():
                os.chmod(candidate, _LOCKED_MEDIA_MODE)
        except OSError:
            logger.warning("Could not lock finalized media %s", Path(value).name)


async def _seal_clip(
    session,
    tenant_id: int,
    clip: AlertClip,
    paths: tuple[str | None, ...],
) -> None:
    """Lock a finalized clip and record its hash in the tenant's audit chain.

    After this point the footage is read-only: its SHA-256 is anchored in the
    append-only chain, so any later change to the file is detectable. Runs
    after the clip is committed; a chain failure is logged, never lost silently,
    and does not undo finalization.
    """
    clip_id = int(clip.id)
    seal_payload = {
        "alert_id": int(clip.alert_id),
        "clip_id": clip_id,
        "sha256": clip.sha256,
        "size_bytes": int(clip.size_bytes or 0),
        "file": Path(clip.file_path).name,
    }
    await asyncio.to_thread(_lock_media_files, paths)
    try:
        await global_merkle_engine.append_block(
            session,
            tenant_id=tenant_id,
            action="footage.sealed",
            payload=seal_payload,
            commit=True,
        )
    except Exception:
        logger.exception("Could not seal clip %s in the audit chain", clip_id)
        await session.rollback()


async def _append_seal(session, tenant_id: int, clip: AlertClip) -> None:
    await global_merkle_engine.append_block(
        session,
        tenant_id=tenant_id,
        action="footage.sealed",
        payload={
            "alert_id": int(clip.alert_id),
            "clip_id": int(clip.id),
            "sha256": clip.sha256,
            "size_bytes": int(clip.size_bytes or 0),
            "file": Path(clip.file_path).name,
        },
        commit=True,
    )


def _sha256_file(path: Path) -> str:
    """Hash a file with bounded memory for crash reconciliation."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


async def trim_acknowledged_alerts(redis_client) -> int:
    """Trim only stream entries older than every pending consumer message."""
    if await redis_client.xlen(STREAM_NAME) < 1_000:
        return 0
    pending = await redis_client.xpending(STREAM_NAME, CONSUMER_GROUP)
    boundary = pending.get("min") if pending.get("pending", 0) else None
    if boundary is None:
        groups = await redis_client.xinfo_groups(STREAM_NAME)
        for group in groups:
            name = group.get(b"name", group.get("name"))
            if name in {CONSUMER_GROUP, CONSUMER_GROUP.encode()}:
                boundary = group.get(
                    b"last-delivered-id",
                    group.get("last-delivered-id"),
                )
                break
    if not boundary:
        return 0
    return int(
        await redis_client.xtrim(
            STREAM_NAME,
            minid=boundary,
            approximate=False,
        )
    )


async def _reclaim_stale_alerts(
    redis_client,
    engine: AsyncEngine,
    consumer: str,
    config: SentinelConfig,
) -> None:
    """Reclaim and process pending alert messages idle > 60 s."""
    claimed = await redis_client.xautoclaim(
        STREAM_NAME,
        CONSUMER_GROUP,
        consumer,
        min_idle_time=60_000,
        start_id="0-0",
        count=20,
    )
    for message_id, fields in claimed[1]:
        await _handle_stream_entry(
            redis_client,
            engine,
            message_id,
            fields,
            config,
        )


async def _ensure_alert_consumer_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(
            STREAM_NAME,
            CONSUMER_GROUP,
            id="0",
            mkstream=True,
        )
    except Exception as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def run_alert_worker(stop_event: asyncio.Event | None = None) -> None:
    config = load_config()
    report = validate_startup_config(config, role="worker")
    for finding in report.warnings:
        logger.warning(
            "Startup validation warning [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    for finding in report.errors:
        logger.error(
            "Startup validation error [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    if config.environment == "production" and not report.ok:
        summary = "; ".join(f"{f.code}: {f.message}" for f in report.errors)
        raise RuntimeError(
            f"Refusing to start Sentinel alert worker in production with fatal configuration errors: {summary}"
        )
    engine = get_engine(config.database.url)
    redis_client = async_redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=5,
        socket_timeout=10,
        health_check_interval=30,
    )
    consumer = f"{socket.gethostname()}-{os.getpid()}"
    maintenance_state = MaintenanceState()
    delivery_task: asyncio.Task | None = None
    face_task: asyncio.Task | None = None
    face_redis = None
    pattern_task: asyncio.Task | None = None
    pattern_redis = None

    own_stop_event = stop_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    registered_signals: list[signal.Signals] = []
    if stop_event is None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, own_stop_event.set)
                registered_signals.append(sig)
            except (NotImplementedError, RuntimeError):
                pass

    try:
        backoff_s = 0.5
        while not own_stop_event.is_set():
            try:
                await _ensure_alert_consumer_group(redis_client)
                break
            except (RedisError, OSError) as exc:
                logger.warning(
                    "Alert worker Redis group setup failed (%s); retrying in %.1f s",
                    exc,
                    backoff_s,
                )
                try:
                    await asyncio.wait_for(own_stop_event.wait(), timeout=backoff_s)
                except asyncio.TimeoutError:
                    pass
                backoff_s = min(10.0, backoff_s * 2.0)

        if own_stop_event.is_set():
            return

        logger.info(
            "Durable alert worker started (stream=%s consumer=%s)",
            STREAM_NAME,
            consumer,
        )
        delivery_task = asyncio.create_task(
            _delivery_loop(engine),
            name="sentinel-outbound-delivery",
        )
        from sentinel.faces.worker_loop import run_face_event_loop

        face_redis = async_redis.Redis.from_url(
            config.redis.url, socket_connect_timeout=5, socket_timeout=10, health_check_interval=30
        )
        face_task = asyncio.create_task(
            run_face_event_loop(engine, face_redis, config),
            name="sentinel-face-events",
        )
        from sentinel.patterns.worker_loop import run_pattern_event_loop

        pattern_redis = async_redis.Redis.from_url(
            config.redis.url, socket_connect_timeout=5, socket_timeout=10, health_check_interval=30
        )
        pattern_task = asyncio.create_task(
            run_pattern_event_loop(engine, pattern_redis, config),
            name="sentinel-pattern-events",
        )
        last_reclaim_at = 0.0
        backoff_s = 0.5
        subtask_started_at = {
            "delivery": loop.time(),
            "face": loop.time(),
            "pattern": loop.time(),
        }
        subtask_backoff_s = {"delivery": 1.0, "face": 1.0, "pattern": 1.0}
        subtask_next_restart_at = {"delivery": 0.0, "face": 0.0, "pattern": 0.0}

        while not own_stop_event.is_set():
            try:
                messages = await redis_client.xreadgroup(
                    CONSUMER_GROUP,
                    consumer,
                    {STREAM_NAME: ">"},
                    count=8,
                    block=1000,
                )
                for _, entries in messages or []:
                    for message_id, fields in entries:
                        await _handle_stream_entry(
                            redis_client,
                            engine,
                            message_id,
                            fields,
                            config,
                        )
                now_monotonic = loop.time()
                if now_monotonic - last_reclaim_at >= RECLAIM_INTERVAL_SECONDS:
                    last_reclaim_at = now_monotonic
                    await _reclaim_stale_alerts(
                        redis_client,
                        engine,
                        consumer,
                        config,
                    )
                backoff_s = 0.5
            except (RedisError, OSError) as exc:
                if "NOGROUP" in str(exc):
                    try:
                        await _ensure_alert_consumer_group(redis_client)
                    except (RedisError, OSError):
                        pass
                logger.warning(
                    "Alert worker Redis stream error (%s); backing off %.1f s",
                    exc,
                    backoff_s,
                )
                try:
                    await asyncio.wait_for(own_stop_event.wait(), timeout=backoff_s)
                except asyncio.TimeoutError:
                    pass
                backoff_s = min(10.0, backoff_s * 2.0)
                continue

            try:
                await reconcile_pending_clips(engine, config=config)
            except Exception:
                logger.exception("Pending clip reconciliation failed")
            now_mono = loop.time()
            for name, task_ref in (
                ("delivery", delivery_task),
                ("face", face_task),
                ("pattern", pattern_task),
            ):
                if task_ref.done() and not own_stop_event.is_set():
                    if now_mono < subtask_next_restart_at[name]:
                        continue
                    exc = task_ref.exception() if not task_ref.cancelled() else None
                    alive_s = now_mono - subtask_started_at[name]
                    if alive_s >= 60.0:
                        subtask_backoff_s[name] = 1.0
                    delay = subtask_backoff_s[name]
                    logger.error(
                        "Alert worker subtask %s exited unexpectedly after %.1fs: %r (restarting with %.1fs backoff)",
                        name,
                        alive_s,
                        exc,
                        delay,
                    )
                    subtask_next_restart_at[name] = now_mono + delay
                    subtask_backoff_s[name] = min(60.0, delay * 2.0)
                    subtask_started_at[name] = now_mono
                    if name == "delivery":
                        delivery_task = asyncio.create_task(_delivery_loop(engine), name="sentinel-outbound-delivery")
                    elif name == "face":
                        face_task = asyncio.create_task(run_face_event_loop(engine, face_redis, config), name="sentinel-face-events")
                    elif name == "pattern":
                        pattern_task = asyncio.create_task(run_pattern_event_loop(engine, pattern_redis, config), name="sentinel-pattern-events")
            try:
                await trim_acknowledged_alerts(redis_client)
            except Exception:
                logger.warning("Could not trim acknowledged alert history")
            try:
                await run_due_maintenance(maintenance_state, engine, config)
            except Exception:
                logger.exception("Scheduled maintenance task failed")
    finally:
        for sig in registered_signals:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError):
                pass
        for task in (delivery_task, face_task, pattern_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        for extra_redis in (face_redis, pattern_redis):
            if extra_redis is not None:
                await extra_redis.aclose()
        await redis_client.aclose()
        await engine.dispose()


def run_alert_subscriber() -> None:
    """Compatibility entry point retained for existing service files."""
    asyncio.run(run_alert_worker())


if __name__ == "__main__":
    from sentinel.utils.logging import setup_logging

    setup_logging("sentinel.alert_worker")
    run_alert_subscriber()
