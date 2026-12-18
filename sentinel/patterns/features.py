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

from sentinel.patterns.catalog import FEATURE_ALLOWLIST
from sentinel.patterns.history import BoxHistory, PoseSample

L_SHO, R_SHO, L_WRI, R_WRI, L_HIP, R_HIP, L_ANK, R_ANK = 5, 6, 9, 10, 11, 12, 15, 16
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


def check_allowlisted(features: dict[str, float]) -> dict[str, float]:
    """Defence in depth: raise on any non-allowlisted or non-finite feature."""
    for key, value in features.items():
        if key not in FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
        if not math.isfinite(float(value)):
            raise ValueError(f"feature {key!r} is not finite")
    return {k: float(v) for k, v in features.items()}
