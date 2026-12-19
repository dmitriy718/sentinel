"""Interaction gate: decides, from boxes only (every inference frame, cheap),
whether anything could need pose. Plan §1.1, R6, F4.

Opens for:

* **proximity** — person pairs whose foot-point distance ÷ mean box height
  < 1.2, or whose closing speed (from Kalman velocities, ÷ box height) is
  > 1.5 h/s while the distance is < 2.5;
* **weapon** — a person whose box, expanded by 20 %, overlaps a validated
  weapon-like box (seen in 2 of the last 3 frames at ≥ 0.25, enabled classes);
* **down** — a person whose box aspect (w/h) rises > 0.6 within 1 s, or whose
  box-top/centre descent (÷ median box height over the prior 1 s) exceeds
  0.6 h/s. Aspect jumps are ignored when the box touches the frame edge or
  another person's box (R6). A down candidate holds the gate until it resolves
  (≤ 10 s);
* **crowd** — ≥ 6 people (only when the camera opted in).

Groups are the connected components of the proximity graph. Group membership
uses tracker ids internally; they never leave the stage.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from sentinel.inference.zones import point_in_polygon
from sentinel.patterns.features import box_kinematic_metrics
from sentinel.patterns.history import BoxHistory
from sentinel.patterns.settings import ZoneSpec

PROXIMITY_RATIO = 1.2
APPROACH_SPEED = 1.5
APPROACH_DISTANCE = 2.5
WEAPON_EXPAND = 0.20
ASPECT_JUMP = 0.6
DESCENT_CANDIDATE = 0.6
DOWN_HOLD_S = 10.0
CROWD_MIN = 6
EDGE_PX = 2.0
WEAPON_FRAMES = 3
WEAPON_MIN_SEEN = 2
SOLO_EGRESS_ACCEL_H_S2 = 0.8
SOLO_ZONE_KINDS = frozenset({"exit_zone", "merchandise", "restricted"})


@dataclass(frozen=True)
class PersonState:
    key: int  # tracker id (internal only)
    box: tuple[float, float, float, float]
    velocity: tuple[float, float] = (0.0, 0.0)  # Kalman centre velocity, px/s
    age_s: float = 0.0
    gate_violation: bool = False

    @property
    def height(self) -> float:
        return max(self.box[3] - self.box[1], 1.0)

    @property
    def foot(self) -> tuple[float, float]:
        return (self.box[0] + self.box[2]) / 2.0, self.box[3]


@dataclass(frozen=True)
class WeaponBox:
    class_name: str
    box: tuple[float, float, float, float]
    confidence: float


@dataclass
class Group:
    members: tuple[int, ...]
    reasons: set[str] = field(default_factory=set)
    weapons: list[WeaponBox] = field(default_factory=list)

    def union_box(self, persons: dict[int, PersonState]) -> tuple[float, float, float, float]:
        boxes = [persons[k].box for k in self.members if k in persons]
        if not boxes:
            return (0.0, 0.0, 0.0, 0.0)
        arr = np.array(boxes)
        return float(arr[:, 0].min()), float(arr[:, 1].min()), float(arr[:, 2].max()), float(arr[:, 3].max())


@dataclass
class GateResult:
    groups: list[Group] = field(default_factory=list)
    down: set[int] = field(default_factory=set)
    crowd: Group | None = None

    @property
    def open(self) -> bool:
        return bool(self.groups or self.down or self.crowd)


def pair_metrics(a: PersonState, b: PersonState) -> tuple[float, float]:
    """(foot distance ÷ mean height, closing speed ÷ mean height in h/s)."""
    mean_h = (a.height + b.height) / 2.0
    fa = np.array(a.foot)
    fb = np.array(b.foot)
    delta = fb - fa
    dist = float(np.hypot(*delta))
    if dist < 1e-6:
        return 0.0, 0.0
    rel_v = np.array(b.velocity) - np.array(a.velocity)
    closing = -float(np.dot(rel_v, delta / dist))
    return dist / mean_h, closing / mean_h


def _overlaps(a, b) -> bool:
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _expand(box, frac: float):
    x1, y1, x2, y2 = box
    dx, dy = (x2 - x1) * frac / 2.0, (y2 - y1) * frac / 2.0
    return x1 - dx, y1 - dy, x2 + dx, y2 + dy


def _components(keys: list[int], edges: list[tuple[int, int]]) -> list[tuple[int, ...]]:
    parent = {k: k for k in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
    groups: dict[int, list[int]] = {}
    for k in keys:
        groups.setdefault(find(k), []).append(k)
    return [tuple(sorted(v)) for _r, v in sorted(groups.items())]


class WeaponValidator:
    """A weapon-like box counts when seen (≥ 0.25) in 2 of the last 3 frames."""

    def __init__(self) -> None:
        self._frames: deque[list[WeaponBox]] = deque(maxlen=WEAPON_FRAMES)

    def update(self, boxes: list[WeaponBox]) -> list[WeaponBox]:
        self._frames.append(list(boxes))
        valid: list[WeaponBox] = []
        frames = list(self._frames)
        for age, frame in enumerate(reversed(frames)):
            for box in frame:
                if any(_same_object(box, v) for v in valid):
                    continue
                seen = sum(1 for other in frames if any(_same_object(box, o) for o in other))
                if seen >= WEAPON_MIN_SEEN:
                    valid.append(box)
            if age >= 1 and valid:
                break
        return valid

    def reset(self) -> None:
        self._frames.clear()


def _same_object(a: WeaponBox, b: WeaponBox) -> bool:
    if a.class_name != b.class_name:
        return False
    acx, acy = (a.box[0] + a.box[2]) / 2, (a.box[1] + a.box[3]) / 2
    bcx, bcy = (b.box[0] + b.box[2]) / 2, (b.box[1] + b.box[3]) / 2
    diag = max(np.hypot(a.box[2] - a.box[0], a.box[3] - a.box[1]), 8.0)
    return float(np.hypot(acx - bcx, acy - bcy)) <= diag


class InteractionGate:
    """Per-camera gate state (box histories, down candidates)."""

    def __init__(self) -> None:
        self.boxes: dict[int, BoxHistory] = {}
        self.down_since: dict[int, float] = {}

    def forget_missing(self, keys: set[int]) -> None:
        for key in list(self.boxes):
            if key not in keys:
                del self.boxes[key]
                self.down_since.pop(key, None)

    def resolve_down(self, key: int) -> None:
        self.down_since.pop(key, None)

    def update(
        self,
        persons: list[PersonState],
        weapons: list[WeaponBox],
        *,
        ts: float,
        frame_w: int,
        frame_h: int,
        crowd_enabled: bool = False,
        zones: Sequence[ZoneSpec] = (),
        solo_enabled: bool = True,
    ) -> GateResult:
        by_key = {p.key: p for p in persons}
        for p in persons:
            self.boxes.setdefault(p.key, BoxHistory()).add(ts, p.box, p.velocity)
        self.forget_missing(set(by_key))

        edges: list[tuple[int, int]] = []
        reasons: dict[tuple[int, int], str] = {}
        keys = sorted(by_key)
        for i, ka in enumerate(keys):
            for kb in keys[i + 1 :]:
                dist, closing = pair_metrics(by_key[ka], by_key[kb])
                if dist < PROXIMITY_RATIO:
                    edges.append((ka, kb))
                    reasons[(ka, kb)] = "proximity"
                elif closing > APPROACH_SPEED and dist < APPROACH_DISTANCE:
                    edges.append((ka, kb))
                    reasons[(ka, kb)] = "approach"

        armed: dict[int, list[WeaponBox]] = {}
        for p in persons:
            zone = _expand(p.box, WEAPON_EXPAND)
            near = [w for w in weapons if _overlaps(zone, w.box)]
            if near:
                armed[p.key] = near

        result = GateResult()
        for key in keys:
            if self._down_candidate(by_key[key], by_key, ts, frame_w, frame_h):
                self.down_since.setdefault(key, ts)
        for key, since in list(self.down_since.items()):
            if ts - since > DOWN_HOLD_S:
                del self.down_since[key]
            else:
                result.down.add(key)

        solo_kinematic: set[int] = set()
        if solo_enabled:
            active_zones = [
                z for z in zones if z.kind in SOLO_ZONE_KINDS and len(z.polygon) >= 3
            ]
            for p in persons:
                if self._solo_kinematic_candidate(p, ts, frame_w, frame_h, active_zones):
                    solo_kinematic.add(p.key)

        grouped: set[int] = set()
        for members in _components(keys, edges):
            if (
                len(members) < 2
                and members[0] not in armed
                and members[0] not in result.down
                and members[0] not in solo_kinematic
            ):
                continue
            group = Group(members=members)
            for a, b in edges:
                if a in members:
                    group.reasons.add(reasons[(a, b)])
            for k in members:
                if k in armed:
                    group.reasons.add("weapon")
                    group.weapons.extend(armed[k])
                if k in result.down:
                    group.reasons.add("down")
                if k in solo_kinematic:
                    group.reasons.add("solo_kinematic")
            result.groups.append(group)
            grouped.update(members)

        if crowd_enabled and len(persons) >= CROWD_MIN:
            result.crowd = Group(members=tuple(keys), reasons={"crowd"})
        return result

    def _solo_kinematic_candidate(
        self,
        p: PersonState,
        ts: float,
        frame_w: int,
        frame_h: int,
        zones: Sequence[ZoneSpec],
    ) -> bool:
        if zones:
            fx = (p.box[0] + p.box[2]) / 2.0 / max(frame_w, 1)
            fy = p.box[3] / max(frame_h, 1)
            for zone in zones:
                if point_in_polygon(fx, fy, [list(pt) for pt in zone.polygon]):
                    return True
        history = self.boxes.get(p.key)
        if history is None:
            return False
        reversals, accel = box_kinematic_metrics(history, ts=ts, lookback=4.0, accel_lookback=1.5)
        return reversals >= 1 or accel >= SOLO_EGRESS_ACCEL_H_S2

    def _down_candidate(self, p: PersonState, by_key: dict[int, PersonState], ts: float, w: int, h: int) -> bool:
        history = self.boxes.get(p.key)
        if history is None:
            return False
        if history.descent_speed(ts) > DESCENT_CANDIDATE:
            return True
        x1, y1, x2, y2 = p.box
        at_edge = x1 <= EDGE_PX or y1 <= EDGE_PX or x2 >= w - EDGE_PX or y2 >= h - EDGE_PX
        touching = any(_overlaps(p.box, o.box) for k, o in by_key.items() if k != p.key)
        if at_edge or touching:
            return False
        return history.aspect_change(ts) > ASPECT_JUMP
