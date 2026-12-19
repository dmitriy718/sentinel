"""Allowlisted feature extraction (plan §1.3, R6, F4, D4).

Every function here returns a ``dict`` whose keys are in
:data:`~sentinel.patterns.catalog.FEATURE_ALLOWLIST` and whose values are
finite floats — nothing else (no ids, no identity, no appearance, no crops)
can reach the scorer. ``None`` means the pattern **abstains** for this group
(not enough continuous data).

Normalization
    Keypoint distances and speeds are divided by the person's torso length:
    shoulder-mid to hip-mid when all four are visible, else shoulder width ×
    1.6, else box height × 0.3. Pair distances use the mean torso of the pair
    and foot points (ankle midpoint when both ankles are visible, else the
    bottom centre of the box). Wrist speeds are relative to the person's hip
    midpoint (walking does not count as arm movement). Box-based quantities
    (person-down descent, aspect, crowd divergence) are divided by box height.

COCO-17 order: 0 nose, 1–4 eyes/ears, 5/6 shoulders, 7/8 elbows, 9/10 wrists,
11/12 hips, 13/14 knees, 15/16 ankles (left/right).
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from sentinel.inference.zones import line_crossing_direction, point_in_polygon
from sentinel.patterns.catalog import FEATURE_ALLOWLIST
from sentinel.patterns.history import CONF_MIN, BoxHistory, PoseSample
from sentinel.patterns.settings import ZoneSpec

NOSE, L_SHO, R_SHO, L_ELB, R_ELB, L_WRI, R_WRI, L_HIP, R_HIP, L_KNE, R_KNE, L_ANK, R_ANK = (
    0,
    5,
    6,
    7,
    8,
    9,
    10,
    11,
    12,
    13,
    14,
    15,
    16,
)
WRISTS = (L_WRI, R_WRI)

MIN_WINDOW_S = 0.5
WINDOW_S = 1.0
STRIKE_SPEED = 3.0  # torso/s: a wrist movement this fast counts as a peak
CONTACT_RADIUS = 0.6  # torso lengths from the other person's torso centre region
REACTION_WINDOW_S = 0.3
EMBRACE_WRIST_SPEED = 1.5
EMBRACE_TORSO_SPEED = 1.0
EMBRACE_DISTANCE = 0.8
PEAK_SEPARATION_S = 0.15
STILL_SPEED = 0.15  # box heights per second
DOWN_TORSO_ANGLE_DEG = 50.0
CROWD_MIN_TRACKS = 6
CROWD_MIN_AGE_S = 1.0
CROWD_MAX_CHURN = 0.5
POCKET_TUCK_RADIUS = 0.35  # torso lengths from hip midpoint
POCKET_APPROACH_RADIUS = 0.55  # torso lengths allowing occlusion carryover
WRIST_OCCLUSION_GRACE_S = 0.6
TAILGATE_MIN_SPEED = 0.25  # torso/s speed gate for velocity alignment
TAILGATE_CROSS_WINDOW_S = 3.0
REVERSAL_MIN_SPEED = 0.25  # normalized units/s
REVERSAL_DOT_THRESHOLD = -0.5  # > 120 deg heading turn
MIN_KINEMATIC_DT_S = 0.12


def _valid(p: np.ndarray) -> bool:
    return bool(np.all(np.isfinite(p)))


def _mid(kps: np.ndarray, a: int, b: int) -> np.ndarray | None:
    if _valid(kps[a]) and _valid(kps[b]):
        return (kps[a] + kps[b]) / 2.0
    return None


def torso_length(sample: PoseSample) -> float:
    kps = sample.kps
    sho = _mid(kps, L_SHO, R_SHO)
    hip = _mid(kps, L_HIP, R_HIP)
    if sho is not None and hip is not None:
        length = float(np.hypot(*(sho - hip)))
        if length > 1.0:
            return length
    if _valid(kps[L_SHO]) and _valid(kps[R_SHO]):
        width = float(np.hypot(*(kps[L_SHO] - kps[R_SHO]))) * 1.6
        if width > 1.0:
            return width
    return max((sample.box[3] - sample.box[1]) * 0.3, 1.0)


def torso_centre(sample: PoseSample) -> np.ndarray:
    pts = [sample.kps[i] for i in (L_SHO, R_SHO, L_HIP, R_HIP) if _valid(sample.kps[i])]
    if pts:
        return np.mean(pts, axis=0)
    x1, y1, x2, y2 = sample.box
    return np.array([(x1 + x2) / 2.0, y1 + (y2 - y1) * 0.4])


def hip_mid(sample: PoseSample) -> np.ndarray:
    mid = _mid(sample.kps, L_HIP, R_HIP)
    if mid is not None:
        return mid
    x1, y1, x2, y2 = sample.box
    return np.array([(x1 + x2) / 2.0, y1 + (y2 - y1) * 0.55])


def foot_point(sample: PoseSample) -> np.ndarray:
    mid = _mid(sample.kps, L_ANK, R_ANK)
    if mid is not None:
        return mid
    x1, _y1, x2, y2 = sample.box
    return np.array([(x1 + x2) / 2.0, y2])


def facing_valid(sample: PoseSample) -> bool:
    kps = sample.kps
    if not (_valid(kps[L_SHO]) and _valid(kps[R_SHO])):
        return False
    return float(np.hypot(*(kps[L_SHO] - kps[R_SHO]))) > 0.15 * torso_length(sample)


def torso_angle_deg(sample: PoseSample) -> float | None:
    """Angle of the shoulder-mid → hip-mid line from vertical (0 = upright)."""
    sho = _mid(sample.kps, L_SHO, R_SHO)
    hip = _mid(sample.kps, L_HIP, R_HIP)
    if sho is None or hip is None:
        return None
    dx, dy = hip - sho
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return None
    return math.degrees(math.atan2(abs(dx), abs(dy)))


def wrist_speeds(samples: Sequence[PoseSample]) -> list[tuple[float, float]]:
    """(ts, max wrist speed relative to the hip midpoint, torso/s) per interval."""
    n = len(samples)
    if n < 2:
        return []
    torsos = [torso_length(s) for s in samples]
    hips = [hip_mid(s) for s in samples]
    out: list[tuple[float, float]] = []
    for i in range(1, n):
        prev, cur = samples[i - 1], samples[i]
        dt = cur.ts - prev.ts
        if dt <= 0:
            continue
        torso = (torsos[i - 1] + torsos[i]) * 0.5
        h0, h1 = hips[i - 1], hips[i]
        best = 0.0
        for w in WRISTS:
            if _valid(prev.kps[w]) and _valid(cur.kps[w]):
                rel = (cur.kps[w] - h1) - (prev.kps[w] - h0)
                best = max(best, float(np.hypot(*rel)) / torso / dt)
        out.append((cur.ts, best))
    return out


def _accel_peak(speeds: list[tuple[float, float]]) -> float:
    peak = 0.0
    for (t0, v0), (t1, v1) in zip(speeds, speeds[1:]):
        if t1 > t0:
            peak = max(peak, abs(v1 - v0) / (t1 - t0))
    return peak


def _torso_speed(samples: Sequence[PoseSample]) -> list[tuple[float, float]]:
    n = len(samples)
    if n < 2:
        return []
    torsos = [torso_length(s) for s in samples]
    centres = [torso_centre(s) for s in samples]
    out: list[tuple[float, float]] = []
    for i in range(1, n):
        prev, cur = samples[i - 1], samples[i]
        dt = cur.ts - prev.ts
        if dt > 0:
            torso = (torsos[i - 1] + torsos[i]) * 0.5
            out.append((cur.ts, float(np.hypot(*(centres[i] - centres[i - 1]))) / torso / dt))
    return out


def _align(a: Sequence[PoseSample], b: Sequence[PoseSample]) -> list[tuple[PoseSample, PoseSample]]:
    by_ts = {round(s.ts, 4): s for s in b}
    return [(s, by_ts[round(s.ts, 4)]) for s in a if round(s.ts, 4) in by_ts]


def _span(samples: Sequence[PoseSample]) -> float:
    return samples[-1].ts - samples[0].ts if len(samples) >= 2 else 0.0


def _pair_distance(sa: PoseSample, sb: PoseSample) -> float:
    torso = (torso_length(sa) + torso_length(sb)) / 2.0
    return float(np.hypot(*(foot_point(sa) - foot_point(sb)))) / torso


def approach_features(pairs: list[tuple[PoseSample, PoseSample]]) -> dict[str, float]:
    dists = [(sa.ts, _pair_distance(sa, sb)) for sa, sb in pairs]
    speed = 0.0
    for i in range(1, len(dists)):
        j = i - 1
        while j > 0 and dists[i][0] - dists[j][0] < 0.15:
            j -= 1
        dt = dists[i][0] - dists[j][0]
        if dt > 0:
            speed = max(speed, -(dists[i][1] - dists[j][1]) / dt)
    return {"approach_speed": speed, "min_distance": min(d for _t, d in dists)}


def _near_torso(wrist: np.ndarray, other: PoseSample) -> bool:
    torso = torso_length(other)
    return float(np.hypot(*(wrist - torso_centre(other)))) / torso <= CONTACT_RADIUS + 0.5


def reaction_impulse(a: Sequence[PoseSample], b: Sequence[PoseSample]) -> float:
    """Displacement of B's torso within 300 ms after A's fast wrist reaches B (torso units),
    beyond what B's own prior motion predicts. 0 when there was no such contact."""
    best = 0.0
    speeds = dict(wrist_speeds(a))
    b_by_ts = {round(s.ts, 4): s for s in b}
    for i, sa in enumerate(a):
        sb = b_by_ts.get(round(sa.ts, 4))
        if sb is None or speeds.get(sa.ts, 0.0) < STRIKE_SPEED:
            continue
        if not any(_valid(sa.kps[w]) and _near_torso(sa.kps[w], sb) for w in WRISTS):
            continue
        after = [s for s in b if sb.ts < s.ts <= sb.ts + REACTION_WINDOW_S + 1e-6]
        before = [s for s in b if sb.ts - REACTION_WINDOW_S - 1e-6 <= s.ts < sb.ts]
        if not after or after[-1].ts - sb.ts < REACTION_WINDOW_S * 0.6:
            continue
        end = after[-1]
        dt = end.ts - sb.ts
        prior_v = np.zeros(2)
        if before:
            first = before[0]
            if sb.ts > first.ts:
                prior_v = (torso_centre(sb) - torso_centre(first)) / (sb.ts - first.ts)
        moved = torso_centre(end) - torso_centre(sb) - prior_v * dt
        best = max(best, float(np.hypot(*moved)) / torso_length(sb))
    return best


def _energy(samples: Sequence[PoseSample]) -> float:
    speeds = [v for _t, v in wrist_speeds(samples)]
    return float(np.mean(np.square(speeds))) if speeds else 0.0


def embrace_seconds(a: Sequence[PoseSample], b: Sequence[PoseSample]) -> float:
    """Time both people are in contact range with slow wrists and torsos (hug-like)."""
    pairs = _align(a, b)
    wa, wb = dict(wrist_speeds(a)), dict(wrist_speeds(b))
    ta, tb = dict(_torso_speed(a)), dict(_torso_speed(b))
    total = 0.0
    for (pa, pb), (ca, cb) in zip(pairs, pairs[1:]):
        if _pair_distance(ca, cb) > EMBRACE_DISTANCE:
            continue
        if max(wa.get(ca.ts, 0.0), wb.get(cb.ts, 0.0)) >= EMBRACE_WRIST_SPEED:
            continue
        if max(ta.get(ca.ts, 0.0), tb.get(cb.ts, 0.0)) >= EMBRACE_TORSO_SPEED:
            continue
        total += ca.ts - pa.ts
    return total


def alternation_count(windows: Sequence[Sequence[PoseSample]]) -> float:
    peaks: list[tuple[float, int]] = []
    for person, samples in enumerate(windows):
        speeds = wrist_speeds(samples)
        last = -math.inf
        for i, (ts, v) in enumerate(speeds):
            prev_v = speeds[i - 1][1] if i else 0.0
            next_v = speeds[i + 1][1] if i + 1 < len(speeds) else 0.0
            if v >= STRIKE_SPEED and v >= prev_v and v >= next_v and ts - last >= PEAK_SEPARATION_S:
                peaks.append((ts, person))
                last = ts
    peaks.sort()
    return float(sum(1 for (_t0, p0), (_t1, p1) in zip(peaks, peaks[1:]) if p0 != p1))


def raised_arm(sample: PoseSample) -> float:
    torso = torso_length(sample)
    for wrist, shoulder in ((L_WRI, L_SHO), (R_WRI, R_SHO)):
        if _valid(sample.kps[wrist]) and _valid(sample.kps[shoulder]):
            if (sample.kps[shoulder][1] - sample.kps[wrist][1]) / torso > 0.3:
                return 1.0
    return 0.0


def object_wrist_distance(sample: PoseSample, box) -> float | None:
    """Distance from the nearest visible wrist to the object box (torso units); None if no wrist."""
    x1, y1, x2, y2 = box
    best = None
    for w in WRISTS:
        if not _valid(sample.kps[w]):
            continue
        wx, wy = sample.kps[w]
        dx = max(x1 - wx, 0.0, wx - x2)
        dy = max(y1 - wy, 0.0, wy - y2)
        dist = float(np.hypot(dx, dy)) / torso_length(sample)
        best = dist if best is None else min(best, dist)
    return best


# ── per-pattern feature sets ─────────────────────────────────────────────


def _continuous(windows: Sequence[Sequence[PoseSample]], min_span: float = MIN_WINDOW_S) -> bool:
    return len(windows) >= 1 and all(len(w) >= 2 and _span(w) >= min_span for w in windows)


def _pairs(keys: Sequence[int]) -> list[tuple[int, int]]:
    return [(a, b) for i, a in enumerate(keys) for b in keys[i + 1 :]]


def rapid_approach(windows: dict[int, list[PoseSample]], motion_z: float) -> dict[str, float] | None:
    best: dict[str, float] | None = None
    for a, b in _pairs(sorted(windows)):
        pairs = _align(windows[a], windows[b])
        if len(pairs) < 2 or pairs[-1][0].ts - pairs[0][0].ts < MIN_WINDOW_S:
            continue
        feats = approach_features(pairs)
        if best is None or feats["approach_speed"] > best["approach_speed"]:
            best = feats
    if best is None:
        return None
    return {**best, "motion_zscore": motion_z}


def contact_impulse(windows: dict[int, list[PoseSample]]) -> dict[str, float] | None:
    best: dict[str, float] | None = None
    best_key = -math.inf
    for a, b in _pairs(sorted(windows)):
        wa, wb = windows[a], windows[b]
        pairs = _align(wa, wb)
        if len(pairs) < 2 or pairs[-1][0].ts - pairs[0][0].ts < MIN_WINDOW_S:
            continue
        sa, sb = wrist_speeds(wa), wrist_speeds(wb)
        ea, eb = _energy(wa), _energy(wb)
        feats = {
            "wrist_peak_speed": max([v for _t, v in sa + sb] or [0.0]),
            "wrist_peak_accel": max(_accel_peak(sa), _accel_peak(sb)),
            "reaction_impulse": max(reaction_impulse(wa, wb), reaction_impulse(wb, wa)),
            "limb_energy_asymmetry": abs(ea - eb) / (ea + eb) if ea + eb > 1e-9 else 0.0,
            "overlap_low_velocity_s": embrace_seconds(wa, wb),
            "min_distance": min(_pair_distance(x, y) for x, y in pairs),
        }
        rank = feats["wrist_peak_speed"] + 2 * feats["reaction_impulse"]
        if rank > best_key:
            best, best_key = feats, rank
    return best


def multi_person_rapid_movement(windows: dict[int, list[PoseSample]], motion_z: float) -> dict[str, float] | None:
    keys = sorted(windows)
    if len(keys) < 2 or not _continuous([windows[k] for k in keys]):
        return None
    contact = contact_impulse(windows)
    if contact is None:
        return None
    return {
        "alternation_count": alternation_count([windows[k] for k in keys]),
        "wrist_peak_speed": contact["wrist_peak_speed"],
        "reaction_impulse": contact["reaction_impulse"],
        "group_size": float(len(keys)),
        "overlap_low_velocity_s": contact["overlap_low_velocity_s"],
        "motion_zscore": motion_z,
    }


def person_down(
    history: BoxHistory,
    window: list[PoseSample],
    *,
    ts: float,
    stillness_s: float,
) -> dict[str, float] | None:
    """Box-based descent/aspect (F4) + running stillness; keypoints only confirm 'down'.

    Abstains unless the latest pose shows a torso tilted ≥ 50° from vertical.
    """
    if not window:
        return None
    angle = torso_angle_deg(window[-1])
    if angle is None or angle < DOWN_TORSO_ANGLE_DEG:
        return None
    return {
        "hip_descent_speed": peak_descent(history, ts),
        "post_fall_stillness_s": stillness_s,
        "aspect_change": peak_aspect_change(history, ts),
    }


def peak_descent(history: BoxHistory, ts: float, lookback: float = 3.0) -> float:
    """Largest descent speed of any 1 s window over the last ``lookback`` seconds."""
    times = [s.ts for s in history.samples if s.ts >= ts - lookback]
    return max([history.descent_speed(t) for t in times] or [0.0])


def peak_aspect_change(history: BoxHistory, ts: float, lookback: float = 3.0) -> float:
    times = [s.ts for s in history.samples if s.ts >= ts - lookback]
    return max([history.aspect_change(t) for t in times] or [0.0])


def weapon_near_hand(window: list[PoseSample], weapon_boxes) -> dict[str, float] | None:
    if not window or not weapon_boxes:
        return None
    latest = window[-1]
    dists = [d for d in (object_wrist_distance(latest, w.box) for w in weapon_boxes) if d is not None]
    if not dists:
        return None
    return {"object_wrist_distance": min(dists), "raised_arm": max(raised_arm(s) for s in window)}


def crowd_divergence(
    persons,
    *,
    churn: float,
    motion_z: float,
) -> dict[str, float] | None:
    """Track-field divergence around the group centroid (heights/s; D4, R6).

    Needs ≥ 6 tracks that are ≥ 1 s old (Kalman velocities settled) and low
    track churn; otherwise the pattern is inactive (returns None).
    """
    settled = [p for p in persons if p.age_s >= CROWD_MIN_AGE_S]
    if len(settled) < CROWD_MIN_TRACKS or churn > CROWD_MAX_CHURN:
        return None
    centres = np.array([[(p.box[0] + p.box[2]) / 2, (p.box[1] + p.box[3]) / 2] for p in settled])
    heights = np.array([p.height for p in settled])
    vel = np.array([p.velocity for p in settled])
    rel = centres - centres.mean(axis=0)
    norm = np.linalg.norm(rel, axis=1)
    mask = norm > 1e-6
    if mask.sum() < CROWD_MIN_TRACKS // 2:
        return None
    radial = (vel[mask] * (rel[mask] / norm[mask, None])).sum(axis=1) / heights[mask]
    return {
        "track_divergence": float(abs(radial.mean())),
        "group_size": float(len(settled)),
        "motion_zscore": motion_z,
    }


def _wrist_visible(sample: PoseSample, idx: int) -> bool:
    if not _valid(sample.kps[idx]):
        return False
    if idx < len(sample.conf) and float(sample.conf[idx]) < CONF_MIN:
        return False
    return True


def _box_center(box: tuple[float, float, float, float]) -> np.ndarray:
    return np.array([(box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5], dtype=np.float64)


def _velocity_series_from_points(
    points: Sequence[tuple[float, np.ndarray, tuple[float, float] | None]],
    ref_scale: float,
    *,
    min_dt: float = MIN_KINEMATIC_DT_S,
) -> list[tuple[float, np.ndarray]]:
    """Build normalized velocity samples ``(ts, v_vec)`` in ``ref_scale/s`` units."""
    scale = max(float(ref_scale), 1.0)
    out: list[tuple[float, np.ndarray]] = []
    anchor_idx = 0
    for i in range(len(points)):
        t_cur, pos_cur, vel_cur = points[i]
        if vel_cur is not None and (abs(vel_cur[0]) > 1e-6 or abs(vel_cur[1]) > 1e-6):
            out.append((t_cur, np.array([vel_cur[0], vel_cur[1]], dtype=np.float64) / scale))
            anchor_idx = i
            continue
        t_prev, pos_prev, _ = points[anchor_idx]
        dt = t_cur - t_prev
        if i > anchor_idx and dt >= min_dt:
            out.append((t_cur, (pos_cur - pos_prev) / scale / dt))
            anchor_idx = i
    return out


def count_heading_reversals(
    velocities: Sequence[tuple[float, np.ndarray]],
    *,
    min_speed: float = REVERSAL_MIN_SPEED,
    dot_threshold: float = REVERSAL_DOT_THRESHOLD,
) -> int:
    """Count sharp (~180 deg) direction reversals among velocity samples above ``min_speed``."""
    ref_dir: np.ndarray | None = None
    reversals = 0
    for _ts, vec in velocities:
        speed = float(np.hypot(vec[0], vec[1]))
        if speed < min_speed:
            continue
        unit = vec / speed
        if ref_dir is None:
            ref_dir = unit
        elif float(np.dot(unit, ref_dir)) < dot_threshold:
            reversals += 1
            ref_dir = unit
    return reversals


def peak_positive_accel(
    velocities: Sequence[tuple[float, np.ndarray]],
    *,
    min_dt: float = 0.20,
    max_dt: float = 1.25,
) -> float:
    """Peak positive speed increase ``(v_j - v_i) / dt`` over ``[min_dt, max_dt]`` windows."""
    if len(velocities) < 2:
        return 0.0
    speeds = [(ts, float(np.hypot(vec[0], vec[1]))) for ts, vec in velocities]
    best = 0.0
    for j in range(1, len(speeds)):
        tj, vj = speeds[j]
        for i in range(j - 1, -1, -1):
            ti, vi = speeds[i]
            dt = tj - ti
            if dt > max_dt:
                break
            if dt >= min_dt and vj > vi:
                best = max(best, (vj - vi) / dt)
    return float(min(20.0, best))


def box_kinematic_metrics(
    history: BoxHistory,
    *,
    ts: float,
    lookback: float = 4.0,
    accel_lookback: float = 1.5,
    ref_scale: float | None = None,
) -> tuple[int, float]:
    """Return ``(heading_reversals, peak_accel)`` from ``BoxHistory`` in normalized units."""
    samples = history.window(ts - lookback, ts)
    if len(samples) < 2:
        return 0, 0.0
    heights = [max(s.box[3] - s.box[1], 1.0) for s in samples]
    scale = float(ref_scale) if ref_scale and ref_scale > 1.0 else float(np.median(heights))
    points = [(s.ts, _box_center(s.box), s.velocity) for s in samples]
    vels = _velocity_series_from_points(points, scale)
    reversals = count_heading_reversals(vels)
    accel_vels = [(t, v) for t, v in vels if t >= ts - accel_lookback]
    accel = peak_positive_accel(accel_vels)
    return reversals, accel


def _samples_to_points(samples: Sequence[PoseSample]) -> list[tuple[float, np.ndarray, tuple[float, float] | None]]:
    return [(s.ts, hip_mid(s), None) for s in samples]


def _box_points(
    box_history: BoxHistory | None,
    start_ts: float,
    end_ts: float,
) -> list[tuple[float, np.ndarray, tuple[float, float] | None]]:
    if box_history is None:
        return []
    win = box_history.window(start_ts, end_ts)
    if len(win) < 2:
        return []
    return [(s.ts, _box_center(s.box), s.velocity) for s in win]


def concealment_egress_features(
    samples: Sequence[PoseSample],
    box_history: BoxHistory | None,
) -> dict[str, float] | None:
    """Extract wrist-to-hip tuck ratio, tuck dwell time, and departure acceleration.

    Tolerates momentary wrist confidence dropouts (``conf < 0.3``) immediately after
    a wrist enters or approaches the hip/lower-torso pocket region.
    """
    if len(samples) < 2:
        return None
    span = _span(samples)
    if span < MIN_WINDOW_S:
        return None

    last_near_ts: dict[int, float] = {L_WRI: -math.inf, R_WRI: -math.inf}
    last_dist: dict[int, float] = {L_WRI: math.inf, R_WRI: math.inf}
    tucked_flags: list[bool] = []
    torsos: list[float] = []

    for s in samples:
        torso = torso_length(s)
        torsos.append(torso)
        hip = hip_mid(s)
        any_tucked = False
        for w in WRISTS:
            if _wrist_visible(s, w):
                dist = float(np.hypot(*(s.kps[w] - hip))) / torso
                below_chest = float(s.kps[w][1]) >= float(hip[1]) - 0.35 * torso
                is_tucked = dist <= POCKET_TUCK_RADIUS and below_chest
                approaching = (
                    dist <= POCKET_APPROACH_RADIUS
                    and below_chest
                    and dist < last_dist[w] - 1e-3
                )
                if is_tucked or approaching:
                    last_near_ts[w] = s.ts
                elif dist > POCKET_APPROACH_RADIUS or not below_chest:
                    last_near_ts[w] = -math.inf
                last_dist[w] = dist
                if is_tucked:
                    any_tucked = True
            elif s.ts - last_near_ts[w] <= WRIST_OCCLUSION_GRACE_S:
                any_tucked = True
        tucked_flags.append(any_tucked)

    tucked_s = 0.0
    for i in range(1, len(samples)):
        dt = samples[i].ts - samples[i - 1].ts
        if dt <= 0:
            continue
        if tucked_flags[i] and tucked_flags[i - 1]:
            tucked_s += dt
        elif tucked_flags[i] or tucked_flags[i - 1]:
            tucked_s += 0.5 * dt
    tucked_s = min(tucked_s, span)
    pocket_tuck_ratio = tucked_s / max(span, 1e-6)

    ref_torso = max(float(np.median(torsos)), 1.0)
    points = _box_points(box_history, samples[0].ts - 0.5, samples[-1].ts) or _samples_to_points(samples)
    vels = _velocity_series_from_points(points, ref_torso)
    egress_accel = peak_positive_accel(vels)
    return {
        "pocket_tuck_ratio": float(min(1.0, max(0.0, pocket_tuck_ratio))),
        "wrist_torso_dwell_s": float(max(0.0, tucked_s)),
        "egress_accel": float(max(0.0, egress_accel)),
    }


def _cross_sign(ax: float, ay: float, bx: float, by: float, px: float, py: float) -> float:
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def _pair_zone_triggered(
    pairs: list[tuple[PoseSample, PoseSample]],
    zones: Sequence[ZoneSpec],
    frame_w: float,
    frame_h: float,
) -> bool:
    if not zones:
        return False
    fw = max(float(frame_w), 1e-6)
    fh = max(float(frame_h), 1e-6)
    norm_a = [(sa.ts, (float(foot_point(sa)[0]) / fw, float(foot_point(sa)[1]) / fh)) for sa, _ in pairs]
    norm_b = [(sb.ts, (float(foot_point(sb)[0]) / fw, float(foot_point(sb)[1]) / fh)) for _, sb in pairs]

    for zone in zones:
        if zone.kind == "entry_line" and len(zone.polygon) >= 2:
            segments = [
                (list(zone.polygon[i]), list(zone.polygon[i + 1]))
                for i in range(len(zone.polygon) - 1)
            ]
            for start, end in segments:
                cross_a: list[tuple[float, str]] = []
                cross_b: list[tuple[float, str]] = []
                for track, target in ((norm_a, cross_a), (norm_b, cross_b)):
                    prev_pt: tuple[float, float] | None = None
                    for ts, pt in track:
                        side = _cross_sign(start[0], start[1], end[0], end[1], pt[0], pt[1])
                        if abs(side) <= 1e-12:
                            continue
                        if prev_pt is not None:
                            direction = line_crossing_direction(prev_pt, pt, start, end)
                            if direction is not None:
                                target.append((ts, direction))
                        prev_pt = pt
                if any(
                    da == db and abs(ta - tb) <= TAILGATE_CROSS_WINDOW_S
                    for ta, da in cross_a
                    for tb, db in cross_b
                ):
                    return True
        elif zone.kind == "exit_zone" and len(zone.polygon) >= 3:
            poly = [list(pt) for pt in zone.polygon]
            a_times = [ts for ts, pt in norm_a if point_in_polygon(pt[0], pt[1], poly)]
            b_times = [ts for ts, pt in norm_b if point_in_polygon(pt[0], pt[1], poly)]
            if a_times and b_times and any(
                abs(ta - tb) <= TAILGATE_CROSS_WINDOW_S for ta in a_times for tb in b_times
            ):
                return True
    return False


def tailgating_features(
    pairs: list[tuple[PoseSample, PoseSample]],
    zones: Sequence[ZoneSpec],
    *,
    frame_w: float = 1.0,
    frame_h: float = 1.0,
) -> dict[str, float] | None:
    """Extract close trailing distance and speed-gated velocity alignment across entry/exit zones."""
    if len(pairs) < 2 or not zones:
        return None
    if not _pair_zone_triggered(pairs, zones, frame_w, frame_h):
        return None

    dists = [_pair_distance(sa, sb) for sa, sb in pairs]
    alignments: list[float] = []
    for (pa, pb), (ca, cb) in zip(pairs, pairs[1:]):
        dt = ca.ts - pa.ts
        if dt <= 0:
            continue
        torso = (torso_length(ca) + torso_length(cb)) * 0.5
        va = (foot_point(ca) - foot_point(pa)) / torso / dt
        vb = (foot_point(cb) - foot_point(pb)) / torso / dt
        sa = float(np.hypot(va[0], va[1]))
        sb = float(np.hypot(vb[0], vb[1]))
        if sa < TAILGATE_MIN_SPEED or sb < TAILGATE_MIN_SPEED:
            continue
        cos_sim = float(np.dot(va, vb) / (sa * sb))
        speed_ratio = min(sa, sb) / max(sa, sb)
        alignments.append(cos_sim * speed_ratio if cos_sim >= 0.0 else cos_sim)

    tandem_corr = float(np.mean(alignments)) if alignments else 0.0
    tandem_corr = min(1.0, max(-1.0, tandem_corr))
    return {
        "follow_distance": float(min(dists)),
        "tandem_speed_corr": tandem_corr,
    }


def evasive_shielding_features(
    samples: Sequence[PoseSample],
    box_history: BoxHistory | None,
    baseline: float = 0.0,
) -> dict[str, float] | None:
    """Extract pacing reversals and crouched/head-shielding ratio.

    Normalizes crouch and head-shielding geometry against the standing box height
    baseline and upper-leg length so a foreshortened/shrinking ``torso_length``
    never masks hunching or crouching.
    """
    if len(samples) < 2 or _span(samples) < MIN_WINDOW_S:
        return None

    end_ts = samples[-1].ts
    box_heights = [max(s.box[3] - s.box[1], 1.0) for s in samples]
    if box_history is not None:
        box_heights.extend(
            max(s.box[3] - s.box[1], 1.0)
            for s in box_history.samples
            if s.ts <= end_ts
        )
    obs_max_h = max(box_heights) if box_heights else 1.0

    upper_legs: list[float] = []
    for s in samples:
        for hip_idx, kne_idx in ((L_HIP, L_KNE), (R_HIP, R_KNE)):
            if _valid(s.kps[hip_idx]) and _valid(s.kps[kne_idx]):
                if hip_idx < len(s.conf) and float(s.conf[hip_idx]) < CONF_MIN:
                    continue
                if kne_idx < len(s.conf) and float(s.conf[kne_idx]) < CONF_MIN:
                    continue
                leg_len = float(np.hypot(*(s.kps[kne_idx] - s.kps[hip_idx])))
                if leg_len > 1.0:
                    upper_legs.append(leg_len)
    median_upper_leg = float(np.median(upper_legs)) if upper_legs else 0.0

    standing_h = max(obs_max_h, float(baseline) if baseline and baseline > 0.0 else 0.0)
    if median_upper_leg > 1.0:
        standing_h = max(standing_h, median_upper_leg / 0.25)
    standing_h = max(standing_h, 1.0)
    ref_scale = max(standing_h * 0.30, median_upper_leg * 1.18, 1.0)

    ratios: list[float] = []
    for s in samples:
        box_h = max(s.box[3] - s.box[1], 1.0)
        crouch_drop = min(1.0, max(0.0, (1.0 - box_h / standing_h) / 0.30))
        sho = _mid(s.kps, L_SHO, R_SHO)
        nose_ok = _valid(s.kps[NOSE]) and (NOSE >= len(s.conf) or float(s.conf[NOSE]) >= CONF_MIN)
        hunch = 0.0
        if nose_ok and sho is not None:
            head_gap = float(sho[1] - s.kps[NOSE][1]) / ref_scale
            hunch = min(1.0, max(0.0, (0.30 - head_gap) / 0.20))

        shield = 0.0
        target = s.kps[NOSE] if nose_ok else sho
        if target is not None:
            best_dist = math.inf
            for w in WRISTS:
                if _wrist_visible(s, w):
                    if not nose_ok and sho is not None and float(s.kps[w][1]) > float(sho[1]) + 0.15 * ref_scale:
                        continue
                    best_dist = min(best_dist, float(np.hypot(*(s.kps[w] - target))) / ref_scale)
            if math.isfinite(best_dist):
                shield = min(1.0, max(0.0, (0.85 - best_dist) / 0.50))
            elif sho is not None:
                elb_dist = math.inf
                for elb in (L_ELB, R_ELB):
                    if _valid(s.kps[elb]) and (elb >= len(s.conf) or float(s.conf[elb]) >= CONF_MIN):
                        if float(s.kps[elb][1]) <= float(sho[1]) + 0.05 * ref_scale:
                            elb_dist = min(elb_dist, float(np.hypot(*(s.kps[elb] - target))) / ref_scale)
                if math.isfinite(elb_dist):
                    shield = min(1.0, max(0.0, (0.70 - elb_dist) / 0.45))

        ratios.append(min(1.0, 0.45 * crouch_drop + 0.30 * hunch + 0.55 * shield))

    points = _box_points(box_history, samples[0].ts - 1.0, samples[-1].ts) or _samples_to_points(samples)
    vels = _velocity_series_from_points(points, standing_h)
    reversals = count_heading_reversals(vels)
    return {
        "pacing_reversals": float(reversals),
        "crouch_shield_ratio": float(np.percentile(ratios, 75)) if ratios else 0.0,
    }


def check_allowlisted(features: dict[str, float]) -> dict[str, float]:
    """Defence in depth: raise on any non-allowlisted or non-finite feature."""
    for key, value in features.items():
        if key not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
        if not math.isfinite(float(value)):
            raise ValueError(f"feature {key!r} is not finite")
    return {k: float(v) for k, v in features.items()}
