"""GPU/tensor optical tamper & defocus/occlusion/redirect forensics (F4.03)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import math
import threading
import time
from typing import Any

import torch
import torch.nn.functional as F

from sentinel.services.quiet_coalescer import QuietCoalescer


@dataclass(frozen=True)
class TamperResult:
    """Single-frame optical tamper telemetry plus calm hysteresis decision."""

    camera_id: int
    tamper_type: str  # "none" | "blackout" | "occlusion" | "spray_blur" | "redirect"
    severity: str  # "none" | "warning" | "critical"
    laplacian_var: float
    entropy_bits: float
    ssim_ref: float
    mean_shift: float
    confirmed: bool
    emit_alert: bool


class TamperForensicsStage:
    """P3-stream optical tamper monitor with calm hysteresis via ``QuietCoalescer``."""

    def __init__(
        self,
        *,
        hold_s: float = 2.0,
        cooldown_s: float = 120.0,
        ref_refresh_s: float = 60.0,
        laplacian_blur_threshold: float = 18.0,
        entropy_blackout_threshold: float = 1.6,
        ssim_redirect_threshold: float = 0.35,
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._coalescer = coalescer or QuietCoalescer(
            hold_s=hold_s,
            cooldown_s=cooldown_s,
            clock=clock,
        )
        self.ref_refresh_s = max(5.0, float(ref_refresh_s))
        self.laplacian_blur_threshold = float(laplacian_blur_threshold)
        self.entropy_blackout_threshold = float(entropy_blackout_threshold)
        self.ssim_redirect_threshold = float(ssim_redirect_threshold)
        self._lock = threading.Lock()
        self._refs: dict[int, tuple[float, torch.Tensor]] = {}
        self._lap_kernels: dict[torch.device, torch.Tensor] = {}

    def _lap_kernel(self, device: torch.device) -> torch.Tensor:
        k = self._lap_kernels.get(device)
        if k is None:
            k = torch.tensor(
                [[[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]]],
                dtype=torch.float32,
                device=device,
            ).unsqueeze(0)
            self._lap_kernels[device] = k
        return k

    @staticmethod
    def _to_luma(rgb_chw: Any) -> torch.Tensor:
        if isinstance(rgb_chw, torch.Tensor):
            t = rgb_chw
        else:
            t = torch.as_tensor(rgb_chw)
        if t.ndim == 3 and t.shape[0] == 3:
            f = t.to(dtype=torch.float32)
            return 0.2126 * f[0] + 0.7152 * f[1] + 0.0722 * f[2]
        if t.ndim == 3 and t.shape[-1] == 3:
            f = t.to(dtype=torch.float32)
            return 0.2126 * f[..., 2] + 0.7152 * f[..., 1] + 0.0722 * f[..., 0]
        if t.ndim == 2:
            return t.to(dtype=torch.float32)
        raise ValueError(f"Unsupported frame shape for tamper forensics: {tuple(t.shape)}")

    @staticmethod
    def _entropy_bits(luma: torch.Tensor) -> float:
        q = torch.clamp((luma / 8.0).floor().to(dtype=torch.int64), 0, 31)
        counts = torch.bincount(q.reshape(-1), minlength=32).to(dtype=torch.float32)
        probs = counts / max(1.0, float(luma.numel()))
        nz = probs[probs > 0]
        ent = -torch.sum(nz * torch.log2(nz))
        return float(ent.item()) if math.isfinite(float(ent.item())) else 0.0

    @staticmethod
    def _downsampled_ssim(a: torch.Tensor, b: torch.Tensor) -> float:
        # Compact 64x64 global structural similarity on device
        a_s = F.interpolate(a.unsqueeze(0).unsqueeze(0), size=(64, 64), mode="bilinear", align_corners=False)
        b_s = F.interpolate(b.unsqueeze(0).unsqueeze(0), size=(64, 64), mode="bilinear", align_corners=False)
        mu_a = float(a_s.mean().item())
        mu_b = float(b_s.mean().item())
        var_a = float(((a_s - mu_a) ** 2).mean().item())
        var_b = float(((b_s - mu_b) ** 2).mean().item())
        cov = float(((a_s - mu_a) * (b_s - mu_b)).mean().item())
        c1, c2 = 6.5025, 58.5225
        denom = (mu_a * mu_a + mu_b * mu_b + c1) * (var_a + var_b + c2)
        if denom <= 0:
            return 1.0
        return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / denom)

    def analyze(self, camera_id: int, frame_rgb_or_bgr: Any, *, ts: float | None = None) -> TamperResult:
        cam = int(camera_id)
        now = float(self._clock() if ts is None else ts)
        luma = self._to_luma(frame_rgb_or_bgr)
        mean_luma = float(luma.mean().item())

        # Laplacian edge energy on tensor's device (CUDA or CPU)
        kernel = self._lap_kernel(luma.device)
        lap = F.conv2d(luma.unsqueeze(0).unsqueeze(0), kernel, padding=1)
        lap_var = float(lap.var().item())
        entropy = self._entropy_bits(luma)

        with self._lock:
            ref_entry = self._refs.get(cam)
            if ref_entry is None:
                self._refs[cam] = (now, luma.detach().clone())
                ssim_ref = 1.0
                mean_shift = 0.0
            else:
                ref_ts, ref_luma = ref_entry
                if ref_luma.device != luma.device:
                    ref_luma = ref_luma.to(luma.device)
                ssim_ref = self._downsampled_ssim(luma, ref_luma)
                mean_shift = abs(mean_luma - float(ref_luma.mean().item()))
                if (now - ref_ts) >= self.ref_refresh_s and ssim_ref >= 0.70 and lap_var >= self.laplacian_blur_threshold:
                    self._refs[cam] = (now, luma.detach().clone())

        # Classify tamper mode deterministically while tolerating normal gradual light changes
        tamper_type = "none"
        severity = "none"
        if entropy < self.entropy_blackout_threshold and mean_luma < 20.0:
            tamper_type = "blackout"
            severity = "critical"
        elif lap_var < self.laplacian_blur_threshold and entropy < 2.5:
            tamper_type = "spray_blur" if mean_luma > 25.0 else "occlusion"
            severity = "critical"
        elif ssim_ref < self.ssim_redirect_threshold and mean_shift > 10.0:
            tamper_type = "redirect"
            severity = "warning"
        elif ssim_ref < 0.25:
            tamper_type = "redirect"
            severity = "critical"

        decision = self._coalescer.evaluate(
            cam,
            "optical_tamper",
            active=(tamper_type != "none"),
            ts=now,
            confidence=1.0 if tamper_type != "none" else 0.0,
            meta={"tamper_type": tamper_type, "lap_var": lap_var, "ssim_ref": ssim_ref},
        )
        return TamperResult(
            camera_id=cam,
            tamper_type=tamper_type,
            severity=severity if decision.confirmed else "none",
            laplacian_var=round(lap_var, 2),
            entropy_bits=round(entropy, 3),
            ssim_ref=round(ssim_ref, 4),
            mean_shift=round(mean_shift, 2),
            confirmed=decision.confirmed,
            emit_alert=decision.emit,
        )
