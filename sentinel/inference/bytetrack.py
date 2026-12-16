"""ByteTrack-style multi-object tracker (numpy only, no scipy).

Plan D6/R1/F3 (``docs/superpowers/specs/2026-12-15-early-warning-implementation-plan.md``):

* Constant-velocity Kalman filter on ``(cx, cy, a, h)`` (centre, aspect w/h,
  height) with **per-second** velocities. ``F`` and ``Q`` are built from the
  real time between frames (``dt`` from capture timestamps), so a camera at
  6 fps and one at 25 fps share one motion model.
* Per class, two-stage association: high-score detections (≥
  ``high_threshold`` = ``inference.confidence_threshold``) are matched to all
  tracked and lost tracks first; the remaining *tracked* tracks are then matched
  to low-score detections (``low_threshold`` ≤ score < ``high_threshold``).
  Low-score boxes can keep an existing track alive but never start one.
* New tracks start only from high-score detections. A new track is
  *tentative* until it has been matched twice (``min_hits``); tentative tracks
  are not returned by :meth:`ByteTracker.current` / :attr:`ByteTracker.tracks`
  and are dropped as soon as they miss a frame. On the very first frame of a
  tracker every new track is confirmed immediately (standard ByteTrack).
* Cost is ``1 - IoU``. Assignment is the exact Hungarian algorithm (numpy
  Munkres with potentials) per connected component of the ``IoU > 0`` graph.
  A component with more than :data:`GREEDY_FALLBACK_BOXES` boxes uses a
  deterministic greedy assignment instead; the fallback is counted and
  reported in :attr:`ByteTracker.greedy_fallbacks` so the pipeline can trace it.
* ``max_disappeared`` is in seconds (monotonic clock), like
  :class:`~sentinel.inference.tracker.CentroidTracker`.

The public interface matches :class:`~sentinel.inference.tracker.CentroidTracker`
(``tracks``, ``update``, ``current``, ``last_update``; :class:`ByteTrack` is a
:class:`~sentinel.inference.tracker.Track`), so the rest of the pipeline is
unchanged.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np

from sentinel.inference.tracker import Track

#: Components with more boxes than this use the greedy fallback.
GREEDY_FALLBACK_BOXES = 64
#: 0.95 quantile of chi-square with 4 degrees of freedom (Mahalanobis gate).
CHI2_4_95 = 9.4877

# Kalman noise, expressed relative to the box height. Position noise follows
# ByteTrack (1/20 of the height); velocity noise is ByteTrack's per-frame
# 1/160 at a 30 fps reference, converted to per-second units.
_STD_POS = 1.0 / 20.0
_STD_VEL = (1.0 / 160.0) * 30.0
_REF_DT = 1.0 / 30.0
_MAX_DT = 2.0
_HISTORY = 60


@dataclass
class ByteTrack(Track):
    """A tracked box. Extends :class:`Track` with Kalman state and timing."""

    capture_timestamps: list[float] = field(default_factory=list)
    mean: np.ndarray = field(default_factory=lambda: np.zeros(8))
    covariance: np.ndarray = field(default_factory=lambda: np.eye(8))
    confirmed: bool = False
    hits: int = 0
    #: Score of the detection matched in the latest update (alias of ``confidence``).
    score: float = 0.0
    lost: bool = False
    kf_ts: float = 0.0
    #: Squared Mahalanobis distance of the latest matched detection to the
    #: prediction (``None`` when the track was not matched).
    mahalanobis: float | None = None

    @property
    def gate_violation(self) -> bool:
        """The latest match fell outside the 95 % Kalman gate (possible ID swap)."""
        return self.mahalanobis is not None and self.mahalanobis > CHI2_4_95

    @property
    def velocity(self) -> tuple[float, float]:
        """Kalman centre velocity in pixels per second."""
        return float(self.mean[4]), float(self.mean[5])

    @property
    def height_velocity(self) -> float:
        return float(self.mean[7])

    def record(
        self,
        det: dict,
        *,
        now: float,
        capture_ts: float,
    ) -> None:
        super().update(
            det["cx"], det["cy"],
            (det["x1"], det["y1"], det["x2"], det["y2"]),
            det["class_name"],
            det.get("confidence"),
            now,
        )
        self.score = float(det.get("confidence", 0.0))
        self.capture_timestamps.append(capture_ts)
        if len(self.capture_timestamps) > _HISTORY:
            self.capture_timestamps = self.capture_timestamps[-_HISTORY:]


# ── Kalman (batched over tracks) ─────────────────────────────────────────


def box_to_xyah(box) -> np.ndarray:
    x1, y1, x2, y2 = box[0], box[1], box[2], box[3]
    w = max(float(x2) - float(x1), 1e-3)
    h = max(float(y2) - float(y1), 1e-3)
    return np.array([float(x1) + w / 2.0, float(y1) + h / 2.0, w / h, h])


def xyah_to_box(xyah) -> tuple[float, float, float, float]:
    cx = float(xyah[0])
    cy = float(xyah[1])
    h = float(xyah[3])
    w = float(xyah[2]) * h
    hw = w * 0.5
    hh = h * 0.5
    return cx - hw, cy - hh, cx + hw, cy + hh


def kalman_initiate(measurement: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h = measurement[3]
    mean = np.concatenate([measurement, np.zeros(4)])
    std = np.array(
        [2 * _STD_POS * h, 2 * _STD_POS * h, 1e-2, 2 * _STD_POS * h,
         10 * _STD_VEL * h, 10 * _STD_VEL * h, 1e-5 / _REF_DT, 10 * _STD_VEL * h]
    )
    return mean, np.diag(np.square(std))


def kalman_predict(means: np.ndarray, covs: np.ndarray, dts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Predict N states forward by their own ``dt`` (seconds). Shapes (N,8), (N,8,8), (N,)."""
    n = means.shape[0]
    dts = np.clip(dts, 0.0, _MAX_DT)
    F = np.broadcast_to(np.eye(8), (n, 8, 8)).copy()
    idx = np.arange(4)
    F[:, idx, idx + 4] = dts[:, None]
    h = np.maximum(means[:, 3], 1e-3)
    scale = np.sqrt(np.maximum(dts, 1e-6) / _REF_DT)
    pos = _STD_POS * h * scale
    vel = _STD_VEL * h * scale
    q = np.stack(
        [pos, pos, np.full(n, 1e-2) * scale, pos, vel, vel, np.full(n, 1e-5) * scale, vel], axis=1
    )
    Q = np.zeros((n, 8, 8))
    Q[:, np.arange(8), np.arange(8)] = np.square(q)
    means = np.einsum("nij,nj->ni", F, means)
    covs = F @ covs @ np.transpose(F, (0, 2, 1)) + Q
    return means, covs


def _project(means: np.ndarray, covs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    h = np.maximum(means[:, 3], 1e-3)
    std = np.stack([_STD_POS * h, _STD_POS * h, np.full_like(h, 1e-1), _STD_POS * h], axis=1)
    R = np.zeros((means.shape[0], 4, 4))
    R[:, np.arange(4), np.arange(4)] = np.square(std)
    return means[:, :4], covs[:, :4, :4] + R


def kalman_update(
    means: np.ndarray, covs: np.ndarray, measurements: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Correct N states; also returns each measurement's squared Mahalanobis distance."""
    proj_mean, proj_cov = _project(means, covs)
    innovation = measurements - proj_mean
    inv = np.linalg.inv(proj_cov)
    maha = np.einsum("ni,nij,nj->n", innovation, inv, innovation)
    # K = P H^T S^-1 ; H selects the first four state components.
    gain = covs[:, :, :4] @ inv
    new_means = means + np.einsum("nij,nj->ni", gain, innovation)
    new_covs = covs - gain @ np.transpose(covs[:, :, :4], (0, 2, 1))
    return new_means, new_covs, maha


# ── assignment ───────────────────────────────────────────────────────────


def iou_matrix(boxes_a: np.ndarray, boxes_b: np.ndarray) -> np.ndarray:
    if boxes_a.size == 0 or boxes_b.size == 0:
        return np.zeros((len(boxes_a), len(boxes_b)))
    a = boxes_a[:, None, :]
    b = boxes_b[None, :, :]
    iw = np.clip(np.minimum(a[..., 2], b[..., 2]) - np.maximum(a[..., 0], b[..., 0]), 0, None)
    ih = np.clip(np.minimum(a[..., 3], b[..., 3]) - np.maximum(a[..., 1], b[..., 1]), 0, None)
    inter = iw * ih
    area_a = np.clip(a[..., 2] - a[..., 0], 0, None) * np.clip(a[..., 3] - a[..., 1], 0, None)
    area_b = np.clip(b[..., 2] - b[..., 0], 0, None) * np.clip(b[..., 3] - b[..., 1], 0, None)
    union = area_a + area_b - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        out = np.where(union > 0, inter / union, 0.0)
    return out


def hungarian_square(cost: np.ndarray) -> np.ndarray:
    """Exact minimum-cost perfect assignment for a square matrix.

    Shortest-augmenting-path Hungarian algorithm with potentials (O(n³)),
    vectorized over columns. Returns ``col_for_row`` (length n).
    """
    if cost.shape[0] <= 12:
        return np.array(_hungarian_small(cost.tolist()), dtype=np.int64)
    return _hungarian_numpy(cost)


def _hungarian_numpy(cost: np.ndarray) -> np.ndarray:
    n = cost.shape[0]
    u = np.zeros(n + 1)
    v = np.zeros(n + 1)
    p = np.zeros(n + 1, dtype=np.int64)  # p[j]: row (1-based) assigned to column j
    way = np.zeros(n + 1, dtype=np.int64)
    inf = math.inf
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, inf)
        used = np.zeros(n + 1, dtype=bool)
        while True:
            used[j0] = True
            i0 = p[j0]
            free = ~used[1:]
            cur = cost[i0 - 1] - u[i0] - v[1:]
            better = free & (cur < minv[1:])
            minv[1:][better] = cur[better]
            way[1:][better] = j0
            candidates = np.where(free, minv[1:], inf)
            j1 = int(np.argmin(candidates)) + 1
            delta = candidates[j1 - 1]
            used_cols = np.nonzero(used)[0]
            u[p[used_cols]] += delta
            v[used_cols] -= delta
            minv[1:][free] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    col_for_row = np.zeros(n, dtype=np.int64)
    for j in range(1, n + 1):
        if p[j]:
            col_for_row[p[j] - 1] = j - 1
    return col_for_row


def _hungarian_small(cost: list[list[float]]) -> list[int]:
    """Same algorithm as :func:`hungarian_square` on plain lists (faster for tiny n)."""
    n = len(cost)
    inf = math.inf
    u = [0.0] * (n + 1)
    v = [0.0] * (n + 1)
    p = [0] * (n + 1)
    way = [0] * (n + 1)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n + 1)
        used = [False] * (n + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            row = cost[i0 - 1]
            ui0 = u[i0]
            delta = inf
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = row[j - 1] - ui0 - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    col_for_row = [0] * n
    for j in range(1, n + 1):
        if p[j]:
            col_for_row[p[j] - 1] = j - 1
    return col_for_row


def optimal_assignment(cost: np.ndarray, limit: float) -> list[tuple[int, int]]:
    """Minimum-cost partial assignment where pairs must cost < ``limit``.

    Equivalent to ``lap.lapjv(cost, extend_cost=True, cost_limit=limit)``:
    leaving a row or column unmatched costs ``limit / 2``.
    """
    n, m = cost.shape
    if n == 0 or m == 0:
        return []
    if n == 1 or m == 1:
        # One row (or column): matching its cheapest feasible partner is optimal,
        # because leaving both unmatched costs exactly ``limit``.
        flat = cost.reshape(-1)
        k = int(np.argmin(flat))
        if flat[k] >= limit:
            return []
        return [(0, k)] if n == 1 else [(k, 0)]
    big = limit * 1e6 + 1e6
    size = n + m
    ext = np.full((size, size), limit / 2.0)
    ext[n:, m:] = 0.0
    ext[:n, :m] = np.where(cost < limit, cost, big)
    cols = hungarian_square(ext)
    return [(r, int(c)) for r, c in enumerate(cols[:n]) if c < m and cost[r, c] < limit]


def greedy_assignment(cost: np.ndarray, limit: float) -> list[tuple[int, int]]:
    """Deterministic greedy: lowest cost first, ties by (row, col)."""
    rows, cols = np.nonzero(cost < limit)
    order = sorted(zip(cost[rows, cols].tolist(), rows.tolist(), cols.tolist()))
    used_r: set[int] = set()
    used_c: set[int] = set()
    out = []
    for _c, r, c in order:
        if r in used_r or c in used_c:
            continue
        used_r.add(r)
        used_c.add(c)
        out.append((r, c))
    return out


def connected_components(adjacency: np.ndarray) -> list[tuple[list[int], list[int]]]:
    """Components of a bipartite graph given its (rows × cols) boolean adjacency."""
    n, m = adjacency.shape
    rows_idx, cols_idx = np.nonzero(adjacency)
    if rows_idx.size == 0:
        return []
    parent = list(range(n + m))

    def find(x: int) -> int:
        root = x
        while parent[root] != root:
            root = parent[root]
        while parent[x] != root:
            parent[x], x = root, parent[x]
        return root

    r_list = rows_idx.tolist()
    c_list = cols_idx.tolist()
    for r, c in zip(r_list, c_list):
        a, b = find(r), find(n + c)
        if a != b:
            if a < b:
                parent[b] = a
            else:
                parent[a] = b
    groups: dict[int, tuple[set[int], set[int]]] = {}
    for r, c in zip(r_list, c_list):
        rows, cols = groups.setdefault(find(r), (set(), set()))
        rows.add(r)
        cols.add(c)
    return [(sorted(rs), sorted(cs)) for _root, (rs, cs) in sorted(groups.items())]


# ── tracker ──────────────────────────────────────────────────────────────


class ByteTracker:
    """Per-class two-stage tracker with a Kalman motion model (see module doc)."""

    def __init__(
        self,
        *,
        high_threshold: float = 0.5,
        low_threshold: float = 0.1,
        max_disappeared: float = 5.0,
        match_iou: float = 0.2,
        low_match_iou: float = 0.5,
        tentative_match_iou: float = 0.3,
        min_hits: int = 2,
        clock=time.monotonic,
    ) -> None:
        self.high_threshold = float(high_threshold)
        self.low_threshold = float(low_threshold)
        self.max_disappeared = float(max_disappeared)
        self.match_iou = match_iou
        self.low_match_iou = low_match_iou
        self.tentative_match_iou = tentative_match_iou
        self.min_hits = max(1, int(min_hits))
        self._clock = clock
        self._next_id = 1
        self._all: dict[int, ByteTrack] = {}
        self._frames = 0
        self.last_update = 0.0
        self.last_capture_ts: float | None = None
        #: Components that used the greedy fallback (total, and in the latest update).
        self.greedy_fallbacks = 0
        self.last_greedy_fallbacks = 0

    # interface shared with CentroidTracker ---------------------------------

    @property
    def tracks(self) -> dict[int, ByteTrack]:
        """Confirmed tracks (tracked or lost, within ``max_disappeared``)."""
        return {tid: t for tid, t in self._all.items() if t.confirmed}

    def current(self) -> list[ByteTrack]:
        """Confirmed tracks matched to a detection in the latest update()."""
        return [t for t in self._all.values() if t.confirmed and t.last_seen == self.last_update]

    def update(self, detections: list[dict], capture_ts: float | None = None) -> list[ByteTrack]:
        """Update with one frame's detections; returns the confirmed tracks.

        ``detections``: dicts with ``cx, cy`` (normalized centre), ``x1, y1,
        x2, y2`` (pixels), ``class_name``, ``confidence``. ``capture_ts`` is
        the frame's capture time (epoch seconds); without it the monotonic
        clock is used for the motion model.
        """
        now = self._clock()
        self.last_update = now
        ts = float(capture_ts) if capture_ts is not None else now
        self.last_capture_ts = ts
        self._frames += 1
        self.last_greedy_fallbacks = 0

        for tid in [tid for tid, t in self._all.items() if now - t.last_seen > self.max_disappeared]:
            del self._all[tid]

        self._predict(ts)
        dets = [d for d in detections if float(d.get("confidence", 0.0)) >= self.low_threshold]
        by_class: dict[str, list[int]] = {}
        for i, d in enumerate(dets):
            by_class.setdefault(d["class_name"], []).append(i)
        track_classes: dict[str, list[int]] = {}
        for tid, t in self._all.items():
            track_classes.setdefault(t.class_name, []).append(tid)
            t.mahalanobis = None

        for cls in sorted(set(by_class) | set(track_classes)):
            self._update_class(
                [dets[i] for i in by_class.get(cls, [])],
                [self._all[tid] for tid in track_classes.get(cls, [])],
                now=now,
                ts=ts,
            )
        return list(self.tracks.values())

    # internals --------------------------------------------------------------

    def _predict(self, ts: float) -> None:
        tracks = list(self._all.values())
        if not tracks:
            return
        means = np.stack([t.mean for t in tracks])
        covs = np.stack([t.covariance for t in tracks])
        for i, t in enumerate(tracks):
            if t.lost:
                means[i, 7] = 0.0
        dts = np.array([max(0.0, ts - t.kf_ts) for t in tracks])
        means, covs = kalman_predict(means, covs, dts)
        for i, t in enumerate(tracks):
            t.mean, t.covariance, t.kf_ts = means[i], covs[i], max(ts, t.kf_ts)

    def _match(self, tracks: list[ByteTrack], dets: list[dict], min_iou: float) -> list[tuple[int, int]]:
        if not tracks or not dets:
            return []
        tmean = np.stack([t.mean[:4] for t in tracks])
        hw = tmean[:, 2] * tmean[:, 3] * 0.5
        hh = tmean[:, 3] * 0.5
        tboxes = np.column_stack([tmean[:, 0] - hw, tmean[:, 1] - hh, tmean[:, 0] + hw, tmean[:, 1] + hh])
        dboxes = np.array([[d["x1"], d["y1"], d["x2"], d["y2"]] for d in dets], dtype=float)
        ious = iou_matrix(tboxes, dboxes)
        cost = 1.0 - ious
        limit = 1.0 - min_iou + 1e-9
        pairs: list[tuple[int, int]] = []
        for rows, cols in connected_components(ious > 0):
            if len(rows) == 1 and len(cols) == 1:
                r, c = rows[0], cols[0]
                if cost[r, c] < limit:
                    pairs.append((r, c))
                continue
            sub = cost[np.ix_(rows, cols)]
            if len(rows) + len(cols) > GREEDY_FALLBACK_BOXES:
                self.greedy_fallbacks += 1
                self.last_greedy_fallbacks += 1
                local = greedy_assignment(sub, limit)
            else:
                local = optimal_assignment(sub, limit)
            pairs.extend((rows[r], cols[c]) for r, c in local)
        return pairs

    def _apply(self, pairs: list[tuple[ByteTrack, dict]], *, now: float, ts: float) -> None:
        if not pairs:
            return
        means = np.stack([t.mean for t, _d in pairs])
        covs = np.stack([t.covariance for t, _d in pairs])
        meas = np.stack([box_to_xyah((d["x1"], d["y1"], d["x2"], d["y2"])) for _t, d in pairs])
        means, covs, maha = kalman_update(means, covs, meas)
        for i, (t, d) in enumerate(pairs):
            t.mean, t.covariance = means[i], covs[i]
            t.mahalanobis = float(maha[i])
            t.kf_ts = ts
            t.lost = False
            t.hits += 1
            if t.hits >= self.min_hits:
                t.confirmed = True
            t.record(d, now=now, capture_ts=ts)

    def _update_class(self, dets: list[dict], tracks: list[ByteTrack], *, now: float, ts: float) -> None:
        high = [d for d in dets if float(d.get("confidence", 0.0)) >= self.high_threshold]
        low = [d for d in dets if float(d.get("confidence", 0.0)) < self.high_threshold]
        confirmed = [t for t in tracks if t.confirmed]
        tentative = [t for t in tracks if not t.confirmed]

        # Stage 1: all confirmed (tracked + lost) tracks vs high-score boxes.
        pairs1 = self._match(confirmed, high, self.match_iou)
        self._apply([(confirmed[r], high[c]) for r, c in pairs1], now=now, ts=ts)
        matched_t = {confirmed[r].track_id for r, _c in pairs1}
        rest_high = [d for i, d in enumerate(high) if i not in {c for _r, c in pairs1}]

        # Stage 2: still-unmatched tracks that were tracked last frame vs low boxes.
        tracked_rest = [t for t in confirmed if t.track_id not in matched_t and not t.lost]
        pairs2 = self._match(tracked_rest, low, self.low_match_iou)
        self._apply([(tracked_rest[r], low[c]) for r, c in pairs2], now=now, ts=ts)
        matched_t |= {tracked_rest[r].track_id for r, _c in pairs2}

        # Tentative tracks vs remaining high boxes; unmatched tentative tracks die.
        pairs3 = self._match(tentative, rest_high, self.tentative_match_iou)
        self._apply([(tentative[r], rest_high[c]) for r, c in pairs3], now=now, ts=ts)
        alive_tentative = {tentative[r].track_id for r, _c in pairs3}
        for t in tentative:
            if t.track_id not in alive_tentative:
                del self._all[t.track_id]
        used_high = {c for _r, c in pairs3}

        for t in confirmed:
            if t.track_id not in matched_t:
                t.lost = True

        for i, d in enumerate(rest_high):
            if i in used_high:
                continue
            self._start(d, now=now, ts=ts)

    def _start(self, det: dict, *, now: float, ts: float) -> None:
        mean, cov = kalman_initiate(box_to_xyah((det["x1"], det["y1"], det["x2"], det["y2"])))
        track = ByteTrack(
            track_id=self._next_id,
            class_name=det["class_name"],
            created_at=now,
            mean=mean,
            covariance=cov,
            kf_ts=ts,
            hits=1,
            confirmed=self._frames == 1 or self.min_hits <= 1,
        )
        track.record(det, now=now, capture_ts=ts)
        self._all[self._next_id] = track
        self._next_id += 1
