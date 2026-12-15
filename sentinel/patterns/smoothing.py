"""One-Euro smoothing of keypoint trajectories (plan R6), applied before any
differentiation (speeds, accelerations).

The One-Euro filter (Casiez, Roussel, Vogel, CHI 2012) is a first-order
low-pass filter whose cutoff rises with speed: slow motion is smoothed hard
(jitter removed), fast motion follows closely (little lag on a fast arm
movement). It runs on real capture timestamps, so uneven frame intervals are
handled exactly.

Documented parameters (pixel units, 256×192 crops of people 100–600 px tall):

* ``min_cutoff = 1.5 Hz`` — cutoff at rest; removes the ±1–2 px keypoint jitter.
* ``beta = 0.01`` — cutoff grows by 1 Hz per 100 px/s of speed (a 1500 px/s
  wrist movement is filtered at ~16.5 Hz, i.e. nearly unfiltered).
* ``d_cutoff = 1.0 Hz`` — cutoff of the speed estimate that drives ``beta``.

Masked keypoints (``NaN``) are not fed to the filter; the filter for that
coordinate keeps its state and restarts from the next valid value after a gap.
"""

from __future__ import annotations

import math

import numpy as np

MIN_CUTOFF_HZ = 1.5
BETA = 0.01
D_CUTOFF_HZ = 1.0


def _alpha(cutoff: np.ndarray | float, dt: float) -> np.ndarray | float:
    tau = 1.0 / (2.0 * math.pi * cutoff)
    return 1.0 / (1.0 + tau / dt)


class OneEuroFilter:
    """Vectorized One-Euro filter over a fixed-shape array of coordinates."""

    def __init__(
        self,
        *,
        min_cutoff: float = MIN_CUTOFF_HZ,
        beta: float = BETA,
        d_cutoff: float = D_CUTOFF_HZ,
    ) -> None:
        self.min_cutoff = float(min_cutoff)
        self.beta = float(beta)
        self.d_cutoff = float(d_cutoff)
        self._x: np.ndarray | None = None
        self._dx: np.ndarray | None = None
        self._t: float | None = None

    def reset(self) -> None:
        self._x = self._dx = None
        self._t = None

    def __call__(self, value: np.ndarray, ts: float) -> np.ndarray:
        value = np.asarray(value, dtype=np.float64)
        valid = np.isfinite(value)
        if self._x is None or self._t is None:
            self._x = np.where(valid, value, np.nan)
            self._dx = np.zeros_like(value)
            self._t = ts
            return self._x.copy()
        dt = ts - self._t
        if dt <= 0:
            return self._x.copy()
        self._t = ts
        prev = self._x
        fresh = valid & ~np.isfinite(prev)  # first valid value after a gap: restart
        both = valid & np.isfinite(prev)
        dx = np.zeros_like(value)
        dx[both] = (value[both] - prev[both]) / dt
        a_d = _alpha(self.d_cutoff, dt)
        dx_hat = np.where(both, a_d * dx + (1 - a_d) * self._dx, 0.0)
        cutoff = self.min_cutoff + self.beta * np.abs(dx_hat)
        a = _alpha(cutoff, dt)
        out = prev.copy()
        out[both] = a[both] * value[both] + (1 - a[both]) * prev[both]
        out[fresh] = value[fresh]
        self._x = out
        self._dx = np.where(valid, dx_hat, self._dx)
        result = out.copy()
        result[~valid] = np.nan
        return result
