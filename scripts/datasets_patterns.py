#!/usr/bin/env python3
"""Clean-room behavioral precursor benchmark & biomechanical training corpus generator.

Generates strictly causally normalized COCO-17 skeleton sequences for both single-person
and pair/scene precursor streams alongside allowlisted ``(T=8, D)`` E-Net scalar windows
and realistic hard-negative benign foils (including lower-body/desk truncation, variable
FPS ``4–15 fps``, camera pitch/scale jitter, and ``OneEuroFilter`` lag simulation).

Provenance separation:
- :func:`generate_clean_behavioral_corpus` emits exclusively ``provenance="clean_commercial"``
  synthetic biomechanical data suitable for Apache-2.0 shipped weights.
- :func:`import_poselift_byod` is an isolated local BYOD adapter that always tags outputs
  ``provenance="research_byod"`` so academic data is blocked from commercial manifests.

Privacy invariant:
- Never imports ``sentinel.faces.*`` and never emits ``track_id``, crops, or biometric IDs.
- All E-Net feature frame keys are dynamically restricted to ``FEATURE_ALLOWLIST`` and
  checked with :func:`sentinel.risk.conformal.validate_allowlisted_features`.
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
import pickle
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sentinel.patterns import features as pf  # noqa: E402
from sentinel.patterns.catalog import FEATURE_ALLOWLIST, PATTERNS  # noqa: E402
from sentinel.patterns.history import CONF_MIN, BoxHistory, PoseSample  # noqa: E402
from sentinel.patterns.smoothing import OneEuroFilter  # noqa: E402
from sentinel.patterns.stgcn import (  # noqa: E402
    STGCN_TEMPORAL_WINDOW,
    causal_normalize_skeleton_sequence,
)
from sentinel.risk.conformal import validate_allowlisted_features  # noqa: E402
from sentinel.risk.eprocess import standardize_allowlist_window  # noqa: E402
from sentinel.risk.manifest import ENET_WINDOW_T  # noqa: E402

PROVENANCE_CLEAN = "clean_commercial"
PROVENANCE_BYOD = "research_byod"
PATTERN_DATASET_PROVENANCE: tuple[str, ...] = (PROVENANCE_CLEAN, PROVENANCE_BYOD)

SINGLE_PERSON_STGCN_CLASSES: tuple[str, ...] = (
    "rapid_arm_raise",
    "postural_collapse",
    "concealment_tuck",
    "grab_and_egress",
    "evasive_loiter",
)
PAIR_SCENE_PRECURSOR_CLASSES: tuple[str, ...] = (
    "approach_surge",
    "crowd_compression",
    "tandem_tailgate",
)
HARD_NEGATIVE_FOILS: tuple[str, ...] = (
    "seated_desk_fidget",
    "pocket_reach_standing_still",
    "hugging",
    "crouching_shoe_tie",
    "fast_walk_past",
    "hallway_side_by_side_non_entry",
    "waving_greeting",
)

_PAIR_FOILS = frozenset({"hugging", "fast_walk_past", "hallway_side_by_side_non_entry"})
_PATTERN_MAP: dict[str, str] = {
    "rapid_arm_raise": "contact_impulse",
    "postural_collapse": "person_down",
    "concealment_tuck": "extended_dwell",
    "grab_and_egress": "extended_dwell",
    "evasive_loiter": "extended_dwell",
    "approach_surge": "rapid_approach",
    "crowd_compression": "crowd_convergence",
    "tandem_tailgate": "rapid_approach",
    "seated_desk_fidget": "extended_dwell",
    "pocket_reach_standing_still": "extended_dwell",
    "hugging": "contact_impulse",
    "crouching_shoe_tie": "person_down",
    "fast_walk_past": "rapid_approach",
    "hallway_side_by_side_non_entry": "rapid_approach",
    "waving_greeting": "weapon_near_hand",
}

# COCO-17 upright template in hip-centered torso units (y increases downward in image coordinates).
_BASE_POSE = np.array(
    [
        [0.00, -1.35],  # 0 nose
        [-0.07, -1.42],  # 1 left eye
        [0.07, -1.42],  # 2 right eye
        [-0.14, -1.36],  # 3 left ear
        [0.14, -1.36],  # 4 right ear
        [-0.36, -1.00],  # 5 left shoulder
        [0.36, -1.00],  # 6 right shoulder
        [-0.46, -0.52],  # 7 left elbow
        [0.46, -0.52],  # 8 right elbow
        [-0.44, -0.05],  # 9 left wrist
        [0.44, -0.05],  # 10 right wrist
        [-0.22, 0.00],  # 11 left hip
        [0.22, 0.00],  # 12 right hip
        [-0.24, 0.85],  # 13 left knee
        [0.24, 0.85],  # 14 right knee
        [-0.26, 1.65],  # 15 left ankle
        [0.26, 1.65],  # 16 right ankle
    ],
    dtype=np.float64,
)

_NOSE = 0
_HEAD_IDX = (0, 1, 2, 3, 4)
_UPPER_IDX = (5, 6, 7, 8, 9, 10)
_L_SHO, _R_SHO = 5, 6
_L_ELB, _R_ELB = 7, 8
_L_WRI, _R_WRI = 9, 10
_L_HIP, _R_HIP = 11, 12
_LOWER_IDX = (13, 14, 15, 16)
_HIPS_AND_LOWER_IDX = (11, 12, 13, 14, 15, 16)

_PAIR_FEATURE_DIM = 8
_FPS_MIN = 4.0
_FPS_MAX = 15.0


@dataclass(frozen=True)
class BehavioralCorpusConfig:
    """Configuration for clean-room synthetic behavioral corpus generation."""

    samples_per_class: int = 16
    fps: float = 12.0
    window_t: int = STGCN_TEMPORAL_WINDOW
    seed: int = 42
    include_hard_negatives: bool = True
    provenance: str = PROVENANCE_CLEAN


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    if edge1 <= edge0:
        return 1.0 if x >= edge1 else 0.0
    u = max(0.0, min(1.0, (x - edge0) / (edge1 - edge0)))
    return u * u * (3.0 - 2.0 * u)


def _rotate_upper_body(pose: np.ndarray, angle_rad: float, *, pivot: tuple[float, float] = (0.0, 0.0)) -> None:
    """Rotate head and upper-body joints around the hip midpoint."""
    c, s = math.cos(angle_rad), math.sin(angle_rad)
    px, py = pivot
    for idx in _HEAD_IDX + _UPPER_IDX:
        dx = pose[idx, 0] - px
        dy = pose[idx, 1] - py
        pose[idx, 0] = px + c * dx - s * dy
        pose[idx, 1] = py + s * dx + c * dy


def _apply_gait(pose: np.ndarray, phase: float, amp: float) -> None:
    """Add mild cyclic knee/ankle/arm swing for walking or running frames."""
    swing = math.sin(phase) * amp
    pose[13, 0] += swing * 0.25
    pose[14, 0] -= swing * 0.25
    pose[15, 0] += swing * 0.55
    pose[16, 0] -= swing * 0.55
    pose[15, 1] -= abs(math.cos(phase)) * amp * 0.12
    pose[16, 1] -= abs(math.cos(phase + math.pi)) * amp * 0.12
    pose[_L_WRI, 0] -= swing * 0.35
    pose[_R_WRI, 0] += swing * 0.35


def _bbox_from_pose(xy: np.ndarray, conf: np.ndarray, fallback_scale: float) -> tuple[float, float, float, float]:
    valid = np.all(np.isfinite(xy), axis=1) & (conf >= CONF_MIN)
    if not np.any(valid):
        return (0.0, 0.0, fallback_scale, fallback_scale * 2.5)
    pts = xy[valid]
    x1, y1 = pts.min(axis=0)
    x2, y2 = pts.max(axis=0)
    pad = max(4.0, fallback_scale * 0.15)
    return (float(x1 - pad), float(y1 - pad), float(x2 + pad), float(y2 + pad))


def _synthesize_actor_trajectories(
    class_name: str,
    window_t: int,
    fps: float,
    rng: np.random.Generator,
) -> tuple[np.ndarray, np.ndarray | None, dict[str, Any]]:
    """Synthesize hip-scale local poses + root displacements for 1 or 2 actors.

    Returns ``(actor_a, actor_b_or_none, meta)`` where each actor is ``(T, 17, 3)``
    in torso-unit world coordinates (``y`` downward) prior to camera transform.
    """
    side = 1.0 if float(rng.random()) >= 0.5 else -1.0
    has_pair = class_name in PAIR_SCENE_PRECURSOR_CLASSES or class_name in _PAIR_FOILS
    a_seq = np.zeros((window_t, 17, 3), dtype=np.float64)
    b_seq = np.zeros((window_t, 17, 3), dtype=np.float64) if has_pair else None

    a_seq[:, :, 2] = rng.uniform(0.82, 0.98, size=(window_t, 17))
    if b_seq is not None:
        b_seq[:, :, 2] = rng.uniform(0.82, 0.98, size=(window_t, 17))

    dur_s = max(1e-3, (window_t - 1) / max(fps, 1e-3))
    group_size = 2.0 if has_pair else 1.0
    object_dist_seq = np.full(window_t, 2.5, dtype=np.float64)
    motion_z = float(rng.normal(0.15, 0.4))
    dwell_s = float(rng.uniform(5.0, 25.0))
    standing_height = 3.0

    if class_name == "crowd_compression":
        group_size = float(rng.integers(6, 13))
        motion_z = float(rng.uniform(1.5, 3.2))
    elif class_name in ("approach_surge", "rapid_arm_raise", "postural_collapse", "grab_and_egress"):
        motion_z = float(rng.uniform(1.2, 2.8))
    elif class_name in ("concealment_tuck", "evasive_loiter"):
        dwell_s = float(rng.uniform(45.0, 180.0))
        motion_z = float(rng.uniform(0.4, 1.4))

    for t in range(window_t):
        u = t / max(1, window_t - 1)
        ts_t = u * dur_s
        pa = _BASE_POSE.copy()
        ra = np.array([0.0, 0.0], dtype=np.float64)
        pb = _BASE_POSE.copy() if b_seq is not None else None
        rb = np.array([0.0, 0.0], dtype=np.float64)

        if class_name == "rapid_arm_raise":
            lift = _smoothstep(0.25, 0.58, u)
            _rotate_upper_body(pa, side * 0.14 * lift)
            w_idx, e_idx = (_R_WRI, _R_ELB) if side > 0 else (_L_WRI, _L_ELB)
            pa[e_idx, 1] -= 0.72 * lift
            pa[e_idx, 0] += side * 0.16 * lift
            pa[w_idx, 1] -= 1.65 * lift
            pa[w_idx, 0] += side * (0.28 * math.sin(u * math.pi))
            ra[0] = side * 0.25 * u

        elif class_name == "postural_collapse":
            drop = _smoothstep(0.20, 0.56, u)
            angle = side * (math.radians(78.0) * drop)
            _rotate_upper_body(pa, angle)
            pa[_LOWER_IDX, 1] -= 0.40 * drop
            ra[1] = 1.35 * drop
            ra[0] = side * 0.45 * drop
            # Mild jitter stays small post-fall so stillness accumulates.
            if u > 0.62:
                pa[:, :2] += rng.normal(0.0, 0.008, size=(17, 2))

        elif class_name == "concealment_tuck":
            reach = _smoothstep(0.05, 0.30, u) * (1.0 - _smoothstep(0.30, 0.52, u))
            tuck = _smoothstep(0.34, 0.56, u) * (1.0 - _smoothstep(0.86, 1.0, u))
            w_idx, e_idx = (_R_WRI, _R_ELB) if side > 0 else (_L_WRI, _L_ELB)
            # Reach forward/outward then tuck closely onto hip/pocket region.
            pa[w_idx, 0] += side * (0.65 * reach - 0.28 * tuck)
            pa[w_idx, 1] += -0.55 * reach + 0.14 * tuck
            pa[e_idx, 0] += side * (0.30 * reach - 0.12 * tuck)
            pa[e_idx, 1] += -0.15 * reach + 0.18 * tuck
            _rotate_upper_body(pa, -side * 0.18 * tuck)
            # Momentary wrist occlusion while tucked near torso.
            if 0.46 <= u <= 0.64:
                a_seq[t, w_idx, 2] = float(rng.uniform(0.05, 0.22))
                pa[w_idx] += rng.normal(0.0, 0.08, size=2)
            ra[0] = side * 0.25 * u
            if tuck > 0.4:
                object_dist_seq[t] = 0.25
            elif reach > 0.3:
                object_dist_seq[t] = 0.85
            elif t > 0 and object_dist_seq[t - 1] <= 0.25:
                object_dist_seq[t] = 0.25

        elif class_name == "grab_and_egress":
            reach = _smoothstep(0.08, 0.28, u) * (1.0 - _smoothstep(0.28, 0.42, u))
            tuck = _smoothstep(0.30, 0.48, u)
            egress_u = max(0.0, (u - 0.40) / 0.60)
            w_idx = _R_WRI if side > 0 else _L_WRI
            pa[w_idx, 0] += side * (0.75 * reach - 0.26 * tuck)
            pa[w_idx, 1] += -0.50 * reach + 0.12 * tuck
            _rotate_upper_body(pa, side * 0.22 * egress_u)
            ra[0] = side * (0.15 * u + 3.6 * (egress_u**2.1))
            _apply_gait(pa, ts_t * 9.0, 0.65 * egress_u)
            if 0.38 <= u <= 0.50:
                a_seq[t, w_idx, 2] = float(rng.uniform(0.08, 0.24))
            if tuck > 0.3:
                object_dist_seq[t] = 0.20
            elif reach > 0.3:
                object_dist_seq[t] = 0.75
            elif t > 0 and object_dist_seq[t - 1] <= 0.20:
                object_dist_seq[t] = 0.20

        elif class_name == "evasive_loiter":
            # Repeated 180-degree pacing reversals with hunched head shielding.
            cycles = 2.2
            ra[0] = side * 1.45 * math.sin(u * math.pi * cycles)
            crouch = 0.35 + 0.15 * math.sin(u * math.pi * 2.0)
            pa[_HEAD_IDX, 1] += 0.32 * crouch
            pa[_UPPER_IDX, 1] += 0.18 * crouch
            pa[_L_SHO, 1] -= 0.10
            pa[_R_SHO, 1] -= 0.10
            pa[_L_WRI, :] = np.array([-0.18, -1.10 + 0.22 * crouch])
            pa[_R_WRI, :] = np.array([0.18, -1.10 + 0.22 * crouch])
            pa[_LOWER_IDX, 1] -= 0.22 * crouch
            ra[1] = 0.25 * crouch
            _apply_gait(pa, u * math.pi * 5.0, 0.32)

        elif class_name == "approach_surge":
            assert pb is not None
            close = _smoothstep(0.05, 0.85, u)
            ra[0] = -side * (2.3 - 2.15 * close)
            rb[0] = side * (0.65 - 0.10 * close)
            _rotate_upper_body(pa, side * 0.18 * close)
            _apply_gait(pa, u * math.pi * 6.0, 0.55)
            # Small late push-like arm motion to exercise kinematic escalation cues.
            if u > 0.65:
                surge_arm = _smoothstep(0.65, 0.88, u)
                pa[_R_WRI if side > 0 else _L_WRI, 0] += side * 0.55 * surge_arm
                pa[_R_WRI if side > 0 else _L_WRI, 1] -= 0.85 * surge_arm
                rb[0] += side * 0.38 * _smoothstep(0.75, 0.96, u)

        elif class_name == "crowd_compression":
            assert pb is not None
            converge = _smoothstep(0.0, 0.9, u)
            ra[0] = -side * (2.1 - 1.55 * converge)
            ra[1] = -0.35 * (1.0 - converge)
            rb[0] = side * (2.1 - 1.55 * converge)
            rb[1] = 0.35 * (1.0 - converge)
            _apply_gait(pa, u * math.pi * 5.0, 0.40)
            _apply_gait(pb, u * math.pi * 5.0 + 1.1, 0.40)
            pa[_R_WRI, 1] -= 0.35 * abs(math.sin(u * math.pi * 3.0))
            pb[_L_WRI, 1] -= 0.35 * abs(math.cos(u * math.pi * 3.0))

        elif class_name == "tandem_tailgate":
            assert pb is not None
            speed = 1.65
            ra[0] = side * (u * speed * dur_s * 0.65)
            # Follower closely shadows 0.65 torso units behind leader at matched speed.
            rb[0] = ra[0] - side * (0.62 + 0.08 * math.sin(u * math.pi))
            rb[1] = 0.12 * math.sin(u * math.pi)
            _apply_gait(pa, u * math.pi * 5.5, 0.42)
            _apply_gait(pb, u * math.pi * 5.5 + 0.4, 0.42)

        elif class_name == "seated_desk_fidget":
            # Gentle seated torso sway + small chest-height fidgeting; lower body truncated later.
            pa[:, 0] += 0.04 * math.sin(u * math.pi * 2.0)
            pa[_L_WRI, 0] = -0.24 + 0.05 * math.sin(u * math.pi * 6.0)
            pa[_L_WRI, 1] = -0.52 + 0.04 * math.cos(u * math.pi * 5.0)
            pa[_R_WRI, 0] = 0.24 + 0.06 * math.cos(u * math.pi * 6.0)
            pa[_R_WRI, 1] = -0.50 + 0.04 * math.sin(u * math.pi * 4.5)
            pa[_L_ELB, 1] = -0.45
            pa[_R_ELB, 1] = -0.45

        elif class_name == "pocket_reach_standing_still":
            reach = math.sin(u * math.pi)
            w_idx = _R_WRI if side > 0 else _L_WRI
            pa[w_idx, 0] -= side * 0.20 * reach
            pa[w_idx, 1] += 0.12 * reach
            # Strictly stationary root position (no egress acceleration).
            ra[:] = rng.normal(0.0, 0.005, size=2)

        elif class_name == "hugging":
            assert pb is not None
            approach = _smoothstep(0.0, 0.45, u)
            ra[0] = -side * (0.48 - 0.22 * approach)
            rb[0] = side * (0.48 - 0.22 * approach)
            pa[_L_WRI, :] = np.array([side * 0.15, -0.78])
            pa[_R_WRI, :] = np.array([side * 0.20, -0.72])
            pb[_L_WRI, :] = np.array([-side * 0.15, -0.78])
            pb[_R_WRI, :] = np.array([-side * 0.20, -0.72])

        elif class_name == "crouching_shoe_tie":
            crouch = _smoothstep(0.05, 0.55, u) * (1.0 - 0.3 * _smoothstep(0.82, 1.0, u))
            _rotate_upper_body(pa, side * math.radians(32.0) * crouch)
            ra[1] = 0.72 * crouch
            pa[_LOWER_IDX, 1] -= 0.62 * crouch
            pa[_L_WRI, 1] += 0.55 * crouch + 0.04 * math.sin(u * math.pi * 6.0)
            pa[_R_WRI, 1] += 0.55 * crouch + 0.04 * math.cos(u * math.pi * 6.0)

        elif class_name == "fast_walk_past":
            assert pb is not None
            ra[0] = side * (-2.4 + 4.8 * u)
            ra[1] = -0.65
            rb[0] = side * (2.4 - 4.8 * u)
            rb[1] = 0.65
            _apply_gait(pa, u * math.pi * 6.5, 0.50)
            _apply_gait(pb, u * math.pi * 6.5 + 0.7, 0.50)

        elif class_name == "hallway_side_by_side_non_entry":
            assert pb is not None
            walk_x = side * (-1.4 + 2.8 * u)
            ra[0] = walk_x
            ra[1] = -0.75
            rb[0] = walk_x + 0.05 * math.sin(u * math.pi)
            rb[1] = 0.75
            _apply_gait(pa, u * math.pi * 5.0, 0.36)
            _apply_gait(pb, u * math.pi * 5.0 + 0.9, 0.36)

        elif class_name == "waving_greeting":
            raise_u = _smoothstep(0.05, 0.30, u)
            wave = math.sin(u * math.pi * 6.0) * raise_u
            w_idx, e_idx = (_R_WRI, _R_ELB) if side > 0 else (_L_WRI, _L_ELB)
            pa[e_idx, 1] -= 0.58 * raise_u
            pa[w_idx, 1] -= 1.48 * raise_u
            pa[w_idx, 0] += side * (0.28 * raise_u + 0.22 * wave)

        a_seq[t, :, :2] = pa + ra[None, :]
        if b_seq is not None and pb is not None:
            b_seq[t, :, :2] = pb + rb[None, :]

    meta = {
        "group_size": group_size,
        "object_wrist_distance_seq": object_dist_seq,
        "motion_zscore": motion_z,
        "dwell_s": dwell_s,
        "standing_height": standing_height,
    }
    return a_seq, b_seq, meta


def _apply_camera_and_sensor_realism(
    seq_local: np.ndarray,
    timestamps: np.ndarray,
    *,
    scale_px: float,
    origin_px: np.ndarray,
    pitch_deg: float,
    truncate_lower: bool,
    truncate_hips: bool,
    rng: np.random.Generator,
) -> np.ndarray:
    """Apply camera pitch/scale jitter, Gaussian noise, truncation, and OneEuroFilter lag."""
    t_len = seq_local.shape[0]
    pitch_rad = math.radians(pitch_deg)
    y_squash = max(0.65, math.cos(pitch_rad))
    shear_x = math.sin(pitch_rad) * 0.12

    out = np.zeros((t_len, 17, 3), dtype=np.float32)
    euro = OneEuroFilter()

    for t in range(t_len):
        xy = seq_local[t, :, :2].copy()
        conf = seq_local[t, :, 2].copy()
        xy[:, 0] = xy[:, 0] + shear_x * xy[:, 1]
        xy[:, 1] = xy[:, 1] * y_squash
        px = xy * scale_px + origin_px[None, :]
        px += rng.normal(0.0, float(rng.uniform(1.0, 2.8)), size=(17, 2))

        if truncate_lower:
            mask_idx = _HIPS_AND_LOWER_IDX if truncate_hips else _LOWER_IDX
            conf[list(mask_idx)] = rng.uniform(0.01, 0.20, size=len(mask_idx))
            # Corrupt raw coords to (0, 0) to verify causal forward-fill never spikes.
            px[list(mask_idx)] = 0.0

        masked = px.copy()
        masked[conf < CONF_MIN] = np.nan
        filtered = euro(masked.reshape(-1), float(timestamps[t])).reshape(17, 2)

        # Preserve raw corrupted values on occluded joints for realistic detector output.
        low = conf < CONF_MIN
        filtered[low] = px[low]
        out[t, :, :2] = filtered.astype(np.float32)
        out[t, :, 2] = np.clip(conf, 0.0, 1.0).astype(np.float32)

    return out


def _build_pair_features(
    raw_a: np.ndarray,
    raw_b: np.ndarray | None,
    timestamps: np.ndarray,
    group_size: float,
) -> np.ndarray:
    """Build strictly causal ``(T, 8)`` inter-actor relational features."""
    t_len = raw_a.shape[0]
    feats = np.zeros((t_len, _PAIR_FEATURE_DIM), dtype=np.float32)
    if raw_b is None or t_len == 0:
        feats[:, 7] = float(min(1.0, group_size / 12.0))
        return feats

    def _root_and_scale(seq: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        roots = np.zeros((t_len, 2), dtype=np.float64)
        scales = np.ones(t_len, dtype=np.float64)
        prev_r = np.zeros(2, dtype=np.float64)
        prev_s = 1.0
        for t in range(t_len):
            xy = seq[t, :, :2].astype(np.float64)
            c = seq[t, :, 2].astype(np.float64)
            v = np.all(np.isfinite(xy), axis=1) & (c >= CONF_MIN)
            if v[_L_HIP] and v[_R_HIP]:
                r = (xy[_L_HIP] + xy[_R_HIP]) * 0.5
            elif v[_L_SHO] and v[_R_SHO]:
                r = (xy[_L_SHO] + xy[_R_SHO]) * 0.5
            elif np.any(v):
                r = xy[v].mean(axis=0)
            else:
                r = prev_r
            prev_r = r
            roots[t] = r

            if v[_L_SHO] and v[_R_SHO] and v[_L_HIP] and v[_R_HIP]:
                s = float(np.hypot(*(((xy[_L_SHO] + xy[_R_SHO]) * 0.5) - ((xy[_L_HIP] + xy[_R_HIP]) * 0.5))))
            elif v[_L_SHO] and v[_R_SHO]:
                s = float(np.hypot(*(xy[_L_SHO] - xy[_R_SHO]))) * 1.6
            else:
                s = prev_s
            if not math.isfinite(s) or s <= 1e-3:
                s = prev_s
            prev_s = s
            scales[t] = s
        return roots, scales

    ra, sa = _root_and_scale(raw_a)
    rb, sb = _root_and_scale(raw_b)
    actor_norm = float(min(1.0, group_size / 12.0))

    prev_dist = 0.0
    for t in range(t_len):
        scale = max(1e-3, 0.5 * (sa[t] + sb[t]))
        delta = (rb[t] - ra[t]) / scale
        dist = float(np.hypot(delta[0], delta[1]))
        if t == 0:
            closing = 0.0
            speed_a = 0.0
            speed_b = 0.0
            cos_sim = 0.0
        else:
            dt = max(1e-3, float(timestamps[t] - timestamps[t - 1]))
            closing = (prev_dist - dist) / dt
            va = (ra[t] - ra[t - 1]) / (scale * dt)
            vb = (rb[t] - rb[t - 1]) / (scale * dt)
            speed_a = float(np.hypot(va[0], va[1]))
            speed_b = float(np.hypot(vb[0], vb[1]))
            denom = speed_a * speed_b
            cos_sim = float(np.dot(va, vb) / denom) if denom > 1e-6 else 0.0
        prev_dist = dist
        vec = np.array([delta[0], delta[1], dist, closing, speed_a, speed_b, cos_sim, actor_norm], dtype=np.float64)
        feats[t] = np.clip(np.where(np.isfinite(vec), vec, 0.0), -20.0, 20.0).astype(np.float32)
    return feats


def _raw_to_samples(raw_seq: np.ndarray, timestamps: np.ndarray, fallback_scale: float) -> tuple[list[PoseSample], BoxHistory]:
    samples: list[PoseSample] = []
    history = BoxHistory(seconds=max(5.0, float(timestamps[-1] - timestamps[0]) + 1.0) if len(timestamps) else 5.0)
    prev_centre: np.ndarray | None = None
    prev_ts: float | None = None

    for t in range(raw_seq.shape[0]):
        ts = float(timestamps[t])
        kps = raw_seq[t, :, :2].astype(np.float64).copy()
        conf = raw_seq[t, :, 2].astype(np.float64).copy()
        kps[conf < CONF_MIN] = np.nan
        box = _bbox_from_pose(kps, conf, fallback_scale)
        centre = np.array([(box[0] + box[2]) * 0.5, (box[1] + box[3]) * 0.5], dtype=np.float64)
        if prev_centre is not None and prev_ts is not None and ts > prev_ts:
            vel = ((centre[0] - prev_centre[0]) / (ts - prev_ts), (centre[1] - prev_centre[1]) / (ts - prev_ts))
        else:
            vel = (0.0, 0.0)
        prev_centre, prev_ts = centre, ts
        samples.append(PoseSample(ts=ts, kps=kps, conf=conf, box=box))
        history.add(ts, box, vel)
    return samples, history


def _compute_optional_extended_features(
    samples_a: list[PoseSample],
    samples_b: list[PoseSample] | None,
    box_hist_a: BoxHistory,
    meta: dict[str, Any],
) -> dict[str, float]:
    """Compute future Task 2 kinematics when their keys exist in ``FEATURE_ALLOWLIST``."""
    out: dict[str, float] = {}
    if not samples_a:
        return out
    latest = samples_a[-1]
    torso = max(1.0, pf.torso_length(latest))
    hip = pf.hip_mid(latest)

    if "pocket_tuck_ratio" in FEATURE_ALLOWLIST or "wrist_torso_dwell_s" in FEATURE_ALLOWLIST:
        tuck_hits = 0
        dwell = 0.0
        for idx, s in enumerate(samples_a):
            s_torso = max(1.0, pf.torso_length(s))
            s_hip = pf.hip_mid(s)
            near = False
            for w in pf.WRISTS:
                if np.all(np.isfinite(s.kps[w])) and float(np.hypot(*(s.kps[w] - s_hip))) / s_torso <= 0.55:
                    near = True
                    break
            if near:
                tuck_hits += 1
                if idx > 0:
                    dwell += max(0.0, s.ts - samples_a[idx - 1].ts)
        if "pocket_tuck_ratio" in FEATURE_ALLOWLIST:
            out["pocket_tuck_ratio"] = float(tuck_hits / len(samples_a))
        if "wrist_torso_dwell_s" in FEATURE_ALLOWLIST:
            out["wrist_torso_dwell_s"] = float(dwell)

    if "egress_accel" in FEATURE_ALLOWLIST:
        speeds: list[tuple[float, float]] = []
        for i in range(1, len(box_hist_a.samples)):
            b0, b1 = box_hist_a.samples[i - 1], box_hist_a.samples[i]
            dt = b1.ts - b0.ts
            if dt > 1e-4:
                c0 = np.array([(b0.box[0] + b0.box[2]) * 0.5, (b0.box[1] + b0.box[3]) * 0.5])
                c1 = np.array([(b1.box[0] + b1.box[2]) * 0.5, (b1.box[1] + b1.box[3]) * 0.5])
                speeds.append((b1.ts, float(np.hypot(*(c1 - c0))) / torso / dt))
        accel = 0.0
        for (t0, v0), (t1, v1) in itertools.pairwise(speeds):
            if t1 > t0:
                accel = max(accel, (v1 - v0) / (t1 - t0))
        out["egress_accel"] = float(max(0.0, accel))

    if "follow_distance" in FEATURE_ALLOWLIST or "tandem_speed_corr" in FEATURE_ALLOWLIST:
        if samples_b and len(samples_b) == len(samples_a) and len(samples_a) >= 2:
            dists = [
                float(np.hypot(*(pf.torso_centre(sa) - pf.torso_centre(sb)))) / max(1.0, 0.5 * (pf.torso_length(sa) + pf.torso_length(sb)))
                for sa, sb in zip(samples_a, samples_b)
            ]
            cos_vals: list[float] = []
            for i in range(1, len(samples_a)):
                dt = max(1e-4, samples_a[i].ts - samples_a[i - 1].ts)
                va = (pf.torso_centre(samples_a[i]) - pf.torso_centre(samples_a[i - 1])) / dt
                vb = (pf.torso_centre(samples_b[i]) - pf.torso_centre(samples_b[i - 1])) / dt
                na, nb = float(np.hypot(*va)), float(np.hypot(*vb))
                if na > 1e-3 and nb > 1e-3:
                    cos_vals.append(float(np.dot(va, vb) / (na * nb)))
            if "follow_distance" in FEATURE_ALLOWLIST:
                out["follow_distance"] = float(min(dists))
            if "tandem_speed_corr" in FEATURE_ALLOWLIST:
                out["tandem_speed_corr"] = float(np.mean(cos_vals)) if cos_vals else 0.0
        else:
            if "follow_distance" in FEATURE_ALLOWLIST:
                out["follow_distance"] = 5.0
            if "tandem_speed_corr" in FEATURE_ALLOWLIST:
                out["tandem_speed_corr"] = 0.0

    if "pacing_reversals" in FEATURE_ALLOWLIST:
        reversals = 0
        prev_dir = 0.0
        for i in range(1, len(samples_a)):
            dx = float(pf.torso_centre(samples_a[i])[0] - pf.torso_centre(samples_a[i - 1])[0])
            if abs(dx) > 0.03 * torso:
                cur_dir = 1.0 if dx > 0 else -1.0
                if prev_dir != 0.0 and cur_dir != prev_dir:
                    reversals += 1
                prev_dir = cur_dir
        out["pacing_reversals"] = float(reversals)

    if "crouch_shield_ratio" in FEATURE_ALLOWLIST:
        ref_h = max(1.0, float(meta.get("standing_height_px", torso * 3.0)))
        cur_h = max(1.0, latest.box[3] - latest.box[1])
        crouch = max(0.0, min(1.0, 1.0 - cur_h / ref_h))
        if np.all(np.isfinite(latest.kps[_NOSE])):
            head_drop = max(0.0, (latest.kps[_NOSE][1] - (hip[1] - torso * 1.35)) / torso)
            crouch = max(crouch, min(1.0, head_drop))
        out["crouch_shield_ratio"] = float(crouch)

    return out


def _extract_allowlisted_enet_frames(
    raw_a: np.ndarray,
    raw_b: np.ndarray | None,
    timestamps: np.ndarray,
    fallback_scale: float,
    meta: dict[str, Any],
) -> list[dict[str, float]]:
    """Extract ``ENET_WINDOW_T`` strictly causal allowlisted feature dicts from pixel sequences."""
    t_len = raw_a.shape[0]
    samples_a, full_box_hist_a = _raw_to_samples(raw_a, timestamps, fallback_scale)
    box_samples_a = list(full_box_hist_a.samples)
    samples_b = _raw_to_samples(raw_b, timestamps, fallback_scale)[0] if raw_b is not None else None
    obj_dist_seq = meta.get("object_wrist_distance_seq")

    end_indices = [
        round(i * (t_len - 1) / max(1, ENET_WINDOW_T - 1))
        for i in range(ENET_WINDOW_T)
    ]
    frames: list[dict[str, float]] = []
    for end_idx in end_indices:
        slice_end = end_idx + 1
        wa = samples_a[:slice_end]
        wb = samples_b[:slice_end] if samples_b is not None else None
        latest_a = wa[-1]
        ts_now = latest_a.ts

        # Strictly causal BoxHistory containing only samples with s.ts <= ts_now.
        causal_box_hist_a = BoxHistory(seconds=max(5.0, float(ts_now - timestamps[0]) + 1.0))
        for bsample in box_samples_a:
            if bsample.ts <= ts_now:
                causal_box_hist_a.add(bsample.ts, bsample.box, bsample.velocity)

        if obj_dist_seq is not None and len(obj_dist_seq) > 0:
            causal_obj_dist = float(obj_dist_seq[min(slice_end - 1, len(obj_dist_seq) - 1)])
        else:
            causal_obj_dist = float(meta.get("object_wrist_distance", 2.5))

        sa = pf.wrist_speeds(wa)
        ea = float(np.mean(np.square([v for _t, v in sa]))) if sa else 0.0
        if wb is not None:
            sb = pf.wrist_speeds(wb)
            eb = float(np.mean(np.square([v for _t, v in sb]))) if sb else 0.0
            pairs = list(zip(wa, wb))
            app = pf.approach_features(pairs)
            approach_speed = float(app["approach_speed"])
            min_dist = float(app["min_distance"])
            react = float(max(pf.reaction_impulse(wa, wb), pf.reaction_impulse(wb, wa)))
            asym = float(abs(ea - eb) / (ea + eb)) if (ea + eb) > 1e-9 else 0.0
            overlap_s = float(pf.embrace_seconds(wa, wb))
            alt = float(pf.alternation_count([wa, wb]))
            wrist_peak_s = float(max([v for _t, v in sa + sb] or [0.0]))
            wrist_peak_a = float(max(pf._accel_peak(sa), pf._accel_peak(sb)))
            # Radial divergence proxy from pair centres over the causal prefix.
            c_a = pf.torso_centre(wa[-1])
            c_b = pf.torso_centre(wb[-1])
            p_a = pf.torso_centre(wa[0])
            p_b = pf.torso_centre(wb[0])
            dt_span = max(1e-3, wa[-1].ts - wa[0].ts)
            d_start = float(np.hypot(*(p_a - p_b)))
            d_end = float(np.hypot(*(c_a - c_b)))
            h_avg = max(1.0, 0.5 * ((wa[-1].box[3] - wa[-1].box[1]) + (wb[-1].box[3] - wb[-1].box[1])))
            track_div = float(abs(d_end - d_start) / h_avg / dt_span)
        else:
            approach_speed = 0.0
            min_dist = 4.0
            react = 0.0
            asym = 0.0
            overlap_s = 0.0
            alt = float(pf.alternation_count([wa]))
            wrist_peak_s = float(max([v for _t, v in sa] or [0.0]))
            wrist_peak_a = float(pf._accel_peak(sa))
            track_div = 0.0

        # Post-fall stillness measured causally on the trailing frames of the prefix.
        stillness_s = 0.0
        for idx in range(len(wa) - 1, 0, -1):
            dt = max(1e-4, wa[idx].ts - wa[idx - 1].ts)
            c0 = np.array([(wa[idx - 1].box[0] + wa[idx - 1].box[2]) * 0.5, (wa[idx - 1].box[1] + wa[idx - 1].box[3]) * 0.5])
            c1 = np.array([(wa[idx].box[0] + wa[idx].box[2]) * 0.5, (wa[idx].box[1] + wa[idx].box[3]) * 0.5])
            h_cur = max(1.0, wa[idx].box[3] - wa[idx].box[1])
            if (float(np.hypot(*(c1 - c0))) / h_cur / dt) <= pf.STILL_SPEED:
                stillness_s += dt
            else:
                break

        candidate: dict[str, float] = {
            "approach_speed": approach_speed,
            "min_distance": min_dist,
            "wrist_peak_speed": wrist_peak_s,
            "wrist_peak_accel": wrist_peak_a,
            "limb_energy_asymmetry": asym,
            "reaction_impulse": react,
            "alternation_count": alt,
            "overlap_low_velocity_s": overlap_s,
            "hip_descent_speed": float(pf.peak_descent(causal_box_hist_a, ts_now)),
            "post_fall_stillness_s": float(stillness_s),
            "aspect_change": float(pf.peak_aspect_change(causal_box_hist_a, ts_now)),
            "raised_arm": float(max(pf.raised_arm(s) for s in wa)),
            "object_wrist_distance": causal_obj_dist,
            "group_size": float(meta.get("group_size", 2.0 if wb is not None else 1.0)),
            "track_divergence": track_div,
            "dwell_s": float(meta.get("dwell_s", 10.0)),
            "motion_zscore": float(meta.get("motion_zscore", 0.0)),
            "facing_valid": 1.0 if pf.facing_valid(latest_a) else 0.0,
        }
        candidate.update(_compute_optional_extended_features(wa, wb, causal_box_hist_a, meta))

        filtered = {
            key: float(val) if math.isfinite(float(val)) else 0.0
            for key, val in candidate.items()
            if key in FEATURE_ALLOWLIST
        }
        frames.append(validate_allowlisted_features(filtered))
    return frames


def generate_clean_behavioral_corpus(
    cfg: BehavioralCorpusConfig,
) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    """Generate a deterministic clean-commercial behavioral skeleton & E-Net corpus."""
    if cfg.provenance != PROVENANCE_CLEAN:
        raise ValueError(
            f"generate_clean_behavioral_corpus requires provenance={PROVENANCE_CLEAN!r}, got {cfg.provenance!r}"
        )
    if cfg.samples_per_class <= 0:
        raise ValueError("samples_per_class must be >= 1")
    if cfg.window_t < 2:
        raise ValueError("window_t must be >= 2")

    rng = np.random.default_rng(cfg.seed)
    class_list: list[str] = list(SINGLE_PERSON_STGCN_CLASSES) + list(PAIR_SCENE_PRECURSOR_CLASSES)
    if cfg.include_hard_negatives:
        class_list.extend(HARD_NEGATIVE_FOILS)

    primary_list: list[np.ndarray] = []
    secondary_list: list[np.ndarray] = []
    pair_feat_list: list[np.ndarray] = []
    solo_labels_list: list[np.ndarray] = []
    pair_labels_list: list[np.ndarray] = []
    hn_flags: list[bool] = []
    enet_windows_list: list[np.ndarray] = []
    enet_labels_list: list[float] = []
    records: list[dict[str, Any]] = []

    sample_idx = 0
    for cls_name in class_list:
        is_solo = cls_name in SINGLE_PERSON_STGCN_CLASSES
        is_pair = cls_name in PAIR_SCENE_PRECURSOR_CLASSES
        is_hn = cls_name in HARD_NEGATIVE_FOILS
        has_pair = is_pair or cls_name in _PAIR_FOILS
        stream = "solo" if is_solo else ("pair_scene" if is_pair else "hard_negative")

        for k in range(cfg.samples_per_class):
            # Cover 4–15 fps explicitly across samples within each class.
            if cfg.samples_per_class >= 2:
                frac = k / float(cfg.samples_per_class - 1)
                base_fps = _FPS_MIN + frac * (_FPS_MAX - _FPS_MIN)
                fps = float(np.clip(base_fps + rng.uniform(-0.8, 0.8), _FPS_MIN, _FPS_MAX))
            else:
                fps = float(np.clip(cfg.fps, _FPS_MIN, _FPS_MAX))

            timestamps = np.arange(cfg.window_t, dtype=np.float64) / fps
            pitch_deg = float(rng.uniform(-20.0, 25.0))
            scale_px = float(rng.uniform(48.0, 132.0))
            origin_px = np.array(
                [float(rng.uniform(280.0, 960.0)), float(rng.uniform(220.0, 480.0))],
                dtype=np.float64,
            )

            truncate_lower = (cls_name == "seated_desk_fidget") or (not has_pair and float(rng.random()) < 0.22)
            truncate_hips = (cls_name == "seated_desk_fidget") or (truncate_lower and float(rng.random()) < 0.4)

            local_a, local_b, meta = _synthesize_actor_trajectories(cls_name, cfg.window_t, fps, rng)
            meta["standing_height_px"] = scale_px * float(meta.get("standing_height", 3.0))

            raw_a = _apply_camera_and_sensor_realism(
                local_a,
                timestamps,
                scale_px=scale_px,
                origin_px=origin_px,
                pitch_deg=pitch_deg,
                truncate_lower=truncate_lower,
                truncate_hips=truncate_hips,
                rng=rng,
            )
            raw_b = (
                _apply_camera_and_sensor_realism(
                    local_b,
                    timestamps,
                    scale_px=scale_px,
                    origin_px=origin_px,
                    pitch_deg=pitch_deg,
                    truncate_lower=truncate_lower and float(rng.random()) < 0.35,
                    truncate_hips=False,
                    rng=rng,
                )
                if local_b is not None
                else None
            )

            norm_a = causal_normalize_skeleton_sequence(raw_a)
            norm_b = (
                causal_normalize_skeleton_sequence(raw_b)
                if raw_b is not None
                else np.zeros((cfg.window_t, 17, 3), dtype=np.float32)
            )
            pair_feats = _build_pair_features(raw_a, raw_b, timestamps, float(meta["group_size"]))

            solo_y = np.zeros(len(SINGLE_PERSON_STGCN_CLASSES), dtype=np.float32)
            pair_y = np.zeros(len(PAIR_SCENE_PRECURSOR_CLASSES), dtype=np.float32)
            if is_solo:
                solo_y[SINGLE_PERSON_STGCN_CLASSES.index(cls_name)] = 1.0
            elif is_pair:
                pair_y[PAIR_SCENE_PRECURSOR_CLASSES.index(cls_name)] = 1.0

            frames = _extract_allowlisted_enet_frames(raw_a, raw_b, timestamps, scale_px, meta)
            enet_win = standardize_allowlist_window(frames, window_t=ENET_WINDOW_T).astype(np.float32)
            label_int = 0 if is_hn else 1
            pattern_key = _PATTERN_MAP[cls_name]
            if pattern_key not in PATTERNS:
                pattern_key = next(iter(sorted(PATTERNS)))

            primary_list.append(norm_a)
            secondary_list.append(norm_b)
            pair_feat_list.append(pair_feats)
            solo_labels_list.append(solo_y)
            pair_labels_list.append(pair_y)
            hn_flags.append(is_hn)
            enet_windows_list.append(enet_win)
            enet_labels_list.append(float(label_int))

            records.append(
                {
                    "index": sample_idx,
                    "class_name": cls_name,
                    "stream": stream,
                    "is_hard_negative": is_hn,
                    "provenance": PROVENANCE_CLEAN,
                    "fps": round(fps, 3),
                    "truncated_lower_body": bool(truncate_lower),
                    "camera_pitch_deg": round(pitch_deg, 2),
                    "camera_scale": round(scale_px, 2),
                    "solo_targets": {c: float(solo_y[i]) for i, c in enumerate(SINGLE_PERSON_STGCN_CLASSES)},
                    "pair_targets": {c: float(pair_y[i]) for i, c in enumerate(PAIR_SCENE_PRECURSOR_CLASSES)},
                    "pattern": pattern_key,
                    "label": label_int,
                    "sampling_propensity": 1.0,
                    "frames": frames,
                }
            )
            sample_idx += 1

    feature_names = np.asarray(sorted(FEATURE_ALLOWLIST), dtype="<U64")
    arrays: dict[str, np.ndarray] = {
        "primary_skeletons": np.stack(primary_list, axis=0).astype(np.float32),
        "secondary_skeletons": np.stack(secondary_list, axis=0).astype(np.float32),
        "pair_features": np.stack(pair_feat_list, axis=0).astype(np.float32),
        "solo_labels": np.stack(solo_labels_list, axis=0).astype(np.float32),
        "pair_labels": np.stack(pair_labels_list, axis=0).astype(np.float32),
        "is_hard_negative": np.asarray(hn_flags, dtype=bool),
        "enet_windows": np.stack(enet_windows_list, axis=0).astype(np.float32),
        "enet_labels": np.asarray(enet_labels_list, dtype=np.float32),
        "enet_feature_names": feature_names,
    }
    return arrays, records


def _coerce_frame_xyc(raw: Any) -> np.ndarray:
    arr = np.asarray(raw, dtype=np.float32)
    if arr.shape == (17, 3):
        return arr
    if arr.shape == (17, 2):
        conf = np.where(np.all(np.isfinite(arr), axis=1), 1.0, 0.0).astype(np.float32)
        return np.concatenate([arr, conf[:, None]], axis=1)
    if arr.size == 51:
        return arr.reshape(17, 3)
    if arr.size == 34:
        xy = arr.reshape(17, 2)
        conf = np.where(np.all(np.isfinite(xy), axis=1), 1.0, 0.0).astype(np.float32)
        return np.concatenate([xy, conf[:, None]], axis=1)
    raise ValueError(f"Unsupported keypoint frame shape {tuple(arr.shape)}")


def _parse_poselift_pickle(payload: Any) -> list[dict[int, np.ndarray]]:
    """Normalize common PoseLift pickle structures into a list of actor frame dicts."""
    actors: list[dict[int, np.ndarray]] = []
    if isinstance(payload, np.ndarray):
        if payload.ndim == 3 and payload.shape[1] == 17:
            actors.append({t: _coerce_frame_xyc(payload[t]) for t in range(payload.shape[0])})
        elif payload.ndim == 4 and payload.shape[2] == 17:
            for i in range(payload.shape[0]):
                actors.append({t: _coerce_frame_xyc(payload[i, t]) for t in range(payload.shape[1])})
        return actors

    if isinstance(payload, Sequence) and not isinstance(payload, (str, bytes)):
        actors.append({t: _coerce_frame_xyc(frame) for t, frame in enumerate(payload)})
        return actors

    if isinstance(payload, dict):
        if "keypoints" in payload or "pose" in payload:
            key = "keypoints" if "keypoints" in payload else "pose"
            return _parse_poselift_pickle(payload[key])
        for actor_frames in payload.values():
            if isinstance(actor_frames, dict):
                parsed: dict[int, np.ndarray] = {}
                for f_idx, frame in actor_frames.items():
                    try:
                        parsed[int(f_idx)] = _coerce_frame_xyc(frame)
                    except (TypeError, ValueError):
                        continue
                if parsed:
                    actors.append(parsed)
            else:
                actors.extend(_parse_poselift_pickle(actor_frames))
    return actors


def _load_clip_annotation(annotation_dir: Path, stem: str) -> np.ndarray | None:
    npy_path = annotation_dir / f"{stem}.npy"
    if npy_path.is_file():
        return np.asarray(np.load(npy_path)).reshape(-1)
    json_path = annotation_dir / f"{stem}.json"
    if json_path.is_file():
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return np.asarray(raw, dtype=np.float32).reshape(-1)
        if isinstance(raw, dict):
            for k in ("labels", "anomaly", "frames"):
                if isinstance(raw.get(k), list):
                    return np.asarray(raw[k], dtype=np.float32).reshape(-1)
            if "label" in raw:
                return np.asarray([float(raw["label"])], dtype=np.float32)
    txt_path = annotation_dir / f"{stem}.txt"
    if txt_path.is_file():
        tokens = txt_path.read_text(encoding="utf-8").strip().split()
        if tokens:
            return np.asarray([float(tok) for tok in tokens], dtype=np.float32)
    return None


_ALLOWED_UNPICKLE_GLOBALS: frozenset[tuple[str, str]] = frozenset(
    {
        ("builtins", "dict"),
        ("builtins", "list"),
        ("builtins", "tuple"),
        ("builtins", "set"),
        ("builtins", "frozenset"),
        ("builtins", "int"),
        ("builtins", "float"),
        ("builtins", "str"),
        ("builtins", "bytes"),
        ("builtins", "bool"),
        ("builtins", "complex"),
        ("builtins", "slice"),
        ("builtins", "object"),
        ("numpy", "ndarray"),
        ("numpy", "dtype"),
        ("numpy.core.multiarray", "_reconstruct"),
        ("numpy.core.multiarray", "scalar"),
        ("numpy._core.multiarray", "_reconstruct"),
        ("numpy._core.multiarray", "scalar"),
        ("numpy.core.numeric", "_frombuffer"),
        ("numpy._core.numeric", "_frombuffer"),
        ("_codecs", "encode"),
    }
)


class _RestrictedUnpickler(pickle.Unpickler):
    """Strict unpickler allowlisting only safe NumPy/builtin reconstruction globals."""

    def find_class(self, module: str, name: str) -> Any:
        if (module, name) not in _ALLOWED_UNPICKLE_GLOBALS:
            raise pickle.UnpicklingError(
                f"Forbidden pickle global blocked: {module}.{name}"
            )
        if module == "_codecs" and name == "encode":
            import _codecs

            return _codecs.encode
        return super().find_class(module, name)


def _safe_load_poselift_pickle(handle: Any) -> Any:
    return _RestrictedUnpickler(handle).load()


def import_poselift_byod(
    pkl_dir: Path | str,
    annotation_dir: Path | str,
    *,
    map_binary_to: str = "concealment_tuck",
    window_t: int = STGCN_TEMPORAL_WINDOW,
    stride: int = 12,
    fps: float = 12.0,
) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    """Isolated local PoseLift BYOD loader strictly tagged ``provenance="research_byod"``."""
    if map_binary_to not in SINGLE_PERSON_STGCN_CLASSES:
        raise ValueError(
            f"Invalid map_binary_to={map_binary_to!r}; expected one of {SINGLE_PERSON_STGCN_CLASSES}"
        )
    pkl_root = Path(pkl_dir)
    ann_root = Path(annotation_dir)
    if not pkl_root.is_dir():
        raise FileNotFoundError(f"PoseLift pickle directory not found: {pkl_root}")
    if not ann_root.is_dir():
        raise FileNotFoundError(f"PoseLift annotation directory not found: {ann_root}")

    pkl_files = sorted(pkl_root.glob("*.pkl"))
    if not pkl_files:
        raise FileNotFoundError(f"No .pkl files found in {pkl_root}")

    primary_list: list[np.ndarray] = []
    secondary_list: list[np.ndarray] = []
    pair_feat_list: list[np.ndarray] = []
    solo_labels_list: list[np.ndarray] = []
    pair_labels_list: list[np.ndarray] = []
    hn_flags: list[bool] = []
    enet_windows_list: list[np.ndarray] = []
    enet_labels_list: list[float] = []
    records: list[dict[str, Any]] = []

    target_idx = SINGLE_PERSON_STGCN_CLASSES.index(map_binary_to)
    sample_idx = 0

    for pkl_path in pkl_files:
        with pkl_path.open("rb") as handle:
            # Isolated user-supplied local BYOD pickle loaded via strict allowlist unpickler.
            payload = _safe_load_poselift_pickle(handle)
        actors = _parse_poselift_pickle(payload)
        ann = _load_clip_annotation(ann_root, pkl_path.stem)

        for actor_frames in actors:
            frame_indices = sorted(actor_frames.keys())
            if not frame_indices:
                continue
            start_f, end_f = frame_indices[0], frame_indices[-1]
            span_len = end_f - start_f + 1
            starts = [0] if span_len <= window_t else list(range(0, span_len - window_t + 1, max(1, stride)))
            if span_len > window_t and starts[-1] != span_len - window_t:
                starts.append(span_len - window_t)

            for offset in starts:
                raw_win = np.zeros((window_t, 17, 3), dtype=np.float32)
                win_ann = np.zeros(window_t, dtype=np.float32)
                last_seen: np.ndarray | None = None
                for k in range(window_t):
                    f_idx = start_f + min(offset + k, span_len - 1)
                    if f_idx in actor_frames:
                        raw_win[k] = actor_frames[f_idx]
                        last_seen = actor_frames[f_idx]
                    elif last_seen is not None:
                        raw_win[k, :, :2] = last_seen[:, :2]
                        raw_win[k, :, 2] = 0.0
                    if ann is not None and len(ann) > 0:
                        if len(ann) == 1:
                            win_ann[k] = float(ann[0] > 0)
                        elif 0 <= f_idx < len(ann):
                            win_ann[k] = float(ann[f_idx] > 0)

                timestamps = np.arange(window_t, dtype=np.float64) / max(fps, 1e-3)
                norm_a = causal_normalize_skeleton_sequence(raw_win)
                norm_b = np.zeros((window_t, 17, 3), dtype=np.float32)
                pair_feats = _build_pair_features(raw_win, None, timestamps, 1.0)
                label_int = 1 if bool(np.any(win_ann > 0.0)) else 0

                solo_y = np.zeros(len(SINGLE_PERSON_STGCN_CLASSES), dtype=np.float32)
                pair_y = np.zeros(len(PAIR_SCENE_PRECURSOR_CLASSES), dtype=np.float32)
                if label_int == 1:
                    solo_y[target_idx] = 1.0

                meta = {"group_size": 1.0, "object_wrist_distance": 2.5, "motion_zscore": 0.0, "dwell_s": 0.0}
                frames = _extract_allowlisted_enet_frames(raw_win, None, timestamps, 80.0, meta)
                enet_win = standardize_allowlist_window(frames, window_t=ENET_WINDOW_T).astype(np.float32)

                primary_list.append(norm_a)
                secondary_list.append(norm_b)
                pair_feat_list.append(pair_feats)
                solo_labels_list.append(solo_y)
                pair_labels_list.append(pair_y)
                hn_flags.append(label_int == 0)
                enet_windows_list.append(enet_win)
                enet_labels_list.append(float(label_int))

                records.append(
                    {
                        "index": sample_idx,
                        "class_name": map_binary_to if label_int == 1 else "benign_byod",
                        "stream": "solo" if label_int == 1 else "hard_negative",
                        "is_hard_negative": label_int == 0,
                        "provenance": PROVENANCE_BYOD,
                        "source_clip": pkl_path.stem,
                        "annotation_found": ann is not None,
                        "fps": round(float(fps), 3),
                        "truncated_lower_body": False,
                        "solo_targets": {c: float(solo_y[i]) for i, c in enumerate(SINGLE_PERSON_STGCN_CLASSES)},
                        "pair_targets": {c: float(pair_y[i]) for i, c in enumerate(PAIR_SCENE_PRECURSOR_CLASSES)},
                        "pattern": _PATTERN_MAP[map_binary_to],
                        "label": label_int,
                        "sampling_propensity": 1.0,
                        "frames": frames,
                    }
                )
                sample_idx += 1

    if not primary_list:
        raise ValueError(f"No valid skeleton windows extracted from {pkl_root}")

    feature_names = np.asarray(sorted(FEATURE_ALLOWLIST), dtype="<U64")
    arrays: dict[str, np.ndarray] = {
        "primary_skeletons": np.stack(primary_list, axis=0).astype(np.float32),
        "secondary_skeletons": np.stack(secondary_list, axis=0).astype(np.float32),
        "pair_features": np.stack(pair_feat_list, axis=0).astype(np.float32),
        "solo_labels": np.stack(solo_labels_list, axis=0).astype(np.float32),
        "pair_labels": np.stack(pair_labels_list, axis=0).astype(np.float32),
        "is_hard_negative": np.asarray(hn_flags, dtype=bool),
        "enet_windows": np.stack(enet_windows_list, axis=0).astype(np.float32),
        "enet_labels": np.asarray(enet_labels_list, dtype=np.float32),
        "enet_feature_names": feature_names,
    }
    return arrays, records


def export_behavioral_corpus(out_dir: Path | str, cfg: BehavioralCorpusConfig) -> dict[str, Any]:
    """Generate and persist deterministic ``corpus.npz`` + ``metadata.json`` into ``out_dir``."""
    arrays, records = generate_clean_behavioral_corpus(cfg)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(dest / "corpus.npz", **arrays)
    summary = {
        "provenance": PROVENANCE_CLEAN,
        "num_samples": int(arrays["primary_skeletons"].shape[0]),
        "window_t": int(cfg.window_t),
        "enet_window_t": ENET_WINDOW_T,
        "enet_features": sorted(FEATURE_ALLOWLIST),
        "solo_classes": list(SINGLE_PERSON_STGCN_CLASSES),
        "pair_classes": list(PAIR_SCENE_PRECURSOR_CLASSES),
        "hard_negative_foils": list(HARD_NEGATIVE_FOILS) if cfg.include_hard_negatives else [],
        "seed": int(cfg.seed),
        "windows": records,
    }
    (dest / "metadata.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export clean-room behavioral skeleton & feature corpus.")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--samples-per-class", type=int, default=16)
    parser.add_argument("--fps", type=float, default=12.0)
    parser.add_argument("--window-t", type=int, default=STGCN_TEMPORAL_WINDOW)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-hard-negatives", action="store_true")
    args = parser.parse_args(argv)

    cfg = BehavioralCorpusConfig(
        samples_per_class=args.samples_per_class,
        fps=args.fps,
        window_t=args.window_t,
        seed=args.seed,
        include_hard_negatives=not args.no_hard_negatives,
    )
    summary = export_behavioral_corpus(args.out_dir, cfg)
    print(f"Exported {summary['num_samples']} clean_commercial samples to {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
