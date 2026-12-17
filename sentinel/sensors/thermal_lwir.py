"""Radiometric LWIR thermal conversion, homography coupling, and calm hotspot detection (F4.10)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import time

import numpy as np

from sentinel.services.quiet_coalescer import QuietCoalescer


@dataclass(frozen=True)
class RadiometricConfig:
    gain_k_per_count: float = 0.04
    offset_k: float = 0.0
    emissivity: float = 0.95
    alarm_temp_c: float = 65.0
    homography_to_optical: Sequence[Sequence[float]] | None = None


@dataclass(frozen=True)
class ThermalHotspotResult:
    camera_id: int
    peak_temp_c: float
    mean_temp_c: float
    peak_xy_norm: tuple[float, float]
    hotspot_confirmed: bool
    emit_alert: bool


def counts_to_celsius(raw_u16: np.ndarray, cfg: RadiometricConfig) -> np.ndarray:
    """Convert raw 16-bit radiometric counts into Celsius temperatures."""
    arr = np.asarray(raw_u16, dtype=np.float64)
    eps = max(0.05, min(1.0, float(cfg.emissivity)))
    kelvin = (arr * float(cfg.gain_k_per_count) + float(cfg.offset_k)) / (eps ** 0.25)
    celsius = kelvin - 273.15
    return np.clip(celsius, -40.0, 1200.0).astype(np.float32)


def map_thermal_point_to_optical(
    x_norm: float,
    y_norm: float,
    homography: Sequence[Sequence[float]] | None,
) -> tuple[float, float]:
    """Project a normalized LWIR coordinate via 3x3 homography onto optical view [0, 1]."""
    if homography is None:
        return float(max(0.0, min(1.0, x_norm))), float(max(0.0, min(1.0, y_norm)))
    h_mat = np.asarray(homography, dtype=np.float64)
    if h_mat.shape != (3, 3):
        raise ValueError(f"Expected 3x3 homography matrix, got {h_mat.shape}")
    vec = h_mat @ np.array([float(x_norm), float(y_norm), 1.0], dtype=np.float64)
    w = vec[2] if abs(vec[2]) > 1e-6 else 1e-6
    ux = max(0.0, min(1.0, float(vec[0] / w)))
    uy = max(0.0, min(1.0, float(vec[1] / w)))
    return ux, uy


class ThermalHotspotDetector:
    """Calm LWIR hotspot detector gating PTZ slews via ``QuietCoalescer``."""

    def __init__(
        self,
        *,
        hold_s: float = 1.5,
        cooldown_s: float = 60.0,
        coalescer: QuietCoalescer | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        self._coalescer = coalescer or QuietCoalescer(
            hold_s=hold_s, cooldown_s=cooldown_s, clock=clock
        )

    def evaluate(
        self,
        camera_id: int,
        raw_u16: np.ndarray,
        cfg: RadiometricConfig,
        *,
        ts: float | None = None,
    ) -> ThermalHotspotResult:
        cam = int(camera_id)
        now = float(self._clock() if ts is None else ts)
        temps_c = counts_to_celsius(raw_u16, cfg)
        h, w = temps_c.shape[:2]
        flat_idx = int(np.argmax(temps_c))
        py, px = divmod(flat_idx, max(1, w))
        peak_c = float(temps_c.reshape(-1)[flat_idx])
        mean_c = float(np.mean(temps_c))

        lx = (px + 0.5) / max(1, w)
        ly = (py + 0.5) / max(1, h)
        opt_xy = map_thermal_point_to_optical(lx, ly, cfg.homography_to_optical)

        above = peak_c >= float(cfg.alarm_temp_c)
        decision = self._coalescer.evaluate(
            cam,
            "thermal_hotspot",
            active=above,
            ts=now,
            confidence=min(1.0, max(0.0, (peak_c - cfg.alarm_temp_c) / 40.0 + 0.6)) if above else 0.0,
        )
        return ThermalHotspotResult(
            camera_id=cam,
            peak_temp_c=round(peak_c, 2),
            mean_temp_c=round(mean_c, 2),
            peak_xy_norm=(round(opt_xy[0], 4), round(opt_xy[1], 4)),
            hotspot_confirmed=decision.confirmed,
            emit_alert=decision.emit,
        )
