"""Pattern scoring: standardized logistic regression with catalog priors
(plan §1.4, R4, R6, F10).

``score = σ(b + Σ wᵢ · zᵢ)`` with ``zᵢ = clip((xᵢ − μᵢ) / σᵢ, ±5)`` using the
hand-set priors in :mod:`sentinel.patterns.catalog` (**uncalibrated**). An
approved site calibration changes this:

* ``platt`` — ``σ(scale · logit + bias)`` (bias + global scale only);
* ``full`` — ``σ(scale · (bias + Σ w'ᵢ · zᵢ))`` with refit weights ``w'``
  (missing weights fall back to the prior).

Threshold = pattern base threshold + sensitivity offset, clipped to
[0.05, 0.95]. Contributing signals are the top-3 ``|wᵢ zᵢ|`` terms, sent as
names + coarse levels (low < 1 ≤ medium < 2 ≤ high), never raw numbers.

:class:`EventGate` turns per-frame scores into events: a pattern fires when its
score stays ≥ threshold for ≥ ``persistence_ms`` of capture time; then a
per-camera, per-pattern cooldown applies (escalation to a higher stage always
bypasses it) and shadow events are capped per camera-hour.
"""

from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from sentinel.patterns.catalog import (
    FEATURE_ALLOWLIST,
    PATTERNS,
    SENSITIVITY_OFFSET,
    STAGE_RANK,
    PatternSpec,
)
from sentinel.patterns.settings import CalibrationParams

Z_CLIP = 5.0
SIGNAL_COUNT = 3


@dataclass(frozen=True)
class Signal:
    name: str
    level: str


@dataclass(frozen=True)
class ScoreResult:
    pattern: str
    score: float
    threshold: float
    signals: tuple[Signal, ...]
    calibrated: bool
    features: dict[str, float] = field(default_factory=dict)

    @property
    def over(self) -> bool:
        return self.score >= self.threshold


def threshold_for(spec: PatternSpec, sensitivity: str) -> float:
    offset = SENSITIVITY_OFFSET.get(sensitivity, 0.0)
    return float(min(0.95, max(0.05, spec.base_threshold + offset)))


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def _level(contribution: float) -> str:
    c = abs(contribution)
    return "low" if c < 1.0 else "medium" if c < 2.0 else "high"


def score_pattern(
    pattern: str,
    features: dict[str, float],
    *,
    sensitivity: str = "standard",
    calibration: CalibrationParams | None = None,
    mean_override: dict[str, float] | None = None,
) -> ScoreResult:
    """Score one feature vector. Raises ``ValueError`` on non-allowlisted keys."""
    spec = PATTERNS[pattern]
    for key in features:
        if key not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
    missing = [k for k in spec.priors if k not in features]
    if missing:
        raise ValueError(f"missing features for {pattern}: {missing}")
    weights = {k: p.weight for k, p in spec.priors.items()}
    bias = spec.bias
    if calibration is not None and calibration.kind == "full" and calibration.weights:
        weights.update({k: float(v) for k, v in calibration.weights.items() if k in weights})
        bias = calibration.bias
    contributions: dict[str, float] = {}
    for key, prior in spec.priors.items():
        mean = (mean_override or {}).get(key, prior.mean)
        z = (float(features[key]) - mean) / prior.std
        z = max(-Z_CLIP, min(Z_CLIP, z))
        contributions[key] = weights[key] * z
    logit = bias + sum(contributions.values())
    if calibration is not None:
        if calibration.kind == "full" and calibration.weights:
            logit = calibration.scale * logit
        else:
            logit = calibration.scale * logit + calibration.bias
    ranked = sorted(contributions.items(), key=lambda kv: (-abs(kv[1]), kv[0]))[:SIGNAL_COUNT]
    return ScoreResult(
        pattern=pattern,
        score=_sigmoid(logit),
        threshold=threshold_for(spec, sensitivity),
        signals=tuple(Signal(name, _level(c)) for name, c in ranked),
        calibrated=calibration is not None,
        features={k: float(v) for k, v in features.items()},
    )


@dataclass
class _Persist:
    since: float | None = None
    last_ts: float = -math.inf


@dataclass(frozen=True)
class FireDecision:
    fire: bool
    reason: str  # "fire" | "persisting" | "below" | "cooldown" | "shadow_cap"
    escalation: bool = False


class EventGate:
    """Persistence, cooldown (escalation bypass) and shadow cap for one camera."""

    def __init__(
        self,
        *,
        cooldown_s: float = 30.0,
        shadow_cap_per_hour: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cooldown_s = float(cooldown_s)
        self.shadow_cap = int(shadow_cap_per_hour)
        self._clock = clock
        self._persist: dict[tuple[str, frozenset], _Persist] = {}
        self._last_fire: dict[str, tuple[float, int]] = {}
        self._shadow: deque[float] = deque()
        self.suppressed_cooldown = 0
        self.suppressed_shadow_cap = 0

    def observe(
        self,
        result: ScoreResult,
        *,
        group: frozenset,
        capture_ts: float,
        stage: str,
        shadow: bool,
        max_gap_s: float,
    ) -> FireDecision:
        spec = PATTERNS[result.pattern]
        key = (result.pattern, group)
        state = self._persist.setdefault(key, _Persist())
        if not result.over:
            state.since = None
            state.last_ts = capture_ts
            return FireDecision(False, "below")
        if state.since is None or capture_ts - state.last_ts > max_gap_s:
            state.since = capture_ts
        state.last_ts = capture_ts
        if (capture_ts - state.since) * 1000.0 < spec.persistence_ms:
            return FireDecision(False, "persisting")
        now = self._clock()
        rank = STAGE_RANK[stage]
        last = self._last_fire.get(result.pattern)
        escalation = last is not None and rank > last[1] and now - last[0] < self.cooldown_s
        if last is not None and now - last[0] < self.cooldown_s and not escalation:
            self.suppressed_cooldown += 1
            return FireDecision(False, "cooldown")
        if shadow:
            while self._shadow and now - self._shadow[0] > 3600.0:
                self._shadow.popleft()
            if len(self._shadow) >= self.shadow_cap:
                self.suppressed_shadow_cap += 1
                return FireDecision(False, "shadow_cap")
            self._shadow.append(now)
        self._last_fire[result.pattern] = (now, rank)
        state.since = None
        return FireDecision(True, "fire", escalation)

    def prune(self, live_groups: set[tuple[str, frozenset]]) -> None:
        for key in [k for k in self._persist if k not in live_groups]:
            del self._persist[key]
