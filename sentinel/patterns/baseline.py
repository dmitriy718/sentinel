"""Per-camera motion baseline for ``motion_zscore`` (plan §1.4, R1, R6).

Running mean/variance (Welford) of group motion energy (mean box-centre speed
of the people in a group, in box heights per second) per camera in three bins:
hour-of-week (168), hour-of-day (24) and global. A z-score uses the most
specific bin with ≥ 30 samples; with fewer than 30 samples overall it is 0
(neutral). z is clipped to ±5. Hours are UTC (the inference host does not know
the site's timezone; bins are consistent either way).

Updates are sampled at most once per second per camera and are skipped for
60 s after a pattern event on that camera ("alert windows excluded").

State lives in memory and is flushed every 60 s to the main Redis as JSON at
``sentinel:patterns:baseline:<camera_id>`` (scalars only), and loaded back on
first use, best effort.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import dataclass
from typing import Callable

logger = logging.getLogger(__name__)

MIN_SAMPLES = 30
Z_CLIP = 5.0
SAMPLE_INTERVAL_S = 1.0
EXCLUDE_AFTER_EVENT_S = 60.0
FLUSH_INTERVAL_S = 60.0
KEY_PREFIX = "sentinel:patterns:baseline:"
KEY_TTL_S = 30 * 24 * 3600


@dataclass
class _Stat:
    n: int = 0
    mean: float = 0.0
    m2: float = 0.0

    def add(self, x: float) -> None:
        self.n += 1
        delta = x - self.mean
        self.mean += delta / self.n
        self.m2 += delta * (x - self.mean)

    @property
    def std(self) -> float:
        return math.sqrt(self.m2 / (self.n - 1)) if self.n > 1 else 0.0

    def to_list(self) -> list[float]:
        return [self.n, self.mean, self.m2]

    @classmethod
    def from_list(cls, data) -> _Stat:
        return cls(int(data[0]), float(data[1]), float(data[2]))


def _bins(ts: float) -> tuple[str, str]:
    t = time.gmtime(ts)
    return f"w{t.tm_wday * 24 + t.tm_hour}", f"d{t.tm_hour}"


class CameraBaseline:
    def __init__(self) -> None:
        self.stats: dict[str, _Stat] = {}
        self.last_sample = -math.inf
        self.excluded_until = -math.inf
        self.dirty = False

    def update(self, ts: float, energy: float, now: float) -> bool:
        if now < self.excluded_until or now - self.last_sample < SAMPLE_INTERVAL_S:
            return False
        if not math.isfinite(energy):
            return False
        self.last_sample = now
        week, day = _bins(ts)
        for key in (week, day, "g"):
            self.stats.setdefault(key, _Stat()).add(energy)
        self.dirty = True
        return True

    def zscore(self, ts: float, energy: float) -> float:
        week, day = _bins(ts)
        for key in (week, day, "g"):
            stat = self.stats.get(key)
            if stat is not None and stat.n >= MIN_SAMPLES:
                std = max(stat.std, 1e-3)
                return float(max(-Z_CLIP, min(Z_CLIP, (energy - stat.mean) / std)))
        return 0.0

    def to_json(self) -> str:
        return json.dumps({k: v.to_list() for k, v in self.stats.items()}, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw) -> CameraBaseline:
        baseline = cls()
        data = json.loads(raw)
        if isinstance(data, dict):
            for key, value in data.items():
                if isinstance(key, str) and isinstance(value, list) and len(value) == 3:
                    baseline.stats[key] = _Stat.from_list(value)
        return baseline


class MotionBaseline:
    """All cameras' baselines with a periodic flush to the main Redis."""

    def __init__(self, redis_client=None, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._redis = redis_client
        self._clock = clock
        self._cameras: dict[int, CameraBaseline] = {}
        self._flushed_at = clock()
        self.flush_errors = 0

    def camera(self, camera_id: int) -> CameraBaseline:
        baseline = self._cameras.get(camera_id)
        if baseline is None:
            baseline = CameraBaseline()
            if self._redis is not None:
                try:
                    raw = self._redis.get(f"{KEY_PREFIX}{int(camera_id)}")
                    if raw:
                        baseline = CameraBaseline.from_json(raw)
                except Exception:
                    logger.debug("Could not load motion baseline for camera %s", camera_id, exc_info=True)
            self._cameras[camera_id] = baseline
        return baseline

    def observe(self, camera_id: int, ts: float, energy: float) -> float:
        """z-score of ``energy`` against the baseline, then (rate-limited) update."""
        baseline = self.camera(camera_id)
        z = baseline.zscore(ts, energy)
        baseline.update(ts, energy, self._clock())
        return z

    def exclude(self, camera_id: int) -> None:
        self.camera(camera_id).excluded_until = self._clock() + EXCLUDE_AFTER_EVENT_S

    def forget(self, camera_id: int) -> None:
        self._cameras.pop(camera_id, None)

    def maybe_flush(self, *, force: bool = False) -> None:
        now = self._clock()
        if self._redis is None or (not force and now - self._flushed_at < FLUSH_INTERVAL_S):
            return
        self._flushed_at = now
        for camera_id, baseline in self._cameras.items():
            if not baseline.dirty:
                continue
            try:
                self._redis.set(f"{KEY_PREFIX}{int(camera_id)}", baseline.to_json(), ex=KEY_TTL_S)
                baseline.dirty = False
            except Exception:
                self.flush_errors += 1
                logger.debug("Could not flush motion baseline", exc_info=True)
