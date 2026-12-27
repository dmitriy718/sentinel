"""Rank 19 tests: fail-closed pinned PAD policy, IR abstention blocking, Migration 026 & synthetic attack dataset."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import fakeredis
import numpy as np
import pytest
from sqlalchemy import inspect, text

from sentinel.capabilities import capability_manifest
from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    CameraGateInput,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.config import FacesConfig, SentinelConfig
from sentinel.faces.engine import Face
from sentinel.faces.live import FACE_STATUS_KEY, LiveFaceStage, PersonBox, live_funnel_key
from sentinel.faces.model_manifest import (
    FACE_MODELS,
    PAD_MODEL,
    PAD_MODELS,
    PAD_OUTPUT_CONVENTION,
    FaceModelError,
    pad_model_provisioned,
    verify_pad_model,
)
from sentinel.faces.pad import MiniFASNetPAD, PADResult, is_ir_monochrome
from sentinel.gpu_runtime.vram_ledger import VRAMLedger
from sentinel.inference.trace import InferenceTrace, read_trace
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.base import get_engine
from sentinel.startup_validation import validate_startup_config


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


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


def _frontal_face(score: float = 0.95) -> Face:
    lm = np.array([[40, 50], [80, 50], [60, 72], [45, 92], [75, 92]], dtype=np.float32)
    return Face(box=(25.0, 25.0, 70.0, 90.0), landmarks=lm, score=score)


class _FixedDetector:
    def __init__(self, faces: list[Face]) -> None:
        self.faces = faces

    def detect(self, _image: np.ndarray) -> list[Face]:
        return list(self.faces)


def _rgb_frame(seed: int = 0) -> np.ndarray:
    """High-sharpness, multi-channel RGB frame that passes quality & is non-monochrome."""
    rng = np.random.default_rng(seed)
    return rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)


def _monochrome_ir_frame(seed: int = 1, jitter: int = 1) -> np.ndarray:
    """High-sharpness monochrome/near-IR frame (all 3 BGR channels equal within +/- jitter)."""
    rng = np.random.default_rng(seed)
    gray = rng.integers(20, 235, size=(480, 640), dtype=np.uint8)
    frame = np.stack([gray, gray, gray], axis=-1)
    if jitter > 0:
        noise = rng.integers(-jitter, jitter + 1, size=(480, 640, 3), dtype=np.int16)
        frame = np.clip(frame.astype(np.int16) + noise, 0, 255).astype(np.uint8)
    return frame


def _load_download_models():
    path = Path(__file__).resolve().parent.parent / "scripts" / "download_models.py"
    spec = importlib.util.spec_from_file_location("_sentinel_download_models_pad", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


PERSON = PersonBox(track_id=7, x1=200, y1=40, x2=360, y2=460, confidence=0.92)


# ── 1. Dedicated PAD_MODELS manifest & verification ─────────────────────────


def test_pad_manifest_preserves_face_models_keys_and_enforces_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SENTINEL_FACES_PAD_MODEL_SHA256", raising=False)
    monkeypatch.delenv("SENTINEL_FACES__PAD_MODEL_SHA256", raising=False)

    # Exact FACE_MODELS keys MUST remain untouched (P1 audit constraint)
    assert set(FACE_MODELS) == {"yunet-2026may", "yunet-2023mar", "sface-2021dec"}

    assert PAD_MODEL == "minifasnet-v2-80"
    assert PAD_MODEL in PAD_MODELS
    spec = PAD_MODELS[PAD_MODEL]
    assert spec.filename == "minifasnet_v2_80x80.onnx"
    assert spec.spdx == "Apache-2.0"
    assert spec.url.startswith("https://github.com/")
    assert len(spec.sha256) == 64
    assert spec.size_bytes == 1_743_581
    assert spec.metadata is not None
    assert spec.metadata["live_index"] == PAD_OUTPUT_CONVENTION["live_index"] == 1
    assert spec.metadata["spoof_indices"] == PAD_OUTPUT_CONVENTION["spoof_indices"] == [0, 2]
    assert spec.metadata["input_size"] == PAD_OUTPUT_CONVENTION["input_size"] == [80, 80]

    # Missing file -> rejected
    with pytest.raises(FaceModelError, match="missing"):
        verify_pad_model(tmp_path)

    # Empty file -> rejected
    pad_file = tmp_path / spec.filename
    pad_file.write_bytes(b"")
    with pytest.raises(FaceModelError, match="empty"):
        verify_pad_model(tmp_path)

    # Wrong size / tampered bytes against default code-pinned manifest -> rejected
    payload = b"ONNX-MINIFASNET-V2-TEST-BYTES" * 32
    pad_file.write_bytes(payload)
    good_sha = hashlib.sha256(payload).hexdigest()
    with pytest.raises(FaceModelError, match="size mismatch"):
        verify_pad_model(tmp_path)

    # Custom unpinned manifest WITHOUT SHA-256 -> rejected by default, dev opt-in only!
    from sentinel.faces.model_manifest import FaceModelSpec

    unpinned_manifest = {
        PAD_MODEL: FaceModelSpec(
            name=PAD_MODEL,
            filename=spec.filename,
            url="",
            sha256="",
            size_bytes=0,
            spdx="Apache-2.0",
            source="test-unpinned",
            purpose="test",
            metadata=spec.metadata,
        )
    }
    with pytest.raises(FaceModelError, match="pinned SHA-256"):
        verify_pad_model(tmp_path, manifest=unpinned_manifest)

    # allow_unpinned_dev=True works in non-prod only, NEVER in production
    assert (
        verify_pad_model(tmp_path, manifest=unpinned_manifest, allow_unpinned_dev=True)
        == pad_file
    )
    monkeypatch.setenv("SENTINEL_ENV", "production")
    with pytest.raises(FaceModelError, match="pinned SHA-256"):
        verify_pad_model(tmp_path, manifest=unpinned_manifest, allow_unpinned_dev=True)
    monkeypatch.delenv("SENTINEL_ENV", raising=False)

    # Matching custom operator-pinned SHA-256 override -> accepted
    assert verify_pad_model(tmp_path, expected_sha256=good_sha) == pad_file

    # Tampered bytes or wrong SHA-256 -> rejected
    with pytest.raises(FaceModelError, match="SHA-256 mismatch"):
        verify_pad_model(tmp_path, expected_sha256="0" * 64)

    # Malformed SHA-256 -> rejected
    with pytest.raises(FaceModelError, match="malformed"):
        verify_pad_model(tmp_path, expected_sha256="not-a-sha")

    # Config + capabilities + startup_validation reflect real verification status
    cfg = SentinelConfig(
        environment="test",
        storage={"models_dir": str(tmp_path)},
        faces={"enabled": True, "pad_policy": "required", "pad_model_sha256": good_sha},
    )
    face_dir = tmp_path / "face"
    face_dir.mkdir(parents=True, exist_ok=True)
    assert pad_model_provisioned(cfg) is False
    caps_missing = {c["key"]: c for c in capability_manifest(cfg)["capabilities"]}
    assert caps_missing["face_pad"]["ready"] is False

    (face_dir / spec.filename).write_bytes(payload)
    assert pad_model_provisioned(cfg) is True
    caps_ready = {c["key"]: c for c in capability_manifest(cfg)["capabilities"]}
    assert caps_ready["face_pad"]["ready"] is True

    # Disabled policy surfaces truthfully in capabilities and startup_validation
    cfg_disabled = SentinelConfig(
        environment="test",
        storage={"models_dir": str(tmp_path)},
        faces={"enabled": True, "pad_policy": "disabled"},
    )
    caps_disabled = {c["key"]: c for c in capability_manifest(cfg_disabled)["capabilities"]}
    assert caps_disabled["face_pad"]["ready"] is False
    assert "disabled" in (caps_disabled["face_pad"]["reason"] or "").lower()
    report_disabled = validate_startup_config(cfg_disabled, role="inference", check_models=True)
    assert any(f.code == "FACE_PAD_DISABLED" for f in report_disabled.warnings)

    # download_models helpers report status & write provenance on verified model
    dm = _load_download_models()
    st_ok = dm.inspect_pad_model_status(face_dir, expected_sha256=good_sha)
    assert st_ok["ready"] is True and st_ok["sha256"] == good_sha
    prov_path = dm.provision_pad_model(face_dir, expected_sha256=good_sha)
    assert prov_path == face_dir / spec.filename
    assert (face_dir / f"{spec.filename}.provenance.json").is_file()


# ── 2. Migration 026 (FaceSettings.pad_policy & pad_ir_policy) ──────────────


@pytest.mark.asyncio
async def test_migration_026_adds_and_backfills_pad_policy_idempotently(tmp_path: Path):
    assert "026" in MIGRATION_VERSIONS

    db_path = tmp_path / "pre_026.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE face_settings (
                    tenant_id INTEGER PRIMARY KEY,
                    onboarding_state VARCHAR(24) DEFAULT 'not_started',
                    gallery_version INTEGER DEFAULT 1,
                    active_embedding_model VARCHAR(32) NOT NULL DEFAULT 'sface-2021dec'
                )
                """
            )
            await conn.exec_driver_sql("INSERT INTO tenants (id, slug) VALUES (1, 't1'), (2, 't2')")
            await conn.exec_driver_sql(
                "INSERT INTO face_settings (tenant_id, onboarding_state, gallery_version) "
                "VALUES (1, 'active', 1), (2, 'not_started', 1)"
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-19T00:00:00Z')"),
                [{"v": f"{v:03d}"} for v in range(2, 26)],
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("026"):])
        # Strictly idempotent on re-run
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            cols = {
                c["name"]
                for c in await conn.run_sync(lambda sync: inspect(sync).get_columns("face_settings"))
            }
            assert {"pad_policy", "pad_ir_policy"} <= cols
            rows = (
                await conn.exec_driver_sql(
                    "SELECT tenant_id, pad_policy, pad_ir_policy FROM face_settings ORDER BY tenant_id"
                )
            ).fetchall()
            assert [tuple(r) for r in rows] == [
                (1, "required", "abstain_block"),
                (2, "required", "abstain_block"),
            ]
    finally:
        await engine.dispose()


def test_faces_config_pad_defaults_are_fail_closed():
    cfg = FacesConfig()
    assert cfg.pad_policy == "required"
    assert cfg.pad_ir_policy == "abstain_block"
    assert cfg.pad_model_sha256 is None


# ── 3. MiniFASNetPAD health_check, IR abstention & ORT error fail-closed ────


def test_pad_health_check_and_error_fail_closed():
    class _HealthyCudaSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            return [np.array([[-1.0, 4.0, -2.0]], dtype=np.float32)]

    class _NaNCudaSession(_HealthyCudaSession):
        def run(self, _out, _feeds):
            return [np.array([[float("nan"), 1.0, 0.0]], dtype=np.float32)]

    class _BoomCudaSession(_HealthyCudaSession):
        def run(self, _out, _feeds):
            raise RuntimeError("CUDA OOM inside MiniFASNet")

    ok_pad = MiniFASNetPAD(session=_HealthyCudaSession())
    assert ok_pad.health_check() is True
    assert ok_pad.healthy is True
    assert ok_pad.last_health_error is None

    nan_pad = MiniFASNetPAD(session=_NaNCudaSession())
    assert nan_pad.health_check() is False
    assert nan_pad.healthy is False
    assert nan_pad.last_health_error is not None

    boom_pad = MiniFASNetPAD(session=_BoomCudaSession())
    assert boom_pad.health_check() is False
    assert boom_pad.healthy is False
    assert "CUDA OOM" in (boom_pad.last_health_error or "")

    # Runtime ORT exception in check_liveness returns fail-closed status="error"
    rgb_crop = _rgb_frame(seed=3)[:80, :80]
    err_res = boom_pad.check_liveness(1, rgb_crop, tenant_id=42)
    assert err_res.is_live is False
    assert err_res.status == "error"
    assert err_res.is_ir_abstain is False
    assert err_res.reason == "pad_inference_error"
    assert err_res.spoof_prob == 1.0


def test_pad_ir_monochrome_detection_and_policies():
    class _LiveCudaSession:
        def __init__(self):
            self.calls = 0

        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            self.calls += 1
            return [np.array([[-2.0, 6.0, -2.0]], dtype=np.float32)]

    mono_crop = _monochrome_ir_frame(seed=2, jitter=2)[:80, :80]
    rgb_crop = _rgb_frame(seed=2)[:80, :80]
    assert is_ir_monochrome(mono_crop) is True
    assert is_ir_monochrome(np.full((80, 80), 120, dtype=np.uint8)) is True
    assert is_ir_monochrome(rgb_crop) is False

    sess = _LiveCudaSession()
    pad = MiniFASNetPAD(session=sess)

    # Default abstain_block: fails closed, never calls ORT
    res_block = pad.check_liveness(5, mono_crop, tenant_id=10)
    assert res_block.is_live is False
    assert res_block.is_ir_abstain is True
    assert res_block.status == "ir_abstain"
    assert res_block.reason == "pad_ir_abstain"
    assert sess.calls == 0

    # Unverified monochrome under allow_ir_exempt MUST still fail closed (H1)
    res_exempt_unverified = pad.check_liveness(5, mono_crop, tenant_id=10, ir_policy="allow_ir_exempt")
    assert res_exempt_unverified.is_live is False
    assert res_exempt_unverified.is_ir_abstain is True
    assert res_exempt_unverified.status == "ir_abstain"
    assert res_exempt_unverified.reason == "pad_ir_unverified_abstain"
    assert sess.calls == 0

    # Explicit opt-in allow_ir_exempt with verified camera IR-mode metadata marks is_ir_abstain=True and allows
    res_exempt = pad.check_liveness(
        5, mono_crop, tenant_id=10, ir_policy="allow_ir_exempt", ir_mode_verified=True
    )
    assert res_exempt.is_live is True
    assert res_exempt.is_ir_abstain is True
    assert res_exempt.status == "ir_abstain"
    assert res_exempt.reason == "pad_ir_exempt"
    assert sess.calls == 0

    # Non-monochrome RGB crop proceeds to ORT
    res_rgb = pad.check_liveness(5, rgb_crop, tenant_id=10)
    assert res_rgb.is_live is True
    assert res_rgb.status == "live"
    assert res_rgb.is_ir_abstain is False
    assert sess.calls == 1


# ── 4. LiveFaceStage fail-closed PAD wiring ─────────────────────────────────


def test_live_stage_required_blocks_when_pad_missing_or_unhealthy():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace_r = fakeredis.FakeRedis()
    trace = InferenceTrace(trace_r, 9)
    clock = _Clock(100.0)

    # 1) Default pad_policy="required" with pad_gate=None -> BLOCKS matching
    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=clock,
    )
    assert stage.pad_policy == "required"
    assert stage.pad_ir_policy == "abstain_block"
    stage.set_gate(9, _open_gate(), trace)
    stage.process(9, trace, _rgb_frame(seed=10), [PERSON])

    assert stage.sent_crops == 0
    stage.publish_status(main_r)
    status = json.loads(main_r.get(FACE_STATUS_KEY))
    assert status["pad_policy"] == "required"
    assert status["pad_status"] == "unavailable"
    assert status["pad_degraded"] is True
    assert status["pad_reason"]

    funnel = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(9)).items()}
    assert funnel["quality_passed"] == 1
    assert funnel["skip_pad_unavailable"] == 1
    assert funnel.get("crops_sent", 0) == 0

    # 2) Unhealthy PAD gate (failed health_check) -> BLOCKS matching & publishes unhealthy
    class _BrokenSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            raise RuntimeError("broken cuda kernel")

    bad_pad = MiniFASNetPAD(session=_BrokenSession())
    assert bad_pad.health_check() is False

    stage_unhealthy = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=_Clock(200.0),
        pad_gate=bad_pad,
        pad_policy="required",
    )
    stage_unhealthy.set_gate(9, _open_gate(), trace)
    stage_unhealthy.process(9, trace, _rgb_frame(seed=11), [PERSON])
    assert stage_unhealthy.sent_crops == 0
    stage_unhealthy.publish_status(main_r)
    status2 = json.loads(main_r.get(FACE_STATUS_KEY))
    assert status2["pad_status"] == "unhealthy"
    assert status2["pad_degraded"] is True
    funnel2 = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(9)).items()}
    assert funnel2["skip_pad_unavailable"] == 1


def test_live_stage_blocks_ir_abstention_and_ort_error_under_required_policy():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace_r = fakeredis.FakeRedis()
    trace = InferenceTrace(trace_r, 12)
    clock = _Clock(100.0)

    class _LiveSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            return [np.array([[-3.0, 6.0, -3.0]], dtype=np.float32)]

    pad = MiniFASNetPAD(session=_LiveSession())
    assert pad.health_check() is True

    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=clock,
        pad_gate=pad,
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )
    stage.set_gate(12, _open_gate(), trace)

    # Monochrome/IR frame -> blocked via skip_pad_ir_abstain
    stage.process(12, trace, _monochrome_ir_frame(seed=4, jitter=1), [PERSON])
    assert stage.sent_crops == 0

    # ORT runtime error -> blocked via skip_pad_error
    class _RuntimeErrorPad(MiniFASNetPAD):
        pass

    class _ErrSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            raise RuntimeError("ORT runtime failure")

    err_pad = _RuntimeErrorPad(session=_ErrSession())
    err_pad.healthy = True  # healthy at startup, fails later during runtime
    stage.pad_gate = err_pad
    clock.now += 2.0
    stage.process(12, trace, _rgb_frame(seed=5), [PERSON])
    assert stage.sent_crops == 0

    stage.publish_status(main_r)
    funnel = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(12)).items()}
    assert funnel["skip_pad_ir_abstain"] == 1
    assert funnel["skip_pad_error"] == 1
    assert funnel.get("crops_sent", 0) == 0


def test_live_stage_advisory_and_disabled_policies():
    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace = InferenceTrace(fakeredis.FakeRedis(), 15)

    # Advisory with missing PAD gate does NOT block
    adv_stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=_Clock(100.0),
        pad_gate=None,
        pad_policy="advisory",
    )
    adv_stage.set_gate(15, _open_gate(), trace)
    adv_stage.process(15, trace, _rgb_frame(seed=6), [PERSON])
    assert adv_stage.sent_crops == 1
    adv_stage.publish_status(main_r)
    adv_status = json.loads(main_r.get(FACE_STATUS_KEY))
    assert adv_status["pad_status"] == "unavailable"
    assert adv_status["pad_degraded"] is False
    adv_funnel = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(15)).items()}
    assert adv_funnel["pad_advisory_unavailable"] == 1

    # Disabled skips PAD cleanly
    dis_stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        clock=_Clock(200.0),
        pad_gate=None,
        pad_policy="disabled",
    )
    dis_stage.set_gate(16, _open_gate(), trace)
    dis_stage.process(16, trace, _rgb_frame(seed=7), [PERSON])
    assert dis_stage.sent_crops == 1
    dis_stage.publish_status(main_r)
    dis_status = json.loads(main_r.get(FACE_STATUS_KEY))
    assert dis_status["pad_status"] == "disabled"
    assert dis_status["pad_degraded"] is False


def test_live_stage_from_models_dir_records_unhealthy_pad_without_faking_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.faces import engine as engine_mod
    from sentinel.faces import model_manifest as manifest_mod

    det_file = tmp_path / "face_detection_yunet_2026may.onnx"
    det_file.write_bytes(b"DET")
    pad_bytes = b"ONNX-PAD-ARTIFACT-BYTES" * 16
    pad_file = tmp_path / "minifasnet_v2_80x80.onnx"
    pad_file.write_bytes(pad_bytes)
    pad_sha = hashlib.sha256(pad_bytes).hexdigest()

    monkeypatch.setattr(
        manifest_mod,
        "resolve_face_models",
        lambda _dir, *_a, **_k: {manifest_mod.DETECTOR_MODEL: det_file},
    )
    monkeypatch.setattr(
        engine_mod,
        "FaceDetector",
        lambda *_a, **_k: _FixedDetector([_frontal_face()]),
    )

    class _FailingHealthSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            raise RuntimeError("PAD self-test kernel failure")

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    stage = LiveFaceStage.from_models_dir(
        str(tmp_path),
        live_fps=2.0,
        max_people=4,
        vram_ledger=ledger,
        pad_policy="required",
        pad_model_sha256=pad_sha,
        pad_session_factory=lambda _p: _FailingHealthSession(),
    )
    assert stage.available is True
    assert stage.pad_gate is None
    assert stage.pad_status == "unhealthy"
    assert stage.pad_unavailable_reason is not None


# ── 5. Deterministic synthetic ISO/IEC 30107-3 attack dataset validation ────


def test_synthetic_attack_dataset_validation_protocol():
    """Validate bona-fide RGB vs print, screen-replay, 3D-mask, and monochrome/IR fixtures."""

    def _make_dataset_frame(kind: str, idx: int) -> np.ndarray:
        """Create deterministic 480x640 frames with distinct chromatic signatures per PAI."""
        rng = np.random.default_rng(1000 + idx)
        if kind == "ir_monochrome":
            return _monochrome_ir_frame(seed=1000 + idx, jitter=1)
        # Base high-frequency textured BGR image (so align_face + sharpness quality gate passes)
        texture = rng.integers(-35, 36, size=(480, 640, 3), dtype=np.int16)
        if kind == "bona_fide_rgb":
            # Natural warm skin-tone RGB mean (R >> G > B)
            base = np.array([105, 145, 198], dtype=np.int16)
        elif kind == "print_attack":
            # Paper print signature (strong blue channel cast for deterministic mock discrimination)
            base = np.array([210, 110, 95], dtype=np.int16)
        elif kind == "screen_replay":
            # Screen replay signature (strong green channel cast)
            base = np.array([95, 215, 105], dtype=np.int16)
        elif kind == "mask_3d":
            # 3D rigid mask signature (low-red, balanced blue-green bias)
            base = np.array([190, 195, 75], dtype=np.int16)
        else:
            raise ValueError(kind)
        return np.clip(base + texture, 0, 255).astype(np.uint8)

    class _DeterministicAttackModelSession:
        """Deterministic CUDA ORT double matching MiniFASNet 3-class convention:
        index 1 = live face, index 0 = print/mask spoof, index 2 = screen replay spoof.
        Input tensor is NCHW float32 BGR in [0, 255] (upstream MiniFASNetV2 spec).
        """

        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, feeds):
            tensor = next(iter(feeds.values()))  # (1, 3, 80, 80) BGR [0..255]
            b_mean = float(np.mean(tensor[0, 0]))
            g_mean = float(np.mean(tensor[0, 1]))
            r_mean = float(np.mean(tensor[0, 2]))
            if r_mean > g_mean + 30.0 and r_mean > b_mean + 50.0:
                return [np.array([[-3.0, 5.5, -2.5]], dtype=np.float32)]  # live (index 1)
            if g_mean > r_mean + 50.0 and g_mean > b_mean + 50.0:
                return [np.array([[-1.0, -3.5, 5.0]], dtype=np.float32)]  # replay spoof (index 2)
            return [np.array([[5.2, -3.5, -1.0]], dtype=np.float32)]  # print / 3D mask spoof (index 0)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.on_face_gate_decision(20, True)
    pad = MiniFASNetPAD(session=_DeterministicAttackModelSession(), vram_ledger=ledger)
    assert pad.health_check() is True

    main_r = fakeredis.FakeRedis()
    transient_r = fakeredis.FakeRedis()
    trace = InferenceTrace(fakeredis.FakeRedis(), 20)
    clock = _Clock(500.0)
    stage = LiveFaceStage(
        detector=_FixedDetector([_frontal_face()]),
        transient=transient_r,
        vram_ledger=ledger,
        clock=clock,
        pad_gate=pad,
        pad_policy="required",
        pad_ir_policy="abstain_block",
    )
    stage.set_gate(20, _open_gate(), trace)

    dataset = (
        [("bona_fide_rgb", i) for i in range(4)]
        + [("print_attack", i) for i in range(3)]
        + [("screen_replay", i) for i in range(3)]
        + [("mask_3d", i) for i in range(2)]
        + [("ir_monochrome", i) for i in range(3)]
    )

    bona_fide_total = 0
    bona_fide_rejected = 0
    pai_counts: dict[str, list[int]] = {
        "print_attack": [0, 0],   # [accepted_as_live, total]
        "screen_replay": [0, 0],
        "mask_3d": [0, 0],
    }
    ir_blocked = 0
    ir_total = 0

    for idx, (category, sample_id) in enumerate(dataset):
        frame = _make_dataset_frame(category, idx)
        # Direct MiniFASNetPAD evaluation
        crop = frame[80:160, 240:320]
        res: PADResult = pad.check_liveness(20, crop, tenant_id=1)

        # End-to-end LiveFaceStage evaluation (fresh track_id per sample to bypass track rate limit)
        person = PersonBox(track_id=100 + idx, x1=200, y1=40, x2=360, y2=460, confidence=0.95)
        before_sent = stage.sent_crops
        clock.now += 1.0
        stage.process(20, trace, frame, [person])
        forwarded = stage.sent_crops > before_sent

        if category == "bona_fide_rgb":
            bona_fide_total += 1
            if not res.is_live or not forwarded:
                bona_fide_rejected += 1
            assert res.status == "live"
            assert forwarded is True
        elif category == "ir_monochrome":
            ir_total += 1
            assert res.is_ir_abstain is True
            assert res.is_live is False
            assert res.status == "ir_abstain"
            assert forwarded is False
            ir_blocked += 1
        else:
            pai_counts[category][1] += 1
            if res.is_live or forwarded:
                pai_counts[category][0] += 1
            assert res.is_live is False
            assert res.status == "spoof"
            assert forwarded is False

    bpcer = bona_fide_rejected / bona_fide_total
    apcer_by_pai = {k: acc / tot for k, (acc, tot) in pai_counts.items()}
    apcer = max(apcer_by_pai.values())
    acer = (apcer + bpcer) / 2.0

    assert bpcer == 0.0
    assert apcer == 0.0
    assert acer == 0.0
    assert ir_blocked == ir_total == 3
    assert stage.sent_crops == bona_fide_total == 4

    stage.publish_status(main_r)
    funnel = {k.decode(): int(v.decode()) for k, v in main_r.hgetall(live_funnel_key(20)).items()}
    assert funnel["pad_passed"] == 4
    assert funnel["skip_pad_spoof"] == 8  # 3 print + 3 replay + 2 mask
    assert funnel["skip_pad_ir_abstain"] == 3
    assert funnel["crops_sent"] == 4

    # Close gate and verify P2 scratch zeroization
    receipt = ledger.on_face_gate_decision(20, False)
    assert receipt is not None and receipt.verified_zero is True
    pad.close()
    assert len(read_trace(trace._redis, 20, after=None)) > 0
