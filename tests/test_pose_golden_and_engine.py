"""RTMPose-t preprocessing, SimCC decode, engine safety, worker & CUDA golden parity tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from sentinel.patterns.manifest import POSE_MODEL, PoseModelError, verify_pose_model
from sentinel.patterns.pose import (
    STD,
    CircuitBreaker,
    PoseEngine,
    PoseEngineError,
    PoseWorker,
    bbox_center_scale,
    bucket_size,
    build_job,
    crop_input,
    decode_simcc,
    warp_matrix,
)

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "pose"


def test_pose_warp_and_rgb_preprocessing_match_rtmlib_golden():
    golden = json.loads((FIXTURE_DIR / "golden.json").read_text(encoding="utf-8"))
    npz = np.load(FIXTURE_DIR / "golden_simcc.npz")

    for name, entry in golden["images"].items():
        bgr = cv2.imread(str(FIXTURE_DIR / f"{name}.jpg"))
        assert bgr is not None
        for idx, box in enumerate(entry["boxes"]):
            inp, center, scale = crop_input(bgr, box)
            assert np.allclose(center, npz[f"{name}_{idx}_center"], atol=1e-4)
            assert np.allclose(scale, npz[f"{name}_{idx}_scale"], atol=1e-4)
            assert np.allclose(warp_matrix(center, scale), npz[f"{name}_{idx}_warp"], atol=1e-6)
            if name == "pose_a" and idx == 0:
                ref = npz["pose_a_0_input"]
                # Mean difference across 256x192x3 is sub-1e-3; max diff is <= 1 uint8 LSB
                # across OpenCV 4.x vs 5.x bilinear rounding, while swapped BGR fails (>1.0).
                assert float(np.mean(np.abs(inp - ref))) < 1e-3
                assert float(np.max(np.abs(inp - ref))) <= (1.0 / float(STD.min())) + 1e-4
                swapped, _, _ = crop_input(bgr[..., ::-1], box)
                assert float(np.max(np.abs(swapped - ref))) > 1.0


def test_simcc_decode_and_inverse_affine_match_rtmlib_keypoints():
    golden = json.loads((FIXTURE_DIR / "golden.json").read_text(encoding="utf-8"))
    npz = np.load(FIXTURE_DIR / "golden_simcc.npz")

    for name, entry in golden["images"].items():
        expected_kps = np.asarray(entry["keypoints"], dtype=np.float64)
        expected_scores = np.asarray(entry["scores"], dtype=np.float64)
        for idx, box in enumerate(entry["boxes"]):
            center, scale = bbox_center_scale(box)
            sx = npz[f"{name}_{idx}_x"]
            sy = npz[f"{name}_{idx}_y"]
            kps, scores = decode_simcc(
                sx,
                sy,
                center[None, :],
                scale[None, :],
            )
            assert float(np.max(np.abs(kps[0] - expected_kps[idx]))) < 1e-2
            spec_min_conf = np.minimum(sx.max(axis=-1)[0], sy.max(axis=-1)[0])
            assert float(np.max(np.abs(scores[0] - spec_min_conf))) < 1e-5
            assert bool(np.all(scores[0] <= expected_scores[idx] + 1e-3))


def test_bucket_padding_and_chunking_over_16_crops(tmp_path):
    assert [bucket_size(n) for n in (1, 2, 3, 5, 9, 16, 25)] == [1, 2, 4, 8, 16, 16, 16]

    seen_batches: list[int] = []

    class FakeCudaSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

        def run(self, _names, feeds):
            batch_n = feeds["input"].shape[0]
            seen_batches.append(batch_n)
            x = np.zeros((batch_n, 17, 384), dtype=np.float32)
            y = np.zeros((batch_n, 17, 512), dtype=np.float32)
            for b in range(batch_n):
                x[b, :, (b + 1) * 4] = 0.9
                y[b, :, (b + 1) * 6] = 0.85
            return [x, y]

    dummy = tmp_path / "dummy.onnx"
    dummy.write_bytes(b"onnx")
    engine = PoseEngine(dummy, session_factory=lambda _p: FakeCudaSession(), verify=False)
    seen_batches.clear()  # clear probe batch

    crops = np.zeros((21, 256, 192, 3), dtype=np.float32)
    sx, sy = engine.infer(crops)
    assert seen_batches == [16, 8]
    assert sx.shape == (21, 17, 384)
    assert sy.shape == (21, 17, 512)


def test_pose_engine_refuses_cpu_provider_and_bad_checksum(tmp_path):
    class CpuOnlySession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

    dummy = tmp_path / POSE_MODEL.filename
    dummy.write_bytes(b"corrupt")
    with pytest.raises(PoseModelError):
        verify_pose_model(dummy)
    with pytest.raises(PoseEngineError):
        PoseEngine(dummy)
    with pytest.raises(PoseEngineError, match="CUDA"):
        PoseEngine(dummy, session_factory=lambda _p: CpuOnlySession(), verify=False)


def test_circuit_breaker_and_worker_drop_oldest(tmp_path):
    now = [100.0]
    breaker = CircuitBreaker(clock=lambda: now[0])
    for _ in range(4):
        breaker.record_error("CUDA out of memory")
        assert breaker.state == "closed"
    breaker.record_error("CUDA out of memory")
    assert breaker.state == "open"
    assert not breaker.allow()
    now[0] += 31.0
    assert breaker.allow()
    assert breaker.state == "half_open"
    breaker.record_error("still failing")
    assert breaker.state == "open"
    assert breaker.backoff_s == 60.0
    now[0] += 61.0
    assert breaker.allow()
    breaker.record_success()
    assert breaker.state == "closed"
    assert breaker.backoff_s == 30.0

    class FakeSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

        def run(self, _names, feeds):
            n = feeds["input"].shape[0]
            return [np.ones((n, 17, 384), dtype=np.float32), np.ones((n, 17, 512), dtype=np.float32)]

    dummy = tmp_path / "ok.onnx"
    dummy.write_bytes(b"ok")
    engine = PoseEngine(dummy, session_factory=lambda _p: FakeSession(), verify=False)
    worker = PoseWorker(engine, clock=lambda: now[0], start=False)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    for seq in (1, 2, 3):
        job = build_job(1, seq, 1000.0 + seq, frame, [(10, (20, 20, 120, 260)), (11, (200, 30, 300, 280))])
        assert job is not None
        worker.submit(job)
    # Queue holds <= 2 batches, so job seq=1 (2 crops) was dropped.
    assert worker.counters.dropped["queue"] == 2
    assert worker.run_once()
    assert worker.run_once()
    results = worker.poll(1)
    assert [r.seq for r in results] == [2, 3]
    assert worker.counters.crops_posed == 4


@pytest.mark.real_model
def test_rtmpose_cuda_golden_parity():
    require = os.environ.get("SENTINEL_REQUIRE_REAL_MODEL") == "1"
    pose_dir = os.environ.get("SENTINEL_POSE_MODELS_DIR")
    candidates = []
    if pose_dir:
        candidates.append(Path(pose_dir) / POSE_MODEL.filename)
        candidates.append(Path(pose_dir) / "end2end.onnx")
    model_path = next((p for p in candidates if p.is_file()), None)
    if model_path is None:
        if require:
            pytest.fail(
                "SENTINEL_REQUIRE_REAL_MODEL=1 but RTMPose ONNX model was not found in SENTINEL_POSE_MODELS_DIR"
            )
        pytest.skip("SENTINEL_POSE_MODELS_DIR not set or pose model not provisioned")

    try:
        engine = PoseEngine(model_path)
    except PoseEngineError as exc:
        if require:
            pytest.fail(f"SENTINEL_REQUIRE_REAL_MODEL=1 and CUDA pose engine failed: {exc}")
        pytest.skip(f"CUDA pose engine unavailable on this host: {exc}")

    assert engine.provider == "CUDAExecutionProvider"
    golden = json.loads((FIXTURE_DIR / "golden.json").read_text(encoding="utf-8"))
    for name, entry in golden["images"].items():
        bgr = cv2.imread(str(FIXTURE_DIR / f"{name}.jpg"))
        assert bgr is not None
        expected_kps = np.asarray(entry["keypoints"], dtype=np.float64)
        expected_scores = np.asarray(entry["scores"], dtype=np.float64)
        crops, centers, scales = [], [], []
        for box in entry["boxes"]:
            inp, c, s = crop_input(bgr, box)
            crops.append(inp)
            centers.append(c)
            scales.append(s)
        sx, sy = engine.infer(np.stack(crops))
        kps, scores = decode_simcc(sx, sy, np.stack(centers), np.stack(scales))
        for person_idx in range(len(entry["boxes"])):
            valid = (scores[person_idx] >= 0.3) & (expected_scores[person_idx] >= 0.3)
            assert int(np.sum(valid)) >= 12
            diffs = np.linalg.norm(kps[person_idx][valid] - expected_kps[person_idx][valid], axis=-1)
            # 1 discrete SimCC argmax bin on a ~500 px crop is 0.5 * (scale / 256) ≈ 0.96 px;
            # mean <= 0.15 px proves >=90% of keypoints match to 0 bins, and max <= 1.5 px
            # stays strictly inside the Spec §H 2.0 px golden bound.
            assert float(np.max(diffs)) <= 1.50
            assert float(np.mean(diffs)) <= 0.15
