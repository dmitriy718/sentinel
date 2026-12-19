"""Unit, privacy, AST, control-theory, and API tests for sentinel.gpu_runtime (Blueprint E8)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import types

import cv2
import fakeredis
import numpy as np
import pytest
import torch

from sentinel.faces import engine as face_engine_mod
from sentinel.gpu_runtime import (
    ACTION_DETECT,
    ACTION_DETECT_POSE_BURST,
    ACTION_SKIP,
    LEDGER_REDIS_KEY,
    NVML_PID_REDIS_KEY,
    SLOT_FACE_ORT_P2,
    SLOT_PLUGIN_SANDBOX,
    SLOT_RISK_FORENSIC_ORT,
    SLOT_RTMPOSE_ORT,
    SLOT_YOLO_PYTORCH,
    TRAJECTORY_FIELDS,
    CameraVoIInput,
    GPUMetricsSnapshot,
    NVMLGovernor,
    VRAMAllocationError,
    VRAMLedger,
    VoIScheduler,
    decode_simcc_tensor,
    get_default_voi_scheduler,
    read_camera_epistemic_sd,
    reset_default_nvml_governor,
    reset_default_voi_scheduler,
    reset_default_vram_ledger,
    tap_yolo_neck,
    warp_pose_rois_tensor,
)
from sentinel.inference.trace import InferenceTrace, format_gpu_bus_trace, read_trace
from sentinel.patterns.catalog import BANNED_WORDS
from sentinel.patterns.pose import PoseEngine, crop_input, decode_simcc
from sentinel.plugins.base import PluginManifest, PluginType, VisionDetectorPlugin
from sentinel.plugins.registry import PluginRegistry, PluginSandboxError

REPO_ROOT = Path(__file__).resolve().parent.parent
POSE_FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "pose"


# ── 1. Deterministic 8 GB VRAMLedger & ORT/PyTorch Caps ───────────────────


def test_vram_ledger_deterministic_8gb_and_7707mb_partition_and_overallocation_rejection(
    monkeypatch, tmp_path
):
    ledger_8192 = VRAMLedger(total_memory_mb=8192, device_index=0)
    snap = ledger_8192.snapshot()
    assert snap["slots"][SLOT_YOLO_PYTORCH]["cap_mb"] == 2048
    assert snap["slots"][SLOT_RTMPOSE_ORT]["cap_mb"] == 448
    assert snap["slots"][SLOT_FACE_ORT_P2]["cap_mb"] == 384
    assert snap["slots"][SLOT_RISK_FORENSIC_ORT]["cap_mb"] == 768
    assert snap["slots"][SLOT_PLUGIN_SANDBOX]["cap_mb"] == 384
    assert snap["guard_headroom_mb"] == 3776
    assert snap["guard_headroom_mb"] >= 2400

    # Physical RTX 5060 reporting 7,707 MB usable VRAM preserves >= 2,400 MB guard headroom
    ledger_7707 = VRAMLedger(total_memory_mb=7707, device_index=0)
    assert ledger_7707.guard_headroom_mb == 3291
    assert ledger_7707.guard_headroom_mb >= 2400
    assert ledger_7707.slot_cap_mb(SLOT_YOLO_PYTORCH) == 2048

    # PyTorch per-process memory fraction hook
    seen_frac: dict[str, float | int] = {}
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        torch.cuda,
        "set_per_process_memory_fraction",
        lambda frac, dev=0: seen_frac.update(frac=frac, dev=dev),
    )
    applied = ledger_8192.apply_pytorch_memory_cap()
    assert applied == pytest.approx(2048.0 / 8192.0, rel=1e-5)
    assert seen_frac["frac"] == pytest.approx(2048.0 / 8192.0, rel=1e-5)
    assert seen_frac["dev"] == 0

    # ORT CUDAExecutionProvider options wired into PoseEngine and FaceDetector/FaceEmbedder
    pose_opts = ledger_8192.ort_provider_options(SLOT_RTMPOSE_ORT)
    assert pose_opts == {
        "device_id": "0",
        "gpu_mem_limit": str(448 * 1024 * 1024),
        "arena_extend_strategy": "kSameAsRequested",
    }
    dummy_pose = tmp_path / "pose.onnx"
    dummy_pose.write_bytes(b"onnx")

    class _FakePoseSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [types.SimpleNamespace(name="input")]

        def get_outputs(self):
            return [types.SimpleNamespace(name="sx"), types.SimpleNamespace(name="sy")]

        def run(self, _names, feed):
            b = feed["input"].shape[0]
            return [
                np.zeros((b, 17, 384), dtype=np.float32),
                np.zeros((b, 17, 512), dtype=np.float32),
            ]

    pe = PoseEngine(
        dummy_pose,
        vram_ledger=ledger_8192,
        session_factory=lambda _p: _FakePoseSession(),
        verify=False,
    )
    assert pe.provider_options == pose_opts

    face_opts = face_engine_mod.face_ort_provider_options(
        device_id=0, gpu_mem_limit_mb=384, vram_ledger=ledger_8192
    )
    assert face_opts == {
        "device_id": "0",
        "gpu_mem_limit": str(384 * 1024 * 1024),
        "arena_extend_strategy": "kSameAsRequested",
    }

    # Over-allocation rejection leaves state completely unchanged
    ledger_8192.reserve(SLOT_RTMPOSE_ORT, "rtmpose_main", 400)
    assert ledger_8192.slot(SLOT_RTMPOSE_ORT).allocated_mb == 400
    with pytest.raises(VRAMAllocationError, match="exhausted"):
        ledger_8192.reserve(SLOT_RTMPOSE_ORT, "rtmpose_extra", 200)
    assert ledger_8192.slot(SLOT_RTMPOSE_ORT).allocated_mb == 400

    with pytest.raises(VRAMAllocationError, match="exceeds cap"):
        ledger_8192.ort_provider_options(SLOT_FACE_ORT_P2, limit_mb=512)

    # Redis publishing with EX=15
    r = fakeredis.FakeRedis()
    ledger_8192.publish(r)
    assert 0 < r.ttl(LEDGER_REDIS_KEY) <= 15
    stored = json.loads(r.get(LEDGER_REDIS_KEY))
    assert stored["total_memory_mb"] == 8192


# ── 2. Hardware P2 Biometric Buffer Zeroization on Face-Gate Close ────────


def test_p2_biometric_scratch_zeroization_and_kernel_blocking_on_gate_close():
    ledger = VRAMLedger(total_memory_mb=8192)
    yunet_scratch = torch.full((4, 3, 160, 160), 187.5, dtype=torch.float32)
    sface_scratch = np.full((4, 3, 112, 112), 215, dtype=np.uint8)
    raw_bytes = bytearray(b"\xfe" * 256)

    ledger.register_p2_buffer(4, "p2_yunet_160", yunet_scratch)
    ledger.register_p2_buffer(4, "p2_sface_112", sface_scratch)
    ledger.register_p2_buffer(4, "p2_raw", raw_bytes)

    # Fail-closed before gate opens
    assert not ledger.is_p2_gate_open(4)
    with pytest.raises(PermissionError, match="compliance gate is closed"):
        ledger.record_p2_kernel(4)
    assert ledger.p2_face_kernels_for(4) == 0

    # Open gate and record active P2 kernels
    assert ledger.on_face_gate_decision(4, True) is None
    assert ledger.is_p2_gate_open(4)
    assert ledger.record_p2_kernel(4, count=3) == 3
    assert ledger.total_p2_face_kernels() == 3

    class _FakeP2Stream:
        def __init__(self) -> None:
            self.synced = False

        def synchronize(self) -> None:
            self.synced = True

    p2_stream = _FakeP2Stream()

    # Transition gate -> closed: every single byte must be wiped & stream synced!
    receipt = ledger.on_face_gate_decision(4, False, p2_stream=p2_stream)
    assert receipt is not None
    assert p2_stream.synced is True
    assert receipt.stream_synced is True
    assert receipt.verified_zero is True
    assert receipt.p2_face_kernels == 0
    assert receipt.buffers_zeroed == 3
    assert receipt.bytes_zeroed == (
        yunet_scratch.numel() * 4 + sface_scratch.nbytes + len(raw_bytes)
    )
    assert len(receipt.receipt_hash) == 64

    assert float(yunet_scratch.abs().sum().item()) == 0.0
    assert not bool(np.any(sface_scratch))
    assert raw_bytes == bytearray(256)
    assert ledger.p2_face_kernels_for(4) == 0
    assert ledger.total_p2_face_kernels() == 0

    # Subsequent P2 kernel launch is blocked again
    with pytest.raises(PermissionError):
        ledger.record_p2_kernel(4)


# ── 3. Plugin Sandbox Validation, AST Ban & SLA Circuit-Breaker ───────────


def test_plugin_sandbox_cuda_pinning_vram_cap_faces_ast_ban_and_sla_circuit_breaker(tmp_path):
    now = [10.0]
    ledger = VRAMLedger(total_memory_mb=8192)
    registry = PluginRegistry(
        vram_ledger=ledger,
        strict_gpu_manifest=True,
        max_sla_breaches=2,
        clock=lambda: now[0],
    )
    # Built-in PPE plugin occupies 128 MB of the 1,024 MB sandbox
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == 128

    # Strict mode rejects missing vram_mb / latency_sla_ms / CUDA EP fields
    with pytest.raises(PluginSandboxError, match="missing required GPU manifest"):
        registry.register_manifest(
            PluginManifest(
                plugin_id="missing-gpu-fields",
                name="Incomplete Plugin",
                version="1.0.0",
                plugin_type=PluginType.VISION_DETECTOR,
                runtime_config={},
            )
        )

    # Rejects CPUExecutionProvider or require_cuda_ep=False
    for bad_cfg in (
        {"vram_mb": 128, "latency_sla_ms": 10.0, "require_cuda_ep": False},
        {
            "vram_mb": 128,
            "latency_sla_ms": 10.0,
            "require_cuda_ep": True,
            "execution_provider": "CPUExecutionProvider",
        },
        {
            "vram_mb": 128,
            "latency_sla_ms": 10.0,
            "providers": ["CPUExecutionProvider", "CUDAExecutionProvider"],
        },
    ):
        with pytest.raises(PluginSandboxError):
            registry.register_manifest(
                PluginManifest(
                    plugin_id="cpu-fallback-plugin",
                    name="CPU Plugin",
                    version="1.0.0",
                    plugin_type=PluginType.VISION_DETECTOR,
                    runtime_config=bad_cfg,
                )
            )

    # Rejects AST imports of sentinel.faces (inline source & .py entrypoint)
    bad_file = tmp_path / "sneaky_face_plugin.py"
    bad_file.write_text(
        "from sentinel.faces import engine\n"
        "def run(frame):\n"
        "    return []\n",
        encoding="utf-8",
    )
    for idx, (ep, src) in enumerate(
        [
            (str(bad_file), None),
            ("", "import sentinel.faces.live as fl\n"),
            ("", "from sentinel import faces\n"),
            ("", "mod = __import__('sentinel.faces.engine')\n"),
        ]
    ):
        cfg = {
            "vram_mb": 64,
            "latency_sla_ms": 10.0,
            "require_cuda_ep": True,
            "execution_provider": "CUDAExecutionProvider",
        }
        if src is not None:
            cfg["source_code"] = src
        with pytest.raises(PluginSandboxError, match="biometric isolation"):
            registry.register_manifest(
                PluginManifest(
                    plugin_id=f"face-spy-{idx}",
                    name="Biometric Violator",
                    version="1.0.0",
                    plugin_type=PluginType.VISION_DETECTOR,
                    entrypoint=ep,
                    runtime_config=cfg,
                )
            )

    # Rejects plugin exceeding remaining 1,024 - 128 = 896 MB sandbox budget
    with pytest.raises(PluginSandboxError, match="plugin_sandbox"):
        registry.register_manifest(
            PluginManifest(
                plugin_id="oversized-vram-plugin",
                name="Huge Model",
                version="1.0.0",
                plugin_type=PluginType.VISION_DETECTOR,
                runtime_config={
                    "vram_mb": 950,
                    "latency_sla_ms": 12.0,
                    "require_cuda_ep": True,
                },
            )
        )

    # Runtime SLA latency circuit breaker trips after 2 consecutive breaches (> 8.0 ms)
    class _SlowPlugin(VisionDetectorPlugin):
        def __init__(self, manifest: PluginManifest) -> None:
            super().__init__(manifest)
            self.step_ms = 12.0
            self.runtime_vram_mb = 64

        def detect(self, frame, confidence_threshold: float = 0.4):
            now[0] += self.step_ms / 1000.0
            return [{"bbox": [0, 0, 10, 10], "class_name": "forklift", "confidence": 0.9}]

    slow_manifest = PluginManifest(
        plugin_id="forklift-sla-test",
        name="Forklift Detector",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        runtime_config={
            "vram_mb": 256,
            "latency_sla_ms": 8.0,
            "require_cuda_ep": True,
            "execution_provider": "CUDAExecutionProvider",
        },
    )
    slow_inst = _SlowPlugin(slow_manifest)
    registry.register_manifest(slow_manifest, plugin_instance=slow_inst)
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == 128 + 256

    frame = np.zeros((120, 160, 3), dtype=np.uint8)
    assert len(registry.execute_detector("forklift-sla-test", frame)) == 1
    assert registry.get_plugin_health("forklift-sla-test")["breaker_state"] == "closed"
    assert len(registry.execute_detector("forklift-sla-test", frame)) == 1
    health = registry.get_plugin_health("forklift-sla-test")
    assert health["breaker_state"] == "open"
    assert "latency_sla_exceeded" in (health["trip_reason"] or "")

    # Once open, plugin is quarantined and skipped immediately
    assert registry.execute_detector("forklift-sla-test", frame) == []
    assert registry.get_plugin_health("forklift-sla-test")["skipped_open"] == 1

    # Reset breaker and verify runtime VRAM breach trips immediately
    registry.reset_circuit_breaker("forklift-sla-test")
    slow_inst.step_ms = 2.0
    slow_inst.runtime_vram_mb = 300  # > 256 MB cap
    assert registry.execute_detector("forklift-sla-test", frame) == []
    assert "vram_cap_exceeded" in (
        registry.get_plugin_health("forklift-sla-test")["trip_reason"] or ""
    )

    assert registry.unregister_plugin("forklift-sla-test") is True
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == 128


# ── 4. Dual-Ascent Lagrangian VoI Convergence & Decoupled Epistemic SD ────


def test_dual_ascent_lagrangian_voi_convergence_under_12_camera_burst_and_decoupled_epistemic_sd():
    r = fakeredis.FakeRedis()
    r.set("sentinel:risk:camera:1", json.dumps({"epistemic_sd": 0.72}))
    r.set("sentinel:risk:camera:2", b"0.41")

    stage_stub = types.SimpleNamespace(camera_epistemic_sd={3: 0.64})
    assert read_camera_epistemic_sd(1, transient_redis=r) == pytest.approx(0.72)
    assert read_camera_epistemic_sd(2, transient_redis=r) == pytest.approx(0.41)
    assert read_camera_epistemic_sd(3, transient_redis=r, pattern_stage=stage_stub) == pytest.approx(0.64)
    assert read_camera_epistemic_sd(99, transient_redis=r) == 0.0

    sched = VoIScheduler(prefer_cuda=False, eta_lambda=0.05)
    # 12-camera simultaneous burst: unconstrained cost = 12 * 4.0 = 48.0 ms >> budget = 18.0 ms
    burst_cameras = [
        CameraVoIInput(
            camera_id=cid,
            kinematic_entropy=0.30 + 0.05 * cid,
            epistemic_sd=0.10 + 0.04 * cid,
            zone_risk=0.20 + 0.05 * (cid % 4),
            active_alert=(cid == 12),
            stage="welfare" if cid == 11 else None,
            idle_seconds=0.05,
        )
        for cid in range(1, 13)
    ]

    lambdas = []
    last_res = None
    for _ in range(40):
        last_res = sched.schedule(burst_cameras, budget_ms=18.0, max_budget_ms=28.0)
        lambdas.append(last_res.lambda_shadow_price)

    assert last_res is not None
    assert last_res.lambda_shadow_price > 0.4
    # Dual variable settles smoothly within a tight band (converged equilibrium)
    assert max(lambdas[-6:]) - min(lambdas[-6:]) < 0.6
    # Total scheduled GPU ms respects the 18.0 ms budget (+ at most 1 discrete action step 4.0 ms)
    assert last_res.total_cost_ms <= 22.0
    # Pinned active-alert (cam 12) and welfare stage (cam 11) MUST get full detect+pose burst (action 2)
    assert last_res.actions[12] == ACTION_DETECT_POSE_BURST
    assert last_res.actions[11] == ACTION_DETECT_POSE_BURST
    assert set(last_res.pinned_cameras) == {11, 12}
    # Lower-priority cameras shed to detect (1) or skip (0)
    assert any(act in (ACTION_SKIP, ACTION_DETECT) for cid, act in last_res.actions.items() if cid < 11)
    assert last_res.solve_ms < 5.0


# ── 5. NVML 1 Hz PID Thermal Shedding at 86 °C & 93 °C Cutoff ─────────────


def test_nvml_pid_governor_86c_thermal_shedding_keeps_active_alert_at_30fps():
    clock = [1000.0]
    gov = NVMLGovernor(clock=lambda: clock[0])

    # Nominal below setpoint (74 C)
    nominal = gov.step(74.0, power_w=55.0)
    assert nominal.tier == "nominal"
    assert nominal.budget_ms == pytest.approx(28.0)
    assert nominal.emergency_cutoff is False

    # Sustained 86 C (> 82 C setpoint) for 6 seconds at 1 Hz
    hot_state = nominal
    for _ in range(6):
        clock[0] += 1.0
        hot_state = gov.step(86.0, power_w=92.0)
    assert hot_state.tier == "thermal_shed"
    assert hot_state.emergency_floor_ms <= hot_state.budget_ms < 15.0
    assert hot_state.encode_fps_scale == pytest.approx(0.40)
    assert hot_state.emergency_cutoff is False

    # Publish to Redis with EX=5
    r = fakeredis.FakeRedis()
    gov.publish(r, hot_state)
    assert 0 < r.ttl(NVML_PID_REDIS_KEY) <= 5

    # Run 10 seconds of 30 Hz closed-loop scheduling (300 ticks):
    # Camera 1 has an active alert; Cameras 2..6 are quiet idle cameras.
    sched = VoIScheduler(prefer_cuda=False)
    inferred_frames = {cid: 0 for cid in range(1, 7)}
    for _ in range(300):
        cams = [
            CameraVoIInput(camera_id=1, kinematic_entropy=0.85, zone_risk=0.8, active_alert=True),
            *[
                CameraVoIInput(camera_id=cid, kinematic_entropy=0.05, zone_risk=0.1, active_alert=False)
                for cid in range(2, 7)
            ],
        ]
        plan = sched.schedule(
            cams,
            budget_ms=hot_state.budget_ms,
            max_budget_ms=hot_state.max_budget_ms,
            emergency_cutoff=hot_state.emergency_cutoff,
            tick_dt_s=1.0 / 30.0,
        )
        for cid, act in plan.actions.items():
            if act != ACTION_SKIP:
                inferred_frames[cid] += 1

    alert_fps = inferred_frames[1] / 10.0
    idle_fps = [inferred_frames[cid] / 10.0 for cid in range(2, 7)]
    assert alert_fps == pytest.approx(30.0)
    for fps in idle_fps:
        assert 2.0 <= fps <= 5.0

    # Cool down to 72 C: anti-windup unwinds integral back to full budget
    for _ in range(10):
        clock[0] += 1.0
        cooled = gov.step(72.0, power_w=45.0)
    assert cooled.budget_ms == pytest.approx(28.0)
    assert cooled.tier == "nominal"

    # Hardware emergency cutoff (> 93 C) pauses everything including pinned alerts
    clock[0] += 1.0
    cutoff = gov.step(94.5, power_w=115.0)
    assert cutoff.emergency_cutoff is True
    assert cutoff.budget_ms == 0.0
    cutoff_plan = sched.schedule(
        [CameraVoIInput(camera_id=1, kinematic_entropy=1.0, active_alert=True)],
        budget_ms=cutoff.budget_ms,
        emergency_cutoff=cutoff.emergency_cutoff,
    )
    assert cutoff_plan.actions[1] == ACTION_SKIP

    # Headless None sensor fallback
    headless_gov = NVMLGovernor(
        probe_fn=lambda _idx: GPUMetricsSnapshot(None, None, None, None, "unavailable")
    )
    none_state = headless_gov.step()
    assert none_state.temp_c is None
    assert none_state.budget_ms == pytest.approx(28.0)


# ── 6. Grid-Sample Golden Math Parity, YOLO Neck Tap & ONNX Serializer ────


def test_pose_grid_sample_tensor_math_matches_cv2_warp_affine_golden_and_yolo_neck_tap():
    golden = json.loads((POSE_FIXTURE_DIR / "golden.json").read_text(encoding="utf-8"))
    npz = np.load(POSE_FIXTURE_DIR / "golden_simcc.npz")

    for name, entry in golden["images"].items():
        bgr = cv2.imread(str(POSE_FIXTURE_DIR / f"{name}.jpg"))
        assert bgr is not None
        rgb_chw = torch.from_numpy(bgr).permute(2, 0, 1)[[2, 1, 0]].contiguous()
        warped_batch, centers, scales, valid_n = warp_pose_rois_tensor(rgb_chw, entry["boxes"])
        assert valid_n == len(entry["boxes"])
        for idx, box in enumerate(entry["boxes"]):
            cpu_crop, c_ref, s_ref = crop_input(bgr, box)
            gpu_crop = warped_batch[idx].permute(1, 2, 0).numpy()
            assert np.allclose(centers[idx], c_ref, atol=1e-5)
            assert np.allclose(scales[idx], s_ref, atol=1e-5)
            # Sub-LSB float32 vs uint8 bilinear quantization agreement (< 0.006 mean, < 0.025 max)
            assert float(np.mean(np.abs(gpu_crop - cpu_crop))) < 0.006
            assert float(np.max(np.abs(gpu_crop - cpu_crop))) < 0.025

            sx = torch.from_numpy(npz[f"{name}_{idx}_x"])
            sy = torch.from_numpy(npz[f"{name}_{idx}_y"])
            kps_cpu, sc_cpu = decode_simcc(sx.numpy(), sy.numpy(), c_ref[None, :], s_ref[None, :])
            kps_gpu, sc_gpu = decode_simcc_tensor(sx, sy, c_ref[None, :], s_ref[None, :])
            assert float(np.max(np.abs(kps_gpu - kps_cpu))) < 1e-3
            assert float(np.max(np.abs(sc_gpu - sc_cpu))) < 1e-5

    # Zero-copy tap_yolo_neck forward hook verification
    layers = torch.nn.ModuleList([torch.nn.Identity() for _ in range(20)])
    fake_yolo = types.SimpleNamespace(model=types.SimpleNamespace(model=layers))
    x = torch.randn(1, 64, 20, 20)
    with tap_yolo_neck(fake_yolo, layer_ids=(15, 18)) as tap:
        out15 = layers[15](x)
        out18 = layers[18](x)
        assert set(tap.features) == {15, 18}
        assert tap.features[15].data_ptr() == out15.data_ptr()
        assert tap.features[18].data_ptr() == out18.data_ptr()
    assert tap.features == {}

    # Verify static opset-18 FP16 ONNX serializer & biometric key rejection
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import train_voi_bandit_router as trainer  # noqa: PLC0415

    rows = trainer.generate_synthetic_trajectories(count=64)
    x_mat, a_vec, r_vec = trainer.validate_and_parse_trajectories(rows)
    assert x_mat.shape == (64, 4) and a_vec.shape == (64,) and r_vec.shape == (64,)

    with pytest.raises(ValueError, match="disallowed/biometric keys"):
        trainer.validate_and_parse_trajectories([{**rows[0], "face_embedding": [0.1, 0.2]}])

    onnx_bytes = trainer.serialize_static_fp16_mlp_onnx(
        np.ones((4, 32), dtype=np.float16) * 0.05,
        np.zeros((32,), dtype=np.float16),
        np.ones((32, 3), dtype=np.float16) * 0.1,
        np.array([0.0, 0.1, 0.2], dtype=np.float16),
    )
    assert 100 < len(onnx_bytes) < 4096  # << 1 MB


# ── 7. Trace Copy Lint & AST Verification of Zero empty_cache() Stall ─────


def test_gpu_bus_trace_copy_has_zero_banned_words_and_reconcile_has_zero_empty_cache_ast():
    r = fakeredis.FakeRedis()
    trace = InferenceTrace(r, camera_id=5)
    msg = trace.gpu_bus(
        voi_lambda=0.42,
        bucket=4,
        vram_allocated_mb=3140,
        vram_total_mb=8192,
        p2_face_kernels=0,
        p2_gate_open=False,
        pose_iobind_ms=1.8,
    )
    assert msg == format_gpu_bus_trace(
        voi_lambda=0.42,
        bucket=4,
        vram_allocated_mb=3140,
        vram_total_mb=8192,
        p2_face_kernels=0,
        p2_gate_open=False,
        pose_iobind_ms=1.8,
    )
    assert "p2_face_kernels=0" in msg
    assert "VoI lambda=0.42" in msg
    lowered = msg.lower()
    for word in BANNED_WORDS:
        assert word not in lowered

    entries = read_trace(r, 5, after=None)
    assert len(entries) == 1
    assert entries[0]["stage"] == "system"

    # AST check: scripts/run_all_pipelines.py _reconcile() must NEVER call torch.cuda.empty_cache()
    pipeline_runner_src = (REPO_ROOT / "scripts" / "run_all_pipelines.py").read_text(encoding="utf-8")
    tree = ast.parse(pipeline_runner_src, filename="run_all_pipelines.py")
    reconcile_nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_reconcile"
    ]
    assert len(reconcile_nodes) == 1
    empty_cache_calls = [
        call
        for call in ast.walk(reconcile_nodes[0])
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "empty_cache"
    ]
    assert empty_cache_calls == [], "_reconcile() must not invoke torch.cuda.empty_cache()"


# ── 8. /api/system/gpu/* FastAPI Telemetry & Owner Export Gate ────────────


@pytest.mark.asyncio
async def test_gpu_runtime_api_endpoints_and_owner_gate(platform_admin_clients, monkeypatch):
    from sentinel.api import gpu_runtime as gpu_api

    plat_client, owner_client, viewer = platform_admin_clients

    async def _no_redis(_key: str):
        return None

    monkeypatch.setattr(gpu_api, "_read_redis_json", _no_redis)

    ledger = VRAMLedger(total_memory_mb=8192)
    ledger.reserve(SLOT_YOLO_PYTORCH, "yolo", 2048)
    reset_default_vram_ledger(ledger)

    sched = VoIScheduler(prefer_cuda=False)
    sched.schedule([CameraVoIInput(camera_id=1, kinematic_entropy=0.8, active_alert=True)], budget_ms=20.0)
    sched.record_trajectory(
        kinematic_entropy=0.8,
        epistemic_sd=0.25,
        zone_risk=0.5,
        nvml_headroom=0.9,
        action_a=2,
        gpu_ms=3.7,
        alert_info_gain=1.0,
    )
    reset_default_voi_scheduler(sched)

    gov = NVMLGovernor()
    gov.step(76.5, power_w=64.0)
    reset_default_nvml_governor(gov)

    try:
        res_ledger = await owner_client.get("/api/system/gpu/ledger")
        assert res_ledger.status_code == 200
        body_ledger = res_ledger.json()
        assert body_ledger["total_memory_mb"] == 8192
        assert body_ledger["p2_face_kernels_total"] == 0

        res_voi = await owner_client.get("/api/system/gpu/voi-schedule")
        assert res_voi.status_code == 200
        assert res_voi.json()["actions"]["1"] == ACTION_DETECT_POSE_BURST

        # Host-level NVML endpoint is restricted to platform administrators
        assert (await owner_client.get("/api/system/gpu/nvml")).status_code == 403
        assert (await viewer.get("/api/system/gpu/nvml")).status_code == 403
        res_nvml = await plat_client.get("/api/system/gpu/nvml")
        assert res_nvml.status_code == 200
        assert res_nvml.json()["temp_c"] == pytest.approx(76.5)

        res_export = await owner_client.get("/api/system/gpu/export-voi-trajectories")
        assert res_export.status_code == 200
        exp = res_export.json()
        assert exp["biometric_fields_present"] is False
        assert exp["fields"] == list(TRAJECTORY_FIELDS)
        assert exp["count"] == 1
        assert set(exp["trajectories"][0].keys()) == set(TRAJECTORY_FIELDS)

        # Viewer role can read non-sensitive operational status, but cannot export training tuples
        viewer_export = await viewer.get("/api/system/gpu/export-voi-trajectories")
        assert viewer_export.status_code == 403
    finally:
        reset_default_vram_ledger(None)
        reset_default_voi_scheduler(None)
        reset_default_nvml_governor(None)
        get_default_voi_scheduler().reset()
