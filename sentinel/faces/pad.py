"""MiniFASNet-V2 face Presentation Attack Detection (PAD) gate on P2 (F4.11)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2, VRAMLedger
from sentinel.inference.ort_cuda import ensure_gpu_session

_SCRATCH_NAME = "p2_minifasnet_80"
_INPUT_H = 80
_INPUT_W = 80


@dataclass(frozen=True)
class PADResult:
    is_live: bool
    liveness_score: float
    spoof_prob: float
    reason: str


def _softmax(logits: np.ndarray) -> np.ndarray:
    arr = np.asarray(logits, dtype=np.float64).reshape(-1)
    shifted = arr - np.max(arr)
    exps = np.exp(shifted)
    return exps / max(1e-12, float(np.sum(exps)))


class MiniFASNetPAD:
    """Anti-spoofing liveness gate bound strictly to ``CUDAExecutionProvider`` & P2 wipe."""

    def __init__(
        self,
        *,
        session: Any,
        model_path: str = "minifasnet_v2_80x80.onnx",
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        liveness_threshold: float = 0.75,
    ) -> None:
        self._session = ensure_gpu_session(session, model_path)
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self.liveness_threshold = float(liveness_threshold)
        self._reserved_tag = "minifasnet_pad"
        self._reserved_mb = 0
        if self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(SLOT_FACE_ORT_P2, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb
        self._scratch_buffers: dict[int, np.ndarray] = {}

    def _ensure_scratch(self, camera_id: int) -> np.ndarray:
        cam = int(camera_id)
        buf = self._scratch_buffers.get(cam)
        if buf is None:
            buf = np.zeros((1, 3, _INPUT_H, _INPUT_W), dtype=np.float32)
            self._scratch_buffers[cam] = buf
            if self.vram_ledger is not None:
                self.vram_ledger.register_p2_buffer(cam, _SCRATCH_NAME, buf)
        return buf

    def check_liveness(self, camera_id: int, crop_bgr: np.ndarray) -> PADResult:
        """Run MiniFASNet-V2 PAD over an 80x80 face crop while P2 biometric gate is open."""
        cam = int(camera_id)
        if self.vram_ledger is not None:
            self.vram_ledger.record_p2_kernel(cam, count=1)

        buf = self._ensure_scratch(cam)
        resized = cv2.resize(crop_bgr, (_INPUT_W, _INPUT_H), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        buf[0, ...] = np.transpose(rgb, (2, 0, 1))

        inp_name = self._session.get_inputs()[0].name
        logits = self._session.run(None, {inp_name: buf})[0]
        probs = _softmax(logits)
        # MiniFASNet-v2 3-class convention: index 1 = live face, indices {0, 2} = spoof print/replay
        if probs.size >= 2:
            live_prob = float(probs[1])
            spoof_prob = float(1.0 - live_prob)
        else:
            live_prob = float(probs[0])
            spoof_prob = float(1.0 - live_prob)

        is_live = live_prob >= self.liveness_threshold
        reason = "live_face" if is_live else f"pad_spoof_rejected({live_prob:.2f})"
        return PADResult(
            is_live=is_live,
            liveness_score=round(live_prob, 4),
            spoof_prob=round(spoof_prob, 4),
            reason=reason,
        )

    def close(self) -> None:
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_FACE_ORT_P2, self._reserved_tag)
            self._reserved_mb = 0
