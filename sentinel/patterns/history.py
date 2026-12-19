"""Per-person history for the pattern stage (memory only, never persisted).

* :class:`KeypointHistory` — smoothed keypoints of posed frames for one tracked
  person, ~1.5 s ring in capture time. It resets on a gap larger than the
  largest per-pattern ``max_gap`` or on a Kalman Mahalanobis gate violation
  (possible ID swap, plan R6). :meth:`KeypointHistory.segment` returns the most
  recent contiguous run for one pattern's own ``max_gap`` (plan G3, §8): a
  pattern whose window has a larger gap abstains.
* :class:`BoxHistory` — box geometry of every inference frame (no pose
  needed), used by the gate and by box-based features (person-down descent,
  aspect change; plan F4).

The keys of these histories are tracker ids. They exist only in memory inside
the stage and never leave it (no packet, trace line or event carries them).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from sentinel.patterns.catalog import PATTERNS
from sentinel.patterns.smoothing import OneEuroFilter

HISTORY_SECONDS = 4.0
BOX_HISTORY_SECONDS = 5.0
CONF_MIN = 0.3
#: History hard-reset gap: the largest per-pattern max-gap of keypoint patterns.
HARD_RESET_GAP_S = max(spec.max_gap_s for spec in PATTERNS.values() if spec.keypoint_based)


@dataclass(frozen=True)
class PoseSample:
    ts: float
    kps: np.ndarray  # (17, 2) smoothed pixels, NaN where masked
    conf: np.ndarray  # (17,)
    box: tuple[float, float, float, float]


class KeypointHistory:
    def __init__(self, *, seconds: float = HISTORY_SECONDS, reset_gap: float = HARD_RESET_GAP_S) -> None:
        self.seconds = seconds
        self.reset_gap = reset_gap
        self.samples: deque[PoseSample] = deque()
        self._filter = OneEuroFilter()
        self.resets = 0

    def reset(self) -> None:
        self.samples.clear()
        self._filter.reset()
        self.resets += 1

    def add(
        self,
        ts: float,
        keypoints: np.ndarray,
        conf: np.ndarray,
        box: tuple[float, float, float, float],
        *,
        gate_violation: bool = False,
    ) -> None:
        if self.samples and ts <= self.samples[-1].ts:
            return
        if self.samples and (gate_violation or ts - self.samples[-1].ts > self.reset_gap):
            self.reset()
        raw = np.asarray(keypoints, dtype=np.float64).copy()
        conf = np.asarray(conf, dtype=np.float64)
        raw[conf < CONF_MIN] = np.nan
        smooth = self._filter(raw.reshape(-1), ts).reshape(17, 2)
        self.samples.append(PoseSample(ts, smooth, conf, tuple(float(v) for v in box)))
        while self.samples and ts - self.samples[0].ts > self.seconds:
            self.samples.popleft()

    @property
    def last_ts(self) -> float | None:
        return self.samples[-1].ts if self.samples else None

    def segment(self, max_gap: float, duration: float = 1.0, *, now: float | None = None) -> list[PoseSample]:
        """Most recent contiguous run (gaps ≤ ``max_gap``) within ``duration`` seconds.

        Empty when the newest sample is already older than ``max_gap`` at ``now``.
        """
        if not self.samples:
            return []
        items = list(self.samples)
        if now is not None and now - items[-1].ts > max_gap:
            return []
        run = [items[-1]]
        for sample in reversed(items[:-1]):
            if run[-1].ts - sample.ts > max_gap:
                break
            if items[-1].ts - sample.ts > duration:
                break
            run.append(sample)
        run.reverse()
        return run


@dataclass(frozen=True)
class BoxSample:
    ts: float
    box: tuple[float, float, float, float]
    velocity: tuple[float, float]


class BoxHistory:
    """Box geometry of every frame a person was tracked (capture time)."""

    def __init__(self, seconds: float = BOX_HISTORY_SECONDS) -> None:
        self.seconds = seconds
        self.samples: deque[BoxSample] = deque()

    def add(self, ts: float, box, velocity=(0.0, 0.0)) -> None:
        if self.samples and ts <= self.samples[-1].ts:
            return
        self.samples.append(BoxSample(ts, tuple(float(v) for v in box), (float(velocity[0]), float(velocity[1]))))
        while self.samples and ts - self.samples[0].ts > self.seconds:
            self.samples.popleft()

    def window(self, start: float, end: float) -> list[BoxSample]:
        return [s for s in self.samples if start <= s.ts <= end]

    def median_height(self, start: float, end: float) -> float | None:
        heights = [s.box[3] - s.box[1] for s in self.window(start, end)]
        return float(np.median(heights)) if heights else None

    def descent_speed(self, ts: float, *, window: float = 1.0) -> float:
        """Box-top and centre descent ÷ median box height over the prior 1 s, per second (F4).

        Positive = moving down the image. Uses the fastest 0.5 s span inside the window.
        """
        samples = self.window(ts - window, ts)
        if len(samples) < 2:
            return 0.0
        ref = self.median_height(ts - window - 1.0, ts - window) or self.median_height(ts - window, ts)
        if not ref or ref <= 1.0:
            return 0.0
        best = 0.0
        j = 0
        for i in range(len(samples)):
            while samples[i].ts - samples[j].ts > 0.5:
                j += 1
            if i == j:
                continue
            a, b = samples[j], samples[i]
            dt = b.ts - a.ts
            if dt < 0.1:
                continue
            top = b.box[1] - a.box[1]
            centre = (b.box[1] + b.box[3]) / 2 - (a.box[1] + a.box[3]) / 2
            best = max(best, ((top + centre) / 2.0) / ref / dt)
        return best

    def aspect_change(self, ts: float, *, window: float = 1.0) -> float:
        """Rise of the box aspect (w/h) within ``window``: latest minus the prior minimum."""
        samples = self.window(ts - window, ts)
        if len(samples) < 2:
            return 0.0
        aspects = [(s.box[2] - s.box[0]) / max(s.box[3] - s.box[1], 1.0) for s in samples]
        return float(max(0.0, aspects[-1] - min(aspects[:-1])))
