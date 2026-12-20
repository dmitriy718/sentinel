"""Sentinel 4.0 Task 13 tests (F4.11): MiniFASNet PAD gate, P2 zeroization & ORT CUDA guard."""

from __future__ import annotations

import numpy as np
import pytest

from sentinel.faces.pad import MiniFASNetPAD, is_ir_monochrome
from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2, VRAMLedger


def _rgb_crop(height: int = 80, width: int = 80) -> np.ndarray:
    """Return a deterministic non-monochrome BGR face crop (distinct R/G/B chroma)."""
    crop = np.zeros((height, width, 3), dtype=np.uint8)
    crop[..., 0] = 95   # B
    crop[..., 1] = 142  # G
    crop[..., 2] = 198  # R (skin-like chroma, channel diff > 40)
    return crop


def test_minifasnet_pad_enforces_cuda_ort_p2_gate_and_zeroization():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)

    class _CpuSession:
        def get_providers(self):
            return ["CPUExecutionProvider"]

    with pytest.raises(RuntimeError, match="CUDAExecutionProvider"):
        MiniFASNetPAD(session=_CpuSession(), vram_ledger=ledger)

    # Fake CUDA ORT session returning logits: first spoofed ([4.0, -3.0, 0.0]), then live ([-2.0, 5.0, -1.0])
    logits_queue = [
        np.array([[4.0, -3.0, 0.0]], dtype=np.float32),
        np.array([[-2.0, 5.0, -1.0]], dtype=np.float32),
    ]

    class _CudaFakeSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            return [logits_queue.pop(0)]

    pad = MiniFASNetPAD(
        session=_CudaFakeSession(),
        vram_ledger=ledger,
        vram_budget_mb=32,
        liveness_threshold=0.75,
    )
    assert ledger.slot(SLOT_FACE_ORT_P2).allocated_mb == 32

    crop = _rgb_crop(80, 80)
    assert is_ir_monochrome(crop) is False

    # Fail-closed when camera P2 gate is CLOSED
    with pytest.raises(PermissionError):
        pad.check_liveness(1, crop)

    # Open camera 1 P2 biometric gate
    ledger.on_face_gate_decision(1, True)

    spoof_res = pad.check_liveness(1, crop)
    assert spoof_res.is_live is False
    assert spoof_res.status == "spoof"
    assert spoof_res.is_ir_abstain is False
    assert spoof_res.liveness_score < 0.1

    live_res = pad.check_liveness(1, crop)
    assert live_res.is_live is True
    assert live_res.status == "live"
    assert live_res.is_ir_abstain is False
    assert live_res.liveness_score > 0.9

    # Verify p2_minifasnet_80 scratch buffer was registered and zeroed cleanly on gate close!
    receipt = ledger.on_face_gate_decision(1, False)
    assert receipt is not None
    assert receipt.buffers_zeroed >= 1
    assert receipt.verified_zero is True
    assert np.all(pad._scratch_buffers[1] == 0)

    pad.close()
    assert ledger.slot(SLOT_FACE_ORT_P2).allocated_mb == 0


def test_pad_blocks_spoof_before_send_crop():
    class _FakeSess:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            # Spoofed print attack logit
            return [np.array([[6.0, -4.0, 0.0]], dtype=np.float32)]

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.on_face_gate_decision(3, True)
    pad = MiniFASNetPAD(session=_FakeSess(), vram_ledger=ledger)
    r = pad.check_liveness(3, _rgb_crop(112, 112))
    assert r.is_live is False
    assert r.status == "spoof"
    assert r.spoof_prob > 0.9
    ledger.on_face_gate_decision(3, False)
    pad.close()


def test_pad_abstains_fail_closed_on_monochrome_ir_crops():
    calls = 0

    class _CountingSess:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, _feeds):
            nonlocal calls
            calls += 1
            return [np.array([[-3.0, 6.0, -2.0]], dtype=np.float32)]

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger.on_face_gate_decision(4, True)
    pad = MiniFASNetPAD(session=_CountingSess(), vram_ledger=ledger)

    for mono in (
        np.full((80, 80, 3), 128, dtype=np.uint8),
        np.zeros((112, 112, 3), dtype=np.uint8),
    ):
        assert is_ir_monochrome(mono) is True
        res = pad.check_liveness(4, mono)
        assert res.is_live is False
        assert res.is_ir_abstain is True
        assert res.status == "ir_abstain"
        assert res.reason == "pad_ir_abstain"

    # ORT session must not be invoked when IR abstention fires
    assert calls == 0
    ledger.on_face_gate_decision(4, False)
    pad.close()


def test_pad_prepare_tensor_uses_bgr_0_255_and_extract_pad_crop_scales():
    from sentinel.faces.pad import extract_pad_crop

    seen: list[np.ndarray] = []

    class _CaptureSess:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [type("Inp", (), {"name": "input"})()]

        def run(self, _out, feeds):
            seen.append(feeds["input"].copy())
            return [np.array([[-3.0, 6.0, -2.0]], dtype=np.float32)]

    pad = MiniFASNetPAD(session=_CaptureSess())
    # Distinct B=10, G=120, R=240 pixels (non-monochrome)
    crop = np.empty((80, 80, 3), dtype=np.uint8)
    crop[:, :, 0] = 10
    crop[:, :, 1] = 120
    crop[:, :, 2] = 240
    res = pad.check_liveness(7, crop)
    assert res.is_live is True
    assert len(seen) == 1
    tensor = seen[0]
    assert tensor.shape == (1, 3, 80, 80)
    assert tensor.dtype == np.float32
    assert float(tensor[0, 0].mean()) == pytest.approx(10.0, abs=1.0)
    assert float(tensor[0, 1].mean()) == pytest.approx(120.0, abs=1.0)
    assert float(tensor[0, 2].mean()) == pytest.approx(240.0, abs=1.0)
    pad.close()

    frame = np.zeros((400, 400, 3), dtype=np.uint8)
    expanded = extract_pad_crop(frame, (150, 150, 250, 250), scale=2.7)
    assert expanded.shape == (270, 270, 3)
    fb = np.ones((112, 112, 3), dtype=np.uint8)
    assert extract_pad_crop(frame, None, fallback=fb) is fb
