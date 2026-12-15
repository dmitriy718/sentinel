"""Real-GPU ORT-CUDA tests for E4 GOP 8x8 DCT Forensics & Lossless Multi-Clip Burst Recording."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from scripts.train_gop_forensics import (
    build_synthetic_gop_dataset,
    compute_roc_auc,
    export_fp16_onnx_opset18,
    train_and_export_gop_forensics,
)
from sentinel.inference.gpu import GPUUnavailableError, require_gpu
from sentinel.inference.recorder import ClipRecorder
from sentinel.provenance.gop_forensics_cuda import (
    FEATURE_DIM,
    MODEL_FILENAME,
    GOPForensicsCUDA,
    GOPForensicsError,
    GOPForensicsResidualMLP,
    build_orthonormal_dct8_matrix,
)
from sentinel.provenance.gop_ring import verify_gop_sei_chain
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.security.sei_watermark import SEIWatermarker


def _require_or_skip_cuda_ort() -> None:
    require = os.environ.get("SENTINEL_REQUIRE_REAL_MODEL") == "1"
    try:
        require_gpu(0)
    except GPUUnavailableError as exc:
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 but CUDA GPU is unavailable: {exc}")
        pytest.skip(f"CUDA GPU unavailable on this host: {exc}")

    try:
        import onnxruntime as ort  # noqa: PLC0415
    except ImportError as exc:
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 but onnxruntime-gpu is not installed: {exc}")
        pytest.skip(f"onnxruntime-gpu not installed: {exc}")

    providers = ort.get_available_providers()
    if "CUDAExecutionProvider" not in providers:
        msg = f"ORT CUDAExecutionProvider unavailable (found {providers!r})"
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1: {msg}")
        pytest.skip(msg)


def test_dct8_orthonormality_and_cpu_provider_rejection(tmp_path):
    c8 = build_orthonormal_dct8_matrix(torch.device("cpu"), torch.float64)
    ident = c8 @ c8.T
    assert torch.allclose(ident, torch.eye(8, dtype=torch.float64), atol=1e-12)

    mlp = GOPForensicsResidualMLP(FEATURE_DIM, 64)
    onnx_path = tmp_path / MODEL_FILENAME
    export_fp16_onnx_opset18(mlp, onnx_path)

    class _CpuOnlySession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="features")]

        def get_outputs(self):
            return [SimpleNamespace(name="splice_prob")]

    with pytest.raises(GOPForensicsError, match="CUDAExecutionProvider"):
        GOPForensicsCUDA(
            onnx_path,
            verify_manifest=True,
            session_factory=lambda _p: _CpuOnlySession(),
        )


@pytest.mark.real_model
def test_gop_forensics_ort_cuda_vram_latency_auc_and_concurrent_recorder(tmp_path):
    _require_or_skip_cuda_ort()

    torch.cuda.synchronize(0)
    vram_before = torch.cuda.memory_allocated(0)

    # 1. Train 96-dim -> FP16 Residual MLP on cuda:0 and export opset-18 ONNX + SHA-256 manifest
    out_dir = tmp_path / "gop_forensics_model"
    manifest = train_and_export_gop_forensics(
        out_dir,
        synthetic_bootstrap=True,
        device_id=0,
        num_samples=960,
        epochs=140,
        min_roc_auc=0.97,
    )
    assert manifest["provider"] == "CUDAExecutionProvider"
    assert manifest["val_roc_auc"] >= 0.97

    onnx_path = out_dir / MODEL_FILENAME
    p3_stream = torch.cuda.Stream(device=0)
    engine = GOPForensicsCUDA(
        onnx_path,
        device_id=0,
        gpu_mem_limit_mb=25,
        cuda_stream=p3_stream,
        verify_manifest=True,
    )
    assert engine.provider == "CUDAExecutionProvider"

    # 2. Verify PyTorch + engine resident VRAM delta <= 28 MB
    torch.cuda.synchronize(0)
    vram_delta_mb = (torch.cuda.memory_allocated(0) - vram_before) / (1024.0 * 1024.0)
    assert vram_delta_mb <= 28.0, f"VRAM delta {vram_delta_mb:.2f} MB exceeded 28 MB cap"

    # 3. Verify separation (ROC-AUC >= 0.97) on fresh held-out single vs double-quantized/spliced GOPs
    x_eval, y_eval = build_synthetic_gop_dataset(
        torch.device("cuda:0"),
        num_samples=320,
        seed=987654,
        include_ffmpeg_pairs=True,
    )
    eval_scores = engine.score_feature_batch(x_eval.to(dtype=torch.float16))
    eval_auc = compute_roc_auc(y_eval.cpu().numpy(), eval_scores)
    assert eval_auc >= 0.97, f"Held-out ORT-CUDA ROC-AUC {eval_auc:.4f} < 0.97"

    # 4a. Benchmark ORT-CUDA IOBinding head latency (< 0.25 ms median per GOP)
    feat_one = x_eval[:1].to(dtype=torch.float16).contiguous()
    for _ in range(12):
        engine.score_feature_batch(feat_one)
    torch.cuda.synchronize(0)
    head_latencies_ms: list[float] = []
    for _ in range(64):
        t0 = time.perf_counter()
        _ = engine.score_feature_batch(feat_one)
        torch.cuda.synchronize(0)
        head_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    head_median_ms = float(np.median(head_latencies_ms))
    assert head_median_ms < 0.25, f"Median ORT-CUDA GOP head latency {head_median_ms:.3f} ms >= 0.25 ms"

    # 4b. Benchmark full end-to-end Python+ATen 8x8 DCT + Benford + dHash64 + ORT-CUDA IOBinding per GOP
    gop_frame_gpu = torch.randint(
        0, 256, (128, 128, 3), device="cuda:0", dtype=torch.uint8
    )
    for _ in range(12):
        engine.analyze_gop(gop_frame_gpu, qp_hint=24.0, prev_qp_hint=24.0)
    torch.cuda.synchronize(0)

    latencies_ms: list[float] = []
    for step in range(64):
        t0 = time.perf_counter()
        verdict = engine.analyze_gop(
            gop_frame_gpu,
            qp_hint=24.0,
            prev_qp_hint=24.0,
            pts_s=float(step + 1),
            prev_pts_s=float(step),
            monotonic_pts_ns=(step + 1) * 1_000_000_000,
            prev_monotonic_pts_ns=step * 1_000_000_000,
        )
        torch.cuda.synchronize(0)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        assert 0.0 <= verdict.splice_probability <= 1.0

    median_ms = float(np.median(latencies_ms))
    assert median_ms < 5.0, f"Median end-to-end GOP forensic latency {median_ms:.3f} ms >= 5.0 ms"

    # 5. Concurrent overlapping ClipRecorder burst triggers on real FFmpeg H.264 Annex-B GOPs
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    raw_h264 = tmp_path / "burst_src.h264"
    subprocess.run(
        [
            ffmpeg, "-nostdin", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10",
            "-c:v", "libx264", "-g", "10", "-keyint_min", "10", "-sc_threshold", "0",
            "-pix_fmt", "yuv420p", "-f", "h264", str(raw_h264),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    rot = HardwareRootOfTrust(key_dir=tmp_path / "cuda_rot")
    wm = SEIWatermarker(rot=rot)
    done_lock = threading.Lock()
    done_paths: list[str] = []

    def _on_clip_done(_eids, cpath, _tpath, _dur, sz, err):
        assert err is None and sz > 0
        with done_lock:
            done_paths.append(cpath)

    recorder = ClipRecorder(
        str(tmp_path / "burst_clips"),
        tenant_id=1,
        camera_id=8,
        pre_roll_seconds=5.0,
        post_roll_seconds=0.0,
        fps=10,
        completion_callback=_on_clip_done,
        watermarker=wm,
    )
    recorder.feed_annexb_packet(raw_h264.read_bytes(), pts_s=1.0, dhash64=verdict.dhash64)
    recorder.gop_ring.flush_open_gop()

    thumb_frame = np.zeros((64, 64, 3), dtype=np.uint8)
    triggered: list[str] = []
    for burst_idx in range(6):
        c_path, _ = recorder.trigger_recording(
            thumb_frame, f"burst-{burst_idx}", coalesce_active=False
        )
        assert c_path is not None
        triggered.append(c_path)

    recorder.shutdown(wait=True)
    assert recorder.clips_dropped_busy == 0
    assert len(done_paths) == 6
    for mp4_path in triggered:
        chain_check = verify_gop_sei_chain(
            Path(mp4_path).read_bytes(), rot=rot, expected_camera_id=8
        )
        assert chain_check.valid is True
        assert chain_check.gop_count == 2
