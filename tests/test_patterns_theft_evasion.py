"""Tests for Task 2 (Addition 2): concealment_egress, tailgating_bypass, and evasive_shielding."""

from __future__ import annotations

import math
from types import SimpleNamespace

import numpy as np
import pytest

from sentinel.config import SentinelConfig
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.models.pattern import PatternCameraSettings
from sentinel.models.zone import Zone
from sentinel.patterns import catalog, features, history, policy
from sentinel.patterns.gate import InteractionGate, PersonState
from sentinel.patterns.history import BoxHistory, PoseSample
from sentinel.patterns.pose import PoseEngine, PoseWorker
from sentinel.patterns.scoring import score_pattern
from sentinel.patterns.settings import EffectivePatternSettings, ZoneSpec
from sentinel.patterns.stage import PatternStage
from sentinel.risk.conformal import KEYPOINT_FEATURES

NEW_FEATURES = frozenset(
    {
        "pocket_tuck_ratio",
        "wrist_torso_dwell_s",
        "egress_accel",
        "follow_distance",
        "tandem_speed_corr",
        "pacing_reversals",
        "crouch_shield_ratio",
    }
)
NEW_PATTERNS = ("concealment_egress", "tailgating_bypass", "evasive_shielding")


def _make_pose_sample(
    ts: float,
    cx: float,
    foot_y: float = 420.0,
    torso: float = 100.0,
    *,
    nose_offset: tuple[float, float] = (0.0, -1.35),
    l_sho_offset: tuple[float, float] = (-0.36, -1.00),
    r_sho_offset: tuple[float, float] = (0.36, -1.00),
    l_elb_offset: tuple[float, float] = (-0.46, -0.52),
    r_elb_offset: tuple[float, float] = (0.46, -0.52),
    l_wri_offset: tuple[float, float] = (-0.44, -0.05),
    r_wri_offset: tuple[float, float] = (0.44, -0.05),
    l_hip_offset: tuple[float, float] = (-0.22, 0.0),
    r_hip_offset: tuple[float, float] = (0.22, 0.0),
    l_kne_offset: tuple[float, float] = (-0.24, 0.85),
    r_kne_offset: tuple[float, float] = (0.24, 0.85),
    l_ank_offset: tuple[float, float] = (-0.26, 1.65),
    r_ank_offset: tuple[float, float] = (0.26, 1.65),
    hip_y_shift: float = 0.0,
    conf_overrides: dict[int, float] | None = None,
    box_override: tuple[float, float, float, float] | None = None,
) -> PoseSample:
    """Build a COCO-17 PoseSample in pixel coordinates centered on the hip midpoint."""
    hip = np.array([cx, foot_y - 1.65 * torso + hip_y_shift * torso], dtype=np.float64)
    kps = np.full((17, 2), np.nan, dtype=np.float64)
    mapping = {
        0: nose_offset,
        5: l_sho_offset,
        6: r_sho_offset,
        7: l_elb_offset,
        8: r_elb_offset,
        9: l_wri_offset,
        10: r_wri_offset,
        11: l_hip_offset,
        12: r_hip_offset,
        13: l_kne_offset,
        14: r_kne_offset,
        15: l_ank_offset,
        16: r_ank_offset,
    }
    conf = np.ones(17, dtype=np.float64) * 0.94
    for idx, off in mapping.items():
        kps[idx] = hip + np.asarray(off, dtype=np.float64) * torso
    for eye_ear in (1, 2, 3, 4):
        kps[eye_ear] = kps[0] + np.array([0.0, -5.0])
    if conf_overrides:
        for idx, cval in conf_overrides.items():
            conf[idx] = cval
            if cval < 0.3:
                kps[idx] = np.nan
    if box_override is not None:
        box = box_override
    else:
        valid = np.all(np.isfinite(kps), axis=1)
        pts = kps[valid]
        box = (
            float(pts[:, 0].min() - 18.0),
            float(pts[:, 1].min() - 22.0),
            float(pts[:, 0].max() + 18.0),
            float(pts[:, 1].max() + 10.0),
        )
    return PoseSample(ts=ts, kps=kps, conf=conf, box=box)


def test_catalog_history_conformal_and_banned_words():
    assert catalog.SCORER_VERSION == "priors-2026-12-19"
    assert len(catalog.FEATURE_ALLOWLIST) == 25
    assert NEW_FEATURES <= catalog.FEATURE_ALLOWLIST
    assert NEW_FEATURES <= set(catalog.SIGNAL_LABELS)
    assert {"pocket_tuck_ratio", "wrist_torso_dwell_s", "crouch_shield_ratio"} <= KEYPOINT_FEATURES
    assert history.HISTORY_SECONDS == 4.0
    assert history.BOX_HISTORY_SECONDS == 5.0
    assert (features.NOSE, features.L_ELB, features.R_ELB, features.L_KNE, features.R_KNE) == (0, 7, 8, 13, 14)

    expected = {
        "concealment_egress": ("alert", 8, True, False, 600),
        "tailgating_bypass": ("alert", 6, False, True, 800),
        "evasive_shielding": ("early_warning", 4, True, False, 1200),
    }
    for name, (stage, min_fps, default_on, opt_in, persistence_ms) in expected.items():
        spec = catalog.PATTERNS[name]
        assert spec.stage == stage
        assert spec.min_fps == min_fps
        assert spec.default_on is default_on
        assert spec.opt_in is opt_in
        assert spec.confrontation is False
        assert spec.keypoint_based is True
        assert spec.persistence_ms == persistence_ms
        assert name in catalog.BURST_PRIORITY
        assert name not in catalog.CONFRONTATION_PATTERNS

    operator_texts = [
        *[p.label for p in catalog.PATTERNS.values()],
        *catalog.SIGNAL_LABELS.values(),
        *catalog.DEFAULT_SOPS.values(),
        catalog.SOP_FOOTER,
        policy.NOTICE_TEXT,
        policy.EU_NOTICE_TEXT,
        *policy.REASON_TEXT.values(),
    ]
    joined = "\n".join(operator_texts).lower()
    for word in catalog.BANNED_WORDS:
        assert word not in joined, f"banned word {word!r} in operator copy"


def test_concealment_egress_with_wrist_dropout_and_benign_discriminators():
    fps = 12.0
    dt = 1.0 / fps
    torso = 90.0

    # 1. Positive: reach -> tuck near hip with 3-frame wrist dropout (conf < 0.3) -> egress acceleration
    pos_samples: list[PoseSample] = []
    pos_boxes = BoxHistory()
    cx = 200.0
    for i in range(24):
        t = i * dt
        u = i / 23.0
        if u < 0.25:
            rw = (0.72, -0.35)
            conf_ov = None
        elif u < 0.65:
            rw = (0.16, 0.08)
            conf_ov = {10: 0.12} if 0.40 <= u <= 0.54 else None
        else:
            rw = (0.20, 0.06)
            conf_ov = None
        egress_u = max(0.0, (u - 0.50) / 0.50)
        cx = 200.0 + torso * (0.10 * u + 3.2 * (egress_u**2.0))
        s = _make_pose_sample(t, cx, torso=torso, r_wri_offset=rw, conf_overrides=conf_ov)
        pos_samples.append(s)
        pos_boxes.add(t, s.box)

    pos_feats = features.concealment_egress_features(pos_samples, pos_boxes)
    assert pos_feats is not None
    assert set(pos_feats) <= catalog.FEATURE_ALLOWLIST
    assert pos_feats["pocket_tuck_ratio"] > 0.45
    assert pos_feats["wrist_torso_dwell_s"] > 0.8
    assert pos_feats["egress_accel"] > 1.0
    assert score_pattern("concealment_egress", pos_feats).over

    # 2. Benign hard negative: seated typing (hands at chest height, zero egress)
    type_samples: list[PoseSample] = []
    type_boxes = BoxHistory()
    for i in range(20):
        t = i * dt
        wiggle = 0.04 * math.sin(i * 1.1)
        s = _make_pose_sample(
            t,
            300.0,
            torso=torso,
            l_wri_offset=(-0.22 + wiggle, -0.52),
            r_wri_offset=(0.22 - wiggle, -0.50),
        )
        type_samples.append(s)
        type_boxes.add(t, s.box)
    type_feats = features.concealment_egress_features(type_samples, type_boxes)
    assert type_feats is not None
    assert type_feats["pocket_tuck_ratio"] == 0.0
    assert not score_pattern("concealment_egress", type_feats).over

    # 3. Benign hard negative: standing stationary reach into pocket (zero egress acceleration)
    still_samples: list[PoseSample] = []
    still_boxes = BoxHistory()
    for i in range(20):
        t = i * dt
        s = _make_pose_sample(t, 300.0, torso=torso, r_wri_offset=(0.16, 0.09))
        still_samples.append(s)
        still_boxes.add(t, s.box)
    still_feats = features.concealment_egress_features(still_samples, still_boxes)
    assert still_feats is not None
    assert still_feats["pocket_tuck_ratio"] > 0.8
    assert still_feats["egress_accel"] < 0.2
    assert not score_pattern("concealment_egress", still_feats).over

    # 4. Short window abstains cleanly
    assert features.concealment_egress_features(pos_samples[:2], pos_boxes) is None

    # 5. Fast walk past without wrist tuck stays below threshold
    walk_samples: list[PoseSample] = []
    walk_boxes = BoxHistory()
    for i in range(20):
        t = i * dt
        u = i / 19.0
        wx = 100.0 + torso * 3.5 * (u**2.0)
        s = _make_pose_sample(t, wx, torso=torso)
        walk_samples.append(s)
        walk_boxes.add(t, s.box)
    walk_feats = features.concealment_egress_features(walk_samples, walk_boxes)
    assert walk_feats is not None
    assert walk_feats["pocket_tuck_ratio"] == 0.0
    assert not score_pattern("concealment_egress", walk_feats).over


def test_tailgating_bypass_entry_line_and_policy_gating():
    w, h = 640.0, 480.0
    torso = 80.0
    entry_line = ZoneSpec(zone_id=10, polygon=((0.50, 0.20), (0.50, 0.95)), kind="entry_line")

    # 1. Positive: two people crossing the vertical 2-pt entry_line at x=320 within < 1.0 torso length at matched speed
    pos_pairs: list[tuple[PoseSample, PoseSample]] = []
    for i in range(14):
        t = i * 0.1
        xa = 265.0 + i * 11.0  # crosses x=320 around step 5
        xb = xa - 52.0         # 0.65 torso behind leader, crosses around step 10
        pos_pairs.append((_make_pose_sample(t, xa, torso=torso), _make_pose_sample(t, xb, torso=torso)))

    tg_pos = features.tailgating_features(pos_pairs, [entry_line], frame_w=w, frame_h=h)
    assert tg_pos is not None
    assert set(tg_pos) <= catalog.FEATURE_ALLOWLIST
    assert tg_pos["follow_distance"] < 1.0
    assert tg_pos["tandem_speed_corr"] > 0.85
    assert score_pattern("tailgating_bypass", tg_pos).over

    # 2. Opposite-direction crossing -> low tandem_speed_corr, stays below threshold
    opp_pairs: list[tuple[PoseSample, PoseSample]] = []
    for i in range(14):
        t = i * 0.1
        xa = 260.0 + i * 10.0
        xb = 380.0 - i * 10.0
        opp_pairs.append((_make_pose_sample(t, xa, torso=torso), _make_pose_sample(t, xb, torso=torso)))
    tg_opp = features.tailgating_features(opp_pairs, [entry_line], frame_w=w, frame_h=h)
    assert tg_opp is None or not score_pattern("tailgating_bypass", tg_opp).over

    # 3. Stationary close pair straddling line (< 0.25 torso/s) -> speed gated out
    slow_pairs = [
        (_make_pose_sample(i * 0.1, 315.0 + i * 0.5, torso=torso), _make_pose_sample(i * 0.1, 355.0 + i * 0.5, torso=torso))
        for i in range(12)
    ]
    exit_poly = ZoneSpec(zone_id=11, polygon=((0.40, 0.20), (0.70, 0.20), (0.70, 0.98), (0.40, 0.98)), kind="exit_zone")
    tg_slow = features.tailgating_features(slow_pairs, [exit_poly], frame_w=w, frame_h=h)
    assert tg_slow is not None
    assert tg_slow["tandem_speed_corr"] == 0.0
    assert not score_pattern("tailgating_bypass", tg_slow).over

    # 4. Walking side-by-side without crossing the entry_line -> abstains (None)
    no_cross_pairs = [
        (_make_pose_sample(i * 0.1, 100.0 + i * 8.0, torso=torso), _make_pose_sample(i * 0.1, 145.0 + i * 8.0, torso=torso))
        for i in range(10)
    ]
    assert features.tailgating_features(no_cross_pairs, [entry_line], frame_w=w, frame_h=h) is None

    # 5. Polygon exit_zone occupancy while trailing closely at aligned speed -> fires
    tg_poly = features.tailgating_features(pos_pairs, [exit_poly], frame_w=w, frame_h=h)
    assert tg_poly is not None and score_pattern("tailgating_bypass", tg_poly).over

    # 6. Policy gating mirrors extended_dwell: disabled without entry_line/exit_zone, enabled with them
    site = Site(id=1, tenant_id=1, name="Retail", country="US", region="FL", site_type="retail")
    cam = Camera(id=1, tenant_id=1, site_id=1, name="Door", source_type="rtsp", source_uri="rtsp://x", audience="public_facing")
    row = PatternCameraSettings(camera_id=1, tenant_id=1, enabled=True, patterns_json={"tailgating_bypass": True, "extended_dwell": True})

    pol_none = policy.resolve_camera_policy(cam, site, row, patterns_enabled=True, zones=[])
    assert pol_none.settings.pattern_on("tailgating_bypass") is False
    assert pol_none.settings.disabled_reasons["tailgating_bypass"] == policy.R_ENTRY_EXIT_ZONES
    assert pol_none.settings.pattern_on("extended_dwell") is False
    assert pol_none.settings.disabled_reasons["extended_dwell"] == policy.R_DWELL_ZONES

    z_entry = Zone(id=1, camera_id=1, name="Entry", zone_type="entry_line", polygon=[[0.2, 0.5], [0.8, 0.5]], is_enabled=True)
    z_exit = Zone(id=2, camera_id=1, name="Exit", zone_type="exit_zone", polygon=[[0.1, 0.1], [0.3, 0.1], [0.3, 0.4]], is_enabled=True)
    z_merch = Zone(id=3, camera_id=1, name="Shelf", zone_type="merchandise", polygon=[[0.4, 0.1], [0.6, 0.1], [0.6, 0.4]], is_enabled=True)
    z_restr = Zone(id=4, camera_id=1, name="Back", zone_type="restricted", polygon=[[0.7, 0.1], [0.9, 0.1], [0.9, 0.4]], is_enabled=True)
    z_dwell = Zone(id=5, camera_id=1, name="Dwell", zone_type="pattern_dwell", polygon=[[0.1, 0.5], [0.3, 0.5], [0.3, 0.9]], config={"dwell_s": 60}, is_enabled=True)
    z_excl = Zone(id=6, camera_id=1, name="Excl", zone_type="pattern_exclusion", polygon=[[0.7, 0.5], [0.9, 0.5], [0.9, 0.9]], config={"patterns": ["rapid_approach"]}, is_enabled=True)

    # Keep PATTERN_ZONE_TYPES narrow so sentinel/api/zones.py and profiles.py keep regular zone validation intact
    assert policy.PATTERN_ZONE_TYPES == frozenset({"pattern_exclusion", "pattern_dwell"})
    pol_full = policy.resolve_camera_policy(
        cam, site, row, patterns_enabled=True, zones=[z_entry, z_exit, z_merch, z_restr, z_dwell, z_excl]
    )
    assert pol_full.settings.pattern_on("tailgating_bypass") is True
    assert pol_full.settings.pattern_on("extended_dwell") is True
    kinds = {z.kind for z in pol_full.settings.zones}
    assert {"entry_line", "exit_zone", "merchandise", "restricted", "dwell", "pattern_exclusion"} <= kinds

    # Merchandise alone must NOT unlock tailgating_bypass
    pol_merch = policy.resolve_camera_policy(cam, site, row, patterns_enabled=True, zones=[z_merch])
    assert pol_merch.settings.pattern_on("tailgating_bypass") is False


def test_evasive_shielding_reversals_hunch_and_standing_baseline():
    torso = 90.0
    standing_box_h = 3.2 * torso  # 288 px upright

    # 1. Positive: repeated 180-deg pacing reversals + hunched head-shielding (shrunk torso shoulder-hip distance!)
    pos_samples: list[PoseSample] = []
    pos_boxes = BoxHistory()
    for i in range(16):
        t = i * 0.25  # 4 fps!
        u = i / 15.0
        cx = 320.0 + 130.0 * math.sin(u * math.pi * 3.0)  # multiple clean 180-deg reversals
        # Simulate hunched posture with shrunken torso segment (shoulders lowered toward hips)
        s = _make_pose_sample(
            t,
            cx,
            torso=torso,
            nose_offset=(0.0, -0.82),
            l_sho_offset=(-0.36, -0.68),
            r_sho_offset=(0.36, -0.68),
            l_elb_offset=(-0.32, -0.78),
            r_elb_offset=(0.32, -0.78),
            l_wri_offset=(-0.18, -0.88),
            r_wri_offset=(0.18, -0.88),
            hip_y_shift=0.35,
            box_override=(cx - 55.0, 210.0, cx + 55.0, 420.0),  # height 210 < 288 standing!
        )
        pos_samples.append(s)
        pos_boxes.add(t, s.box)

    ev_pos = features.evasive_shielding_features(pos_samples, pos_boxes, baseline=standing_box_h)
    assert ev_pos is not None
    assert set(ev_pos) <= catalog.FEATURE_ALLOWLIST
    assert ev_pos["pacing_reversals"] >= 2.0
    assert ev_pos["crouch_shield_ratio"] > 0.65
    assert score_pattern("evasive_shielding", ev_pos).over

    # 2. Benign: upright straight walking (no reversals, no shielding)
    walk_samples: list[PoseSample] = []
    walk_boxes = BoxHistory()
    for i in range(16):
        t = i * 0.25
        cx = 120.0 + i * 25.0
        s = _make_pose_sample(t, cx, torso=torso)
        walk_samples.append(s)
        walk_boxes.add(t, s.box)
    ev_walk = features.evasive_shielding_features(walk_samples, walk_boxes, baseline=standing_box_h)
    assert ev_walk is not None
    assert ev_walk["pacing_reversals"] == 0.0
    assert ev_walk["crouch_shield_ratio"] < 0.2
    assert not score_pattern("evasive_shielding", ev_walk).over

    # 3. Benign: brief stationary shoe-tie crouch without pacing reversals
    shoe_samples: list[PoseSample] = []
    shoe_boxes = BoxHistory()
    for i in range(16):
        t = i * 0.25
        s = _make_pose_sample(
            t,
            320.0,
            torso=torso,
            l_wri_offset=(-0.22, 0.90),
            r_wri_offset=(0.22, 0.90),
            hip_y_shift=0.55,
            box_override=(270.0, 260.0, 370.0, 420.0),
        )
        shoe_samples.append(s)
        shoe_boxes.add(t, s.box)
    ev_shoe = features.evasive_shielding_features(shoe_samples, shoe_boxes, baseline=standing_box_h)
    assert ev_shoe is not None
    assert ev_shoe["pacing_reversals"] == 0.0
    assert not score_pattern("evasive_shielding", ev_shoe).over

    # 4. Verify upright waving greeting stays well below threshold
    wave_samples = [
        _make_pose_sample(i * 0.25, 300.0, torso=torso, r_wri_offset=(0.45 + 0.1 * math.sin(i), -1.45))
        for i in range(12)
    ]
    ev_wave = features.evasive_shielding_features(wave_samples, None, baseline=standing_box_h)
    assert ev_wave is not None and not score_pattern("evasive_shielding", ev_wave).over

    # 5. Shrunk-torso anti-aliasing check: crouching posture even with baseline=0.0 uses upper-leg length!
    ev_no_base = features.evasive_shielding_features(pos_samples, pos_boxes, baseline=0.0)
    assert ev_no_base is not None
    assert ev_no_base["crouch_shield_ratio"] > 0.6


def test_interaction_gate_solo_kinematic_and_pattern_stage_trace(tmp_path, monkeypatch):
    # 1. Zone occupancy trigger (exit_zone, merchandise, restricted)
    for kind in ("exit_zone", "merchandise", "restricted"):
        gate = InteractionGate()
        z = ZoneSpec(zone_id=1, polygon=((0.2, 0.2), (0.6, 0.2), (0.6, 0.9), (0.2, 0.9)), kind=kind)
        p = PersonState(key=7, box=(220.0, 150.0, 300.0, 380.0), velocity=(0.0, 0.0), age_s=2.0)
        res = gate.update([p], [], ts=1.0, frame_w=640, frame_h=480, zones=[z])
        assert res.open and len(res.groups) == 1
        assert res.groups[0].members == (7,)
        assert "solo_kinematic" in res.groups[0].reasons

    # 2. Rapid box-heading reversal opens solo_kinematic outside any zone
    gate_rev = InteractionGate()
    res_rev = None
    for i in range(12):
        t = i * 0.2
        x = 320.0 + (i * 32.0 if i < 6 else (12 - i) * 32.0)
        vx = 160.0 if i < 6 else -160.0
        res_rev = gate_rev.update(
            [PersonState(key=9, box=(x - 30.0, 150.0, x + 30.0, 350.0), velocity=(vx, 0.0), age_s=2.0)],
            [],
            ts=t,
            frame_w=640,
            frame_h=480,
        )
    assert res_rev is not None and res_rev.open
    assert any(g.members == (9,) and "solo_kinematic" in g.reasons for g in res_rev.groups)

    # 3. Speed surge (egress_accel) opens solo_kinematic outside any zone
    gate_acc = InteractionGate()
    res_acc = None
    for i in range(8):
        t = i * 0.15
        vx = 0.0 if i < 3 else 220.0 * ((i - 2) / 5.0)
        x = 150.0 + vx * 0.15
        res_acc = gate_acc.update(
            [PersonState(key=11, box=(x - 30.0, 150.0, x + 30.0, 350.0), velocity=(vx, 0.0), age_s=2.0)],
            [],
            ts=t,
            frame_w=640,
            frame_h=480,
        )
    assert res_acc is not None and res_acc.open
    assert any(g.members == (11,) and "solo_kinematic" in g.reasons for g in res_acc.groups)

    # 4. Calm straight walker outside zones keeps gate CLOSED
    gate_calm = InteractionGate()
    for i in range(8):
        t = i * 0.2
        x = 100.0 + i * 16.0
        res_calm = gate_calm.update(
            [PersonState(key=3, box=(x - 30.0, 150.0, x + 30.0, 350.0), velocity=(80.0, 0.0), age_s=2.0)],
            [],
            ts=t,
            frame_w=640,
            frame_h=480,
        )
    assert not res_calm.open

    # 5. PatternStage end-to-end solo kinematic trace emits clean copy (zero BANNED_WORDS)
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "44" * 32)
    now = [2000.0]
    wall = [1_700_002_000.0]

    class FakePoseSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

        def run(self, _names, feeds):
            n = feeds["input"].shape[0]
            sx = np.zeros((n, 17, 384), dtype=np.float32)
            sy = np.zeros((n, 17, 512), dtype=np.float32)
            sx[:, :, 192] = 0.95
            sy[:, 0, 160] = 0.95
            sy[:, 5:7, 190] = 0.95
            sy[:, 9:11, 290] = 0.95
            sy[:, 11:13, 285] = 0.95
            sy[:, 13:15, 375] = 0.95
            sy[:, 15:17, 465] = 0.95
            return [sx, sy]

    dummy = tmp_path / "pose.onnx"
    dummy.write_bytes(b"pose")
    worker = PoseWorker(PoseEngine(dummy, session_factory=lambda _p: FakePoseSession(), verify=False), clock=lambda: now[0], start=False)
    stage = PatternStage(worker=worker, config=SentinelConfig().patterns, spool_dir=tmp_path / "sp", clock=lambda: now[0], wall_clock=lambda: wall[0])
    trace_lines: list[str] = []
    trace = SimpleNamespace(
        emit=lambda _stg, msg, **_kw: trace_lines.append(msg),
        emit_throttled=lambda _k, _i, _stg, msg, **_kw: trace_lines.append(msg),
    )
    merch = ZoneSpec(zone_id=20, polygon=((0.05, 0.05), (0.95, 0.05), (0.95, 0.95), (0.05, 0.95)), kind="merchandise")
    settings = EffectivePatternSettings(
        camera_id=1,
        enabled=True,
        patterns={"concealment_egress": True, "evasive_shielding": True},
        zones=(merch,),
    )
    stage.set_settings(1, settings, trace=trace)
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    for step in range(18):
        dt = 1.0 / 10.0
        now[0] += dt
        wall[0] += dt
        vx = 0.0 if step < 6 else 180.0 * ((step - 5) / 12.0)
        x1 = 220.0 + (0.0 if step < 6 else (step - 5) ** 2 * 2.5)
        tr = SimpleNamespace(track_id=1, class_name="person", bbox=(x1, 140.0, x1 + 80.0, 420.0), velocity=(vx, 0.0), created_at=1995.0, gate_violation=False)
        stage.process(1, trace, frame, [tr], seq=step + 1, capture_ts=wall[0])
        while worker.run_once():
            pass
    assert any("interaction gate open" in line for line in trace_lines)
    for line in trace_lines:
        lower = line.lower()
        for word in catalog.BANNED_WORDS:
            assert word not in lower, f"banned word {word!r} in trace: {line!r}"
    stage.stop()


def test_wrist_departure_clears_occlusion_carryover_midpoint_dwell_and_pos_accel():
    torso = 90.0
    dt = 0.1

    # 1. Visible tuck -> visible departure outside POCKET_APPROACH_RADIUS -> dropout must NOT carry over
    seq_depart: list[PoseSample] = []
    for i in range(10):
        t = i * dt
        if i in (0, 1):
            # tucked at hip
            s = _make_pose_sample(t, 200.0, torso=torso, r_wri_offset=(0.16, 0.08))
        elif i in (2, 3):
            # visibly departed well outside pocket-approach radius and above chest band
            s = _make_pose_sample(t, 200.0, torso=torso, r_wri_offset=(0.85, -0.55))
        else:
            # occluded wrist (conf < 0.3)
            s = _make_pose_sample(t, 200.0, torso=torso, conf_overrides={10: 0.10})
        seq_depart.append(s)
    f_depart = features.concealment_egress_features(seq_depart, None)
    assert f_depart is not None
    # Frames 0 and 1 tucked (interval 0->1 = 0.1) + half of interval 1->2 (0.05) = 0.15 s; dropout adds 0!
    assert f_depart["wrist_torso_dwell_s"] == pytest.approx(0.15, abs=1e-6)
    assert f_depart["pocket_tuck_ratio"] == pytest.approx(0.15 / 0.9, abs=1e-6)

    # 2. Isolated single tucked frame uses midpoint weighting: 0.5*dt + 0.5*dt = dt (not 2*dt)
    seq_iso: list[PoseSample] = []
    for i in range(7):
        t = i * dt
        rw = (0.16, 0.08) if i == 3 else (0.75, -0.35)
        seq_iso.append(_make_pose_sample(t, 200.0, torso=torso, r_wri_offset=rw))
    f_iso = features.concealment_egress_features(seq_iso, None)
    assert f_iso is not None
    assert f_iso["wrist_torso_dwell_s"] == pytest.approx(dt, abs=1e-6)
    assert f_iso["pocket_tuck_ratio"] == pytest.approx(dt / (6 * dt), abs=1e-6)

    # 3. Integrated-position egress_accel with zero velocity field and box_history=None fallback
    seq_acc: list[PoseSample] = []
    boxes_zero_vel = BoxHistory()
    for i in range(15):
        t = i * 0.1
        u = max(0.0, (t - 0.3) / 1.1)
        cx = 200.0 + torso * 3.0 * (u**2.0)
        s = _make_pose_sample(t, cx, torso=torso, r_wri_offset=(0.16, 0.08))
        seq_acc.append(s)
        boxes_zero_vel.add(t, s.box, velocity=(0.0, 0.0))
    f_box = features.concealment_egress_features(seq_acc, boxes_zero_vel)
    f_nobox = features.concealment_egress_features(seq_acc, None)
    assert f_box is not None and f_box["egress_accel"] > 1.5
    assert f_nobox is not None and f_nobox["egress_accel"] > 1.5


def test_jitter_zero_reversals_elbow_shielding_and_causal_obs_max_h():
    torso = 60.0  # smaller distant subject (~192 px tall)
    standing_box_h = 3.2 * torso

    # 1. Alternating +/-3 px horizontal jitter yields 0 pacing reversals (unit-consistent standing_h scale)
    jit_samples: list[PoseSample] = []
    jit_boxes = BoxHistory()
    for i in range(16):
        t = i * 0.125  # 8 fps
        cx = 300.0 + (3.0 if i % 2 == 0 else -3.0)
        s = _make_pose_sample(t, cx, torso=torso)
        jit_samples.append(s)
        jit_boxes.add(t, s.box)
    ev_jit = features.evasive_shielding_features(jit_samples, jit_boxes, baseline=standing_box_h)
    assert ev_jit is not None
    assert ev_jit["pacing_reversals"] == 0.0

    # 2. Elbow-only shielding (wrists occluded < 0.3, elbows raised near nose)
    elb_samples: list[PoseSample] = []
    for i in range(10):
        t = i * 0.2
        s = _make_pose_sample(
            t,
            300.0,
            torso=torso,
            nose_offset=(0.0, -1.20),
            l_sho_offset=(-0.36, -0.95),
            r_sho_offset=(0.36, -0.95),
            l_elb_offset=(-0.22, -1.08),
            r_elb_offset=(0.22, -1.08),
            conf_overrides={9: 0.05, 10: 0.05},
        )
        elb_samples.append(s)
    ev_elb = features.evasive_shielding_features(elb_samples, None, baseline=standing_box_h)
    assert ev_elb is not None
    assert ev_elb["crouch_shield_ratio"] > 0.30

    # 3. Causal obs_max_h: future tall box (ts > samples[-1].ts) must not affect current features
    bh_clean = BoxHistory()
    bh_future = BoxHistory()
    for s in elb_samples:
        bh_clean.add(s.ts, s.box)
        bh_future.add(s.ts, s.box)
    bh_future.add(elb_samples[-1].ts + 0.5, (100.0, 10.0, 300.0, 510.0))
    res_clean = features.evasive_shielding_features(elb_samples, bh_clean, baseline=0.0)
    res_future = features.evasive_shielding_features(elb_samples, bh_future, baseline=0.0)
    assert res_clean is not None and res_clean == res_future


def test_tailgating_collinear_crossing_and_restricted_zone_alignment():
    w, h = 640.0, 480.0
    torso = 80.0
    entry_line = ZoneSpec(zone_id=10, polygon=((0.50, 0.20), (0.50, 0.95)), kind="entry_line")

    # Exact collinear points: leader hits x=320.0 at i=5, follower hits x=320.0 at i=10
    col_pairs: list[tuple[PoseSample, PoseSample]] = []
    for i in range(14):
        t = i * 0.1
        xa = 265.0 + i * 11.0  # i=5 -> 320.0 exactly
        xb = xa - 55.0         # i=10 -> 320.0 exactly
        col_pairs.append((_make_pose_sample(t, xa, torso=torso), _make_pose_sample(t, xb, torso=torso)))
    tg_col = features.tailgating_features(col_pairs, [entry_line], frame_w=w, frame_h=h)
    assert tg_col is not None
    assert tg_col["follow_distance"] < 1.0
    assert tg_col["tandem_speed_corr"] > 0.85
    assert score_pattern("tailgating_bypass", tg_col).over

    # restricted zone alone must NOT trigger tailgating_features (aligned with policy.py & stage.py)
    restricted_poly = ZoneSpec(
        zone_id=12,
        polygon=((0.20, 0.20), (0.80, 0.20), (0.80, 0.98), (0.20, 0.98)),
        kind="restricted",
    )
    assert features.tailgating_features(col_pairs, [restricted_poly], frame_w=w, frame_h=h) is None


def test_pattern_stage_evaluate_scores_all_three_new_patterns(tmp_path):
    from sentinel.patterns.gate import GateResult, Group
    from sentinel.patterns.history import KeypointHistory

    stage = PatternStage(config=SentinelConfig().patterns, spool_dir=tmp_path / "sp")
    cam = stage._cams.setdefault(1, stage._new_cam())
    trace = SimpleNamespace(emit=lambda *_a, **_kw: None, emit_throttled=lambda *_a, **_kw: None)
    w, h = 640, 480
    torso = 90.0

    # 1. concealment_egress via PatternStage._evaluate
    kp1 = KeypointHistory()
    bh1 = BoxHistory()
    for i in range(24):
        t = 10.0 + i * (1.0 / 12.0)
        u = i / 23.0
        rw = (0.72, -0.35) if u < 0.25 else (0.16, 0.08)
        conf_ov = {10: 0.12} if 0.40 <= u <= 0.54 else None
        egress_u = max(0.0, (u - 0.50) / 0.50)
        cx = 200.0 + torso * (0.10 * u + 3.2 * (egress_u**2.0))
        s = _make_pose_sample(t, cx, torso=torso, r_wri_offset=rw, conf_overrides=conf_ov)
        kp1.add(t, s.kps, s.conf, s.box)
        bh1.add(t, s.box)
    cam.kp[1] = kp1
    cam.gate.boxes[1] = bh1
    ts1 = kp1.last_ts
    assert ts1 is not None
    p1 = PersonState(key=1, box=bh1.samples[-1].box)
    gate1 = GateResult(groups=[Group(members=(1,), reasons={"solo_kinematic"})])
    settings1 = EffectivePatternSettings(camera_id=1, enabled=True, patterns={"concealment_egress": True})
    res1 = stage._evaluate(cam, "concealment_egress", gate1, {1: p1}, settings1, ts1, 0.0, w, h, trace)
    assert len(res1) == 1 and res1[0][2].pattern == "concealment_egress" and res1[0][2].over

    # 2. evasive_shielding via PatternStage._evaluate
    kp2 = KeypointHistory()
    bh2 = BoxHistory()
    for i in range(16):
        t = 20.0 + i * 0.25
        u = i / 15.0
        cx = 320.0 + 130.0 * math.sin(u * math.pi * 3.0)
        s = _make_pose_sample(
            t,
            cx,
            torso=torso,
            nose_offset=(0.0, -0.82),
            l_sho_offset=(-0.36, -0.68),
            r_sho_offset=(0.36, -0.68),
            l_elb_offset=(-0.32, -0.78),
            r_elb_offset=(0.32, -0.78),
            l_wri_offset=(-0.18, -0.88),
            r_wri_offset=(0.18, -0.88),
            hip_y_shift=0.35,
            box_override=(cx - 55.0, 210.0, cx + 55.0, 420.0),
        )
        kp2.add(t, s.kps, s.conf, s.box)
        bh2.add(t, s.box)
    cam.kp[2] = kp2
    cam.gate.boxes[2] = bh2
    ts2 = kp2.last_ts
    assert ts2 is not None
    p2 = PersonState(key=2, box=bh2.samples[-1].box)
    gate2 = GateResult(groups=[Group(members=(2,), reasons={"solo_kinematic"})])
    settings2 = EffectivePatternSettings(camera_id=1, enabled=True, patterns={"evasive_shielding": True})
    res2 = stage._evaluate(cam, "evasive_shielding", gate2, {2: p2}, settings2, ts2, 0.0, w, h, trace)
    assert len(res2) == 1 and res2[0][2].pattern == "evasive_shielding" and res2[0][2].over

    # 3. tailgating_bypass via PatternStage._evaluate
    kp3, kp4 = KeypointHistory(), KeypointHistory()
    for i in range(14):
        t = 30.0 + i * 0.1
        xa = 265.0 + i * 11.0
        xb = xa - 52.0
        sa = _make_pose_sample(t, xa, torso=80.0)
        sb = _make_pose_sample(t, xb, torso=80.0)
        kp3.add(t, sa.kps, sa.conf, sa.box)
        kp4.add(t, sb.kps, sb.conf, sb.box)
    cam.kp[3], cam.kp[4] = kp3, kp4
    ts3 = kp3.last_ts
    assert ts3 is not None
    p3 = PersonState(key=3, box=kp3.samples[-1].box)
    p4 = PersonState(key=4, box=kp4.samples[-1].box)
    entry_line = ZoneSpec(zone_id=10, polygon=((0.50, 0.20), (0.50, 0.95)), kind="entry_line")
    gate3 = GateResult(groups=[Group(members=(3, 4), reasons={"proximity"})])
    settings3 = EffectivePatternSettings(
        camera_id=1,
        enabled=True,
        patterns={"tailgating_bypass": True},
        zones=(entry_line,),
    )
    res3 = stage._evaluate(
        cam, "tailgating_bypass", gate3, {3: p3, 4: p4}, settings3, ts3, 0.0, w, h, trace
    )
    assert len(res3) == 1 and res3[0][2].pattern == "tailgating_bypass" and res3[0][2].over
