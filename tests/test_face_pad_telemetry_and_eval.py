"""Rank 32 tests: tenant/model PAD operational telemetry & ISO/IEC 30107-3 labeled evaluation."""

from __future__ import annotations

import json
import math
from typing import Any

import fakeredis
import numpy as np
import pytest

from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    CameraGateInput,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces.engine import Face
from sentinel.faces.gates import CameraFaceContext
from sentinel.faces.live import LiveFaceStage, PersonBox
from sentinel.faces.model_manifest import PAD_MODEL
from sentinel.faces.pad import (
    PAD_TELEMETRY_TTL_SECONDS,
    LabeledPADSample,
    MiniFASNetPAD,
    evaluate_labeled_pad_dataset,
    get_pad_operational_telemetry,
    pad_telemetry_key,
    parse_pad_telemetry_snapshot,
    reset_pad_operational_telemetry,
    wilson_ci,
)
from sentinel.inference.trace import InferenceTrace
from sentinel.metrics.exporter import global_metrics_registry
from sentinel.models.base import get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db

MODEL_SHA_A = "a" * 64
MODEL_SHA_B = "b" * 64
Z95 = 1.959963984540054


def _closed_form_wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))) / denom
    return (max(0.0, center - half), min(1.0, center + half))


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


class _FixedDetector:
    def __init__(self, faces: list[Face]) -> None:
        self.faces = faces

    def detect(self, _image: np.ndarray) -> list[Face]:
        return list(self.faces)


def _frontal_face(score: float = 0.95) -> Face:
    lm = np.array([[40, 50], [80, 50], [60, 72], [45, 92], [75, 92]], dtype=np.float32)
    return Face(box=(25.0, 25.0, 70.0, 90.0), landmarks=lm, score=score)


def _open_gate():
    decision = evaluate_camera_gate(
        CameraGateInput(
            face_recognition_enabled=True,
            faces_enabled=True,
            onboarding_state="active",
            acknowledged_policy_hash=current_policy_hash(),
            current_policy_hash=current_policy_hash(),
            country="US",
            region="NY",
            city=None,
            site_type="retail",
            audience=AUDIENCE_CONSENTED_POPULATION,
        )
    )
    assert decision.open is True
    return decision


def _rgb_frame(seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)


def _monochrome_ir_frame(seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    gray = rng.integers(25, 230, size=(480, 640), dtype=np.uint8)
    return np.stack([gray, gray, gray], axis=-1)


class _QueuedCudaSession:
    """Fake CUDA ORT session returning queued logits (or raising queued exceptions)."""

    def __init__(self, actions: list[Any]) -> None:
        self._actions = list(actions)

    def get_providers(self) -> list[str]:
        return ["CUDAExecutionProvider"]

    def get_inputs(self):
        return [type("Inp", (), {"name": "input"})()]

    def run(self, _out, _feeds):
        action = self._actions.pop(0)
        if isinstance(action, Exception):
            raise action
        return [action]


class _AsyncFakeRedisClient:
    """Async adapter over a synchronous FakeRedis for API endpoint tests."""

    def __init__(self, backing: fakeredis.FakeRedis) -> None:
        self._backing = backing

    async def get(self, key: str):
        return self._backing.get(key)

    async def aclose(self) -> None:
        return None


@pytest.fixture(autouse=True)
def _reset_pad_telemetry_and_metrics():
    reset_pad_operational_telemetry()
    global_metrics_registry.reset()
    yield
    reset_pad_operational_telemetry()
    global_metrics_registry.reset()


# ── 1. LiveFaceStage threads tenant_id + model context into PAD & Prometheus ─


def test_live_face_stage_threads_tenant_and_model_telemetry_and_prometheus():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace_r = fakeredis.FakeRedis()
    clock = _Clock(100.0)

    # 1 health-check logit + 3 runtime actions (live, spoof, inference error)
    sess = _QueuedCudaSession(
        [
            np.array([[-2.0, 5.0, -2.0]], dtype=np.float32),  # health_check
            np.array([[-3.0, 6.0, -2.0]], dtype=np.float32),  # tenant 101 live_pass
            np.array([[5.0, -4.0, -1.0]], dtype=np.float32),  # tenant 101 spoof_reject
            RuntimeError("CUDA kernel error"),                # tenant 101 error_blocked
            np.array([[-3.0, 6.0, -2.0]], dtype=np.float32),  # tenant 202 live_pass
        ]
    )
    pad = MiniFASNetPAD(
        session=sess,
        model_version="minifasnet-v2-80",
        model_sha256=MODEL_SHA_A,
    )
    assert pad.health_check() is True

    # Spy wrapper to verify tenant_id is explicitly threaded into check_liveness
    seen_tenants: list[int | None] = []
    orig_check = pad.check_liveness

    def _spied_check(camera_id, crop_bgr, *, tenant_id=None, ir_policy=None):
        seen_tenants.append(tenant_id)
        return orig_check(camera_id, crop_bgr, tenant_id=tenant_id, ir_policy=ir_policy)

    pad.check_liveness = _spied_check  # type: ignore[method-assign]

    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=clock,
        pad_gate=pad,
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )

    gate = _open_gate()
    ctx_101 = CameraFaceContext(
        camera_id=11,
        tenant_id=101,
        gate=gate,
        auto_enroll=False,
        auto_enroll_reason="off",
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )
    ctx_202 = CameraFaceContext(
        camera_id=22,
        tenant_id=202,
        gate=gate,
        auto_enroll=False,
        auto_enroll_reason="off",
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )

    trace_11 = InferenceTrace(trace_r, 11)
    trace_22 = InferenceTrace(trace_r, 22)
    stage.set_gate(11, gate, trace_11, context=ctx_101)
    stage.set_gate(22, gate, trace_22, context=ctx_202)

    def person(tid):
        return PersonBox(track_id=tid, x1=200, y1=40, x2=360, y2=460, confidence=0.95)

    # Tenant 101: live_pass, spoof_reject, ir_abstain, error_blocked
    stage.process(11, trace_11, _rgb_frame(1), [person(1)])
    clock.now += 1.0
    stage.process(11, trace_11, _rgb_frame(2), [person(2)])
    clock.now += 1.0
    stage.process(11, trace_11, _monochrome_ir_frame(3), [person(3)])
    clock.now += 1.0
    stage.process(11, trace_11, _rgb_frame(4), [person(4)])

    # Tenant 202: 1 live_pass
    stage.process(22, trace_22, _rgb_frame(5), [person(5)])

    # Tenant 101: unavailable_blocked when PAD gate becomes unavailable under required policy
    stage.pad_gate = None
    clock.now += 1.0
    stage.process(11, trace_11, _rgb_frame(6), [person(6)])

    assert seen_tenants == [101, 101, 101, 101, 202]

    telemetry = get_pad_operational_telemetry()
    snap_101 = telemetry.snapshot_for_tenant(101)
    snap_202 = telemetry.snapshot_for_tenant(202)

    assert snap_101["tenant_id"] == 101
    assert snap_101["telemetry_kind"] == "operational_unlabeled"
    assert snap_101["not_certification_evidence"] is True
    assert snap_101["model_version"] == "minifasnet-v2-80"
    assert snap_101["model_sha256"] == MODEL_SHA_A
    assert snap_101["attempts"] == 5
    assert snap_101["live_pass"] == 1
    assert snap_101["spoof_reject"] == 1
    assert snap_101["ir_abstain"] == 1
    assert snap_101["error_blocked"] == 1
    assert snap_101["unavailable_blocked"] == 1
    assert snap_101["last_updated_at"] is not None
    assert "apcer" not in snap_101
    assert "bpcer" not in snap_101
    assert "acer" not in snap_101

    assert snap_202["tenant_id"] == 202
    assert snap_202["attempts"] == 1
    assert snap_202["live_pass"] == 1
    assert snap_202["spoof_reject"] == 0
    assert snap_202["ir_abstain"] == 0
    assert snap_202["error_blocked"] == 0
    assert snap_202["unavailable_blocked"] == 0

    # Prometheus sentinel_pad_attempts_total{tenant_id, outcome} wired live
    prom = global_metrics_registry.generate_prometheus_text()
    assert 'sentinel_pad_attempts_total{outcome="live_pass",tenant_id="101"} 1.0' in prom
    assert 'sentinel_pad_attempts_total{outcome="spoof_reject",tenant_id="101"} 1.0' in prom
    assert 'sentinel_pad_attempts_total{outcome="ir_abstain",tenant_id="101"} 1.0' in prom
    assert 'sentinel_pad_attempts_total{outcome="error_blocked",tenant_id="101"} 1.0' in prom
    assert 'sentinel_pad_attempts_total{outcome="unavailable_blocked",tenant_id="101"} 1.0' in prom
    assert 'sentinel_pad_attempts_total{outcome="live_pass",tenant_id="202"} 1.0' in prom

    # publish_status publishes zero-PII per-tenant snapshots with TTL 300s to main Redis
    stage.publish_status(main_r)
    raw_101 = main_r.get(pad_telemetry_key(101))
    raw_202 = main_r.get(pad_telemetry_key(202))
    assert raw_101 is not None and raw_202 is not None
    assert 0 < main_r.ttl(pad_telemetry_key(101)) <= PAD_TELEMETRY_TTL_SECONDS
    parsed_101 = json.loads(raw_101)
    parsed_202 = json.loads(raw_202)
    assert parsed_101["attempts"] == 5
    assert parsed_101["not_certification_evidence"] is True
    assert parsed_101["telemetry_kind"] == "operational_unlabeled"
    assert parsed_202["attempts"] == 1
    assert "apcer" not in parsed_101 and "bpcer" not in parsed_101


# ── 2. Wilson CI & ISO/IEC 30107-3 labeled dataset evaluation ────────────────


def test_wilson_ci_matches_closed_form_and_handles_edge_cases():
    assert wilson_ci(0, 0) == (0.0, 1.0)

    for k, n in [(0, 10), (1, 10), (5, 20), (19, 20), (20, 20), (3, 100), (47, 130)]:
        lo, hi = wilson_ci(k, n)
        exp_lo, exp_hi = _closed_form_wilson(k, n)
        assert lo == pytest.approx(exp_lo, abs=1e-9)
        assert hi == pytest.approx(exp_hi, abs=1e-9)
        assert 0.0 <= lo <= hi <= 1.0

    with pytest.raises(ValueError):
        wilson_ci(-1, 10)
    with pytest.raises(ValueError):
        wilson_ci(11, 10)
    with pytest.raises(ValueError):
        wilson_ci(0, -5)


def test_evaluate_labeled_pad_dataset_iso30107_3_and_ir_abstention_semantics():
    # Bona fide (20 total):
    #   15 live, 2 spoof, 2 ir_abstain, 1 error -> 5 rejected -> BPCER = 5/20 = 0.25
    # Attacks:
    #   print_attack (20 total): 1 live, 18 spoof, 1 ir_abstain -> APCER_print = 1/20 = 0.05
    #   screen_replay (10 total): 3 live, 6 spoof, 1 error -> APCER_replay = 3/10 = 0.30 (WORST!)
    #   mask_3d (10 total): 0 live, 8 spoof, 2 ir_abstain -> APCER_mask = 0/10 = 0.00
    # Overall attacks: 4 accepted / 40 total = 0.10
    # Worst-species APCER = 3/10 = 0.30 (screen_replay)
    # ACER = (0.30 + 0.25) / 2 = 0.275
    samples = (
        [LabeledPADSample(label="bona_fide", predicted_status="live", live_prob=0.95) for _ in range(15)]
        + [LabeledPADSample(label="bona_fide", predicted_status="spoof", live_prob=0.20) for _ in range(2)]
        + [LabeledPADSample(label="bona_fide", predicted_status="ir_abstain", live_prob=0.0) for _ in range(2)]
        + [LabeledPADSample(label="bona_fide", predicted_status="error", live_prob=0.0)]
        + [LabeledPADSample(label="attack", attack_species="print_attack", predicted_status="live", live_prob=0.88)]
        + [LabeledPADSample(label="attack", attack_species="print_attack", predicted_status="spoof", live_prob=0.10) for _ in range(18)]
        + [LabeledPADSample(label="attack", attack_species="print_attack", predicted_status="ir_abstain", live_prob=0.0)]
        + [LabeledPADSample(label="attack", attack_species="screen_replay", predicted_status="live", live_prob=0.85) for _ in range(3)]
        + [LabeledPADSample(label="attack", attack_species="screen_replay", predicted_status="spoof", live_prob=0.12) for _ in range(6)]
        + [LabeledPADSample(label="attack", attack_species="screen_replay", predicted_status="error", live_prob=0.0)]
        + [LabeledPADSample(label="attack", attack_species="mask_3d", predicted_status="spoof", live_prob=0.05) for _ in range(8)]
        + [LabeledPADSample(label="attack", attack_species="mask_3d", predicted_status="ir_abstain", live_prob=0.0) for _ in range(2)]
    )

    report = evaluate_labeled_pad_dataset(
        samples,
        dataset_id="iso30107-bench-v1",
        model_version=PAD_MODEL,
        model_sha256=MODEL_SHA_A,
        ir_policy="abstain_block",
    )

    assert report.evaluation_kind == "labeled_benchmark"
    assert report.dataset_id == "iso30107-bench-v1"
    assert report.model_version == PAD_MODEL
    assert report.model_sha256 == MODEL_SHA_A
    assert report.total_samples == 60
    assert report.bona_fide_count == 20
    assert report.bona_fide_rejected == 5  # 2 spoof + 2 ir_abstain + 1 error
    assert report.attack_count == 40
    assert report.attack_accepted == 4  # 1 print + 3 replay; ir_abstain attacks are blocked!
    assert report.abstain_count == 5  # 2 bona_fide + 1 print + 2 mask
    assert report.error_count == 2  # 1 bona_fide + 1 replay

    assert report.worst_attack_species == "screen_replay"
    assert report.apcer == pytest.approx(3 / 10, abs=1e-9)
    assert report.overall_attack_accept_rate == pytest.approx(4 / 40, abs=1e-9)
    assert report.bpcer == pytest.approx(5 / 20, abs=1e-9)
    assert report.acer == pytest.approx((0.30 + 0.25) / 2.0, abs=1e-9)

    assert report.apcer_ci95 == pytest.approx(_closed_form_wilson(3, 10), abs=1e-6)
    assert report.overall_attack_accept_ci95 == pytest.approx(_closed_form_wilson(4, 40), abs=1e-6)
    assert report.bpcer_ci95 == pytest.approx(_closed_form_wilson(5, 20), abs=1e-6)

    assert set(report.attack_species_breakdown.keys()) == {"print_attack", "screen_replay", "mask_3d"}
    assert report.attack_species_breakdown["print_attack"]["apcer"] == pytest.approx(1 / 20, abs=1e-9)
    assert report.attack_species_breakdown["print_attack"]["apcer_ci95"] == pytest.approx(
        _closed_form_wilson(1, 20), abs=1e-6
    )
    assert report.attack_species_breakdown["mask_3d"]["apcer"] == 0.0
    assert report.attack_species_breakdown["mask_3d"]["abstain_count"] == 2
    assert report.attack_species_breakdown["mask_3d"]["accepted"] == 0


def test_evaluate_labeled_pad_dataset_with_live_pad_gate_does_not_pollute_operational_telemetry():
    sess = _QueuedCudaSession(
        [
            np.array([[-3.0, 6.0, -2.0]], dtype=np.float32),  # bona_fide -> live
            np.array([[5.0, -4.0, -1.0]], dtype=np.float32),  # print_attack -> spoof
        ]
    )
    pad = MiniFASNetPAD(session=sess, model_version=PAD_MODEL, model_sha256=MODEL_SHA_B)
    rgb_crop = _rgb_frame(99)[:80, :80]
    mono_crop = _monochrome_ir_frame(99)[:80, :80]

    report = evaluate_labeled_pad_dataset(
        [
            LabeledPADSample(label="bona_fide", crop_bgr=rgb_crop),
            LabeledPADSample(label="attack", attack_species="print_attack", crop_bgr=rgb_crop),
            LabeledPADSample(label="attack", attack_species="ir_spoof", crop_bgr=mono_crop),
        ],
        dataset_id="crop-eval-1",
        model_version=PAD_MODEL,
        pad_gate=pad,
        ir_policy="abstain_block",
    )

    assert report.model_sha256 == MODEL_SHA_B
    assert report.apcer == 0.0
    assert report.bpcer == 0.0
    assert report.acer == 0.0
    assert report.abstain_count == 1
    # Operational telemetry and Prometheus counters must remain completely untouched
    assert get_pad_operational_telemetry().tenant_ids() == []
    assert "sentinel_pad_attempts_total{" not in global_metrics_registry.generate_prometheus_text()


def test_parse_pad_telemetry_snapshot_strips_apcer_bpcer_and_rejects_cross_tenant():
    tampered = json.dumps(
        {
            "tenant_id": 10,
            "attempts": 4,
            "live_pass": 3,
            "spoof_reject": 1,
            "apcer": 0.01,
            "bpcer": 0.02,
            "acer": 0.015,
            "not_certification_evidence": False,
            "telemetry_kind": "certified",
        }
    )
    sanitized = parse_pad_telemetry_snapshot(tampered, expected_tenant_id=10)
    assert sanitized is not None
    assert sanitized["not_certification_evidence"] is True
    assert sanitized["telemetry_kind"] == "operational_unlabeled"
    assert "apcer" not in sanitized
    assert "bpcer" not in sanitized
    assert "acer" not in sanitized
    assert sanitized["attempts"] == 4
    # Mismatched tenant_id in Redis payload is rejected
    assert parse_pad_telemetry_snapshot(tampered, expected_tenant_id=99) is None


# ── 3. API endpoints: tenant isolation, RBAC & exact evaluation contract ─────


@pytest.fixture
async def pad_api_env(monkeypatch):
    import redis.asyncio as redis_async

    fake_redis_backing = fakeredis.FakeRedis()
    monkeypatch.setattr(
        redis_async.Redis,
        "from_url",
        classmethod(lambda cls, *_a, **_k: _AsyncFakeRedisClient(fake_redis_backing)),
    )

    engine = await _setup_db()
    tenant_a, _owner_a, _cam_a = await _seed_base(engine)

    async for session in get_session(engine):
        session.add(
            User(
                tenant_id=tenant_a.id,
                email="admin-a@test.com",
                password_hash=hash_password("password123"),
                role="admin",
            )
        )
        session.add(
            User(
                tenant_id=tenant_a.id,
                email="viewer-a@test.com",
                password_hash=hash_password("password123"),
                role="viewer",
            )
        )
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add(tenant_b)
        await session.flush()
        session.add(
            User(
                tenant_id=tenant_b.id,
                email="owner-b@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
        )
        await session.commit()
        tenant_b_id = tenant_b.id
        break

    clients = {
        "owner_a": await _make_client(engine, "test@test.com"),
        "admin_a": await _make_client(engine, "admin-a@test.com"),
        "viewer_a": await _make_client(engine, "viewer-a@test.com"),
        "owner_b": await _make_client(engine, "owner-b@test.com"),
    }
    yield {
        "engine": engine,
        "tenant_a_id": tenant_a.id,
        "tenant_b_id": tenant_b_id,
        "redis": fake_redis_backing,
        **clients,
    }
    for c in clients.values():
        await c.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_pad_telemetry_endpoint_tenant_isolation_and_no_apcer_bpcer(pad_api_env):
    tid_a = pad_api_env["tenant_a_id"]
    tid_b = pad_api_env["tenant_b_id"]
    fake_r = pad_api_env["redis"]

    telemetry = get_pad_operational_telemetry()
    telemetry.record(tid_a, "live_pass", model_version=PAD_MODEL, model_sha256=MODEL_SHA_A, count=7)
    telemetry.record(tid_a, "spoof_reject", model_version=PAD_MODEL, model_sha256=MODEL_SHA_A, count=2)
    telemetry.record(tid_a, "ir_abstain", model_version=PAD_MODEL, model_sha256=MODEL_SHA_A, count=1)
    telemetry.record(tid_a, "unavailable_blocked", model_version=PAD_MODEL, model_sha256=MODEL_SHA_A, count=1)

    # 1) Local fallback (before Redis publish): Tenant A sees its own operational counts
    res_a = await pad_api_env["owner_a"].get("/api/faces/pad/telemetry")
    assert res_a.status_code == 200, res_a.text
    body_a = res_a.json()
    assert body_a["tenant_id"] == tid_a
    assert body_a["telemetry_kind"] == "operational_unlabeled"
    assert body_a["not_certification_evidence"] is True
    assert body_a["model_version"] == PAD_MODEL
    assert body_a["model_sha256"] == MODEL_SHA_A
    assert body_a["attempts"] == 11
    assert body_a["live_pass"] == 7
    assert body_a["spoof_reject"] == 2
    assert body_a["ir_abstain"] == 1
    assert body_a["error_blocked"] == 0
    assert body_a["unavailable_blocked"] == 1
    assert "apcer" not in body_a
    assert "bpcer" not in body_a
    assert "acer" not in body_a

    # Admin in Tenant A can also read Tenant A telemetry
    res_admin = await pad_api_env["admin_a"].get("/api/faces/pad/telemetry")
    assert res_admin.status_code == 200
    assert res_admin.json()["attempts"] == 11

    # Tenant B NEVER sees Tenant A's PAD attempts
    res_b = await pad_api_env["owner_b"].get("/api/faces/pad/telemetry")
    assert res_b.status_code == 200, res_b.text
    body_b = res_b.json()
    assert body_b["tenant_id"] == tid_b
    assert body_b["attempts"] == 0
    assert body_b["live_pass"] == 0
    assert body_b["spoof_reject"] == 0
    assert body_b["ir_abstain"] == 0
    assert body_b["error_blocked"] == 0
    assert body_b["unavailable_blocked"] == 0
    assert body_b["not_certification_evidence"] is True
    assert body_b["telemetry_kind"] == "operational_unlabeled"
    assert "apcer" not in body_b
    assert "bpcer" not in body_b

    # 2) Redis-backed read (after publishing Tenant A snapshot to Redis and clearing local)
    assert telemetry.publish_tenant_snapshot(fake_r, tid_a) is True
    reset_pad_operational_telemetry()
    res_a_redis = await pad_api_env["owner_a"].get("/api/faces/pad/telemetry")
    assert res_a_redis.status_code == 200
    assert res_a_redis.json()["attempts"] == 11
    assert res_a_redis.json()["not_certification_evidence"] is True

    res_b_redis = await pad_api_env["owner_b"].get("/api/faces/pad/telemetry")
    assert res_b_redis.status_code == 200
    assert res_b_redis.json()["attempts"] == 0


@pytest.mark.asyncio
async def test_pad_evaluate_endpoint_and_rbac(pad_api_env):
    payload = {
        "dataset_id": "site-bench-2026-12",
        "model_version": PAD_MODEL,
        "model_sha256": MODEL_SHA_A,
        "ir_policy": "abstain_block",
        "samples": (
            [{"label": "bona_fide", "predicted_status": "live", "live_prob": 0.94} for _ in range(17)]
            + [{"label": "bona_fide", "predicted_status": "spoof", "live_prob": 0.30}]
            + [{"label": "bona_fide", "predicted_status": "ir_abstain", "live_prob": 0.0} for _ in range(2)]
            + [
                {"label": "attack", "attack_species": "print", "predicted_status": "live", "live_prob": 0.82},
                {"label": "attack", "attack_species": "print", "predicted_status": "live", "live_prob": 0.80},
            ]
            + [{"label": "attack", "attack_species": "print", "predicted_status": "spoof", "live_prob": 0.10} for _ in range(8)]
            + [{"label": "attack", "attack_species": "replay", "predicted_status": "spoof", "live_prob": 0.05} for _ in range(8)]
            + [{"label": "attack", "attack_species": "replay", "predicted_status": "ir_abstain", "live_prob": 0.0} for _ in range(2)]
        ),
    }

    # Viewer gets 403 on BOTH endpoints
    assert (await pad_api_env["viewer_a"].get("/api/faces/pad/telemetry")).status_code == 403
    assert (await pad_api_env["viewer_a"].post("/api/faces/pad/evaluate", json=payload)).status_code == 403

    # Owner and Admin get 200 with exact ISO/IEC 30107-3 metrics & 95% Wilson CIs
    for role_key in ("owner_a", "admin_a"):
        res = await pad_api_env[role_key].post("/api/faces/pad/evaluate", json=payload)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["tenant_id"] == pad_api_env["tenant_a_id"]
        assert data["evaluation_kind"] == "labeled_benchmark"
        assert data["dataset_id"] == "site-bench-2026-12"
        assert data["model_version"] == PAD_MODEL
        assert data["model_sha256"] == MODEL_SHA_A
        assert data["bona_fide_count"] == 20
        assert data["bona_fide_rejected"] == 3  # 1 spoof + 2 ir_abstain
        assert data["attack_count"] == 20
        assert data["attack_accepted"] == 2  # 2 print accepted; replay ir_abstain blocked
        assert data["worst_attack_species"] == "print"
        assert data["apcer"] == pytest.approx(2 / 10, abs=1e-9)
        assert data["overall_attack_accept_rate"] == pytest.approx(2 / 20, abs=1e-9)
        assert data["bpcer"] == pytest.approx(3 / 20, abs=1e-9)
        assert data["acer"] == pytest.approx((0.20 + 0.15) / 2.0, abs=1e-9)
        assert data["apcer_ci95"] == pytest.approx(list(_closed_form_wilson(2, 10)), abs=1e-6)
        assert data["bpcer_ci95"] == pytest.approx(list(_closed_form_wilson(3, 20)), abs=1e-6)
        assert data["overall_attack_accept_ci95"] == pytest.approx(
            list(_closed_form_wilson(2, 20)), abs=1e-6
        )
        assert data["abstain_count"] == 4
        assert data["attack_species_breakdown"]["replay"]["apcer"] == 0.0
        assert data["attack_species_breakdown"]["replay"]["abstain_count"] == 2

    # Labeled evaluation MUST NOT pollute operational telemetry
    tel_after = await pad_api_env["owner_a"].get("/api/faces/pad/telemetry")
    assert tel_after.status_code == 200
    assert tel_after.json()["attempts"] == 0

    # Validation rejects empty samples and malformed SHA-256
    bad_empty = await pad_api_env["owner_a"].post(
        "/api/faces/pad/evaluate",
        json={"dataset_id": "empty", "samples": []},
    )
    assert bad_empty.status_code == 422
    bad_sha = await pad_api_env["owner_a"].post(
        "/api/faces/pad/evaluate",
        json={
            "dataset_id": "bad-sha",
            "model_sha256": "not-a-sha256",
            "samples": [{"label": "bona_fide", "predicted_status": "live"}],
        },
    )
    assert bad_sha.status_code == 422
