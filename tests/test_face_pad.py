"""Sentinel 4.0 Task 13 tests (F4.11): MiniFASNet PAD gate, P2 zeroization & ORT CUDA guard."""

from __future__ import annotations

import numpy as np
import pytest

from sentinel.faces.pad import MiniFASNetPAD
from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2, VRAMLedger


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

    crop = np.full((80, 80, 3), 128, dtype=np.uint8)
    # Fail-closed when camera P2 gate is CLOSED
    with pytest.raises(PermissionError):
        pad.check_liveness(1, crop)

    # Open camera 1 P2 biometric gate
    ledger.on_face_gate_decision(1, True)

    spoof_res = pad.check_liveness(1, crop)
    assert spoof_res.is_live is False
    assert spoof_res.liveness_score < 0.1

    live_res = pad.check_liveness(1, crop)
    assert live_res.is_live is True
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
    r = pad.check_liveness(3, np.zeros((112, 112, 3), dtype=np.uint8))
    assert r.is_live is False
    assert r.spoof_prob > 0.9
    ledger.on_face_gate_decision(3, False)
    pad.close()
