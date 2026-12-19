"""Online streaming risk drift monitor for sequential e-process & conformal scoring.

Tracks per-``(camera_id, pattern)`` streaming telemetry without ever storing raw
frames, boxes, tracker IDs, or biometric identifiers:
1. Rolling out-of-distribution (OOD) abstention rate over the last ``window_size``
   observations.
2. Conformal ``alpha_t`` floor pressure (sustained ``alpha_t <= alpha_floor_ratio * alpha_target``).
3. Two-sided Page-Hinkley change-point statistic on ``eta_eff`` detecting upward
   or downward score distribution shifts.

Strict privacy invariant: this module operates solely on scalar risk telemetry
and never imports ``sentinel.faces.*`` or biometric identity modules.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

DriftState = Literal["nominal", "warning", "recalibration_recommended"]

DRIFT_NOMINAL = 0
DRIFT_WARNING = 1
DRIFT_RECALIBRATION_RECOMMENDED = 2

DRIFT_STATE_TO_CODE: dict[DriftState, int] = {
    "nominal": DRIFT_NOMINAL,
    "warning": DRIFT_WARNING,
    "recalibration_recommended": DRIFT_RECALIBRATION_RECOMMENDED,
}
DRIFT_CODE_TO_STATE: dict[int, DriftState] = {
    DRIFT_NOMINAL: "nominal",
    DRIFT_WARNING: "warning",
    DRIFT_RECALIBRATION_RECOMMENDED: "recalibration_recommended",
}

DEFAULT_DRIFT_WINDOW_SIZE = 128
DEFAULT_OOD_WARN_RATE = 0.15
DEFAULT_OOD_RECAL_RATE = 0.35
DEFAULT_ALPHA_FLOOR_RATIO = 0.25
DEFAULT_PH_DELTA = 0.05
DEFAULT_PH_WARN_LAMBDA = 4.0
DEFAULT_PH_RECAL_LAMBDA = 8.0


@dataclass(frozen=True)
class DriftSnapshot:
    """Point-in-time drift classification for a single ``(camera_id, pattern)`` stream."""

    camera_id: int
    pattern: str
    state: DriftState
    state_code: int
    ood_rate: float
    alpha_floor_pressure: bool
    alpha_t: float
    alpha_target: float
    ph_statistic: float
    mean_shift: float
    observations: int
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "camera_id": int(self.camera_id),
            "pattern": self.pattern,
            "state": self.state,
            "state_code": int(self.state_code),
            "ood_rate": round(float(self.ood_rate), 4),
            "alpha_floor_pressure": bool(self.alpha_floor_pressure),
            "alpha_t": round(float(self.alpha_t), 6),
            "alpha_target": round(float(self.alpha_target), 6),
            "ph_statistic": round(float(self.ph_statistic), 4),
            "mean_shift": round(float(self.mean_shift), 4),
            "observations": int(self.observations),
            "reasons": list(self.reasons),
        }


@dataclass
class _StreamDriftState:
    window_size: int
    ood_window: deque[int] = field(init=False)
    eta_window: deque[float] = field(init=False)
    observations: int = 0
    ph_count: int = 0
    running_mean: float = 0.0
    baseline_m2: float = 0.0
    baseline_std: float = 0.0
    m_pos: float = 0.0
    min_m_pos: float = 0.0
    m_neg: float = 0.0
    min_m_neg: float = 0.0
    alpha_floor_streak: int = 0
    last_alpha_t: float = 0.05
    last_alpha_target: float = 0.05
    last_snapshot: DriftSnapshot | None = None

    def __post_init__(self) -> None:
        self.ood_window = deque(maxlen=self.window_size)
        self.eta_window = deque(maxlen=self.window_size)


class RiskDriftMonitor:
    """Online streaming drift monitor across ``(camera_id, pattern)`` risk streams."""

    def __init__(
        self,
        window_size: int = DEFAULT_DRIFT_WINDOW_SIZE,
        ood_warn_rate: float = DEFAULT_OOD_WARN_RATE,
        ood_recal_rate: float = DEFAULT_OOD_RECAL_RATE,
        alpha_floor_ratio: float = DEFAULT_ALPHA_FLOOR_RATIO,
        ph_delta: float = DEFAULT_PH_DELTA,
        ph_warn_lambda: float = DEFAULT_PH_WARN_LAMBDA,
        ph_recal_lambda: float = DEFAULT_PH_RECAL_LAMBDA,
        *,
        min_observations: int = 8,
        alpha_floor_warn_streak: int = 3,
        alpha_floor_recal_streak: int = 8,
    ) -> None:
        if int(window_size) < 4:
            raise ValueError("window_size must be >= 4")
        if not (0.0 < float(ood_warn_rate) <= float(ood_recal_rate) <= 1.0):
            raise ValueError("Require 0 < ood_warn_rate <= ood_recal_rate <= 1")
        if not (0.0 < float(alpha_floor_ratio) <= 1.0):
            raise ValueError("alpha_floor_ratio must be in (0, 1]")
        if float(ph_delta) < 0.0 or not math.isfinite(float(ph_delta)):
            raise ValueError("ph_delta must be finite and >= 0")
        if not (0.0 < float(ph_warn_lambda) <= float(ph_recal_lambda)):
            raise ValueError("Require 0 < ph_warn_lambda <= ph_recal_lambda")
        if int(min_observations) < 1:
            raise ValueError("min_observations must be >= 1")
        if int(alpha_floor_warn_streak) < 1 or int(alpha_floor_recal_streak) < int(alpha_floor_warn_streak):
            raise ValueError("Require 1 <= alpha_floor_warn_streak <= alpha_floor_recal_streak")

        self.window_size = int(window_size)
        self.ood_warn_rate = float(ood_warn_rate)
        self.ood_recal_rate = float(ood_recal_rate)
        self.alpha_floor_ratio = float(alpha_floor_ratio)
        self.ph_delta = float(ph_delta)
        self.ph_warn_lambda = float(ph_warn_lambda)
        self.ph_recal_lambda = float(ph_recal_lambda)
        self.min_observations = int(min_observations)
        self.alpha_floor_warn_streak = int(alpha_floor_warn_streak)
        self.alpha_floor_recal_streak = int(alpha_floor_recal_streak)

        self._streams: dict[tuple[int, str], _StreamDriftState] = {}
        self._lock = threading.RLock()

    def _effective_min_observations(self) -> int:
        return min(self.min_observations, max(4, self.window_size // 2))

    def observe(
        self,
        camera_id: int,
        pattern: str,
        eta_eff: float = 0.0,
        *,
        is_ood: bool = False,
        alpha_t: float = 0.05,
        alpha_target: float = 0.05,
    ) -> DriftSnapshot:
        """Ingest one streaming risk observation and return the updated :class:`DriftSnapshot`."""
        cam_id = int(camera_id)
        pat = str(pattern)
        ood_flag = bool(is_ood)
        a_target = float(alpha_target) if math.isfinite(float(alpha_target)) and float(alpha_target) > 0.0 else 0.05
        a_t = float(alpha_t) if math.isfinite(float(alpha_t)) and float(alpha_t) >= 0.0 else a_target
        eta_val = float(eta_eff)

        with self._lock:
            key = (cam_id, pat)
            st = self._streams.get(key)
            if st is None:
                st = _StreamDriftState(window_size=self.window_size)
                self._streams[key] = st

            st.observations += 1
            st.ood_window.append(1 if ood_flag else 0)
            st.last_alpha_t = a_t
            st.last_alpha_target = a_target

            # 1. Rolling OOD abstention rate
            ood_rate = sum(st.ood_window) / len(st.ood_window)

            # 2. Conformal alpha_t floor pressure
            floor_bound = self.alpha_floor_ratio * a_target
            if a_t <= floor_bound + 1e-12:
                st.alpha_floor_streak += 1
            else:
                st.alpha_floor_streak = 0
            alpha_floor_pressure = st.alpha_floor_streak >= self.alpha_floor_warn_streak

            # 3. Two-sided Huberized, baseline-variance-calibrated Page-Hinkley detector on eta_eff
            if (not ood_flag) and math.isfinite(eta_val):
                st.ph_count += 1
                delta_x = eta_val - st.running_mean
                st.running_mean += delta_x / st.ph_count
                baseline_warmup = min(16, max(6, self.window_size // 4))
                if st.ph_count <= baseline_warmup:
                    st.baseline_m2 += delta_x * (eta_val - st.running_mean)
                    if st.ph_count >= 2:
                        st.baseline_std = math.sqrt(max(0.0, st.baseline_m2 / (st.ph_count - 1)))
                if st.ph_count >= 4:
                    scale = max(1.0, st.baseline_std)
                    z_std = st.baseline_std / scale
                    eff_delta = self.ph_delta + 0.75 * z_std
                    z_res = max(-3.0, min(3.0, (eta_val - st.running_mean) / scale))
                    st.m_pos += z_res - eff_delta
                    if st.m_pos < st.min_m_pos:
                        st.min_m_pos = st.m_pos
                    st.m_neg += -z_res - eff_delta
                    if st.m_neg < st.min_m_neg:
                        st.min_m_neg = st.m_neg
                st.eta_window.append(eta_val)

            ph_pos = max(0.0, st.m_pos - st.min_m_pos)
            ph_neg = max(0.0, st.m_neg - st.min_m_neg)
            ph_stat = max(ph_pos, ph_neg)

            if len(st.eta_window) >= 8:
                recent_n = max(4, len(st.eta_window) // 4)
                recent_slice = list(st.eta_window)[-recent_n:]
                mean_shift = (sum(recent_slice) / len(recent_slice)) - st.running_mean
            else:
                mean_shift = 0.0

            min_obs = self._effective_min_observations()
            state_code = DRIFT_NOMINAL
            reasons: list[str] = []

            if st.observations >= min_obs:
                if ood_rate >= self.ood_recal_rate:
                    state_code = max(state_code, DRIFT_RECALIBRATION_RECOMMENDED)
                    reasons.append(f"ood_rate_recalibration:{ood_rate:.2f}>={self.ood_recal_rate:.2f}")
                elif ood_rate >= self.ood_warn_rate:
                    state_code = max(state_code, DRIFT_WARNING)
                    reasons.append(f"ood_rate_warning:{ood_rate:.2f}>={self.ood_warn_rate:.2f}")

            if st.alpha_floor_streak >= self.alpha_floor_recal_streak:
                state_code = max(state_code, DRIFT_RECALIBRATION_RECOMMENDED)
                reasons.append(
                    f"alpha_floor_sustained:alpha_t={a_t:.4f}<=ratio*{a_target:.4f}({st.alpha_floor_streak})"
                )
            elif alpha_floor_pressure:
                state_code = max(state_code, DRIFT_WARNING)
                reasons.append(
                    f"alpha_floor_pressure:alpha_t={a_t:.4f}<=ratio*{a_target:.4f}({st.alpha_floor_streak})"
                )

            if st.ph_count >= min_obs:
                if ph_stat >= self.ph_recal_lambda:
                    state_code = max(state_code, DRIFT_RECALIBRATION_RECOMMENDED)
                    reasons.append(f"page_hinkley_recalibration:{ph_stat:.2f}>={self.ph_recal_lambda:.2f}")
                elif ph_stat >= self.ph_warn_lambda:
                    state_code = max(state_code, DRIFT_WARNING)
                    reasons.append(f"page_hinkley_warning:{ph_stat:.2f}>={self.ph_warn_lambda:.2f}")

            snap = DriftSnapshot(
                camera_id=cam_id,
                pattern=pat,
                state=DRIFT_CODE_TO_STATE[state_code],
                state_code=state_code,
                ood_rate=ood_rate,
                alpha_floor_pressure=alpha_floor_pressure,
                alpha_t=a_t,
                alpha_target=a_target,
                ph_statistic=ph_stat,
                mean_shift=mean_shift,
                observations=st.observations,
                reasons=tuple(reasons),
            )
            st.last_snapshot = snap
            return snap

    def snapshot(self, camera_id: int, pattern: str) -> DriftSnapshot:
        """Return latest :class:`DriftSnapshot` for ``(camera_id, pattern)`` (or nominal default)."""
        cam_id = int(camera_id)
        pat = str(pattern)
        with self._lock:
            st = self._streams.get((cam_id, pat))
            if st is not None and st.last_snapshot is not None:
                return st.last_snapshot
        return DriftSnapshot(
            camera_id=cam_id,
            pattern=pat,
            state="nominal",
            state_code=DRIFT_NOMINAL,
            ood_rate=0.0,
            alpha_floor_pressure=False,
            alpha_t=0.05,
            alpha_target=0.05,
            ph_statistic=0.0,
            mean_shift=0.0,
            observations=0,
            reasons=(),
        )

    def summary(self, *, camera_ids: Sequence[int] | None = None) -> dict[str, Any]:
        """Return aggregated drift telemetry grouped by camera ID and pattern."""
        allowed = {int(c) for c in camera_ids} if camera_ids is not None else None
        with self._lock:
            grouped: dict[int, dict[str, DriftSnapshot]] = {}
            for (cam_id, pat), st in sorted(self._streams.items()):
                if allowed is not None and cam_id not in allowed:
                    continue
                if st.last_snapshot is None:
                    continue
                grouped.setdefault(cam_id, {})[pat] = st.last_snapshot

        overall_code = DRIFT_NOMINAL
        cameras_out: dict[str, dict[str, Any]] = {}
        for cam_id, pat_map in sorted(grouped.items()):
            cam_code = max((s.state_code for s in pat_map.values()), default=DRIFT_NOMINAL)
            overall_code = max(overall_code, cam_code)
            cameras_out[str(cam_id)] = {
                "state": DRIFT_CODE_TO_STATE[cam_code],
                "state_code": cam_code,
                "patterns": {pat: snap.to_dict() for pat, snap in sorted(pat_map.items())},
            }

        return {
            "overall_state": DRIFT_CODE_TO_STATE[overall_code],
            "overall_state_code": overall_code,
            "cameras": cameras_out,
        }

    def reset(self, camera_id: int | None = None, pattern: str | None = None) -> None:
        """Reset all drift streams, all patterns for *camera_id*, or a single ``(camera_id, pattern)``."""
        with self._lock:
            if camera_id is None:
                self._streams.clear()
                return
            cam_id = int(camera_id)
            if pattern is not None:
                self._streams.pop((cam_id, str(pattern)), None)
                return
            for key in [k for k in self._streams if k[0] == cam_id]:
                del self._streams[key]


__all__ = [
    "DEFAULT_ALPHA_FLOOR_RATIO",
    "DEFAULT_DRIFT_WINDOW_SIZE",
    "DEFAULT_OOD_RECAL_RATE",
    "DEFAULT_OOD_WARN_RATE",
    "DEFAULT_PH_DELTA",
    "DEFAULT_PH_RECAL_LAMBDA",
    "DEFAULT_PH_WARN_LAMBDA",
    "DRIFT_CODE_TO_STATE",
    "DRIFT_NOMINAL",
    "DRIFT_RECALIBRATION_RECOMMENDED",
    "DRIFT_STATE_TO_CODE",
    "DRIFT_WARNING",
    "DriftSnapshot",
    "DriftState",
    "RiskDriftMonitor",
]
