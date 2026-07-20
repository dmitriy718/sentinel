"""Durable alert worker, outbox, and evidence finalization tests."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from sentinel.alert_worker import (
    CONSUMER_GROUP,
    DEAD_LETTER_STREAM,
    RETRY_HASH,
    STREAM_NAME,
    _dead_letter,
    _handle_stream_entry,
    _process_stream_message,
    _sha256_file,
    _stream_payload,
    deliver_pending_webhooks,
    finalize_clip,
    persist_alert,
    trim_acknowledged_alerts,
)
from sentinel.config import SentinelConfig
from sentinel.models.alert import AlertClip
from sentinel.models.base import get_session
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery


def _event(tenant_id: int, camera_id: int, **overrides) -> dict:
    payload = {
        "source_event_id": "event-000000000001",
        "tenant_id": tenant_id,
        "camera_id": camera_id,
        "alert_type": "person",
        "severity": "medium",
        "confidence": 0.91,
        "class_name": "person",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    payload.update(overrides)
    return payload


@pytest.mark.asyncio
async def test_persist_alert_is_idempotent_and_creates_webhook_outbox(
    db_engine,
):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(
            Webhook(
                tenant_id=tenant.id,
                url="https://example.invalid/sentinel",
                events=["alert.created"],
                secret="test-secret",
            )
        )
        await session.commit()

    first = await persist_alert(engine, _event(tenant.id, camera.id))
    second = await persist_alert(engine, _event(tenant.id, camera.id))

    assert first is not None and first[1] is True
    assert second == (first[0], False)
    async for session in get_session(engine):
        deliveries = (
            await session.execute(select(WebhookDelivery))
        ).scalars().all()
        assert len(deliveries) == 1
        assert deliveries[0].payload["camera_id"] == camera.id


@pytest.mark.asyncio
async def test_persist_alert_rejects_cross_tenant_camera(db_engine):
    engine, tenant, camera = db_engine
    with pytest.raises(ValueError, match="does not belong"):
        await persist_alert(engine, _event(tenant.id + 1, camera.id))


@pytest.mark.asyncio
async def test_finalize_clip_records_verified_evidence(db_engine, tmp_path):
    engine, tenant, camera = db_engine
    clip_root = tmp_path / str(tenant.id) / str(camera.id)
    clip_root.mkdir(parents=True)
    clip_path = clip_root / "evidence.mp4"
    clip_path.write_bytes(b"sentinel-evidence")
    digest = hashlib.sha256(clip_path.read_bytes()).hexdigest()
    config = SentinelConfig(storage={"clips_dir": str(tmp_path)})
    created = await persist_alert(
        engine,
        _event(tenant.id, camera.id, clip_path=str(clip_path)),
        config=config,
    )
    assert created is not None

    ready = await finalize_clip(
        engine,
        {
            "event_kind": "clip_finalized",
            "source_event_id": "event-000000000001",
            "tenant_id": tenant.id,
            "camera_id": camera.id,
            "clip_path": str(clip_path),
            "duration_s": 3.5,
            "size_bytes": clip_path.stat().st_size,
            "sha256": digest,
        },
        config,
    )

    assert ready is True
    async for session in get_session(engine):
        clip = (await session.execute(select(AlertClip))).scalar_one()
        assert clip.recording_status == "ready"
        assert clip.sha256 == digest


@pytest.mark.asyncio
async def test_deliver_pending_webhooks_updates_outbox(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(
            Webhook(
                tenant_id=tenant.id,
                url="https://example.invalid/sentinel",
                events=["alert.created"],
                secret="test-secret",
            )
        )
        await session.commit()
    await persist_alert(engine, _event(tenant.id, camera.id))

    with patch(
        "sentinel.notifications.webhook.deliver_webhook_attempt",
        new=AsyncMock(return_value=(True, 204, None)),
    ):
        assert await deliver_pending_webhooks(engine, limit=1) == 1

    async for session in get_session(engine):
        delivery = (
            await session.execute(select(WebhookDelivery))
        ).scalar_one()
        assert delivery.delivery_status == "delivered"
        assert delivery.delivered_at is not None


@pytest.mark.asyncio
async def test_stream_processing_acknowledges_valid_event(db_engine):
    engine, tenant, camera = db_engine
    redis_client = AsyncMock()
    fields = {"payload": json.dumps(_event(tenant.id, camera.id))}

    await _process_stream_message(
        redis_client,
        engine,
        "1700000000000-0",
        fields,
        SentinelConfig(),
    )

    redis_client.xack.assert_awaited_once_with(
        STREAM_NAME,
        CONSUMER_GROUP,
        "1700000000000-0",
    )
    redis_client.hdel.assert_awaited_once_with(
        RETRY_HASH,
        "1700000000000-0",
    )


@pytest.mark.asyncio
async def test_invalid_stream_payload_is_quarantined():
    redis_client = AsyncMock()
    fields = {b"payload": b"not-json"}

    await _handle_stream_entry(
        redis_client,
        AsyncMock(),
        b"1700000000000-1",
        fields,
        SentinelConfig(),
    )

    redis_client.xadd.assert_awaited_once()
    args = redis_client.xadd.await_args.args
    assert args[0] == DEAD_LETTER_STREAM
    assert args[1]["payload"] == "not-json"
    redis_client.xack.assert_awaited_once()


@pytest.mark.asyncio
async def test_transient_stream_failure_remains_pending_before_retry_limit():
    redis_client = AsyncMock()
    redis_client.hincrby.return_value = 1
    with patch(
        "sentinel.alert_worker._process_stream_message",
        new=AsyncMock(side_effect=RuntimeError("redis outage")),
    ):
        await _handle_stream_entry(
            redis_client,
            AsyncMock(),
            "1700000000000-2",
            {"payload": "{}"},
            SentinelConfig(),
        )

    redis_client.hincrby.assert_awaited_once()
    redis_client.xack.assert_not_awaited()


@pytest.mark.asyncio
async def test_dead_letter_bounds_reason_and_payload():
    redis_client = AsyncMock()
    await _dead_letter(
        redis_client,
        b"1700000000000-3",
        {b"payload": b"x" * 70_000},
        "r" * 1_000,
    )

    record = redis_client.xadd.await_args.args[1]
    assert len(record["reason"]) == 500
    assert len(record["payload"]) == 65_536
    assert _stream_payload({"payload": "ok"}) == "ok"


@pytest.mark.asyncio
async def test_trim_uses_consumer_boundary_and_preserves_pending():
    redis_client = AsyncMock()
    redis_client.xlen.return_value = 2_000
    redis_client.xpending.return_value = {
        "pending": 1,
        "min": "1700000000000-4",
    }
    redis_client.xtrim.return_value = 12

    assert await trim_acknowledged_alerts(redis_client) == 12
    redis_client.xtrim.assert_awaited_once_with(
        STREAM_NAME,
        minid="1700000000000-4",
        approximate=False,
    )


def test_file_hash_uses_artifact_bytes(tmp_path):
    path = tmp_path / "artifact.bin"
    path.write_bytes(b"sentinel")
    assert _sha256_file(path) == hashlib.sha256(b"sentinel").hexdigest()
