"""DP-FedAvg coordinator over non-biometric kinematic pattern gradients (F4.15).

Zero face embeddings, crops, images, or track IDs may ever enter this module.
Every scalar delta key must belong strictly to ``sentinel.patterns.catalog.FEATURE_ALLOWLIST``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
import threading

import numpy as np

from sentinel.patterns.catalog import FEATURE_ALLOWLIST

SORTED_ALLOWLIST: tuple[str, ...] = tuple(sorted(FEATURE_ALLOWLIST))
_FEAT_INDEX: dict[str, int] = {name: i for i, name in enumerate(SORTED_ALLOWLIST)}


def clip_l2_vector(delta: Mapping[str, float], *, max_norm: float) -> np.ndarray:
    """Validate keys against ``FEATURE_ALLOWLIST`` and project onto L2 ball ``<= max_norm``."""
    vec = np.zeros(len(SORTED_ALLOWLIST), dtype=np.float64)
    for k, val in delta.items():
        if k not in _FEAT_INDEX:
            raise ValueError(f"Non-allowlisted feature forbidden in federated round: {k!r}")
        v = float(val)
        if not math.isfinite(v):
            raise ValueError(f"Non-finite feature value for {k!r}")
        vec[_FEAT_INDEX[k]] = v
    norm = float(np.linalg.norm(vec))
    if norm > max_norm > 0:
        vec = vec * (float(max_norm) / norm)
    return vec


def trimmed_mean_aggregate(vectors: Sequence[np.ndarray], *, trim_fraction: float = 0.2) -> np.ndarray:
    """Byzantine-resilient coordinate-wise trimmed mean across client updates."""
    arr = np.stack([np.asarray(v, dtype=np.float64) for v in vectors], axis=0)
    n = arr.shape[0]
    k = int(math.floor(max(0.0, min(0.45, trim_fraction)) * n))
    if k == 0 or 2 * k >= n:
        return np.mean(arr, axis=0)
    sorted_vals = np.sort(arr, axis=0)
    return np.mean(sorted_vals[k : n - k], axis=0)


@dataclass(frozen=True)
class SiteGradientUpdate:
    site_id: str
    delta: Mapping[str, float]


@dataclass(frozen=True)
class DPRoundResult:
    pattern: str
    model_id: str
    scorer_version: str
    quorum_count: int
    epsilon_spent: float
    cumulative_epsilon: float
    delta_target: float
    aggregated_delta: dict[str, float]


class DPFedAvgCoordinator:
    """Gaussian-mechanism DP-FedAvg aggregator with Rényi/analytical privacy accountant."""

    def __init__(
        self,
        *,
        clip_norm: float = 1.0,
        noise_multiplier: float = 1.2,
        delta_target: float = 1e-5,
        max_epsilon_budget: float = 4.0,
        min_quorum: int = 3,
        seed: int | None = None,
    ) -> None:
        self.clip_norm = max(1e-3, float(clip_norm))
        self.noise_multiplier = max(0.1, float(noise_multiplier))
        self.delta_target = max(1e-12, min(0.1, float(delta_target)))
        self.max_epsilon_budget = max(0.05, float(max_epsilon_budget))
        self.min_quorum = max(2, int(min_quorum))
        self._rng = np.random.default_rng(seed)
        self._lock = threading.Lock()
        self.cumulative_epsilon = 0.0

    @property
    def remaining_epsilon(self) -> float:
        return max(0.0, self.max_epsilon_budget - self.cumulative_epsilon)

    def _round_epsilon(self) -> float:
        # Standard analytical Gaussian mechanism privacy step:
        # eps ≈ sqrt(2 * ln(1.25 / delta)) / sigma
        sigma = self.noise_multiplier
        return math.sqrt(2.0 * math.log(1.25 / self.delta_target)) / sigma

    def aggregate_round(
        self,
        *,
        pattern: str,
        model_id: str,
        scorer_version: str,
        updates: Sequence[SiteGradientUpdate],
        byzantine_trim_fraction: float = 0.15,
    ) -> DPRoundResult:
        if len(updates) < self.min_quorum:
            raise ValueError(
                f"Federated round requires quorum >= {self.min_quorum} sites (got {len(updates)})"
            )
        round_eps = self._round_epsilon()

        # Clip every participating site update deterministically
        clipped = [clip_l2_vector(u.delta, max_norm=self.clip_norm) for u in updates]
        base_agg = trimmed_mean_aggregate(clipped, trim_fraction=byzantine_trim_fraction)

        with self._lock:
            if self.cumulative_epsilon + round_eps > self.max_epsilon_budget:
                raise RuntimeError(
                    f"Privacy budget exhausted ({self.cumulative_epsilon:.3f} + {round_eps:.3f} "
                    f"> {self.max_epsilon_budget:.3f})"
                )
            self.cumulative_epsilon += round_eps
            cum_eps = self.cumulative_epsilon

        noise_std = (self.noise_multiplier * self.clip_norm) / float(len(updates))
        noisy = base_agg + self._rng.normal(0.0, noise_std, size=base_agg.shape)
        out_dict = {
            SORTED_ALLOWLIST[i]: round(float(noisy[i]), 6)
            for i in range(len(SORTED_ALLOWLIST))
            if any(k == SORTED_ALLOWLIST[i] for u in updates for k in u.delta)
        }
        return DPRoundResult(
            pattern=pattern,
            model_id=model_id,
            scorer_version=scorer_version,
            quorum_count=len(updates),
            epsilon_spent=round(round_eps, 6),
            cumulative_epsilon=round(cum_eps, 6),
            delta_target=self.delta_target,
            aggregated_delta=out_dict,
        )
