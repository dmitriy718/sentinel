"""GPU/tensor optical tamper & defocus/occlusion/redirect forensics (F4.03 / Rank 28)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import math
import threading
import time
from typing import Any, Literal

import torch
import torch.nn.functional as F

from sentinel.services.quiet_coalescer import QuietCoalescer

logger = logging.getLogger("sentinel.inference.tamper")

_VALID_DEVICES = frozenset({"auto", "cuda", "cpu"})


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
    device_used: str = "cpu"
    latency_ms: float = 0.0
    skipped_cadence: bool = False
    reason: str = ""

    @property
    def is_tampered(self) -> bool:
        return self.tamper_type != "none"


class TamperForensicsStage:
    """P3-stream optical tamper monitor with cadence throttling, device policy,
    gradual luminance EMA adaptation, and calm hysteresis via ``QuietCoalescer``."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        check_hz: float | None = None,
        hold_s: float = 2.0,
        cooldown_s: float = 120.0,
        ref_refresh_s: float = 60.0,
        ref_ema_alpha: float = 0.03,
        laplacian_blur_threshold: float = 18.0,
        entropy_blackout_threshold: float = 1.6,
        ssim_redirect_threshold: float = 0.35,
        device: Literal["auto", "cuda", "cpu"] = "auto",
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        normalized_device = str(device).strip().lower()
        if normalized_device not in _VALID_DEVICES:
            raise ValueError(
                f"Invalid tamper device policy {device!r}; expected one of {sorted(_VALID_DEVICES)}"
            )
        if check_hz is not None and float(check_hz) <= 0.0:
            raise ValueError(f"check_hz must be > 0 when provided, got {check_hz!r}")

        self.enabled = bool(enabled)
        self.check_hz: float | None = float(check_hz) if check_hz is not None else None
        self.hold_s = float(hold_s)
        self.cooldown_s = float(cooldown_s)
        self.ref_refresh_s = max(5.0, float(ref_refresh_s))
        self.ref_ema_alpha = min(0.5, max(0.0, float(ref_ema_alpha)))
        self.laplacian_blur_threshold = float(laplacian_blur_threshold)
        self.entropy_blackout_threshold = float(entropy_blackout_threshold)
        self.ssim_redirect_threshold = float(ssim_redirect_threshold)
        self.device: Literal["auto", "cuda", "cpu"] = normalized_device  # type: ignore[assignment]

        self._clock = clock
        self._coalescer = coalescer or QuietCoalescer(
            hold_s=hold_s,
            cooldown_s=cooldown_s,
            clock=clock,
        )
        self._lock = threading.Lock()
        self._refs: dict[int, tuple[float, torch.Tensor]] = {}
        self._last_check_ts: dict[int, float] = {}
        self._last_results: dict[int, TamperResult] = {}
        self._lap_kernels: dict[torch.device, torch.Tensor] = {}
        self._warned_cuda_fallback = False

        # Telemetry counters for status()
        self._last_device_used: str = "none"
        self._frames_analyzed: int = 0
        self._frames_skipped_cadence: int = 0
        self._confirmed_events_total: int = 0
        self._total_latency_ms: float = 0.0

    @classmethod
    def from_config(
        cls,
        config: Any,
        *,
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> "TamperForensicsStage":
        """Build a configured stage from ``SentinelConfig`` or ``TamperConfig``."""
        tamper_cfg = getattr(config, "tamper", config)
        return cls(
            enabled=bool(getattr(tamper_cfg, "enabled", True)),
            check_hz=float(getattr(tamper_cfg, "check_hz", 1.0)),
            hold_s=float(getattr(tamper_cfg, "hold_s", 2.0)),
            cooldown_s=float(getattr(tamper_cfg, "cooldown_s", 120.0)),
            laplacian_blur_threshold=float(
                getattr(tamper_cfg, "laplacian_blur_threshold", 18.0)
            ),
            entropy_blackout_threshold=float(
                getattr(tamper_cfg, "entropy_blackout_threshold", 1.6)
            ),
            ssim_redirect_threshold=float(
                getattr(tamper_cfg, "ssim_redirect_threshold", 0.35)
            ),
            device=str(getattr(tamper_cfg, "device", "auto")),  # type: ignore[arg-type]
            coalescer=coalescer,
            clock=clock,
        )

    def reset_reference(self, camera_id: int) -> None:
        """Reset stored reference, cadence timer, and hysteresis for ``camera_id``.

        Invoke on PTZ slew, camera reconnect/source change, or IR day/night
        filter switch so the next healthy frame establishes a fresh baseline
        without false redirect alerts.
        """
        cam = int(camera_id)
        with self._lock:
            self._refs.pop(cam, None)
            self._last_check_ts.pop(cam, None)
            self._last_results.pop(cam, None)
        self._coalescer.reset_camera(cam)

    def reset_all(self) -> None:
        """Reset reference frames, cadence state, and hysteresis for all cameras."""
        with self._lock:
            cam_ids = set(self._refs) | set(self._last_check_ts) | set(self._last_results)
            self._refs.clear()
            self._last_check_ts.clear()
            self._last_results.clear()
        for cam in cam_ids:
            self._coalescer.reset_camera(cam)

    def status(self) -> dict[str, Any]:
        """Return a JSON-serializable health snapshot for ``sentinel:inference:status``."""
        with self._lock:
            avg_latency_ms = (
                round(self._total_latency_ms / self._frames_analyzed, 3)
                if self._frames_analyzed > 0
                else 0.0
            )
            return {
                "enabled": self.enabled,
                "device_policy": self.device,
                "last_device_used": self._last_device_used,
                "check_hz": self.check_hz,
                "cameras_monitored": len(self._refs),
                "confirmed_events_total": self._confirmed_events_total,
                "avg_latency_ms": avg_latency_ms,
                "frames_analyzed": self._frames_analyzed,
                "frames_skipped_cadence": self._frames_skipped_cadence,
            }

    def _lap_kernel(self, device: torch.device) -> torch.Tensor:
        with self._lock:
            k = self._lap_kernels.get(device)
            if k is None:
                k = torch.tensor(
                    [[[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]]],
                    dtype=torch.float32,
                    device=device,
                ).unsqueeze(0)
                self._lap_kernels[device] = k
            return k

    def _resolve_device(self, frame_rgb_or_bgr: Any) -> tuple[torch.device, str, str]:
        if self.device == "cpu":
            return torch.device("cpu"), "cpu", ""
        if self.device == "cuda":
            if isinstance(frame_rgb_or_bgr, torch.Tensor) and frame_rgb_or_bgr.is_cuda:
                dev = frame_rgb_or_bgr.device
                return dev, str(dev), ""
            if torch.cuda.is_available():
                dev = torch.device("cuda:0")
                return dev, str(dev), ""
            if not self._warned_cuda_fallback:
                self._warned_cuda_fallback = True
                logger.warning(
                    "TamperForensicsStage device='cuda' requested but CUDA is unavailable; falling back to CPU"
                )
            return torch.device("cpu"), "cpu", "cuda_unavailable_cpu_fallback"
        # "auto": stay on CUDA if input is already CUDA or CUDA is available, else CPU
        if isinstance(frame_rgb_or_bgr, torch.Tensor) and frame_rgb_or_bgr.is_cuda:
            dev = frame_rgb_or_bgr.device
            return dev, str(dev), ""
        if torch.cuda.is_available():
            dev = torch.device("cuda:0")
            return dev, str(dev), ""
        return torch.device("cpu"), "cpu", ""

    @staticmethod
    def _to_luma(rgb_chw: Any, target_device: torch.device | None = None) -> torch.Tensor:
        if isinstance(rgb_chw, torch.Tensor):
            t = rgb_chw.detach()
        else:
            t = torch.as_tensor(rgb_chw)
        if target_device is not None and t.device != target_device:
            t = t.to(device=target_device)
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
        val = float(ent.item())
        return max(0.0, val) if math.isfinite(val) else 0.0

    @staticmethod
    def _downsample_64(luma: torch.Tensor) -> torch.Tensor:
        return F.interpolate(
            luma.unsqueeze(0).unsqueeze(0),
            size=(64, 64),
            mode="bilinear",
            align_corners=False,
        )

    @staticmethod
    def _ssim_64(a_s: torch.Tensor, b_s: torch.Tensor) -> float:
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

    @classmethod
    def _downsampled_ssim(cls, a: torch.Tensor, b: torch.Tensor) -> float:
        # Compact 64x64 global structural similarity on device
        return cls._ssim_64(cls._downsample_64(a), cls._downsample_64(b))

    def _compute_metrics(
        self, frame_rgb_or_bgr: Any, target_device: torch.device
    ) -> tuple[float, float, float, torch.Tensor]:
        luma = self._to_luma(frame_rgb_or_bgr, target_device=target_device)
        mean_luma = float(luma.mean().item())
        kernel = self._lap_kernel(luma.device)
        luma_4d = luma.unsqueeze(0).unsqueeze(0)
        # Use valid interior convolution (no zero-padding border artifacts on uniform frames)
        if luma.shape[0] >= 3 and luma.shape[1] >= 3:
            lap = F.conv2d(luma_4d, kernel, padding=0)
        else:
            lap = F.conv2d(F.pad(luma_4d, (1, 1, 1, 1), mode="replicate"), kernel, padding=0)
        lap_var = float(lap.var(unbiased=False).item()) if lap.numel() > 0 else 0.0
        entropy = self._entropy_bits(luma)
        cur_64 = self._downsample_64(luma)
        return mean_luma, lap_var, entropy, cur_64

    def analyze(self, camera_id: int, frame_rgb_or_bgr: Any, *, ts: float | None = None) -> TamperResult:
        t0 = time.perf_counter()
        cam = int(camera_id)
        now = float(self._clock() if ts is None else ts)

        if not self.enabled:
            return TamperResult(
                camera_id=cam,
                tamper_type="none",
                severity="none",
                laplacian_var=0.0,
                entropy_bits=0.0,
                ssim_ref=1.0,
                mean_shift=0.0,
                confirmed=False,
                emit_alert=False,
                device_used="none",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                skipped_cadence=False,
                reason="disabled",
            )

        # Per-camera cadence throttling (bounds latency on high-FPS streams)
        if self.check_hz is not None:
            min_interval = 1.0 / self.check_hz
            with self._lock:
                prev_ts = self._last_check_ts.get(cam)
                prev_res = self._last_results.get(cam)
                if (
                    prev_ts is not None
                    and prev_res is not None
                    and now >= prev_ts
                    and (now - prev_ts) < (min_interval - 1e-6)
                ):
                    self._frames_skipped_cadence += 1
                    return TamperResult(
                        camera_id=cam,
                        tamper_type=prev_res.tamper_type,
                        severity=prev_res.severity,
                        laplacian_var=prev_res.laplacian_var,
                        entropy_bits=prev_res.entropy_bits,
                        ssim_ref=prev_res.ssim_ref,
                        mean_shift=prev_res.mean_shift,
                        confirmed=prev_res.confirmed,
                        emit_alert=False,
                        device_used=prev_res.device_used,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
                        skipped_cadence=True,
                        reason="cadence_throttled",
                    )

        target_device, device_used, fallback_note = self._resolve_device(frame_rgb_or_bgr)

        with torch.inference_mode():
            try:
                mean_luma, lap_var, entropy, cur_64 = self._compute_metrics(
                    frame_rgb_or_bgr, target_device
                )
            except RuntimeError as exc:
                if target_device.type != "cuda":
                    raise
                logger.warning(
                    "Optical tamper CUDA execution failed for camera %s (%s); falling back to CPU",
                    cam,
                    exc,
                )
                target_device = torch.device("cpu")
                device_used = "cpu"
                fallback_note = "cuda_runtime_cpu_fallback"
                mean_luma, lap_var, entropy, cur_64 = self._compute_metrics(
                    frame_rgb_or_bgr, target_device
                )

            with self._lock:
                ref_entry = self._refs.get(cam)
                if ref_entry is None:
                    self._refs[cam] = (now, cur_64.detach().clone())
                    ssim_ref = 1.0
                    mean_shift = 0.0
                    ref_is_new = True
                else:
                    _ref_ts, ref_64 = ref_entry
                    if ref_64.device != cur_64.device:
                        ref_64 = ref_64.to(cur_64.device)
                    ssim_ref = self._ssim_64(cur_64, ref_64)
                    mean_shift = abs(mean_luma - float(ref_64.mean().item()))
                    ref_is_new = False

            # Classify tamper mode deterministically while tolerating gradual lighting shifts
            tamper_type = "none"
            severity = "none"
            reason = fallback_note or "healthy"
            if entropy < self.entropy_blackout_threshold and mean_luma < 20.0:
                tamper_type = "blackout"
                severity = "critical"
                reason = f"blackout(entropy={entropy:.2f},mean_luma={mean_luma:.1f})"
            elif lap_var < self.laplacian_blur_threshold and entropy < self.entropy_blackout_threshold:
                tamper_type = "occlusion"
                severity = "critical"
                reason = f"occlusion(lap_var={lap_var:.2f},entropy={entropy:.2f})"
            elif lap_var < self.laplacian_blur_threshold:
                tamper_type = "spray_blur"
                severity = "critical"
                reason = f"spray_blur(lap_var={lap_var:.2f},entropy={entropy:.2f})"
            elif ssim_ref < self.ssim_redirect_threshold:
                tamper_type = "redirect"
                severity = (
                    "critical"
                    if ssim_ref < min(0.25, self.ssim_redirect_threshold)
                    else "warning"
                )
                reason = f"redirect(ssim={ssim_ref:.3f},mean_shift={mean_shift:.1f})"

            # Slowly adapt the 64x64 luma reference EMA ONLY on healthy frames so
            # gradual day->night brightness ramps never trigger false redirect alarms.
            if tamper_type == "none" and not ref_is_new:
                with self._lock:
                    cur_entry = self._refs.get(cam)
                    if cur_entry is not None:
                        ref_ts, ref_64 = cur_entry
                        if ref_64.device != cur_64.device:
                            ref_64 = ref_64.to(cur_64.device)
                        if self.ref_ema_alpha > 0.0:
                            updated_ref = (
                                (1.0 - self.ref_ema_alpha) * ref_64
                                + self.ref_ema_alpha * cur_64.detach()
                            )
                            self._refs[cam] = (now, updated_ref)
                        elif (now - ref_ts) >= self.ref_refresh_s and ssim_ref >= 0.70:
                            self._refs[cam] = (now, cur_64.detach().clone())

        decision = self._coalescer.evaluate(
            cam,
            "optical_tamper",
            active=(tamper_type != "none"),
            ts=now,
            confidence=1.0 if tamper_type != "none" else 0.0,
            meta={
                "tamper_type": tamper_type,
                "lap_var": lap_var,
                "entropy_bits": entropy,
                "ssim_ref": ssim_ref,
                "device_used": device_used,
            },
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        result = TamperResult(
            camera_id=cam,
            tamper_type=tamper_type,
            severity=severity if decision.confirmed else "none",
            laplacian_var=round(lap_var, 2),
            entropy_bits=round(entropy, 3),
            ssim_ref=round(ssim_ref, 4),
            mean_shift=round(mean_shift, 2),
            confirmed=decision.confirmed,
            emit_alert=decision.emit,
            device_used=device_used,
            latency_ms=latency_ms,
            skipped_cadence=False,
            reason=reason,
        )
        with self._lock:
            self._last_check_ts[cam] = now
            self._last_results[cam] = result
            self._last_device_used = device_used
            self._frames_analyzed += 1
            self._total_latency_ms += latency_ms
            if decision.emit and tamper_type != "none":
                self._confirmed_events_total += 1
        return result
