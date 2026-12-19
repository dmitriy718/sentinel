"""MiniFASNet-V2 face Presentation Attack Detection (PAD) gate on P2 (F4.11)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal

import cv2
import numpy as np

from sentinel.faces.model_manifest import (
    PAD_MODEL,
    PAD_MODELS,
    PAD_OUTPUT_CONVENTION,
    sha256_file,
    verify_pad_model,
)
from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2, VRAMLedger
from sentinel.inference.ort_cuda import create_cuda_session, ensure_gpu_session

logger = logging.getLogger(__name__)

_SCRATCH_NAME = "p2_minifasnet_80"
_INPUT_H = 80
_INPUT_W = 80

PADStatus = Literal["live", "spoof", "ir_abstain", "error"]
PADIRPolicy = Literal["abstain_block", "allow_ir_exempt"]
VALID_PAD_POLICIES: frozenset[str] = frozenset({"required", "advisory", "disabled"})
VALID_PAD_IR_POLICIES: frozenset[str] = frozenset({"abstain_block", "allow_ir_exempt"})


@dataclass(frozen=True)
class PADResult:
    is_live: bool
    liveness_score: float = 0.0
    spoof_prob: float = 0.0
    reason: str = ""
    status: PADStatus = "live"
    is_ir_abstain: bool = False
    model_version: str = PAD_MODEL
    latency_ms: float = 0.0

    @property
    def live_prob(self) -> float:
        """Alias for ``liveness_score``."""
        return self.liveness_score


def is_ir_monochrome(crop_bgr: np.ndarray, *, max_channel_diff: float = 4.0) -> bool:
    """Return True when *crop_bgr* is monochrome or near-monochrome (e.g., IR night vision).

    Uses both the mean and 95th percentile of ``max(|B-G|, |G-R|, |B-R|)`` so
    slight codec noise or tiny colored overlays do not mask monochrome IR feeds,
    while genuine RGB skin/scene crops remain clearly distinguishable.
    """
    arr = np.asarray(crop_bgr)
    if arr.size == 0:
        return True
    if arr.ndim < 3 or arr.shape[2] == 1:
        return True
    if arr.shape[2] < 3:
        return True
    b = arr[..., 0].astype(np.int16)
    g = arr[..., 1].astype(np.int16)
    r = arr[..., 2].astype(np.int16)
    diff = np.maximum(np.maximum(np.abs(b - g), np.abs(g - r)), np.abs(b - r))
    mean_diff = float(np.mean(diff))
    p95_diff = float(np.percentile(diff, 95))
    return mean_diff <= max_channel_diff and p95_diff <= max_channel_diff


def _deterministic_health_probe_bgr() -> np.ndarray:
    """Build a deterministic non-monochrome 80x80 RGB/BGR probe for startup self-testing."""
    y_grad = np.linspace(32, 224, _INPUT_H, dtype=np.uint8)[:, None]
    x_grad = np.linspace(24, 216, _INPUT_W, dtype=np.uint8)[None, :]
    b = np.broadcast_to(y_grad, (_INPUT_H, _INPUT_W)).copy()
    g = np.broadcast_to(x_grad, (_INPUT_H, _INPUT_W)).copy()
    r = np.clip(255 - ((b.astype(np.int16) + g.astype(np.int16)) // 2), 16, 240).astype(np.uint8)
    return np.stack([b, g, r], axis=-1)


def _softmax(logits: np.ndarray) -> np.ndarray:
    arr = np.asarray(logits, dtype=np.float64).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError("PAD model returned empty or non-finite logits")
    shifted = arr - np.max(arr)
    exps = np.exp(shifted)
    total = float(np.sum(exps))
    if not np.isfinite(total) or total <= 0.0:
        raise ValueError("PAD softmax normalization failed")
    return exps / total


class MiniFASNetPAD:
    """Anti-spoofing liveness gate bound strictly to ``CUDAExecutionProvider`` & P2 wipe."""

    def __init__(
        self,
        *,
        session: Any,
        model_path: str = "minifasnet_v2_80x80.onnx",
        model_version: str = PAD_MODEL,
        model_sha256: str = "",
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        liveness_threshold: float = 0.75,
        ir_policy: PADIRPolicy = "abstain_block",
        max_ir_channel_diff: float = 4.0,
        live_index: int | None = None,
    ) -> None:
        if ir_policy not in VALID_PAD_IR_POLICIES:
            raise ValueError(f"Unsupported pad_ir_policy: {ir_policy!r}")
        self._session = ensure_gpu_session(session, model_path)
        self.model_path = str(model_path)
        self.model_version = str(model_version)
        self.model_sha256 = str(model_sha256)
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self.liveness_threshold = float(liveness_threshold)
        self.ir_policy: PADIRPolicy = ir_policy
        self.max_ir_channel_diff = float(max_ir_channel_diff)
        self._live_index = int(
            PAD_OUTPUT_CONVENTION["live_index"] if live_index is None else live_index
        )
        self.healthy: bool = True
        self.health_checked: bool = False
        self.last_health_error: str | None = None
        self._reserved_tag = "minifasnet_pad"
        self._reserved_mb = 0
        if self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(SLOT_FACE_ORT_P2, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb
        self._scratch_buffers: dict[int, np.ndarray] = {}

    @classmethod
    def from_models_dir(
        cls,
        models_dir: Path | str,
        *,
        device_id: int = 0,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        liveness_threshold: float = 0.75,
        ir_policy: PADIRPolicy = "abstain_block",
        expected_sha256: str | None = None,
        allow_unpinned_dev: bool = False,
        session_factory: Callable[[Path], Any] | None = None,
    ) -> MiniFASNetPAD:
        """Verify the pinned PAD model, build its CUDA session, and run startup ``health_check()``."""
        path = verify_pad_model(
            models_dir,
            name=PAD_MODEL,
            expected_sha256=expected_sha256,
            allow_unpinned_dev=allow_unpinned_dev,
        )
        spec = PAD_MODELS[PAD_MODEL]
        live_index = (spec.metadata or {}).get("live_index", PAD_OUTPUT_CONVENTION["live_index"])
        digest = sha256_file(path)
        if session_factory is not None:
            session = session_factory(path)
        else:
            session = create_cuda_session(
                path,
                device_id=device_id,
                provider_options={"gpu_mem_limit": max(16, int(vram_budget_mb)) * 1024 * 1024},
            )
        pad = cls(
            session=session,
            model_path=str(path),
            model_version=spec.name,
            model_sha256=digest,
            vram_ledger=vram_ledger,
            vram_budget_mb=vram_budget_mb,
            liveness_threshold=liveness_threshold,
            ir_policy=ir_policy,
            live_index=int(live_index),
        )
        if not pad.health_check():
            err = pad.last_health_error or "PAD startup health check failed"
            pad.close()
            raise RuntimeError(f"PAD health check failed: {err}")
        return pad

    def _ensure_scratch(self, camera_id: int) -> np.ndarray:
        cam = int(camera_id)
        buf = self._scratch_buffers.get(cam)
        if buf is None:
            buf = np.zeros((1, 3, _INPUT_H, _INPUT_W), dtype=np.float32)
            self._scratch_buffers[cam] = buf
            if self.vram_ledger is not None:
                self.vram_ledger.register_p2_buffer(cam, _SCRATCH_NAME, buf)
        return buf

    def _prepare_tensor(self, crop_bgr: np.ndarray, out: np.ndarray) -> np.ndarray:
        resized = cv2.resize(crop_bgr, (_INPUT_W, _INPUT_H), interpolation=cv2.INTER_AREA)
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        out[0, ...] = np.transpose(rgb, (2, 0, 1))
        return out

    def health_check(self) -> bool:
        """Run a deterministic non-monochrome 80x80 RGB self-test against the ORT session."""
        probe_bgr = _deterministic_health_probe_bgr()
        assert not is_ir_monochrome(probe_bgr, max_channel_diff=self.max_ir_channel_diff)
        probe_tensor = np.zeros((1, 3, _INPUT_H, _INPUT_W), dtype=np.float32)
        try:
            self._prepare_tensor(probe_bgr, probe_tensor)
            inputs = self._session.get_inputs()
            if not inputs:
                raise RuntimeError("PAD session exposes no inputs")
            inp_name = inputs[0].name
            outputs = self._session.run(None, {inp_name: probe_tensor})
            if not outputs:
                raise RuntimeError("PAD session returned no outputs")
            probs = _softmax(outputs[0])
            if probs.size < 2 or self._live_index >= probs.size:
                raise ValueError(
                    f"PAD output shape mismatch: expected >= {self._live_index + 1} classes, "
                    f"got {probs.size}"
                )
            live_prob = float(probs[self._live_index])
            if not (0.0 <= live_prob <= 1.0):
                raise ValueError(f"PAD live probability out of range: {live_prob}")
            self.healthy = True
            self.health_checked = True
            self.last_health_error = None
            return True
        except Exception as exc:
            self.healthy = False
            self.health_checked = True
            self.last_health_error = str(exc).splitlines()[0][:240] or exc.__class__.__name__
            logger.warning("MiniFASNetPAD health check failed: %s", self.last_health_error)
            return False

    def check_liveness(
        self,
        camera_id: int,
        crop_bgr: np.ndarray,
        *,
        tenant_id: int | None = None,
        ir_policy: PADIRPolicy | None = None,
    ) -> PADResult:
        """Run MiniFASNet-V2 PAD over an 80x80 face crop while P2 biometric gate is open."""
        started = time.perf_counter()
        cam = int(camera_id)
        if self.vram_ledger is not None:
            self.vram_ledger.record_p2_kernel(cam, count=1)

        eff_ir_policy: PADIRPolicy = self.ir_policy if ir_policy is None else ir_policy
        if eff_ir_policy not in VALID_PAD_IR_POLICIES:
            eff_ir_policy = "abstain_block"

        if is_ir_monochrome(crop_bgr, max_channel_diff=self.max_ir_channel_diff):
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            if eff_ir_policy == "allow_ir_exempt":
                return PADResult(
                    is_live=True,
                    liveness_score=0.0,
                    spoof_prob=0.0,
                    reason="pad_ir_exempt",
                    status="ir_abstain",
                    is_ir_abstain=True,
                    model_version=self.model_version,
                    latency_ms=latency_ms,
                )
            return PADResult(
                is_live=False,
                liveness_score=0.0,
                spoof_prob=0.0,
                reason="pad_ir_abstain",
                status="ir_abstain",
                is_ir_abstain=True,
                model_version=self.model_version,
                latency_ms=latency_ms,
            )

        try:
            buf = self._ensure_scratch(cam)
            self._prepare_tensor(crop_bgr, buf)
            inp_name = self._session.get_inputs()[0].name
            logits = self._session.run(None, {inp_name: buf})[0]
            probs = _softmax(logits)
            # MiniFASNet-v2 3-class convention: index 1 = live face, indices {0, 2} = spoof print/replay
            if probs.size > self._live_index:
                live_prob = float(probs[self._live_index])
            elif probs.size >= 2:
                live_prob = float(probs[1])
            else:
                live_prob = float(probs[0])
            spoof_prob = float(max(0.0, min(1.0, 1.0 - live_prob)))

            is_live = live_prob >= self.liveness_threshold
            status: PADStatus = "live" if is_live else "spoof"
            reason = "live_face" if is_live else f"pad_spoof_rejected({live_prob:.2f})"
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            return PADResult(
                is_live=is_live,
                liveness_score=round(live_prob, 4),
                spoof_prob=round(spoof_prob, 4),
                reason=reason,
                status=status,
                is_ir_abstain=False,
                model_version=self.model_version,
                latency_ms=latency_ms,
            )
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 3)
            logger.warning(
                "MiniFASNetPAD inference failed (camera_id=%s, tenant_id=%s): %s",
                cam,
                tenant_id,
                exc,
            )
            return PADResult(
                is_live=False,
                liveness_score=0.0,
                spoof_prob=1.0,
                reason="pad_inference_error",
                status="error",
                is_ir_abstain=False,
                model_version=self.model_version,
                latency_ms=latency_ms,
            )

    def close(self) -> None:
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_FACE_ORT_P2, self._reserved_tag)
            self._reserved_mb = 0
