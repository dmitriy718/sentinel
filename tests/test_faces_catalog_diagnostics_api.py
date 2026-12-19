"""Task 10: End-to-end DB thresholds, main-Redis funnel telemetry, Migration 023 & diagnostics API."""

from __future__ import annotations

import base64
import json
import time

import cv2
import fakeredis
import fakeredis.aioredis
import numpy as np
import pytest
from sqlalchemy import select, text

from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    CameraGateInput,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import messages
from sentinel.faces.engine import Face
from sentinel.faces.gates import (
    CameraFaceContext,
    load_camera_context,
    load_camera_contexts,
)
from sentinel.faces.live import LIVE_FUNNEL_TTL_SECONDS, LiveFaceStage, PersonBox, live_funnel_key
from sentinel.faces.matching import (
    AUTO_ENROLL_MAX_YAW,
    AUTO_ENROLL_MIN_IOD,
    AUTO_ENROLL_MIN_SCORE,
    ENROLL_SAMPLE_SPACING_S,
    Gallery,
    Identity,
    auto_enroll_tier,
    l2n,
)
from sentinel.faces.service import (
    HEARTBEAT_KEY,
    METRICS_KEY,
    SERVICE_FUNNEL_TTL_SECONDS,
    FacesService,
    service_funnel_key,
)
from sentinel.inference.trace import InferenceTrace
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.audit import AuditLog
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import FaceSettings
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _gate(open_: bool = True):
    decision = evaluate_camera_gate(
        CameraGateInput(
            face_recognition_enabled=True,
            faces_enabled=True,
            onboarding_state="active",
            acknowledged_policy_hash=current_policy_hash(),
            current_policy_hash=current_policy_hash(),
            country="US",
            region="FL",
            city=None,
            site_type="residential",
            audience=AUDIENCE_CONSENTED_POPULATION,
        )
    )
    assert decision.open is open_
    return decision


def _frontal_face(score: float = 0.95, scale: float = 1.0) -> Face:
    lm = np.array([[40, 50], [80, 50], [60, 72], [45, 92], [75, 92]], dtype=np.float32) * scale
    return Face(box=(25 * scale, 25 * scale, 70 * scale, 90 * scale), landmarks=lm, score=score)


def _frame() -> np.ndarray:
    rng = np.random.default_rng(42)
    return rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)


def _vec(seed: int) -> np.ndarray:
    r = np.random.default_rng(seed)
    return l2n(r.normal(size=128).astype(np.float32))


def _near(base: np.ndarray, sim: float, seed: int = 123) -> np.ndarray:
    r = np.random.default_rng(seed)
    noise = l2n(r.normal(size=base.shape[0]).astype(np.float32))
    noise = l2n(noise - float(np.dot(noise, base)) * base)
    return l2n(sim * base + float(np.sqrt(max(0.0, 1.0 - sim * sim))) * noise)


def _make_crop_fields(
    camera_id: int,
    track_id: int,
    capture_ts: float,
    quality: dict,
    *,
    overlapping: bool = False,
    box_jump: bool = False,
) -> dict:
    img = np.full((112, 112, 3), 128, dtype=np.uint8)
    ok_a, aligned_jpg = cv2.imencode(".jpg", img)
    ok_t, thumb_jpg = cv2.imencode(".jpg", img)
    assert ok_a and ok_t
    payload = {
        "aligned": base64.b64encode(aligned_jpg.tobytes()).decode("ascii"),
        "thumb": base64.b64encode(thumb_jpg.tobytes()).decode("ascii"),
        "quality": quality,
        "person_box": [100.0, 40.0, 260.0, 460.0],
        "fb": [0.2, 0.1, 0.3, 0.25],
        "overlapping": overlapping,
        "box_jump": box_jump,
        "seq": 1,
    }
    msg_id = messages.new_msg_id()
    blob = messages.seal_crop(camera_id, track_id, capture_ts, msg_id, json.dumps(payload).encode())
    return {
        "msg_id": msg_id,
        "camera_id": str(camera_id),
        "track": str(track_id),
        "ts": f"{capture_ts:.6f}",
        "blob": blob,
    }


class _FixedDetector:
    def __init__(self, faces: list[Face]) -> None:
        self.faces = faces

    def detect(self, _crop) -> list[Face]:
        return list(self.faces)


class _ScriptedEmbedder:
    def __init__(self, vecs: list[np.ndarray]) -> None:
        self._vecs = list(vecs)
        self._idx = 0

    def embed(self, _aligned) -> np.ndarray:
        vec = self._vecs[min(self._idx, len(self._vecs) - 1)]
        self._idx += 1
        return vec


async def _add_user(engine, tenant_id: int, email: str, role: str) -> User:
    async for session in get_session(engine):
        user = User(
            tenant_id=tenant_id,
            email=email,
            password_hash=hash_password("password123"),
            role=role,
        )
        session.add(user)
        await session.commit()
        return user


@pytest.fixture
async def diag_env(tmp_path, monkeypatch):
    import redis.asyncio as redis_async
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config

    config = load_config()
    config.storage.faces_dir = str(tmp_path / "faces")
    config.faces.enabled = True
    monkeypatch.setattr(faces_api, "load_config", lambda: config)

    server = fakeredis.FakeServer()
    sync_redis = fakeredis.FakeRedis(server=server)

    def _fake_from_url(*_args, **_kwargs):
        return fakeredis.aioredis.FakeRedis(server=server)

    monkeypatch.setattr(redis_async.Redis, "from_url", staticmethod(_fake_from_url))

    engine = await _setup_db()
    tenant_a, _owner_a, cam_a = await _seed_base(engine)
    await _add_user(engine, tenant_a.id, "admin_a@test.com", "admin")
    await _add_user(engine, tenant_a.id, "viewer_a@test.com", "viewer")

    # Seed Tenant B with its own camera and owner
    async for session in get_session(engine):
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add(tenant_b)
        await session.flush()
        owner_b = User(
            tenant_id=tenant_b.id,
            email="owner_b@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(owner_b)
        cam_b = Camera(
            tenant_id=tenant_b.id,
            name="Tenant B Entry",
            source_type="rtsp",
            source_uri="rtsp://192.168.1.99/stream",
            audience=AUDIENCE_CONSENTED_POPULATION,
            face_recognition_enabled=True,
        )
        session.add(cam_b)
        await session.commit()
        await session.refresh(tenant_b)
        await session.refresh(cam_b)

    clients = {
        "owner_a": await _make_client(engine, "test@test.com"),
        "admin_a": await _make_client(engine, "admin_a@test.com"),
        "viewer_a": await _make_client(engine, "viewer_a@test.com"),
        "owner_b": await _make_client(engine, "owner_b@test.com"),
    }
    yield {
        "engine": engine,
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "cam_a": cam_a,
        "cam_b": cam_b,
        "redis": sync_redis,
        "config": config,
        **clients,
    }
    for c in clients.values():
        await c.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


# ── 1. Matching & auto_enroll_tier finite validation + threshold overrides ─


def test_auto_enroll_tier_rejects_non_finite_overrides():
    good = {
        "score": 0.92,
        "iod_px": 45.0,
        "yaw": 4.0,
        "roll": 1.0,
        "pitch": 0.55,
        "sharpness": 180.0,
    }
    assert auto_enroll_tier(good) == "tier_a"
    assert auto_enroll_tier(good, min_iod=float("nan")) is None
    assert auto_enroll_tier(good, max_yaw=float("inf")) is None
    assert auto_enroll_tier(good, min_score=float("-inf")) is None


def test_gallery_match_honors_recognized_threshold_override():
    base = _vec(10)
    probe = _near(base, 0.50, seed=11)
    gallery = Gallery([Identity(1, [base])], [], version=1)

    # Default (0.42) matches as candidate; stricter override (0.55) classifies as uncertain
    assert gallery.match(probe).kind == "candidate"
    assert gallery.match(probe, recognized_threshold=0.55).kind == "uncertain"
    assert gallery.match(probe, recognized_threshold=0.48).kind == "candidate"


# ── 2. LiveFaceStage funnel telemetry (main Redis only on publish_status) ──


def test_live_face_stage_accumulates_in_memory_and_flushes_to_main_redis():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace_r = fakeredis.FakeRedis()
    trace = InferenceTrace(trace_r, 7)
    clock = _Clock(100.0)
    person = PersonBox(track_id=5, x1=200, y1=40, x2=360, y2=460, confidence=0.9)
    frame = _frame()

    # 1) No face detected
    stage = LiveFaceStage(
        detector=_FixedDetector([]),
        transient=transient_r,
        clock=clock,
        pad_policy="disabled",
    )
    stage.set_gate(7, _gate(True), trace)
    stage.process(7, trace, frame, [person])

    # 2) Face fails live quality gate (iod too small: 40 * 0.4 = 16 px < 24 px)
    clock.now += 1.0
    stage.detector = _FixedDetector([_frontal_face(score=0.95, scale=0.4)])
    stage.process(7, trace, frame, [person])

    # 3) Face passes live quality gate and gets sent
    clock.now += 1.0
    stage.detector = _FixedDetector([_frontal_face(score=0.95, scale=1.0)])
    stage.process(7, trace, frame, [person])

    # Before publish_status, main Redis has ZERO funnel keys (never written per crop!)
    assert main_r.get(live_funnel_key(7)) is None
    assert main_r.hgetall(live_funnel_key(7)) == {}
    # Transient Redis must NEVER receive funnel keys either
    assert transient_r.hgetall(live_funnel_key(7)) == {}

    # Flush via publish_status(main_redis)
    stage.publish_status(main_r)
    raw = main_r.hgetall(live_funnel_key(7))
    funnel = {k.decode(): int(v.decode()) for k, v in raw.items()}
    assert funnel["frames_evaluated"] == 3
    assert funnel["people_checked"] == 3
    assert funnel["skip_no_face"] == 1
    assert funnel["quality_failed"] == 1
    assert funnel["skip_live_iod"] == 1
    assert funnel["quality_passed"] == 1
    assert funnel["crops_sent"] == 1
    ttl = main_r.ttl(live_funnel_key(7))
    assert 0 < ttl <= LIVE_FUNNEL_TTL_SECONDS


def test_live_face_stage_honors_context_overrides_and_respects_live_floors():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace = InferenceTrace(fakeredis.FakeRedis(), 8)
    clock = _Clock(100.0)
    person = PersonBox(track_id=1, x1=200, y1=40, x2=360, y2=460, confidence=0.9)
    frame = _frame()

    # Stricter override min_iod=50 rejects a 40px IOD face
    strict_ctx = CameraFaceContext(
        camera_id=8,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=True,
        auto_enroll_reason="on",
        auto_enroll_min_iod=50.0,
    )
    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face(score=0.95, scale=1.0)]),
        transient=transient_r,
        clock=clock,
        pad_policy="disabled",
    )
    stage.set_gate(8, strict_ctx.gate, trace, context=strict_ctx)
    stage.process(8, trace, frame, [person])
    assert stage.sent_crops == 0

    # Loose override below floor (min_iod=10.0) STILL respects LIVE_MIN_IOD_PX=24.0 floor
    loose_ctx = CameraFaceContext(
        camera_id=8,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=True,
        auto_enroll_reason="on",
        auto_enroll_min_iod=10.0,
    )
    clock.now += 1.0
    stage.detector = _FixedDetector([_frontal_face(score=0.95, scale=0.45)])  # iod ~ 18 px < 24 px
    stage.set_gate(8, loose_ctx.gate, trace, context=loose_ctx)
    stage.process(8, trace, frame, [person])
    assert stage.sent_crops == 0

    stage.publish_status(main_r)
    funnel = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(8)).items()}
    assert funnel["skip_live_iod"] == 2


# ── 3. FacesService threshold propagation & per-camera main-Redis funnel ──


def test_faces_service_honors_context_thresholds_and_flushes_service_funnel():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    clock = _Clock(500.0)
    wall = _Clock(1_700_000_000.0)

    known_vec = _vec(100)
    probe_mid = _near(known_vec, 0.50, seed=101)  # >= 0.42 default, < 0.60 override
    novel_vec = _vec(200)

    gallery = Gallery([Identity(42, [known_vec])], [], version=1)
    ctx = CameraFaceContext(
        camera_id=11,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=True,
        auto_enroll_reason="on",
        recognized_threshold=0.60,
        auto_enroll_min_iod=36.0,
        auto_enroll_max_yaw=18.0,
        auto_enroll_min_score=0.88,
    )
    embedder = _ScriptedEmbedder([probe_mid, novel_vec, novel_vec, novel_vec])
    svc = FacesService(
        embedder=embedder,
        transient=transient_r,
        main=main_r,
        load_context=lambda _cam: ctx,
        load_gallery=lambda _tid: gallery,
        load_version=lambda _tid: 1,
        trace_factory=lambda cam: InferenceTrace(main_r, cam),
        clock=clock,
        wall=wall,
    )

    good_q = {"score": 0.92, "iod_px": 44.0, "yaw": 5.0, "roll": 1.0, "pitch": 0.55, "sharpness": 180.0}
    below_override_q = {**good_q, "iod_px": 30.0}  # >= 24 default, but < 36 DB override

    # 1) probe_mid (sim=0.50) must be uncertain because ctx.recognized_threshold=0.60
    svc.handle_crop(_make_crop_fields(11, 1, wall.now, good_q))
    assert svc.metrics["uncertain"] == 1
    assert svc.metrics["recognized"] == 0

    # 2) novel face with iod=30 rejected because ctx.auto_enroll_min_iod=36.0
    wall.now += 1.0
    clock.now += 1.0
    svc.handle_crop(_make_crop_fields(11, 2, wall.now, below_override_q))
    assert svc.metrics["enroll_proposed"] == 0

    # 3) Two Tier-A samples (>= 36 iod, >= 0.88 score, <= 18 yaw) spaced by >= 0.8 s enroll fast!
    wall.now += 1.0
    clock.now += 1.0
    svc.handle_crop(_make_crop_fields(11, 2, wall.now, good_q))
    wall.now += ENROLL_SAMPLE_SPACING_S + 0.1
    clock.now += ENROLL_SAMPLE_SPACING_S + 0.1
    svc.handle_crop(_make_crop_fields(11, 2, wall.now, good_q))
    assert svc.metrics["enroll_proposed"] == 1

    svc.heartbeat()
    raw = main_r.hgetall(service_funnel_key(11))
    sf = {k.decode(): int(v.decode()) for k, v in raw.items()}
    assert sf["crops_consumed"] == 4
    assert sf["uncertain"] == 1
    assert sf["novel"] == 3
    assert sf["drop_low_iod"] == 1
    assert sf["enroll_proposed"] == 1
    assert sf["tier_a_enrolled"] == 1
    assert sf["tier_b_enrolled"] == 0
    assert sf["active_clusters"] == 0
    ttl = main_r.ttl(service_funnel_key(11))
    assert 0 < ttl <= SERVICE_FUNNEL_TTL_SECONDS


# ── 4. API: /status, /auto-enroll/diagnostics (RBAC + tenant isolation), PATCH /settings/auto-enroll ─


@pytest.mark.asyncio
async def test_status_reflects_tenant_recognized_threshold_and_preserves_unmeasured_source(diag_env):
    async for session in get_session(diag_env["engine"]):
        session.add(FaceSettings(tenant_id=diag_env["tenant_a"].id, recognized_threshold=0.53))
        await session.commit()

    r = await diag_env["viewer_a"].get("/api/faces/status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["thresholds"]["recognized"] == pytest.approx(0.53)
    assert body["thresholds"]["source"] == "unmeasured"


@pytest.mark.asyncio
async def test_diagnostics_rbac_and_strict_cross_tenant_isolation(diag_env):
    # Viewer forbidden; owner & admin allowed
    assert (await diag_env["viewer_a"].get("/api/faces/auto-enroll/diagnostics")).status_code == 403
    assert (await diag_env["admin_a"].get("/api/faces/auto-enroll/diagnostics")).status_code == 200

    cam_a_id = diag_env["cam_a"].id
    cam_b_id = diag_env["cam_b"].id
    r_sync = diag_env["redis"]

    # Seed per-camera main-Redis funnel keys for Tenant A and Tenant B
    r_sync.hset(
        live_funnel_key(cam_a_id),
        mapping={
            "frames_evaluated": "20",
            "people_checked": "20",
            "quality_passed": "12",
            "quality_failed": "8",
            "skip_live_iod": "5",
            "skip_no_face": "3",
            "crops_sent": "10",
        },
    )
    r_sync.hset(
        service_funnel_key(cam_a_id),
        mapping={
            "crops_consumed": "10",
            "recognized": "2",
            "uncertain": "1",
            "novel": "7",
            "enroll_proposed": "1",
            "tier_a_enrolled": "0",
            "tier_b_enrolled": "1",
            "cluster_enrolled": "1",
            "drop_high_yaw": "4",
            "active_clusters": "2",
        },
    )
    r_sync.hset(
        live_funnel_key(cam_b_id),
        mapping={"frames_evaluated": "500", "skip_live_yaw": "300", "crops_sent": "200"},
    )
    r_sync.hset(
        service_funnel_key(cam_b_id),
        mapping={"crops_consumed": "200", "enroll_proposed": "50", "active_clusters": "15"},
    )

    # Seed global METRICS_KEY and HEARTBEAT_KEY with huge cross-tenant totals — MUST NOT LEAK!
    r_sync.hset(
        METRICS_KEY,
        mapping={"crops_consumed": "99999", "enroll_proposed": "8888", "recognized": "7777"},
    )
    beat_env = messages.build_envelope(
        messages.HEARTBEAT_PURPOSE,
        "heartbeat",
        0,
        {
            "state": "ready",
            "active_clusters": 999,
            "provisional_pending": 555,
            "active_clusters_by_camera": {str(cam_a_id): 2, str(cam_b_id): 997},
        },
        ts=time.time(),
    )
    r_sync.set(HEARTBEAT_KEY, json.dumps(beat_env), ex=30)

    resp = await diag_env["owner_a"].get("/api/faces/auto-enroll/diagnostics")
    assert resp.status_code == 200, resp.text
    data = resp.json()

    # Strict tenant isolation: only Tenant A's camera appears
    cam_ids = [c["camera_id"] for c in data["cameras"]]
    assert cam_ids == [cam_a_id]
    assert cam_b_id not in cam_ids

    # Summary reflects ONLY Tenant A's camera — never global METRICS_KEY or Tenant B
    summary = data["summary"]
    assert summary["camera_count"] == 1
    assert summary["crops_sent"] == 10
    assert summary["crops_consumed"] == 10
    assert summary["recognized"] == 2
    assert summary["uncertain"] == 1
    assert summary["novel"] == 7
    assert summary["enroll_proposed"] == 1
    assert summary["tier_b_enrolled"] == 1
    assert summary["cluster_enrolled"] == 1
    assert summary["active_clusters"] == 2

    # Top skip reasons sorted descending and strictly Tenant A's reasons
    cam_row = data["cameras"][0]
    assert cam_row["active_clusters"] == 2
    top_reasons = cam_row["top_skip_reasons"]
    assert top_reasons[0] == {"reason": "live_iod", "count": 5}
    assert top_reasons[1] == {"reason": "high_yaw", "count": 4}
    assert top_reasons[2] == {"reason": "no_face", "count": 3}
    assert all(item["reason"] != "live_yaw" for item in top_reasons)


@pytest.mark.asyncio
async def test_patch_auto_enroll_settings_rbac_validation_persistence_and_audit(diag_env):
    # RBAC: viewer and admin are forbidden (owner-only)
    assert (
        await diag_env["viewer_a"].patch("/api/faces/settings/auto-enroll", json={"min_iod": 30.0})
    ).status_code == 403
    assert (
        await diag_env["admin_a"].patch("/api/faces/settings/auto-enroll", json={"min_iod": 30.0})
    ).status_code == 403

    # Validation: 422 below LIVE_* floors and outside upper/lower bounds
    for bad_payload in (
        {"min_iod": 23.9},
        {"min_iod": 80.1},
        {"max_yaw": 25.1},
        {"max_yaw": 9.9},
        {"min_score": 0.79},
        {"min_score": 0.99},
    ):
        bad = await diag_env["owner_a"].patch("/api/faces/settings/auto-enroll", json=bad_payload)
        assert bad.status_code == 422, f"Expected 422 for {bad_payload}, got {bad.status_code}"

    # Valid update persists, propagates via load_camera_context & load_camera_contexts, and emits audit + Merkle
    ok = await diag_env["owner_a"].patch(
        "/api/faces/settings/auto-enroll",
        json={"min_iod": 32.0, "max_yaw": 18.0, "min_score": 0.86},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["min_iod"] == pytest.approx(32.0)
    assert body["max_yaw"] == pytest.approx(18.0)
    assert body["min_score"] == pytest.approx(0.86)

    async for session in get_session(diag_env["engine"]):
        ctx = await load_camera_context(session, diag_env["cam_a"].id, faces_enabled=True)
        assert ctx is not None
        assert ctx.auto_enroll_min_iod == pytest.approx(32.0)
        assert ctx.auto_enroll_max_yaw == pytest.approx(18.0)
        assert ctx.auto_enroll_min_score == pytest.approx(0.86)

        ctxs = await load_camera_contexts(session, faces_enabled=True, camera_ids={diag_env["cam_a"].id})
        assert ctxs[diag_env["cam_a"].id].auto_enroll_min_iod == pytest.approx(32.0)

        audits = (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.tenant_id == diag_env["tenant_a"].id,
                    AuditLog.action == "faces.auto_enroll_thresholds_updated",
                )
            )
        ).scalars().all()
        assert len(audits) == 1

        merkle = (
            await session.execute(
                select(MerkleAuditBlock).where(
                    MerkleAuditBlock.tenant_id == diag_env["tenant_a"].id,
                    MerkleAuditBlock.action == "faces.auto_enroll_thresholds_updated",
                )
            )
        ).scalars().all()
        assert len(merkle) == 1

    # Partial update preserves other fields; null resets cleanly to default
    partial = await diag_env["owner_a"].patch(
        "/api/faces/settings/auto-enroll",
        json={"min_iod": None},
    )
    assert partial.status_code == 200, partial.text
    pbody = partial.json()
    assert pbody["min_iod"] is None
    assert pbody["max_yaw"] == pytest.approx(18.0)
    assert pbody["min_score"] == pytest.approx(0.86)
    assert pbody["effective"]["min_iod"] == pytest.approx(AUTO_ENROLL_MIN_IOD)
    assert pbody["effective"]["max_yaw"] == pytest.approx(18.0)
    assert pbody["effective"]["min_score"] == pytest.approx(0.86)

    # Reset remaining fields to verify full default fallback
    reset = await diag_env["owner_a"].patch(
        "/api/faces/settings/auto-enroll",
        json={"max_yaw": None, "min_score": None},
    )
    assert reset.status_code == 200
    assert reset.json()["effective"]["max_yaw"] == pytest.approx(AUTO_ENROLL_MAX_YAW)
    assert reset.json()["effective"]["min_score"] == pytest.approx(AUTO_ENROLL_MIN_SCORE)


# ── 5. Migration 022 -> 023 idempotency ───────────────────────────────────


@pytest.mark.asyncio
async def test_migration_022_to_023_adds_nullable_auto_enroll_columns_idempotently(tmp_path):
    db_path = tmp_path / "m022_to_023.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE face_settings (
                    tenant_id INTEGER PRIMARY KEY,
                    onboarding_state VARCHAR(24) DEFAULT 'not_started',
                    recognized_threshold FLOAT DEFAULT 0.42,
                    watchlist_threshold FLOAT DEFAULT 0.50,
                    gallery_version INTEGER DEFAULT 1
                )
                """
            )
            await conn.exec_driver_sql("INSERT INTO tenants (id, name, slug) VALUES (1, 'Acme', 'acme')")
            await conn.exec_driver_sql(
                "INSERT INTO face_settings (tenant_id, onboarding_state, recognized_threshold) VALUES (1, 'active', 0.45)"
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-18T00:00:00Z')"),
                [{"v": f"{v:03d}"} for v in range(2, 23)],
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("023"):])
        # Second run is strictly idempotent
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            cols = {
                row[1]
                for row in (await conn.exec_driver_sql("PRAGMA table_info(face_settings)")).fetchall()
            }
            assert {"auto_enroll_min_iod", "auto_enroll_max_yaw", "auto_enroll_min_score"} <= cols
            row = (
                await conn.exec_driver_sql(
                    "SELECT recognized_threshold, auto_enroll_min_iod, auto_enroll_max_yaw, auto_enroll_min_score "
                    "FROM face_settings WHERE tenant_id = 1"
                )
            ).one()
            assert row == (0.45, None, None, None)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_load_gallery_carries_tenant_recognized_threshold():
    from sentinel.faces.gallery import encrypt_embedding, load_gallery
    from sentinel.models.face import KnownFace, KnownFaceSample

    engine = await _setup_db()
    try:
        tenant, _owner, _cam = await _seed_base(engine)
        base = _vec(77)
        probe = _near(base, 0.50, seed=78)
        async for session in get_session(engine):
            session.add(FaceSettings(tenant_id=tenant.id, recognized_threshold=0.58))
            face = KnownFace(
                tenant_id=tenant.id,
                name="Alice",
                label="employee",
                provisional=False,
                enrollment_status="ready",
            )
            session.add(face)
            await session.flush()
            sample = KnownFaceSample(
                known_face_id=face.id,
                tenant_id=tenant.id,
                status="ready",
                embedding_model="sface-2021dec",
            )
            session.add(sample)
            await session.flush()
            sample.encrypted_embedding = encrypt_embedding(tenant.id, face.id, sample.id, base)
            await session.commit()

            gallery = await load_gallery(session, tenant.id)
            assert gallery.recognized_threshold == pytest.approx(0.58)
            # 0.50 < 0.58 -> uncertain; lowering override to 0.42 -> candidate
            assert gallery.match(probe).kind == "uncertain"
            assert gallery.match(probe, recognized_threshold=0.42).kind == "candidate"
    finally:
        await engine.dispose()


def test_faces_service_tracks_active_clusters_tier_b_and_cluster_enrolled_in_funnel():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    clock = _Clock(600.0)
    wall = _Clock(1_700_000_100.0)

    novel_vec = _vec(300)
    gallery = Gallery([], [], version=1)
    ctx = CameraFaceContext(
        camera_id=12,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=True,
        auto_enroll_reason="on",
    )
    svc = FacesService(
        embedder=_ScriptedEmbedder([novel_vec]),
        transient=transient_r,
        main=main_r,
        load_context=lambda _cam: ctx,
        load_gallery=lambda _tid: gallery,
        load_version=lambda _tid: 1,
        trace_factory=lambda cam: InferenceTrace(main_r, cam),
        clock=clock,
        wall=wall,
    )
    # Tier B seated quality across 3 distinct track IDs -> cross-track cluster enrollment
    tier_b_q = {
        "score": 0.82,
        "iod_px": 27.0,
        "yaw": -19.0,
        "roll": 2.0,
        "pitch": 0.55,
        "sharpness": 160.0,
    }
    svc.handle_crop(_make_crop_fields(12, 101, wall.now, tier_b_q))
    svc.heartbeat()
    sf1 = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(service_funnel_key(12)).items()}
    assert sf1["active_clusters"] == 1
    assert sf1["enroll_proposed"] == 0

    wall.now += ENROLL_SAMPLE_SPACING_S + 0.1
    clock.now += ENROLL_SAMPLE_SPACING_S + 0.1
    svc.handle_crop(_make_crop_fields(12, 102, wall.now, tier_b_q))
    wall.now += ENROLL_SAMPLE_SPACING_S + 0.1
    clock.now += ENROLL_SAMPLE_SPACING_S + 0.1
    svc.handle_crop(_make_crop_fields(12, 103, wall.now, tier_b_q))
    svc.heartbeat()

    sf2 = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(service_funnel_key(12)).items()}
    assert sf2["active_clusters"] == 0
    assert sf2["enroll_proposed"] == 1
    assert sf2["tier_b_enrolled"] == 1
    assert sf2["tier_a_enrolled"] == 0
    assert sf2["cluster_enrolled"] == 1


@pytest.mark.asyncio
async def test_diagnostics_degrades_gracefully_when_main_redis_unavailable(diag_env, monkeypatch):
    import redis.asyncio as redis_async

    class _BrokenRedis:
        async def get(self, *_args, **_kwargs):
            raise RuntimeError("redis down")

        async def hgetall(self, *_args, **_kwargs):
            raise RuntimeError("redis down")

        async def aclose(self):
            return None

    monkeypatch.setattr(redis_async.Redis, "from_url", staticmethod(lambda *_a, **_k: _BrokenRedis()))

    r = await diag_env["owner_a"].get("/api/faces/auto-enroll/diagnostics")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["service"] == "not_reporting"
    assert len(body["cameras"]) == 1
    assert body["cameras"][0]["live_funnel"] == {}
    assert body["cameras"][0]["service_funnel"] == {}
    assert body["summary"]["crops_consumed"] == 0


# ── 6. Fix Round 1: strict bounds validation, persist overrides & tenant PATCH isolation ─


def test_matching_and_band_reject_out_of_bounds_negative_bool_and_nan_overrides():
    from sentinel.faces.matching import (
        RECOGNIZED,
        auto_enroll_skip_reason,
        band_for,
        validated_recognized_threshold,
    )

    good = {
        "score": 0.92,
        "iod_px": 45.0,
        "yaw": 4.0,
        "roll": 1.0,
        "pitch": 0.55,
        "sharpness": 180.0,
    }
    # Sub-floor, negative, zero, >ceiling, bool, and non-finite auto_enroll overrides fail closed
    for bad_kwargs in (
        {"min_iod": -5.0},
        {"min_iod": 0.0},
        {"min_iod": 23.9},
        {"min_iod": True},
        {"min_iod": float("nan")},
        {"max_yaw": -10.0},
        {"max_yaw": 0.0},
        {"max_yaw": 25.1},
        {"max_yaw": 45.0},
        {"max_yaw": False},
        {"max_yaw": float("inf")},
        {"min_score": -0.2},
        {"min_score": 0.50},
        {"min_score": 1.05},
        {"min_score": True},
        {"min_score": float("-inf")},
    ):
        assert auto_enroll_tier(good, **bad_kwargs) is None, bad_kwargs
        assert auto_enroll_skip_reason(good, **bad_kwargs) == "invalid_quality", bad_kwargs

    # API upper bound max_yaw=25.0 is valid (matches LIVE_MAX_YAW_DEG=25.0)
    assert auto_enroll_tier({**good, "yaw": 24.5}, max_yaw=25.0) == "tier_b"

    # Recognized threshold validation enforces [UNCERTAIN_FLOOR, 1.0] and rejects bool / NaN / negative
    for bad_rec in (-0.5, 0.0, 0.25, 1.1, True, False, float("nan"), float("inf"), "bad"):
        assert validated_recognized_threshold(bad_rec) == pytest.approx(RECOGNIZED)

    base = _vec(55)
    probe_low = _near(base, 0.35, seed=56)  # in uncertain band [0.30, 0.42)
    gallery = Gallery([Identity(1, [base])], [], version=1, recognized_threshold=-1.0)
    assert gallery.recognized_threshold == pytest.approx(RECOGNIZED)
    # Invalid override (-0.5, 0.10, True, NaN) must fall back to default (0.42), never match 0.35 as candidate!
    for bad_rec in (-0.5, 0.10, True, float("nan"), 1.5):
        assert gallery.match(probe_low, recognized_threshold=bad_rec).kind == "uncertain"
        assert band_for(0.35, recognized_threshold=bad_rec) == "weak"


def test_faces_service_trace_never_formats_invalid_override_and_live_recognize_only_keeps_floors():
    from sentinel.inference.trace import read_trace

    # 1) FacesService trace with corrupted negative override never prints negative IOD
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    clock = _Clock(700.0)
    wall = _Clock(1_700_000_200.0)
    novel_vec = _vec(401)
    bad_ctx = CameraFaceContext(
        camera_id=14,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=True,
        auto_enroll_reason="on",
        auto_enroll_min_iod=-99.0,
    )
    svc = FacesService(
        embedder=_ScriptedEmbedder([novel_vec]),
        transient=transient_r,
        main=main_r,
        load_context=lambda _cam: bad_ctx,
        load_gallery=lambda _tid: Gallery([], [], version=1),
        load_version=lambda _tid: 1,
        trace_factory=lambda cam: InferenceTrace(main_r, cam),
        clock=clock,
        wall=wall,
    )
    good_q = {"score": 0.92, "iod_px": 45.0, "yaw": 4.0, "roll": 1.0, "pitch": 0.55, "sharpness": 180.0}
    svc.handle_crop(_make_crop_fields(14, 1, wall.now, good_q))
    assert svc.metrics["enroll_proposed"] == 0
    lines = [e["message"] for e in read_trace(main_r, 14, after=None)]
    assert any("invalid_quality" in line and "-99" not in line for line in lines)

    # 2) LiveFaceStage with auto_enroll=False ignores ctx.auto_enroll_min_iod and preserves LIVE_* defaults
    live_transient = fakeredis.FakeRedis()
    trace = InferenceTrace(fakeredis.FakeRedis(), 15)
    rec_only_ctx = CameraFaceContext(
        camera_id=15,
        tenant_id=1,
        gate=_gate(True),
        auto_enroll=False,
        auto_enroll_reason="automatic enrollment is not enabled",
        auto_enroll_min_iod=60.0,
    )
    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face(score=0.95, scale=1.0)]),  # iod ~ 40 px (< 60, >= 24)
        transient=live_transient,
        clock=_Clock(100.0),
        pad_policy="disabled",
    )
    stage.set_gate(15, rec_only_ctx.gate, trace, context=rec_only_ctx)
    person = PersonBox(track_id=1, x1=200, y1=40, x2=360, y2=460, confidence=0.9)
    stage.process(15, trace, _frame(), [person])
    assert stage.sent_crops == 1


@pytest.mark.asyncio
async def test_patch_auto_enroll_settings_is_strictly_tenant_isolated(diag_env):
    # Tenant A updates thresholds
    r_a = await diag_env["owner_a"].patch(
        "/api/faces/settings/auto-enroll",
        json={"min_iod": 44.0, "max_yaw": 16.0, "min_score": 0.90},
    )
    assert r_a.status_code == 200, r_a.text

    # Tenant B's diagnostics must still show untouched defaults and None overrides
    diag_b = (await diag_env["owner_b"].get("/api/faces/auto-enroll/diagnostics")).json()
    assert diag_b["thresholds"]["overrides"] == {"min_iod": None, "max_yaw": None, "min_score": None}
    assert diag_b["thresholds"]["auto_enroll_min_iod"] == pytest.approx(AUTO_ENROLL_MIN_IOD)
    assert diag_b["thresholds"]["auto_enroll_max_yaw"] == pytest.approx(AUTO_ENROLL_MAX_YAW)
    assert diag_b["thresholds"]["auto_enroll_min_score"] == pytest.approx(AUTO_ENROLL_MIN_SCORE)

    # Tenant B sets distinct values; Tenant A remains unchanged
    r_b = await diag_env["owner_b"].patch(
        "/api/faces/settings/auto-enroll",
        json={"min_iod": 28.0},
    )
    assert r_b.status_code == 200, r_b.text
    diag_a = (await diag_env["owner_a"].get("/api/faces/auto-enroll/diagnostics")).json()
    assert diag_a["thresholds"]["overrides"] == {"min_iod": 44.0, "max_yaw": 16.0, "min_score": 0.90}


@pytest.mark.asyncio
async def test_persist_honors_tenant_auto_enroll_overrides_on_two_sample_enroll(tmp_path):
    from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.face import Site

    engine = await _setup_db()
    try:
        tenant, _owner, camera = await _seed_base(engine)
        async for session in get_session(engine):
            site = Site(tenant_id=tenant.id, name="Lab", country="US", region="FL", site_type="residential")
            session.add(site)
            await session.flush()
            cam = await session.get(Camera, camera.id)
            cam.site_id = site.id
            cam.audience = AUDIENCE_CONSENTED_POPULATION
            cam.face_recognition_enabled = True
            session.add(
                FaceSettings(
                    tenant_id=tenant.id,
                    onboarding_state="active",
                    acknowledged_policy_hash=current_policy_hash(),
                    auto_enroll_consented=True,
                    auto_enroll_attestation_version=AUTO_ENROLL_ATTESTATION_VERSION,
                    auto_enroll_min_iod=55.0,  # stricter than Tier A default 36.0!
                )
            )
            await session.commit()

            v = _vec(808)
            q_44 = {"score": 0.92, "iod_px": 44.0, "yaw": 4.0, "roll": 1.0, "pitch": 0.55, "sharpness": 180.0}
            msg_id, ts = messages.new_msg_id(), time.time()
            fields = messages.build_envelope(
                messages.EVENT_PURPOSE,
                "enroll_new",
                camera.id,
                {
                    "enroll_key": f"{camera.id}:1:100.000",
                    "track": 1,
                    "first_ts": 100.0,
                    "samples": [
                        {
                            "quality": q_44,
                            "embedding": messages.seal_blob(camera.id, msg_id, ts, f"enroll_new:{i}", v.astype("<f4").tobytes()),
                        }
                        for i in range(2)
                    ],
                    "thumb": messages.seal_blob(camera.id, msg_id, ts, "enroll_new:thumb", b"\xff\xd8thumb"),
                },
                msg_id=msg_id,
                ts=ts,
            )
            persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
            out = await persister.persist(session, await persister.open(fields))
            assert out.status == "rejected"
            assert "tier_a" in out.detail
    finally:
        await engine.dispose()


def test_opt_float_guards_non_finite_and_bool():
    from sentinel.api.faces import _finite_opt_float
    from sentinel.faces.gates import _opt_float

    for bad in (None, True, False, float("nan"), float("inf"), float("-inf")):
        assert _opt_float(bad) is None
        assert _finite_opt_float(bad) is None
    assert _opt_float(32.5) == pytest.approx(32.5)
    assert _finite_opt_float(0.45) == pytest.approx(0.45)
