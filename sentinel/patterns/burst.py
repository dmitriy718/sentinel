"""Global pose budget and burst scheduling across cameras (plan §1.1, R1, F2, G3 minors).

* Budget: ``patterns.pose_budget_per_s`` crops per second across all cameras
  (token bucket) and ``patterns.max_burst_cameras`` cameras bursting at once.
* A burst lasts while the camera's gate holds, plus 2 s (a person-down
  candidate holds the gate itself, up to 10 s; see :mod:`.gate`).
* When the burst slots are saturated, priority follows
  :data:`~sentinel.patterns.catalog.BURST_PRIORITY` (person down first, then
  critical-capable multi-person / weapon-like, then contact, then approach);
  a waiting camera with a strictly better priority preempts the worst active one.
* Fair share: each bursting camera gets ``budget / n_bursting`` crops/s, so its
  pose fps is ``min(burst_max_fps, share / crops_per_frame)``. A pattern whose
  minimum fps exceeds that reports ``inactive_low_fps`` (reason ``budget``).
* Thermal: at ``throttle``/``pause`` there are no bursts (reason ``thermal``).
* Main-loop protection: when the loop p95 stays above
  ``patterns.loop_p95_target_ms`` for 10 s, bursts are shed (reason ``load``);
  they return after the p95 stays below 80 % of the target for 30 s.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Callable

import numpy as np

HOLD_S = 2.0
SHED_AFTER_S = 10.0
RESTORE_AFTER_S = 30.0
RESTORE_FRACTION = 0.8
LOOP_WINDOW_S = 10.0
FPS_TOLERANCE = 0.9
THERMAL_LEVELS = frozenset({"throttle", "pause"})


@dataclass(frozen=True)
class BurstDecision:
    in_burst: bool
    pose_now: bool
    target_fps: float
    reason: str | None = None  # why not bursting / not posing (budget|thermal|load|slots)
    preempted: int | None = None  # camera that lost its slot to this one


class BurstScheduler:
    def __init__(
        self,
        *,
        budget_per_s: float = 60.0,
        max_burst_cameras: int = 1,
        burst_max_fps: float = 15.0,
        loop_p95_target_ms: float = 120.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.budget_per_s = float(budget_per_s)
        self.max_burst_cameras = int(max_burst_cameras)
        self.burst_max_fps = float(burst_max_fps)
        self.loop_p95_target_ms = float(loop_p95_target_ms)
        self._clock = clock
        self._tokens = self.budget_per_s * 0.5
        self._tokens_at = clock()
        self._active: dict[int, dict] = {}  # camera -> {until, priority, crops}
        self._last_pose: dict[int, float] = {}
        self._loop: deque[tuple[float, float]] = deque()
        self._loop_p95 = 0.0
        self._loop_p95_at = float("-inf")
        self._above_since: float | None = None
        self._below_since: float | None = None
        self.shed = False
        self.thermal = "normal"
        self.dropped_budget = 0
        self.dropped_thermal = 0
        self.preemptions = 0

    # ── inputs ──────────────────────────────────────────────────────────

    def set_thermal(self, level: str | None) -> None:
        self.thermal = level or "normal"

    def record_loop_ms(self, ms: float) -> None:
        now = self._clock()
        self._loop.append((now, float(ms)))
        while self._loop and now - self._loop[0][0] > LOOP_WINDOW_S:
            self._loop.popleft()
        if now - self._loop_p95_at >= 1.0:
            self._loop_p95_at = now
            self._loop_p95 = float(np.percentile([v for _t, v in self._loop], 95))
            self._update_shed(now)

    @property
    def loop_p95_ms(self) -> float:
        return self._loop_p95

    def _update_shed(self, now: float) -> None:
        target = self.loop_p95_target_ms
        if self._loop_p95 > target:
            self._above_since = self._above_since if self._above_since is not None else now
            self._below_since = None
            if not self.shed and now - self._above_since >= SHED_AFTER_S:
                self.shed = True
        elif self._loop_p95 < target * RESTORE_FRACTION:
            self._below_since = self._below_since if self._below_since is not None else now
            self._above_since = None
            if self.shed and now - self._below_since >= RESTORE_AFTER_S:
                self.shed = False
        else:
            self._above_since = None
            self._below_since = None

    # ── decisions ───────────────────────────────────────────────────────

    def active_cameras(self) -> list[int]:
        now = self._clock()
        return sorted(c for c, s in self._active.items() if s["until"] >= now)

    def in_burst(self, camera_id: int) -> bool:
        state = self._active.get(camera_id)
        return state is not None and state["until"] >= self._clock()

    def blocked_reason(self) -> str | None:
        if self.thermal in THERMAL_LEVELS:
            return "thermal"
        if self.shed:
            return "load"
        if self.max_burst_cameras <= 0:
            return "budget"
        return None

    def forget(self, camera_id: int) -> None:
        self._active.pop(camera_id, None)
        self._last_pose.pop(camera_id, None)

    def request(
        self,
        camera_id: int,
        *,
        wanted: bool,
        priority: int,
        crops: int,
        capture_ts: float,
    ) -> BurstDecision:
        now = self._clock()
        self._expire(now)
        blocked = self.blocked_reason()
        if blocked is not None:
            self._active.pop(camera_id, None)
            if wanted and blocked == "thermal":
                self.dropped_thermal += crops
            return BurstDecision(False, False, 0.0, blocked if wanted else None)
        state = self._active.get(camera_id)
        preempted = None
        if wanted:
            if state is None:
                if len(self._active) >= self.max_burst_cameras:
                    worst = max(self._active, key=lambda c: (self._active[c]["priority"], -c))
                    if self._active[worst]["priority"] > priority:
                        del self._active[worst]
                        preempted = worst
                        self.preemptions += 1
                    else:
                        return BurstDecision(False, False, 0.0, "budget")
                state = self._active[camera_id] = {"until": now + HOLD_S, "priority": priority, "crops": crops}
            state["until"] = now + HOLD_S
            state["priority"] = priority
            state["crops"] = max(1, crops)
        elif state is None:
            return BurstDecision(False, False, 0.0, None)
        target = self.target_fps(camera_id)
        if not wanted or crops <= 0:
            return BurstDecision(True, False, target, None, preempted)
        last = self._last_pose.get(camera_id)
        if last is not None and capture_ts - last < FPS_TOLERANCE / max(target, 1e-6):
            return BurstDecision(True, False, target, None, preempted)
        if not self._take(crops, now):
            self.dropped_budget += crops
            return BurstDecision(True, False, target, "budget", preempted)
        self._last_pose[camera_id] = capture_ts
        return BurstDecision(True, True, target, None, preempted)

    def target_fps(self, camera_id: int) -> float:
        active = self._active
        if camera_id not in active:
            return 0.0
        share = self.budget_per_s / max(1, len(active))
        return float(min(self.burst_max_fps, share / max(1, active[camera_id]["crops"])))

    def _expire(self, now: float) -> None:
        for camera_id in [c for c, s in self._active.items() if s["until"] < now]:
            del self._active[camera_id]

    def _take(self, crops: int, now: float) -> bool:
        capacity = max(self.budget_per_s * 0.5, 16.0)
        self._tokens = min(capacity, self._tokens + (now - self._tokens_at) * self.budget_per_s)
        self._tokens_at = now
        if self._tokens + 1e-9 < crops:
            return False
        self._tokens -= crops
        return True
