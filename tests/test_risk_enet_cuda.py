"""Real GPU execution test for FP16 E-Net training, ONNX export, and ORT-CUDA ENetSession.

Follows Sentinel's ``@pytest.mark.real_model`` contract:
- When ``SENTINEL_REQUIRE_REAL_MODEL=1`` (e.g. ``homeserv`` RTX 5060 gate), missing
  CUDA or missing ``CUDAExecutionProvider`` fails the test loudly via ``pytest.fail``.
- On CPU-only CI runners where ``SENTINEL_REQUIRE_REAL_MODEL`` is unset, cleanly skips.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import torch

from sentinel.inference.gpu import GPUUnavailableError, require_gpu
from sentinel.risk.eprocess import CUDA_PROVIDER, ENetSession
from sentinel.risk.manifest import ENET_FEATURES, ENET_GPU_MEM_LIMIT_BYTES, verify_enet_model


@pytest.mark.real_model
def test_enet_cuda_training_ort_session_parity_and_vram_budget(tmp_path: Path):
    require = os.environ.get("SENTINEL_REQUIRE_REAL_MODEL") == "1"

    try:
        gpu_info = require_gpu(0)
    except GPUUnavailableError as exc:
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 but CUDA GPU 0 is unavailable: {exc}")
        pytest.skip(f"CUDA GPU unavailable on this runner: {exc}")

    try:
        import onnxruntime as ort
    except ImportError as exc:
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 but onnxruntime-gpu is missing: {exc}")
        pytest.skip(f"onnxruntime-gpu not installed on this runner: {exc}")

    available = list(ort.get_available_providers() or [])
    if CUDA_PROVIDER not in available:
        msg = f"{CUDA_PROVIDER} unavailable in onnxruntime (available={available})"
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1: {msg}")
        pytest.skip(msg)

    from scripts.train_enet_conformal import (
        build_synthetic_bootstrap_dataset,
        train_and_export_enet,
    )
    from sentinel.risk.conformal import CudaUncertaintyProjector

    dataset = build_synthetic_bootstrap_dataset(samples_per_pattern=48, seed=101)
    model_fp16, onnx_path, manifest = train_and_export_enet(
        dataset,
        tmp_path,
        device_index=gpu_info.device_index,
        epochs=30,
        seed=101,
    )
    verified = verify_enet_model(onnx_path)
    assert verified.sha256 == manifest.sha256

    # Snapshot baseline VRAM after offline training finishes (when PyTorch's one-time
    # cuBLAS workspace is already initialized) so we measure live inference resident
    # VRAM (ENetSession + CudaUncertaintyProjector <= 24 MB).
    torch.cuda.synchronize(gpu_info.device_index)
    torch.cuda.empty_cache()
    baseline_vram_bytes = torch.cuda.memory_allocated(gpu_info.device_index)

    projector = CudaUncertaintyProjector(require_cuda=True)
    enet_session = ENetSession(onnx_path, device_id=gpu_info.device_index)
    assert enet_session.get_providers()[0] == CUDA_PROVIDER
    assert enet_session.disable_cpu_ep_fallback == "1"
    assert enet_session.provider_options["gpu_mem_limit"] == str(ENET_GPU_MEM_LIMIT_BYTES)
    assert enet_session.provider_options["arena_extend_strategy"] == "kSameAsRequested"

    for batch_n in (1, 3, 8, 19):
        sample_windows = dataset.sequences[:batch_n]
        with torch.no_grad():
            pt_in = torch.as_tensor(sample_windows, dtype=torch.float16, device="cuda:0")
            pt_out = model_fp16(pt_in)[:, 0, :].detach().to(device="cpu", dtype=torch.float32).numpy()
        ort_out = enet_session.infer_raw(sample_windows)
        assert ort_out.shape == pt_out.shape
        max_abs_diff = float(np.max(np.abs(pt_out - ort_out)))
        assert max_abs_diff < 1e-3, f"Batch {batch_n} parity drift {max_abs_diff:.6f} >= 1e-3"
    del pt_in, pt_out

    # Verify tilted e-values maintain null expectation <= 1.0 on held-out negatives
    neg_windows = dataset.sequences[dataset.labels < 0.5]
    tilted = enet_session.infer_tilted_evalues(neg_windows)
    assert float(np.max(np.mean(tilted, axis=0))) <= 1.0 + 1e-3

    # Exercise CudaUncertaintyProjector on cuda:0 and verify live resident VRAM <= 24 MB
    evals = projector.evaluate_batch(
        "person_down",
        [{k: 0.25 for k in ENET_FEATURES}],
    )
    assert len(evals) == 1
    torch.cuda.synchronize(gpu_info.device_index)
    torch.cuda.empty_cache()
    torch_delta_mb = max(0.0, (torch.cuda.memory_allocated(gpu_info.device_index) - baseline_vram_bytes) / (1024 * 1024))
    ort_arena_mb = ENET_GPU_MEM_LIMIT_BYTES / (1024 * 1024)
    assert (torch_delta_mb + ort_arena_mb) <= 24.0
