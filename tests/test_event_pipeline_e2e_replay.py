"""Deterministic end-to-end event pipeline replay tests (Rank 11).

Exercises the complete production event pipeline with zero sleeps and zero
network flakiness:
  1. Synthetic BGR frames -> DeterministicDetector -> ByteTracker -> Zone ->
     AlertEngine(clock=FakeClock) (zone entry, severity dedup, flood collapse)
  2. Redis Stream (sentinel:alerts) -> alert_worker consumer group ->
     persist_alert (tenant/camera/zone auth, cross-tenant rejection & DLQ,
     source_event_id idempotency, AlertClip, AlertNotification, WebhookDelivery)
  3. Clip finalization -> SHA-256 verification -> Ed25519 ProvenanceReceipt ->
     MerkleAuditBlock footage.sealed chain integrity
  4. Live relay (sentinel/services/live_relay.py) -> role-filtered &
     tenant-isolated fan-out to Tenant A Owner, Tenant A Viewer, Tenant B Owner
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.alert_engine import AlertEngine
from sentinel.alert_worker import (
    CONSUMER_GROUP,
    DEAD_LETTER_STREAM,
    STREAM_NAME,
    _ensure_alert_consumer_group,
    _handle_stream_entry,
)
from sentinel.config import SentinelConfig
from sentinel.inference.live import pack_frame
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import Base, get_engine
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
from sentinel.provenance.models import ProvenanceReceipt
from sentinel.provenance.quorum_sig import verify_provenance_receipt
from sentinel.security.merkle_audit import MerkleAuditEngine
from sentinel.services import live_relay
from sentinel.services.live_relay import (
    CameraChannel,
    LiveHub,
    LiveViewer,
    coerce_mode,
)
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import live_meta_channel, live_video_channel
from tests.fixtures.replay_pipeline import (
    FakeClock,
    build_replay_pipeline,
    make_cross_tenant_tamper_scenario,
    make_flood_collapse_scenario,
    make_intrusion_replay_scenario,
    run_replay_scenario,
)


class _FakeWebSocket:
    """Async in-memory WebSocket sink with event-driven completion signaling."""

    def __init__(self, *, expect_text: int = 0, expect_bytes: int = 0) -> None:
        self.sent_text: list[str] = []
        self.sent_bytes: list[bytes] = []
        self._expect_text = expect_text
        self._expect_bytes = expect_bytes
        self.drained = asyncio.Event()
        if expect_text == 0 and expect_bytes == 0:
            self.drained.set()

    def _check_drained(self) -> None:
        if (
            len(self.sent_text) >= self._expect_text
            and len(self.sent_bytes) >= self._expect_bytes
        ):
            self.drained.set()

    async def send_text(self, data: str) -> None:
        self.sent_text.append(data)
        self._check_drained()

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)
        self._check_drained()

    def parsed_packets(self) -> list[dict[str, Any]]:
        return [json.loads(raw) for raw in self.sent_text]


async def _seed_two_tenants(engine) -> dict[str, int]:
    """Seed Tenant A (owner, viewer, cam, zone, webhook) and Tenant B (owner, cam, zone, webhook)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(engine, expire_on_commit=False)
    password = hash_password("password123")
    async with factory() as session:
        tenant_a = Tenant(name="Tenant Alpha", slug="tenant-alpha")
        tenant_b = Tenant(name="Tenant Beta", slug="tenant-beta")
        session.add_all([tenant_a, tenant_b])
        await session.flush()

        owner_a = User(
            tenant_id=tenant_a.id,
            email="owner@alpha.test",
            password_hash=password,
            role="owner",
            is_active=True,
            notification_prefs={
                "email": {"enabled": True, "address": "owner@alpha.test"}
            },
        )
        viewer_a = User(
            tenant_id=tenant_a.id,
            email="viewer@alpha.test",
            password_hash=password,
            role="viewer",
            is_active=True,
            notification_prefs={},
        )
        owner_b = User(
            tenant_id=tenant_b.id,
            email="owner@beta.test",
            password_hash=password,
            role="owner",
            is_active=True,
            notification_prefs={
                "email": {"enabled": True, "address": "owner@beta.test"}
            },
        )
        session.add_all([owner_a, viewer_a, owner_b])

        cam_a = Camera(
            tenant_id=tenant_a.id,
            name="Alpha Vault Cam",
            source_type="rtsp",
            source_uri="rtsp://127.0.0.1/alpha1",
        )
        cam_b = Camera(
            tenant_id=tenant_b.id,
            name="Beta Lobby Cam",
            source_type="rtsp",
            source_uri="rtsp://127.0.0.1/beta1",
        )
        session.add_all([cam_a, cam_b])
        await session.flush()

        zone_a = Zone(
            camera_id=cam_a.id,
            name="Restricted Vault",
            zone_type="restricted",
            polygon=[[0.50, 0.20], [0.95, 0.20], [0.95, 0.90], [0.50, 0.90]],
            is_enabled=True,
        )
        zone_b = Zone(
            camera_id=cam_b.id,
            name="Beta Perimeter",
            zone_type="restricted",
            polygon=[[0.10, 0.10], [0.40, 0.10], [0.40, 0.40], [0.10, 0.40]],
            is_enabled=True,
        )
        session.add_all([zone_a, zone_b])

        webhook_a = Webhook(
            tenant_id=tenant_a.id,
            url="https://alpha.invalid/hooks/sentinel",
            events=["alert.created"],
            secret="alpha-webhook-secret",
            active=True,
        )
        webhook_b = Webhook(
            tenant_id=tenant_b.id,
            url="https://beta.invalid/hooks/sentinel",
            events=["alert.created"],
            secret="beta-webhook-secret",
            active=True,
        )
        session.add_all([webhook_a, webhook_b])
        await session.commit()
        return {
            "tenant_a": tenant_a.id,
            "tenant_b": tenant_b.id,
            "owner_a": owner_a.id,
            "viewer_a": viewer_a.id,
            "owner_b": owner_b.id,
            "cam_a": cam_a.id,
            "cam_b": cam_b.id,
            "zone_a": zone_a.id,
            "zone_b": zone_b.id,
            "webhook_a": webhook_a.id,
            "webhook_b": webhook_b.id,
        }


async def _consume_alert_stream_batch(
    redis_async,
    engine,
    config: SentinelConfig,
    *,
    consumer: str = "replay-worker-1",
) -> int:
    """Drain all unread entries from ``sentinel:alerts`` via the real consumer group."""
    await _ensure_alert_consumer_group(redis_async)
    processed = 0
    while True:
        batches = await redis_async.xreadgroup(
            CONSUMER_GROUP,
            consumer,
            {STREAM_NAME: ">"},
            count=32,
        )
        if not batches:
            break
        entries_found = 0
        for _, entries in batches:
            for message_id, fields in entries:
                entries_found += 1
                await _handle_stream_entry(
                    redis_async,
                    engine,
                    message_id,
                    fields,
                    config,
                )
                processed += 1
        if entries_found == 0:
            break
    return processed


# ── Stage 0: Injectable AlertEngine clock & deterministic replay fixtures ──


def test_replay_frame_and_detector_determinism():
    scenario = make_intrusion_replay_scenario()
    frame_a = scenario.frames[3].render_bgr()
    frame_b = scenario.frames[3].render_bgr()
    assert frame_a.shape == (480, 640, 3)
    assert frame_a.dtype.name == "uint8"
    assert (frame_a == frame_b).all()
    # Detection rectangle pixel color differs from background
    assert not (frame_a[200, 350] == frame_a[10, 10]).all()

    results = scenario.detector(frame_a, seq=scenario.frames[3].seq)
    assert len(results) == 1
    assert len(results[0].boxes) == 1
    assert results[0].names[int(results[0].boxes[0].cls[0])] == "person"


def test_alert_engine_injectable_clock_dedup_and_flood_zero_sleep():
    clock = FakeClock(500.0)
    engine = AlertEngine(flood_threshold=3, flood_window_s=60.0, clock=clock)

    # Critical (weapon) has a 30s dedup window
    assert engine.should_suppress(camera_id=1, alert_type="weapon", zone_id=None) is False
    clock.advance(29.9)
    assert engine.should_suppress(camera_id=1, alert_type="weapon", zone_id=None) is True
    clock.advance(0.2)  # 30.1s elapsed
    assert engine.should_suppress(camera_id=1, alert_type="weapon", zone_id=None) is False

    # High (intrusion) has a 300s dedup window
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=7) is False
    clock.advance(299.0)
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=7) is True
    clock.advance(1.5)  # 300.5s elapsed
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=7) is False

    # Flood collapse within 60s window, then deterministic expiry
    engine.record_alert(camera_id=2)
    clock.advance(10.0)
    engine.record_alert(camera_id=2)
    assert engine.is_flooding(camera_id=2) is False
    clock.advance(10.0)
    engine.record_alert(camera_id=2)
    assert engine.is_flooding(camera_id=2) is True
    clock.advance(61.0)
    assert engine.is_flooding(camera_id=2) is False


# ── Stage 1: Frame -> Detection -> ByteTrack -> Zone -> AlertEngine ───────


def test_flood_collapse_and_recovery_replay(tmp_path):
    main_server = fakeredis.FakeServer()
    redis_sync = fakeredis.FakeRedis(server=main_server)
    scenario = make_flood_collapse_scenario(
        tenant_id=1,
        camera_id=7,
        flood_threshold=5,
        flood_window_s=60.0,
    )
    pipeline, _recorder = build_replay_pipeline(
        scenario,
        redis_client=redis_sync,
        clips_dir=tmp_path / "clips",
        logs_dir=tmp_path / "logs",
        save_clips=False,
    )

    run_replay_scenario(pipeline, scenario)

    entries = redis_sync.xrange(STREAM_NAME)
    assert len(entries) == 6
    events = [json.loads(fields[b"payload"].decode("utf-8")) for _id, fields in entries]

    # Alerts 1-4 fire individually as intrusion; alert 5 collapses to multiple_incidents
    assert [ev["alert_type"] for ev in events[:4]] == ["intrusion"] * 4
    assert events[4]["alert_type"] == "multiple_incidents"
    assert events[4]["original_alert_type"] == "intrusion"
    assert events[4]["severity"] == "high"
    # Frame 6 advanced FakeClock past flood_window_s -> recovery to normal intrusion
    assert events[5]["alert_type"] == "intrusion"
    assert events[5]["original_alert_type"] == "intrusion"
    assert len({ev["source_event_id"] for ev in events}) == 6


# ── Full E2E Replay: Frame -> Stream -> Worker -> Provenance -> Live Relay ─


@pytest.mark.asyncio
async def test_full_event_pipeline_e2e_deterministic_replay(tmp_path, monkeypatch):
    clips_dir = tmp_path / "clips"
    logs_dir = tmp_path / "logs"
    db_path = tmp_path / "e2e_replay.db"

    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    ids = await _seed_two_tenants(engine)
    config = SentinelConfig(
        storage={"clips_dir": str(clips_dir), "logs_dir": str(logs_dir)},
    )

    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    redis_sync = fakeredis.FakeRedis(server=main_server)
    redis_async = fakeredis.aioredis.FakeRedis(server=main_server)

    # Subscribe to Tenant A's transient live metadata channel before replay
    transient_sync = fakeredis.FakeRedis(server=transient_server)
    live_sub = transient_sync.pubsub(ignore_subscribe_messages=False)
    live_sub.subscribe(live_meta_channel(ids["cam_a"]))

    try:
        # ── 1. Frame -> Detection -> ByteTrack -> Zone -> AlertEngine ──────
        scenario = make_intrusion_replay_scenario(
            tenant_id=ids["tenant_a"],
            camera_id=ids["cam_a"],
            zone_id=ids["zone_a"],
        )
        pipeline, recorder = build_replay_pipeline(
            scenario,
            redis_client=redis_sync,
            clips_dir=clips_dir,
            logs_dir=logs_dir,
            save_clips=True,
            transient_client_factory=lambda: fakeredis.FakeRedis(server=transient_server),
        )

        frame_summaries = run_replay_scenario(pipeline, scenario)

        # ByteTrack maintained a single continuous track ID across frames 1..4
        approach_track_ids = [s["track_ids"] for s in frame_summaries[:4]]
        assert all(len(tids) == 1 for tids in approach_track_ids)
        tracked_id = approach_track_ids[0][0]
        assert all(tids == [tracked_id] for tids in approach_track_ids)

        # Exactly 2 alerts emitted: Frame 4 (zone entry) and Frame 6 (post-dedup);
        # Frames 1-3 (outside zone) and Frame 5 (inside 300s dedup window) emitted none.
        stream_entries = redis_sync.xrange(STREAM_NAME)
        assert len(stream_entries) == 2
        emitted_events = [
            json.loads(fields[b"payload"].decode("utf-8"))
            for _msg_id, fields in stream_entries
        ]
        first_event, second_event = emitted_events
        assert first_event["source_event_id"] != second_event["source_event_id"]
        for ev in emitted_events:
            assert ev["tenant_id"] == ids["tenant_a"]
            assert ev["camera_id"] == ids["cam_a"]
            assert ev["zone_id"] == ids["zone_a"]
            assert ev["alert_type"] == "intrusion"
            assert ev["severity"] == "high"
            assert ev["clip_path"] is not None

        # Collect raw live packets emitted by DetectionPipeline onto transient pub/sub
        published_live_raw: list[bytes] = []
        while True:
            msg = live_sub.get_message(timeout=0.0)
            if msg is None:
                break
            if msg.get("type") == "message":
                data = msg["data"]
                published_live_raw.append(
                    data if isinstance(data, bytes) else str(data).encode("utf-8")
                )
        published_live_packets = [json.loads(raw) for raw in published_live_raw]
        perception_packets = [p for p in published_live_packets if p.get("t") == "p"]
        alert_live_packets = [
            p for p in published_live_packets if p.get("t") == "e" and p.get("kind") == "alert"
        ]
        assert len(perception_packets) == len(scenario.frames)
        assert len(alert_live_packets) == 2
        assert alert_live_packets[0]["event"] == first_event["source_event_id"]
        assert alert_live_packets[0]["id"] == tracked_id

        # ── 2. Redis Stream -> alert_worker Consumer Group -> persist_alert ─
        consumed = await _consume_alert_stream_batch(redis_async, engine, config)
        assert consumed == 2

        # Verify zero pending messages after ACK
        pending = await redis_async.xpending(STREAM_NAME, CONSUMER_GROUP)
        assert pending["pending"] == 0

        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            alerts = (await session.execute(select(Alert).order_by(Alert.id))).scalars().all()
            clips = (await session.execute(select(AlertClip).order_by(AlertClip.id))).scalars().all()
            notifs = (
                await session.execute(select(AlertNotification).order_by(AlertNotification.id))
            ).scalars().all()
            deliveries = (
                await session.execute(select(WebhookDelivery).order_by(WebhookDelivery.id))
            ).scalars().all()

        assert len(alerts) == 2
        assert [a.source_event_id for a in alerts] == [
            first_event["source_event_id"],
            second_event["source_event_id"],
        ]
        assert all(
            a.tenant_id == ids["tenant_a"]
            and a.camera_id == ids["cam_a"]
            and a.zone_id == ids["zone_a"]
            and a.severity == "high"
            for a in alerts
        )
        assert len(clips) == 2
        assert all(c.recording_status == "pending" for c in clips)
        # Only Tenant A's owner (with email enabled) receives queued notifications
        assert len(notifs) == 2
        assert all(n.user_id == ids["owner_a"] and n.channel == "email" for n in notifs)
        # Only Tenant A's webhook receives deliveries
        assert len(deliveries) == 2
        assert all(
            d.tenant_id == ids["tenant_a"] and d.webhook_id == ids["webhook_a"]
            for d in deliveries
        )

        # 2b. Idempotency: re-deliver identical first alert payload via XADD
        await redis_async.xadd(STREAM_NAME, {"payload": json.dumps(first_event)})
        assert await _consume_alert_stream_batch(redis_async, engine, config) == 1
        async with factory() as session:
            assert len((await session.execute(select(Alert))).scalars().all()) == 2
            assert len((await session.execute(select(AlertClip))).scalars().all()) == 2
            assert len((await session.execute(select(AlertNotification))).scalars().all()) == 2
            assert len((await session.execute(select(WebhookDelivery))).scalars().all()) == 2

        # 2c. Cross-tenant & path-traversal rejection -> quarantined to DLQ
        tamper = make_cross_tenant_tamper_scenario(
            tenant_a_id=ids["tenant_a"],
            camera_a_id=ids["cam_a"],
            zone_a_id=ids["zone_a"],
            tenant_b_id=ids["tenant_b"],
            camera_b_id=ids["cam_b"],
            zone_b_id=ids["zone_b"],
            forged_clip_path=str(
                (clips_dir / str(ids["tenant_b"]) / str(ids["cam_b"]) / "escape.mp4").resolve()
            ),
        )
        for forged in (
            tamper.forged_camera_event,
            tamper.forged_zone_event,
            tamper.forged_clip_path_event,
        ):
            await redis_async.xadd(STREAM_NAME, {"payload": json.dumps(forged)})

        assert await _consume_alert_stream_batch(redis_async, engine, config) == 3

        dlq_entries = await redis_async.xrange(DEAD_LETTER_STREAM)
        assert len(dlq_entries) == 3
        dlq_reasons = [
            fields[b"reason"].decode("utf-8") for _mid, fields in dlq_entries
        ]
        assert any("camera does not belong" in r for r in dlq_reasons)
        assert any("zone does not belong" in r for r in dlq_reasons)
        assert any("outside the camera storage directory" in r for r in dlq_reasons)

        # Neither Tenant A nor Tenant B was polluted by any forged event
        async with factory() as session:
            all_alerts = (await session.execute(select(Alert))).scalars().all()
            assert len(all_alerts) == 2
            assert all(a.tenant_id == ids["tenant_a"] for a in all_alerts)
            assert not any(a.tenant_id == ids["tenant_b"] for a in all_alerts)
            all_notifs = (await session.execute(select(AlertNotification))).scalars().all()
            assert all(n.user_id != ids["owner_b"] for n in all_notifs)
            all_deliveries = (await session.execute(select(WebhookDelivery))).scalars().all()
            assert all(d.tenant_id == ids["tenant_a"] for d in all_deliveries)

        # ── 3. Clip Finalization & Provenance Integrity ────────────────────
        first_event_id = first_event["source_event_id"]
        first_artifact = recorder.recorded[first_event_id]
        finalized_payload = recorder.build_finalized_event(
            first_event_id, include_provenance=True
        )
        await redis_async.xadd(STREAM_NAME, {"payload": json.dumps(finalized_payload)})
        assert await _consume_alert_stream_batch(redis_async, engine, config) == 1

        async with factory() as session:
            finalized_clip = (
                await session.execute(
                    select(AlertClip).where(AlertClip.alert_id == alerts[0].id)
                )
            ).scalar_one()
            assert finalized_clip.recording_status == "ready"
            assert finalized_clip.size_bytes == first_artifact.size_bytes
            assert finalized_clip.sha256 == first_artifact.sha256
            assert finalized_clip.finalized_at is not None

            receipt = (
                await session.execute(
                    select(ProvenanceReceipt).where(
                        ProvenanceReceipt.tenant_id == ids["tenant_a"],
                        ProvenanceReceipt.source_event_id == first_event_id,
                    )
                )
            ).scalar_one()
            assert receipt.alert_id == alerts[0].id
            assert receipt.clip_sha256 == first_artifact.sha256
            assert receipt.gop_merkle_root == first_artifact.gop_merkle_root
            assert receipt.sei_chain_head == first_artifact.sei_chain_head
            ok, msg = verify_provenance_receipt(
                receipt, observed_clip_sha256=first_artifact.sha256
            )
            assert ok is True, msg
            # Tampered clip digest must fail cryptographic verification
            tampered_sha = hashlib.sha256(b"tampered-bytes").hexdigest()
            tampered_ok, _ = verify_provenance_receipt(
                receipt, observed_clip_sha256=tampered_sha
            )
            assert tampered_ok is False

            blocks = (
                await session.execute(
                    select(MerkleAuditBlock)
                    .where(MerkleAuditBlock.tenant_id == ids["tenant_a"])
                    .order_by(MerkleAuditBlock.sequence_number)
                )
            ).scalars().all()
            assert len(blocks) >= 1
            sealed_blocks = [b for b in blocks if b.action == "footage.sealed"]
            assert len(sealed_blocks) == 1
            assert sealed_blocks[0].payload_json["clip_id"] == finalized_clip.id
            assert sealed_blocks[0].payload_json["alert_id"] == alerts[0].id
            assert sealed_blocks[0].payload_json["sha256"] == first_artifact.sha256
            chain_ok, bad_seq, chain_msg = MerkleAuditEngine.verify_chain_integrity(blocks)
            assert chain_ok is True, f"Chain broken at seq={bad_seq}: {chain_msg}"

        # ── 4. Live Client Delivery (live_relay: role filter & tenant isolation) ─
        async def _fake_resolve_names(_tenant_id: int, identity_ids: list[int]) -> dict[int, str]:
            return {iid: f"Authorized Person {iid}" for iid in identity_ids}

        async def _fake_sightings(_tenant_id: int, identity_ids: list[int]) -> dict[int, int]:
            return {iid: 4 for iid in identity_ids}

        monkeypatch.setattr(live_relay, "resolve_identity_names", _fake_resolve_names)
        monkeypatch.setattr(live_relay, "identity_sightings_today", _fake_sightings)

        hub = LiveHub(
            client_factory=lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
            main_client_factory=lambda: fakeredis.aioredis.FakeRedis(server=main_server),
        )
        channel_a = CameraChannel(hub, camera_id=ids["cam_a"], tenant_id=ids["tenant_a"])
        channel_b = CameraChannel(hub, camera_id=ids["cam_b"], tenant_id=ids["tenant_b"])

        # 4 packets will be dispatched on cam_a (shadow perception, non-shadow perception,
        # real pipeline alert packet, face identity packet) + 1 video frame
        ws_owner_a = _FakeWebSocket(expect_text=4, expect_bytes=1)
        ws_viewer_a = _FakeWebSocket(expect_text=4, expect_bytes=1)
        ws_owner_b = _FakeWebSocket(expect_text=0, expect_bytes=0)

        owner_a_viewer = LiveViewer(
            websocket=ws_owner_a,
            user_id=ids["owner_a"],
            tenant_id=ids["tenant_a"],
            camera_id=ids["cam_a"],
            role="owner",
            mode=coerce_mode("owner", "analyst"),
        )
        viewer_a_viewer = LiveViewer(
            websocket=ws_viewer_a,
            user_id=ids["viewer_a"],
            tenant_id=ids["tenant_a"],
            camera_id=ids["cam_a"],
            role="viewer",
            mode=coerce_mode("viewer", "analyst"),  # coerced down to "guard"
        )
        owner_b_viewer = LiveViewer(
            websocket=ws_owner_b,
            user_id=ids["owner_b"],
            tenant_id=ids["tenant_b"],
            camera_id=ids["cam_b"],
            role="owner",
            mode=coerce_mode("owner", "analyst"),
        )
        assert owner_a_viewer.mode == "analyst"
        assert viewer_a_viewer.mode == "guard"

        channel_a.viewers.update({owner_a_viewer, viewer_a_viewer})
        channel_b.viewers.add(owner_b_viewer)

        sender_tasks = [
            asyncio.create_task(owner_a_viewer.run_sender()),
            asyncio.create_task(viewer_a_viewer.run_sender()),
            asyncio.create_task(owner_b_viewer.run_sender()),
        ]
        try:
            # Take the real frame-4 perception packet produced by DetectionPipeline
            # and attach shadow + ST-GCN precursor + sensitive diagnostic fields
            base_zone_entry_packet = dict(perception_packets[3])
            assert base_zone_entry_packet["zones"] == [
                {"id": ids["zone_a"], "hit": [tracked_id]}
            ]
            shadow_packet = {
                **base_zone_entry_packet,
                "debug_internal": "secret-gpu-trace",
                "raw_embedding": [0.11, 0.22, 0.33],
                "pt": {
                    "sh": True,
                    "stage": "alert",
                    "risk": 0.87,
                    "groups": [],
                    "rk": {"er": 0.72, "cp": 0.912, "es": 2.45},
                    "sg": {
                        "top_precursor": "approach_surge",
                        "ttc_s": 1.8,
                        "conf": 0.88,
                    },
                },
            }
            non_shadow_packet = {
                **base_zone_entry_packet,
                "seq": 99,
                "pt": {
                    "sh": False,
                    "stage": "alert",
                    "risk": 0.81,
                    "groups": [],
                    "rk": {"er": 0.65, "cp": 0.850, "es": 1.90},
                    "sg": {
                        "top_precursor": "rapid_arm_raise",
                        "ttc_s": 2.1,
                        "conf": 0.79,
                    },
                },
            }
            face_packet = {
                "t": "f",
                "seq": base_zone_entry_packet["seq"],
                "ts": base_zone_entry_packet["ts"],
                "id": tracked_id,
                "st": "known",
                "band": "strong",
                "identity_id": 42,
                "name": "UpstreamLeakedName",
            }
            video_frame_bytes = pack_frame(
                base_zone_entry_packet["seq"],
                base_zone_entry_packet["ts"],
                b"\xff\xd8\xff\xe0replay-jpeg\xff\xd9",
            )

            # Dispatch all Tenant A telemetry through Tenant A's CameraChannel
            meta_chan_a = live_meta_channel(ids["cam_a"])
            video_chan_a = live_video_channel(ids["cam_a"], 0)
            await channel_a.dispatch(video_chan_a, video_frame_bytes)
            await channel_a.dispatch(meta_chan_a, json.dumps(shadow_packet))
            await channel_a.dispatch(meta_chan_a, json.dumps(non_shadow_packet))
            await channel_a.dispatch(meta_chan_a, json.dumps(alert_live_packets[0]))
            await channel_a.dispatch(meta_chan_a, json.dumps(face_packet))

            # Also prove cross-camera dispatch onto channel_b ignores cam_a channels
            await channel_b.dispatch(video_chan_a, video_frame_bytes)
            await channel_b.dispatch(meta_chan_a, json.dumps(shadow_packet))
            await channel_b.dispatch(meta_chan_a, json.dumps(alert_live_packets[0]))

            await asyncio.wait_for(ws_owner_a.drained.wait(), timeout=2.0)
            await asyncio.wait_for(ws_viewer_a.drained.wait(), timeout=2.0)

            # (a) Tenant A Owner receives full authorized live telemetry
            assert ws_owner_a.sent_bytes == [video_frame_bytes]
            owner_a_pkts = ws_owner_a.parsed_packets()
            assert len(owner_a_pkts) == 4
            owner_shadow, owner_non_shadow, owner_alert, owner_face = owner_a_pkts
            assert owner_shadow["zones"] == [{"id": ids["zone_a"], "hit": [tracked_id]}]
            assert "debug_internal" not in owner_shadow
            assert "raw_embedding" not in owner_shadow
            assert owner_shadow["pt"]["sh"] is True
            assert owner_shadow["pt"]["risk"] == 0.87
            assert owner_shadow["pt"]["rk"] == {"er": 0.72, "cp": 0.912, "es": 2.45}
            assert owner_shadow["pt"]["sg"] == {
                "top_precursor": "approach_surge",
                "ttc_s": 1.8,
                "conf": 0.88,
            }
            assert owner_non_shadow["pt"]["sg"]["top_precursor"] == "rapid_arm_raise"
            assert owner_alert["t"] == "e"
            assert owner_alert["kind"] == "alert"
            assert owner_alert["event"] == first_event_id
            assert owner_alert["sev"] == "high"
            assert owner_alert["type"] == "intrusion"
            assert owner_face["identity_id"] == 42
            assert owner_face["label"] == "Authorized Person 42"
            assert owner_face["seen_today"] == 4
            assert "UpstreamLeakedName" not in json.dumps(owner_a_pkts)

            # (b) Tenant A Viewer receives role-sanitized metadata
            assert ws_viewer_a.sent_bytes == [video_frame_bytes]
            viewer_a_pkts = ws_viewer_a.parsed_packets()
            assert len(viewer_a_pkts) == 4
            viewer_shadow, viewer_non_shadow, viewer_alert, viewer_face = viewer_a_pkts
            assert viewer_shadow["zones"] == [{"id": ids["zone_a"], "hit": [tracked_id]}]
            assert "debug_internal" not in viewer_shadow
            assert "raw_embedding" not in viewer_shadow
            # Shadow camera: rk, sg, stage, risk, groups, sh are ALL stripped for viewer
            assert "rk" not in viewer_shadow["pt"]
            assert "sg" not in viewer_shadow["pt"]
            assert "stage" not in viewer_shadow["pt"]
            assert "risk" not in viewer_shadow["pt"]
            assert "sh" not in viewer_shadow["pt"]
            # Non-shadow camera: ST-GCN precursor (sg) is still stripped for viewer
            assert "sg" not in viewer_non_shadow["pt"]
            # Alert event delivered without leaking identities
            assert viewer_alert["t"] == "e"
            assert viewer_alert["event"] == first_event_id
            # Face packet stripped to generic label with no identity_id or sightings
            assert viewer_face["label"] == "Known"
            assert "identity_id" not in viewer_face
            assert "seen_today" not in viewer_face
            assert "Authorized Person" not in json.dumps(viewer_a_pkts)
            assert "UpstreamLeakedName" not in json.dumps(viewer_a_pkts)

            # (c) Tenant B Owner receives ZERO frames and ZERO packets from Tenant A
            assert ws_owner_b.sent_bytes == []
            assert ws_owner_b.sent_text == []
            assert len(owner_b_viewer.video) == 0
            assert len(owner_b_viewer.meta) == 0
        finally:
            for v in (owner_a_viewer, viewer_a_viewer, owner_b_viewer):
                v.request_close(1000, "replay_complete")
            await asyncio.gather(*sender_tasks, return_exceptions=True)
    finally:
        live_sub.close()
        transient_sync.close()
        redis_sync.close()
        await redis_async.aclose()
        await engine.dispose()
