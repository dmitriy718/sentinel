"""Real NVIDIA CUDA GPU tests for GPURoiTensorBus, ORT IOBinding & VoI Bandit ONNX (Blueprint E8)."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sys

import cv2
import numpy as np
import pytest

from sentinel.faces.engine import CUDA_PROVIDER, ARCFACE_112_TEMPLATE, umeyama_similarity
from sentinel.gpu_runtime import (
    ACTION_DETECT_POSE_BURST,
    CameraVoIInput,
    GPURoiTensorBus,
    VRAMLedger,
    VoiBanditSession,
    VoIScheduler,
)
from sentinel.inference.gpu import GPUUnavailableError, require_gpu
from sentinel.patterns.manifest import POSE_MODEL
from sentinel.patterns.pose import PoseEngine, PoseEngineError, crop_input, decode_simcc

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "pose"


def _require_or_skip(reason: str) -> None:
    if os.environ.get("SENTINEL_REQUIRE_REAL_MODEL") == "1":
        pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 but prerequisite unavailable: {reason}")
    pytest.skip(reason)


def _require_cuda_and_ort():
    try:
        gpu_info = require_gpu(0)
    except GPUUnavailableError as exc:
        _require_or_skip(f"CUDA GPU unavailable: {exc}")
        raise

    try:
        import onnxruntime as ort  # noqa: PLC0415
    except ImportError as exc:
        _require_or_skip(f"onnxruntime-gpu not installed: {exc}")
        raise

    providers = ort.get_available_providers()
    if CUDA_PROVIDER not in providers:
        _require_or_skip(f"{CUDA_PROVIDER} not available in onnxruntime ({providers})")
    return gpu_info, ort


def _resolve_rtmpose_onnx() -> tuple[Path, bool]:
    """Return ``(model_path, verify_manifest_hash)`` or skip/fail cleanly."""
    pose_dir = os.environ.get("SENTINEL_POSE_MODELS_DIR")
    candidates: list[tuple[Path, bool]] = []
    if pose_dir:
        candidates.append((Path(pose_dir) / POSE_MODEL.filename, True))
        candidates.append((Path(pose_dir) / "end2end.onnx", False))
    candidates.append(
        (
            Path(
                "/tmp/rtm/20230831/rtmpose_onnx/"
                "rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504/end2end.onnx"
            ),
            False,
        )
    )
    for path, should_verify in candidates:
        if path.is_file():
            return path, should_verify
    _require_or_skip(
        "RTMPose ONNX model not found in SENTINEL_POSE_MODELS_DIR"
    )
    raise AssertionError("unreachable")


@pytest.mark.real_model
def test_gpu_tensor_bus_grid_sample_and_ort_iobinding_golden_parity_on_cuda():
    gpu_info, _ort = _require_cuda_and_ort()
    model_path, verify_hash = _resolve_rtmpose_onnx()

    ledger = VRAMLedger(
        total_memory_mb=gpu_info.total_memory_mb,
        device_index=gpu_info.device_index,
        apply_hardware_caps=True,
    )
    bus = GPURoiTensorBus(device_index=gpu_info.device_index, vram_ledger=ledger)
    try:
        try:
            engine = PoseEngine(
                model_path,
                device_id=gpu_info.device_index,
                vram_ledger=ledger,
                verify=verify_hash,
            )
        except PoseEngineError as exc:
            _require_or_skip(f"CUDA PoseEngine could not start: {exc}")
            return

        assert engine.provider == CUDA_PROVIDER
        assert set(bus.streams.keys()) == {"P0", "P1", "P2", "P3"}

        golden = json.loads((FIXTURE_DIR / "golden.json").read_text(encoding="utf-8"))
        for cam_idx, (name, entry) in enumerate(golden["images"].items(), start=1):
            bgr = cv2.imread(str(FIXTURE_DIR / f"{name}.jpg"))
            assert bgr is not None
            boxes = entry["boxes"]

            # Reference CPU cv2.warpAffine + ORT run + numpy SimCC decode
            crops, centers, scales = [], [], []
            for box in boxes:
                inp, c, s = crop_input(bgr, box)
                crops.append(inp)
                centers.append(c)
                scales.append(s)
            sx_ref, sy_ref = engine.infer(np.stack(crops))
            kps_ref, scores_ref = decode_simcc(sx_ref, sy_ref, np.stack(centers), np.stack(scales))

            # Zero-copy GPU tensor bus: pinned upload -> CUDA grid_sample -> ORT IOBinding -> GPU SimCC decode
            kps_gpu, scores_gpu, elapsed_ms = bus.run_pose_iobinding(
                cam_idx,
                boxes,
                engine,
                frame_bgr=bgr,
            )
            assert elapsed_ms > 0.0
            assert kps_gpu.shape == kps_ref.shape
            assert scores_gpu.shape == scores_ref.shape

            for person_idx in range(len(boxes)):
                valid = (scores_ref[person_idx] >= 0.3) & (scores_gpu[person_idx] >= 0.3)
                assert int(np.sum(valid)) >= 12
                deltas = np.linalg.norm(
                    kps_gpu[person_idx][valid] - kps_ref[person_idx][valid], axis=-1
                )
                # 1 discrete SimCC argmax bin on a ~490 px scale box is 0.5 * (scale / 256) ≈ 0.96 px;
                # mean < 0.25 px proves >=80% of keypoints match to 0 bins (~3e-5 px), and max < 1.50 px
                # bounds tied-bin rounding to at most 1 SimCC bin (well inside Spec §H 2.0 px).
                assert float(np.mean(deltas)) < 0.25, (
                    f"{name} person {person_idx} mean SimCC keypoint delta {float(np.mean(deltas)):.4f} px >= 0.25 px"
                )
                assert float(np.max(deltas)) < 1.50, (
                    f"{name} person {person_idx} max SimCC keypoint delta {float(np.max(deltas)):.4f} px >= 1.50 px"
                )

            # Also verify PoseEngine.infer_gpu_tensor direct CUDA IOBinding path
            batch_cuda, _, _, valid_n = bus.warp_pose_rois(cam_idx, boxes)
            sx_cuda, sy_cuda = engine.infer_gpu_tensor(
                batch_cuda[:valid_n], producer_stream=bus.p1_stream
            )
            assert sx_cuda.is_cuda and sy_cuda.is_cuda
            assert tuple(sx_cuda.shape) == (len(boxes), 17, 384)
            assert tuple(sy_cuda.shape) == (len(boxes), 17, 512)

        # Verify P2 consent-gated CUDA ROI warps & hardware cudaMemsetAsync zeroization on gate close
        sample_bgr = cv2.imread(str(FIXTURE_DIR / "pose_a.jpg"))
        assert sample_bgr is not None
        with pytest.raises(PermissionError):
            bus.warp_face_p2_head_rois(77, [(20, 20, 180, 180)], frame_bgr=sample_bgr)

        bus.on_face_gate_decision(77, True)
        det_rois = bus.warp_face_p2_head_rois(77, [(20, 20, 180, 180)], frame_bgr=sample_bgr)
        assert det_rois.is_cuda and tuple(det_rois.shape) == (1, 3, 160, 160)
        assert float(det_rois.abs().sum().item()) > 0.0

        m_umeyama = umeyama_similarity(ARCFACE_112_TEMPLATE * 2.0 + 30.0, ARCFACE_112_TEMPLATE)
        aligned_rois = bus.warp_face_p2_aligned_112(77, [m_umeyama])
        assert aligned_rois.is_cuda and tuple(aligned_rois.shape) == (1, 3, 112, 112)
        assert float(aligned_rois.abs().sum().item()) > 0.0

        receipt = bus.on_face_gate_decision(77, False)
        assert receipt is not None
        assert receipt.verified_zero is True
        assert receipt.p2_face_kernels == 0
        assert float(bus._p2_det_buffers[77].abs().sum().item()) == 0.0
        assert float(bus._p2_align_buffers[77].abs().sum().item()) == 0.0

        # Confirm _reconcile() in run_all_pipelines.py has zero torch.cuda.empty_cache() calls
        runner_tree = ast.parse(
            (REPO_ROOT / "scripts" / "run_all_pipelines.py").read_text(encoding="utf-8")
        )
        reconcile_fn = next(
            n for n in ast.walk(runner_tree) if isinstance(n, ast.FunctionDef) and n.name == "_reconcile"
        )
        assert not any(
            isinstance(c, ast.Call)
            and isinstance(c.func, ast.Attribute)
            and c.func.attr == "empty_cache"
            for c in ast.walk(reconcile_fn)
        )
    finally:
        bus.shutdown()


@pytest.mark.real_model
def test_train_voi_bandit_router_cuda_export_and_ort_disable_cpu_fallback(tmp_path):
    gpu_info, _ort = _require_cuda_and_ort()

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    import train_voi_bandit_router as trainer  # noqa: PLC0415

    exit_code = trainer.main(
        [
            "--synthetic-bootstrap",
            "--samples",
            "512",
            "--epochs",
            "30",
            "--device",
            str(gpu_info.device_index),
            "--out",
            str(tmp_path),
        ]
    )
    assert exit_code == 0

    onnx_path = tmp_path / "voi_router_fp16.onnx"
    manifest_path = tmp_path / "voi_router_fp16.manifest.json"
    assert onnx_path.is_file() and manifest_path.is_file()
    assert onnx_path.stat().st_size < 1024 * 1024

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["precision"] == "fp16"
    assert manifest["opset_version"] == 18
    assert manifest["disable_cpu_ep_fallback_compatible"] is True

    ledger = VRAMLedger(total_memory_mb=gpu_info.total_memory_mb, device_index=gpu_info.device_index)
    # VoiBanditSession sets session.disable_cpu_ep_fallback="1" and asserts CUDAExecutionProvider primary
    bandit = VoiBanditSession(onnx_path, device_id=gpu_info.device_index, vram_ledger=ledger)
    assert bandit.provider == CUDA_PROVIDER

    sched = VoIScheduler(
        device_index=gpu_info.device_index,
        bandit_session=bandit,
        prefer_cuda=True,
    )
    cams = [
        CameraVoIInput(camera_id=1, kinematic_entropy=0.9, epistemic_sd=0.7, zone_risk=0.8, active_alert=True),
        *[
            CameraVoIInput(camera_id=cid, kinematic_entropy=0.15, epistemic_sd=0.05, zone_risk=0.2)
            for cid in range(2, 9)
        ],
    ]
    # Warm-up CUDA kernels, then measure steady-state Dual-Ascent + bandit scheduling
    sched.schedule(cams, budget_ms=16.0)
    plan = sched.schedule(cams, budget_ms=16.0)
    assert plan.bandit_active is True
    assert plan.device.startswith("cuda:")
    assert plan.actions[1] == ACTION_DETECT_POSE_BURST
