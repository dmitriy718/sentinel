"""ByteTrack-style tracker: assignment exactness, ID-switch scenarios, timing."""

from __future__ import annotations

import itertools
import time
from types import SimpleNamespace

import numpy as np
import pytest

from sentinel.inference.bytetrack import (
    CHI2_4_95,
    GREEDY_FALLBACK_BOXES,
    ByteTrack,
    ByteTracker,
    box_to_xyah,
    connected_components,
    greedy_assignment,
    hungarian_square,
    iou_matrix,
    kalman_initiate,
    kalman_predict,
    kalman_update,
    optimal_assignment,
    xyah_to_box,
)
from sentinel.inference.tracker import Track

W, H = 1280, 720


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def det(x1, y1, x2, y2, conf=0.9, cls="person"):
    return {
        "cx": (x1 + x2) / 2 / W, "cy": (y1 + y2) / 2 / H,
        "x1": float(x1), "y1": float(y1), "x2": float(x2), "y2": float(y2),
        "class_name": cls, "confidence": conf,
    }


def person_at(cx, cy=400, w=80, h=200, conf=0.9):
    return det(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, conf)


def run(tracker, clock, frames, fps=15.0):
    out = []
    for i, dets in enumerate(frames):
        clock.t += 1.0 / fps
        tracker.update(dets, capture_ts=1000.0 + i / fps)
        # Snapshot (tracks are mutated by later updates).
        out.append({t.track_id: SimpleNamespace(track_id=t.track_id, bbox=t.bbox, score=t.score) for t in tracker.current()})
    return out


def nearest_id(current: dict, cx: float) -> int:
    return min(current.values(), key=lambda t: abs((t.bbox[0] + t.bbox[2]) / 2 - cx)).track_id


# ── assignment ───────────────────────────────────────────────────────────


def _brute_force_cost(cost: np.ndarray, limit: float) -> float:
    n, m = cost.shape
    best = (n + m) * limit / 2.0
    for k in range(1, min(n, m) + 1):
        for rows in itertools.combinations(range(n), k):
            for cols in itertools.permutations(range(m), k):
                if all(cost[r, c] < limit for r, c in zip(rows, cols)):
                    total = sum(cost[r, c] for r, c in zip(rows, cols)) + (n + m - 2 * k) * limit / 2.0
                    best = min(best, total)
    return best


def _assignment_cost(cost, pairs, limit):
    n, m = cost.shape
    return sum(cost[r, c] for r, c in pairs) + (n + m - 2 * len(pairs)) * limit / 2.0


@pytest.mark.parametrize("seed", range(60))
def test_optimal_assignment_matches_brute_force(seed):
    rng = np.random.default_rng(seed)
    n, m = int(rng.integers(1, 8)), int(rng.integers(1, 8))
    while n + m > 10:  # keep the brute force fast; still covers n, m up to 7
        n, m = int(rng.integers(1, 8)), int(rng.integers(1, 8))
    cost = rng.random((n, m))
    cost[rng.random((n, m)) < 0.3] = 1.0
    limit = 0.8
    pairs = optimal_assignment(cost, limit)
    assert len({r for r, _ in pairs}) == len(pairs) == len({c for _, c in pairs})
    assert all(cost[r, c] < limit for r, c in pairs)
    assert _assignment_cost(cost, pairs, limit) == pytest.approx(_brute_force_cost(cost, limit))


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, 7])
def test_hungarian_square_is_exact(n):
    rng = np.random.default_rng(n)
    for _ in range(5):
        cost = rng.random((n, n))
        cols = hungarian_square(cost)
        assert sorted(cols.tolist()) == list(range(n))
        best = min(sum(cost[i, p[i]] for i in range(n)) for p in itertools.permutations(range(n)))
        assert sum(cost[i, cols[i]] for i in range(n)) == pytest.approx(best)


def test_numpy_and_list_hungarian_agree():
    from sentinel.inference.bytetrack import _hungarian_numpy, _hungarian_small

    rng = np.random.default_rng(7)
    for n in (2, 5, 9, 13, 20):
        cost = rng.random((n, n))
        a = _hungarian_numpy(cost)
        b = np.array(_hungarian_small(cost.tolist()))
        assert cost[np.arange(n), a].sum() == pytest.approx(cost[np.arange(n), b].sum())
    assert sorted(hungarian_square(rng.random((15, 15))).tolist()) == list(range(15))


def test_greedy_assignment_is_deterministic_and_respects_limit():
    cost = np.array([[0.1, 0.2], [0.15, 0.9]])
    assert greedy_assignment(cost, 0.5) == [(0, 0)]
    assert greedy_assignment(cost, 0.5) == greedy_assignment(cost.copy(), 0.5)


def test_connected_components_and_iou():
    boxes_a = np.array([[0, 0, 10, 10], [100, 100, 110, 110]], dtype=float)
    boxes_b = np.array([[5, 5, 15, 15], [200, 200, 210, 210], [105, 105, 120, 120]], dtype=float)
    ious = iou_matrix(boxes_a, boxes_b)
    assert ious[0, 0] == pytest.approx(25 / 175)
    comps = connected_components(ious > 0)
    assert comps == [([0], [0]), ([1], [2])]
    assert iou_matrix(np.zeros((0, 4)), boxes_b).shape == (0, 3)


def test_optimal_assignment_edge_cases():
    assert optimal_assignment(np.zeros((0, 3)), 0.5) == []
    assert optimal_assignment(np.array([[0.7]]), 0.5) == []
    assert optimal_assignment(np.array([[0.2]]), 0.5) == [(0, 0)]


# ── Kalman ───────────────────────────────────────────────────────────────


def test_kalman_velocity_is_per_second_and_uses_dt():
    mean, cov = kalman_initiate(box_to_xyah((100, 100, 180, 300)))
    means, covs = mean[None], cov[None]
    for step in range(1, 20):
        means, covs = kalman_predict(means, covs, np.array([0.1]))
        cx = 140 + 50 * step * 0.1  # 50 px/s
        meas = box_to_xyah((cx - 40, 100, cx + 40, 300))[None]
        means, covs, maha = kalman_update(means, covs, meas)
    assert means[0, 4] == pytest.approx(50, rel=0.1)
    assert maha[0] < CHI2_4_95
    box = xyah_to_box(means[0])
    assert box[2] - box[0] == pytest.approx(80, rel=0.05)


def test_bytetrack_is_a_track():
    assert issubclass(ByteTrack, Track)


# ── tracker behaviour ────────────────────────────────────────────────────


def test_first_frame_confirms_then_new_tracks_need_two_hits():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    clock.t += 0.1
    tr.update([person_at(200)], capture_ts=1.0)
    assert len(tr.current()) == 1  # very first frame: confirmed immediately
    clock.t += 0.1
    tr.update([person_at(202), person_at(800)], capture_ts=1.1)
    assert len(tr.current()) == 1 and len(tr.tracks) == 1  # newcomer is tentative
    clock.t += 0.1
    tr.update([person_at(204), person_at(802)], capture_ts=1.2)
    assert len(tr.current()) == 2


def test_tentative_track_that_misses_a_frame_is_dropped():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    run(tr, clock, [[person_at(200)]])
    run(tr, clock, [[person_at(200), person_at(900)], [person_at(200)], [person_at(200), person_at(900)]])
    ids = {t.track_id for t in tr.current()}
    assert len(ids) == 1  # the one-frame blips never became tracks


def test_low_score_boxes_never_start_tracks():
    clock = Clock()
    tr = ByteTracker(clock=clock, high_threshold=0.5, low_threshold=0.1)
    run(tr, clock, [[person_at(300, conf=0.3)]] * 5)
    assert tr.tracks == {}


def test_boxes_below_low_threshold_are_ignored():
    clock = Clock()
    tr = ByteTracker(clock=clock, low_threshold=0.1)
    run(tr, clock, [[person_at(300)]])
    run(tr, clock, [[person_at(302, conf=0.05)]])
    assert tr.current() == []


def test_low_score_recovery_keeps_the_id():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    frames = [[person_at(200 + 4 * i, conf=0.9 if i < 5 or i >= 12 else 0.25)] for i in range(20)]
    seen, scores = [], []
    for i, dets in enumerate(frames):
        seen.extend(run(tr, clock, [dets]))
        scores.append([t.score for t in tr.current()])
    ids = {tid for frame in seen for tid in frame}
    assert len(ids) == 1
    assert all(frame for frame in seen)  # matched every frame, including the low-score ones
    assert scores[8] == [pytest.approx(0.25)]


def test_crossing_people_keep_their_ids():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    frames = []
    for i in range(40):
        a = 200 + 15 * i
        b = 800 - 15 * i
        frames.append([person_at(a), person_at(b, cy=410)])
    seen = run(tr, clock, frames)
    left_id = nearest_id(seen[2], 230)
    right_id = nearest_id(seen[2], 770)
    assert left_id != right_id
    final = seen[-1]
    assert nearest_id(final, 200 + 15 * 39) == left_id
    assert nearest_id(final, 800 - 15 * 39) == right_id
    assert len({tid for frame in seen for tid in frame}) == 2


def test_ten_frame_occlusion_recovers_the_same_id():
    clock = Clock()
    tr = ByteTracker(clock=clock, max_disappeared=5.0)
    frames = [[person_at(200 + 10 * i)] if not 10 <= i < 20 else [] for i in range(30)]
    seen = run(tr, clock, frames)
    before = set(seen[9])
    after = set(seen[25])
    assert before == after and len(before) == 1
    assert all(not seen[i] for i in range(10, 20))
    assert len(tr.tracks) == 1


def test_swap_during_contact_preserves_ids():
    """Two people meet, stay in contact (heavy overlap), then walk apart."""
    clock = Clock()
    tr = ByteTracker(clock=clock)
    frames = []
    pos_a, pos_b = 300.0, 700.0
    for i in range(45):
        if i < 15:
            pos_a += 12
            pos_b -= 12
        elif i < 25:
            pass  # contact: boxes overlap ~40 %
        else:
            pos_a -= 12
            pos_b += 12
        frames.append([person_at(pos_a, h=210), person_at(pos_b, h=190, cy=405)])
    seen = run(tr, clock, frames)
    a_id = nearest_id(seen[1], 312)
    b_id = nearest_id(seen[1], 688)
    assert nearest_id(seen[-1], pos_a) == a_id
    assert nearest_id(seen[-1], pos_b) == b_id


def test_classes_are_tracked_separately():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    run(tr, clock, [[person_at(300), det(260, 300, 340, 500, cls="chair")]] * 3)
    classes = sorted(t.class_name for t in tr.current())
    assert classes == ["chair", "person"]


def test_max_disappeared_is_in_seconds():
    clock = Clock()
    tr = ByteTracker(clock=clock, max_disappeared=1.0)
    run(tr, clock, [[person_at(300)]] * 3)
    assert len(tr.tracks) == 1
    clock.t += 0.5
    tr.update([], capture_ts=2000.0)
    assert len(tr.tracks) == 1  # lost, still kept
    clock.t += 1.0
    tr.update([], capture_ts=2001.0)
    assert tr.tracks == {}


def test_capture_timestamps_and_monotonic_last_seen_are_recorded():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    run(tr, clock, [[person_at(300 + i)] for i in range(4)], fps=10.0)
    track = tr.current()[0]
    assert track.capture_timestamps == pytest.approx([1000.0, 1000.1, 1000.2, 1000.3])
    assert track.last_seen == clock.t
    assert track.positions and track.timestamps


def test_kalman_velocity_matches_motion_and_gate_flags_jumps():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    run(tr, clock, [[person_at(200 + 6 * i)] for i in range(30)], fps=15.0)  # 90 px/s
    track = tr.current()[0]
    assert track.velocity[0] == pytest.approx(90, rel=0.15)
    assert not track.gate_violation
    clock.t += 1 / 15
    # A differently sized person takes over the box (still overlapping enough to match).
    tr.update([person_at(200 + 6 * 30 + 30, h=260)], capture_ts=1000.0 + 30 / 15)
    track = tr.current()[0]
    assert track.gate_violation


def test_without_capture_ts_monotonic_time_is_used():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    for i in range(3):
        clock.t += 0.1
        tr.update([person_at(300 + i)])
    assert tr.current()[0].capture_timestamps[-1] == clock.t


def test_greedy_fallback_above_64_boxes_is_counted():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    # A dense overlapping crowd: one IoU component with > 64 boxes.
    crowd = [person_at(100 + 12 * i, w=60) for i in range(40)]
    run(tr, clock, [crowd, crowd])
    assert len(crowd) * 2 > GREEDY_FALLBACK_BOXES
    assert tr.greedy_fallbacks >= 1 and tr.last_greedy_fallbacks >= 1
    assert len(tr.current()) == 40


def test_update_returns_confirmed_tracks_like_centroid_tracker():
    clock = Clock()
    tr = ByteTracker(clock=clock)
    clock.t += 0.1
    result = tr.update([person_at(300)], capture_ts=1.0)
    assert [t.track_id for t in result] == list(tr.tracks)


def test_benchmark_p95_under_2ms_at_40_tracks():
    import gc
    import sys

    clock = Clock()
    tr = ByteTracker(clock=clock)
    rng = np.random.default_rng(1)
    starts = [(60 + (i % 10) * 120, 120 + (i // 10) * 150) for i in range(40)]
    vel = rng.uniform(-3, 3, size=(40, 2))
    timings = []
    was_gc = gc.isenabled()
    gc.disable()
    try:
        for frame in range(120):
            dets = [
                det(x + vel[i, 0] * frame - 25, y + vel[i, 1] * frame - 60,
                    x + vel[i, 0] * frame + 25, y + vel[i, 1] * frame + 60, conf=0.9)
                for i, (x, y) in enumerate(starts)
            ]
            clock.t += 1 / 15
            t0 = time.thread_time()
            tr.update(dets, capture_ts=frame / 15)
            timings.append(time.thread_time() - t0)
    finally:
        if was_gc:
            gc.enable()
    assert len(tr.current()) == 40
    p95 = float(np.percentile(timings[10:], 95)) * 1000
    traced = sys.gettrace() is not None or (
        hasattr(sys, "monitoring") and sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None
    )
    budget_ms = 4.0 if traced else 2.0
    assert p95 < budget_ms, f"p95 {p95:.2f} ms (budget {budget_ms:.1f} ms)"
