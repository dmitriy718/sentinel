"""Early Warning engine tests: allowlist, identity isolation, banned words, synthetic
keypoint/box trajectories, discriminators, burst scheduler, outage spool, perception
packets/relay shadow filtering, and ByteTrack pipeline regression.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sentinel.config import SentinelConfig
from sentinel.faces import messages as envelopes
from sentinel.inference.live import MAX_PACKET_BYTES, TrackView, build_perception_packet, encode_packet
from sentinel.patterns import catalog, features, messages
from sentinel.patterns.baseline import MotionBaseline
from sentinel.patterns.burst import BurstScheduler
from sentinel.patterns.gate import PersonState, WeaponBox
from sentinel.patterns.history import BoxHistory, KeypointHistory, PoseSample
from sentinel.patterns.pose import PoseResult
from sentinel.patterns.scoring import EventGate, score_pattern
from sentinel.patterns.settings import EffectivePatternSettings, ZoneSpec
from sentinel.patterns.stage import PatternPublisher, PatternStage, skeleton_entry
from sentinel.services.live_relay import sanitize_packet

PATTERNS_DIR = Path(__file__).resolve().parent.parent / "sentinel" / "patterns"
FORBIDDEN_FACE_IMPORTS = {
    "sentinel.faces.live",
    "sentinel.faces.gallery",
    "sentinel.faces.matching",
    "sentinel.faces.service",
    "sentinel.faces.persist",
    "sentinel.faces.worker_loop",
    "sentinel.services.live_identity",
}


def _standing_person(
    cx: float,
    foot_y: float = 400.0,
    torso: float = 100.0,
    left_wrist_offset: tuple[float, float] = (-25.0, 0.0),
    right_wrist_offset: tuple[float, float] = (25.0, 0.0),
    tilt_deg: float = 0.0,
) -> tuple[np.ndarray, tuple[float, float, float, float]]:
    """Build 17 COCO keypoints + bbox for a synthetic person."""
    kps = np.full((17, 2), np.nan, dtype=np.float64)
    rad = np.deg2rad(tilt_deg)
    hip = np.array([cx, foot_y - torso * 0.9])
    sho = hip + np.array([np.sin(rad) * torso, -np.cos(rad) * torso])
    kps[5] = sho + np.array([-20.0, 0.0])
    kps[6] = sho + np.array([20.0, 0.0])
    kps[11] = hip + np.array([-16.0, 0.0])
    kps[12] = hip + np.array([16.0, 0.0])
    kps[9] = hip + np.array(left_wrist_offset)
    kps[10] = hip + np.array(right_wrist_offset)
    kps[15] = np.array([cx - 12.0, foot_y])
    kps[16] = np.array([cx + 12.0, foot_y])
    x1 = float(np.nanmin(kps[:, 0]) - 20.0)
    x2 = float(np.nanmax(kps[:, 0]) + 20.0)
    y1 = float(np.nanmin(kps[:, 1]) - 35.0)
    y2 = float(np.nanmax(kps[:, 1]) + 10.0)
    return kps, (x1, y1, x2, y2)


def _sample(ts: float, cx: float, **kwargs) -> PoseSample:
    kps, box = _standing_person(cx, **kwargs)
    return PoseSample(ts=ts, kps=kps, conf=np.ones(17, dtype=np.float64) * 0.95, box=box)


def _is_docstring_expr(parent_body: list[ast.stmt], stmt: ast.stmt) -> bool:
    return bool(parent_body) and parent_body[0] is stmt and isinstance(stmt, ast.Expr)


def test_identity_isolation_and_banned_words_across_patterns_package():
    for py_file in sorted(PATTERNS_DIR.glob("*.py")):
        src = py_file.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(py_file))
        doc_exprs: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                if _is_docstring_expr(node.body, node.body[0]):
                    doc_exprs.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_exprs:
                assert "faces:resolved" not in node.value, f"{py_file.name} code literal touches faces:resolved:*"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in FORBIDDEN_FACE_IMPORTS
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module not in FORBIDDEN_FACE_IMPORTS
                if node.module == "sentinel.faces":
                    imported = {a.name for a in node.names}
                    assert imported <= {"crypto", "messages", "engine", "model_manifest"}

    from sentinel.patterns.policy import EU_NOTICE_TEXT, NOTICE_TEXT, REASON_TEXT

    operator_texts = [
        *[p.label for p in catalog.PATTERNS.values()],
        *catalog.SIGNAL_LABELS.values(),
        *catalog.DEFAULT_SOPS.values(),
        catalog.SOP_FOOTER,
        NOTICE_TEXT,
        EU_NOTICE_TEXT,
        *REASON_TEXT.values(),
    ]
    joined = "\n".join(operator_texts).lower()
    for word in catalog.BANNED_WORDS:
        assert word not in joined, f"Banned word {word!r} found in operator copy"


def test_feature_allowlist_enforced_by_scorer_and_envelope():
    with pytest.raises(ValueError, match="not allowlisted"):
        score_pattern("rapid_approach", {"approach_speed": 1.0, "min_distance": 0.5, "identity_id": 7.0})
    with pytest.raises(ValueError, match="not allowlisted"):
        features.check_allowlisted({"face_embedding_0": 0.1})
    with pytest.raises(Exception):
        messages.PatternEventPayload(
            msg_id="a" * 32,
            camera_id=1,
            pattern="rapid_approach",
            stage="early_warning",
            score=0.8,
            threshold=0.7,
            calibrated=False,
            shadow=False,
            features={"track_id": 42.0},
            group_size=2,
            effective_fps=10.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=100.0,
            seq=1,
            dedupe_cell=0,
        )


def test_synthetic_trajectories_and_discriminators():
    # 1. Rapid approach -> fires early_warning
    wa, wb = [], []
    for i in range(10):
        t = i * 0.1
        wa.append(_sample(t, 150.0 + i * 24.0))
        wb.append(_sample(t, 430.0))
    rf = features.rapid_approach({1: wa, 2: wb}, motion_z=1.2)
    assert rf is not None and set(rf) <= catalog.FEATURE_ALLOWLIST
    r_score = score_pattern("rapid_approach", rf)
    assert r_score.over and not r_score.calibrated

    # 2. Contact impulse (push + reaction impulse) -> fires; slow embrace/hug -> suppressed!
    push_a, push_b = [], []
    hug_a, hug_b = [], []
    for i in range(15):
        t = i / 15.0
        rw = (105.0, -70.0) if i >= 6 else (20.0, 0.0)
        bx = 310.0 + (max(0, i - 6) * 14.0)
        push_a.append(_sample(t, 220.0, right_wrist_offset=rw))
        push_b.append(_sample(t, bx))
        hug_a.append(_sample(t, 250.0, right_wrist_offset=(22.0, -20.0)))
        hug_b.append(_sample(t, 290.0, left_wrist_offset=(-22.0, -20.0)))

    cf_push = features.contact_impulse({1: push_a, 2: push_b})
    cf_hug = features.contact_impulse({1: hug_a, 2: hug_b})
    assert cf_push is not None and cf_hug is not None
    assert cf_hug["overlap_low_velocity_s"] > 0.5
    assert score_pattern("contact_impulse", cf_push).over
    assert not score_pattern("contact_impulse", cf_hug).over

    # 3. Multi-person rapid movement (alternating back-and-forth strikes) -> fires
    fa, fb = [], []
    for i in range(24):
        t = i / 15.0
        a_out = (95.0, -65.0) if i in (4, 5, 12, 13, 20, 21) else (20.0, 0.0)
        b_out = (-95.0, -65.0) if i in (8, 9, 16, 17) else (-20.0, 0.0)
        bx = 305.0 + (28.0 if i in (6, 7, 14, 15, 22, 23) else 0.0)
        ax = 215.0 - (25.0 if i in (10, 11, 18, 19) else 0.0)
        fa.append(_sample(t, ax, right_wrist_offset=a_out))
        fb.append(_sample(t, bx, left_wrist_offset=b_out))
    mf = features.multi_person_rapid_movement({1: fa, 2: fb}, motion_z=2.0)
    assert mf is not None and mf["alternation_count"] >= 2.0
    assert score_pattern("multi_person_rapid_movement", mf).over

    # 4. Person down (fast fall + horizontal torso + stillness -> welfare) vs slow sit-down -> no alert
    fall_hist = BoxHistory()
    sit_hist = BoxHistory()
    for i in range(10):
        t = i * 0.1
        fall_hist.add(t, (200.0, 100.0, 270.0, 320.0))
        sit_hist.add(t, (200.0, 100.0 + i * 3.0, 270.0, 320.0))
    for j in range(1, 5):
        t = 0.9 + j * 0.1
        fall_hist.add(t, (180.0, 250.0, 390.0, 330.0))
        sit_hist.add(t, (200.0, 132.0, 285.0, 320.0))
    fallen_pose = [_sample(1.3, 280.0, foot_y=320.0, tilt_deg=78.0)]
    seated_pose = [_sample(1.3, 240.0, foot_y=320.0, tilt_deg=15.0)]
    pf = features.person_down(fall_hist, fallen_pose, ts=1.3, stillness_s=3.5)
    assert pf is not None and score_pattern("person_down", pf).over
    assert features.person_down(sit_hist, seated_pose, ts=1.3, stillness_s=3.5) is None

    # 5. Weapon near hand (knife box overlapping raised right wrist) -> fires
    armed = [_sample(0.0, 300.0, right_wrist_offset=(40.0, -135.0))]
    rw_x, rw_y = armed[0].kps[10]
    wbox = [WeaponBox("knife", (float(rw_x - 5), float(rw_y - 5), float(rw_x + 15), float(rw_y + 15)), 0.42)]
    wf = features.weapon_near_hand(armed, wbox)
    assert wf is not None and wf["raised_arm"] == 1.0
    assert score_pattern("weapon_near_hand", wf).over

    # 6. Crowd convergence (>= 6 settled tracks >= 1 s old converging radially)
    crowd = []
    for k in range(6):
        ang = k * (2 * np.pi / 6)
        cx, cy = 320.0 + 140.0 * np.cos(ang), 240.0 + 140.0 * np.sin(ang)
        vx, vy = -110.0 * np.cos(ang), -110.0 * np.sin(ang)
        crowd.append(
            PersonState(
                key=k + 1,
                box=(cx - 20, cy - 50, cx + 20, cy + 50),
                velocity=(float(vx), float(vy)),
                age_s=2.0,
            )
        )
    cf = features.crowd_divergence(crowd, churn=0.05, motion_z=2.5)
    assert cf is not None and score_pattern("crowd_convergence", cf).over
    assert features.crowd_divergence(crowd, churn=0.8, motion_z=2.5) is None


def test_each_pattern_tolerates_one_dropped_frame_at_min_fps_and_resets_above_max_gap():
    for key, spec in catalog.PATTERNS.items():
        if not spec.keypoint_based:
            continue
        dt = 1.0 / spec.min_fps
        hist = KeypointHistory(reset_gap=spec.max_gap_s)
        t = 10.0
        for step in range(10):
            # Drop frame 4 so gap is exactly 2 * dt (boundary drop at min_fps!)
            if step == 4:
                t += dt
                continue
            s = _sample(t, 200.0 + step * 3.0)
            hist.add(s.ts, s.kps, s.conf, s.box)
            t += dt
        seg = hist.segment(spec.max_gap_s, duration=1.5, now=t - dt)
        assert len(seg) >= 6, f"{key} must stay continuous across 1 dropped frame at min_fps"

        # Exceeding max_gap_s or a Mahalanobis gate violation resets history cleanly
        s2 = _sample(t + spec.max_gap_s + 0.05, 250.0)
        hist.add(s2.ts, s2.kps, s2.conf, s2.box)
        assert len(hist.samples) == 1
        s3 = _sample(s2.ts + 0.05, 252.0)
        hist.add(s3.ts, s3.kps, s3.conf, s3.box, gate_violation=True)
        assert len(hist.samples) == 1


def test_burst_scheduler_priority_preemption_thermal_and_hysteresis():
    now = [0.0]
    sched = BurstScheduler(
        budget_per_s=60.0,
        max_burst_cameras=1,
        burst_max_fps=15.0,
        loop_p95_target_ms=100.0,
        clock=lambda: now[0],
    )
    d1 = sched.request(1, wanted=True, priority=catalog.BURST_PRIORITY["rapid_approach"], crops=2, capture_ts=0.0)
    assert d1.in_burst
    d2 = sched.request(2, wanted=True, priority=catalog.BURST_PRIORITY["person_down"], crops=1, capture_ts=0.1)
    assert d2.in_burst and d2.preempted == 1
    assert sched.preemptions == 1

    sched.set_thermal("throttle")
    dt = sched.request(2, wanted=True, priority=0, crops=1, capture_ts=0.2)
    assert not dt.in_burst and dt.reason == "thermal"
    sched.set_thermal("normal")

    for step in range(13):
        now[0] = 10.0 + step * 1.0
        sched.record_loop_ms(145.0)
    assert sched.shed
    ds = sched.request(2, wanted=True, priority=0, crops=1, capture_ts=now[0])
    assert not ds.in_burst and ds.reason == "load"
    for step in range(42):
        now[0] = 25.0 + step * 1.0
        sched.record_loop_ms(50.0)
    assert not sched.shed


def test_pattern_publisher_spool_survives_5_min_outage_and_drops_over_15_min(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "11" * 32)
    now = [1_700_000_000.0]
    sent: list[tuple[str, dict]] = []
    online = [False]

    class FakeRedis:
        def xadd(self, stream, fields, maxlen=None, approximate=True):
            if not online[0]:
                raise ConnectionError("redis down")
            sent.append((stream, dict(fields)))
            return b"1-0"

    pub = PatternPublisher(FakeRedis(), tmp_path / "pattern-spool", clock=lambda: now[0])
    base = messages.PatternEventPayload(
        msg_id="b" * 32,
        camera_id=1,
        pattern="contact_impulse",
        stage="alert",
        score=0.84,
        threshold=0.75,
        calibrated=False,
        shadow=False,
        features={"reaction_impulse": 1.4},
        group_size=2,
        effective_fps=14.0,
        model=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        capture_ts=now[0],
        seq=5,
        dedupe_cell=6,
    ).model_dump()
    # Event 1 spooled at t0 (will be 16 min old at drain -> dropped as >15 min stale)
    assert not pub.publish(messages.TYPE_EVENT, 1, {**base, "msg_id": "c" * 32})
    # Event 2 spooled 11 minutes into the outage (will be 5 min old at drain -> re-signed & sent!)
    now[0] += 660.0
    assert not pub.publish(messages.TYPE_EVENT, 1, {**base, "msg_id": "b" * 32, "capture_ts": now[0]})
    spool_file = tmp_path / "pattern-spool" / "camera-1.jsonl"
    assert spool_file.is_file()
    assert (spool_file.stat().st_mode & 0o777) == 0o600

    now[0] += 300.0  # total 960 s since Event 1 (>900 s), 300 s since Event 2 (<900 s)
    online[0] = True
    pub.drain()
    assert pub.spool_dropped_stale == 1
    assert len(sent) == 1
    env = envelopes.open_envelope(
        messages.PURPOSE,
        sent[0][1],
        replay_store=None,
        now=now[0] + 5.0,
        max_age=messages.MAX_AGE_SECONDS,
        allowed_types=messages.ALLOWED_TYPES,
    )
    assert env.msg_id == "b" * 32
    assert not spool_file.exists()


def test_perception_packet_budget_and_shadow_viewer_stripping():
    kps = np.ones((17, 2), dtype=np.float64) * 120.0
    conf = np.ones(17, dtype=np.float64) * 0.9
    pt = {
        "stage": "alert",
        "risk": 0.82,
        "sh": True,
        "groups": [{"b": [20, 30, 220, 360], "pattern": "contact_impulse", "level": "high"}],
        "sk": [skeleton_entry((20 + i, 30, 120 + i, 300), kps, conf) for i in range(4)],
        "inactive": ["crowd_convergence"],
    }
    tracks = [
        TrackView(track_id=i + 1, class_name="person", score=0.9, box=(10, 10, 90, 200), age_s=2.0, velocity=(1.0, 0.0))
        for i in range(6)
    ]
    pkt = build_perception_packet(
        seq=10, ts=100.0, width=1280, height=720, infer_ms=11.0, ai_fps=15.0, tracks=tracks, pt=pt
    )
    assert len(encode_packet(pkt)) <= MAX_PACKET_BYTES
    assert all("id" not in sk for sk in pkt["pt"]["sk"])

    tight = build_perception_packet(
        seq=10, ts=100.0, width=1280, height=720, infer_ms=11.0, ai_fps=15.0, tracks=tracks, pt=pt, max_bytes=900
    )
    assert len(encode_packet(tight)) <= 900
    assert tight["pt"]["sk"] == []
    assert len(tight["objs"]) == 6

    viewer_pkt = sanitize_packet(pkt, role="viewer", mode="guard")
    owner_pkt = sanitize_packet(pkt, role="owner", mode="analyst")
    assert viewer_pkt is not None and owner_pkt is not None
    assert "risk" not in viewer_pkt["pt"] and "stage" not in viewer_pkt["pt"] and "groups" not in viewer_pkt["pt"]
    assert viewer_pkt["pt"]["sk"] == []
    assert owner_pkt["pt"]["stage"] == "alert" and owner_pkt["pt"]["risk"] == 0.82 and owner_pkt["pt"]["sh"] is True


def test_event_gate_escalation_bypasses_cooldown_and_inactive_low_fps_emits_no_events(tmp_path):
    now = [50.0]
    gate = EventGate(cooldown_s=30.0, shadow_cap_per_hour=60, clock=lambda: now[0])
    w_res = score_pattern("weapon_near_hand", {"object_wrist_distance": 0.05, "raised_arm": 1.0})
    grp = frozenset({1})
    # Continuous window (gaps <= 0.367 s) reaches >= 300 ms persistence -> fires alert
    assert not gate.observe(w_res, group=grp, capture_ts=10.0, stage="alert", shadow=False, max_gap_s=0.36).fire
    assert not gate.observe(w_res, group=grp, capture_ts=10.18, stage="alert", shadow=False, max_gap_s=0.36).fire
    assert gate.observe(w_res, group=grp, capture_ts=10.36, stage="alert", shadow=False, max_gap_s=0.36).fire

    # Same stage within 30 s cooldown is suppressed
    assert not gate.observe(w_res, group=grp, capture_ts=11.0, stage="alert", shadow=False, max_gap_s=0.36).fire
    assert not gate.observe(w_res, group=grp, capture_ts=11.18, stage="alert", shadow=False, max_gap_s=0.36).fire
    assert not gate.observe(w_res, group=grp, capture_ts=11.36, stage="alert", shadow=False, max_gap_s=0.36).fire
    assert gate.suppressed_cooldown == 1

    # Corroborated escalation to critical bypasses cooldown immediately!
    assert not gate.observe(w_res, group=grp, capture_ts=12.0, stage="critical", shadow=False, max_gap_s=0.36).fire
    assert not gate.observe(w_res, group=grp, capture_ts=12.18, stage="critical", shadow=False, max_gap_s=0.36).fire
    esc = gate.observe(w_res, group=grp, capture_ts=12.36, stage="critical", shadow=False, max_gap_s=0.36)
    assert esc.fire and esc.escalation

    cfg = SentinelConfig()
    stage = PatternStage(unavailable_reason="no CUDA", config=cfg.patterns, spool_dir=tmp_path / "sp")
    stage.set_settings(
        1,
        EffectivePatternSettings(
            camera_id=1,
            enabled=True,
            patterns={k: True for k in ("rapid_approach", "contact_impulse")},
            zones=(ZoneSpec(1, ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)), "pattern_exclusion"),),
        ),
    )
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    pf = stage.process(1, None, frame, [], seq=1, capture_ts=100.0)
    assert pf.events == []
    assert pf.pt is not None and set(pf.pt["inactive"]) == {"contact_impulse", "rapid_approach"}

    b_now = [100.0]
    mb = MotionBaseline(None, clock=lambda: b_now[0])
    assert mb.observe(1, 1000.0, 5.0) == 0.0
    for i in range(35):
        b_now[0] += 1.5
        mb.observe(1, 1000.0 + i * 2.0, 1.0 + (i % 3) * 0.1)
    b_now[0] += 1.5
    z = mb.observe(1, 1080.0, 100.0)
    assert 0.0 < z <= 5.0
    from sentinel.patterns.baseline import CameraBaseline

    roundtrip = CameraBaseline.from_json(mb.camera(1).to_json())
    assert roundtrip.zscore(1080.0, 100.0) == pytest.approx(mb.camera(1).zscore(1080.0, 100.0))
    mb.exclude(1)
    mb.forget(1)
    _ = PoseResult(1, 1, 10.0, [1], [(0, 0, 10, 10)], np.zeros((1, 17, 2)), np.ones((1, 17)), 2.0)


def test_pipeline_bytetrack_filters_low_score_boxes_from_rules_live_and_trace(tmp_path, monkeypatch):
    from sentinel.inference import pipeline as pipeline_mod

    cfg = SentinelConfig()
    cfg.storage.logs_dir = str(tmp_path / "logs")
    cfg.storage.clips_dir = str(tmp_path / "clips")
    cfg.storage.models_dir = str(tmp_path / "models")

    class DummyRedis:
        def get(self, *_a, **_k):
            return None

        def set(self, *_a, **_k):
            return True

        def setex(self, *_a, **_k):
            return True

        def xadd(self, *_a, **_k):
            return b"1-0"

        def pipeline(self):
            return SimpleNamespace(xadd=lambda *_a, **_k: None, xtrim=lambda *_a, **_k: None, execute=lambda: [])

        def close(self):
            return None

    monkeypatch.setattr(pipeline_mod.redis.Redis, "from_url", lambda *_a, **_k: DummyRedis())
    pipe = pipeline_mod.DetectionPipeline(1, 1, "rtsp://example/stream", "rtsp", cfg, save_clips=False)
    alerts_fired: list[tuple[str, float]] = []
    monkeypatch.setattr(
        pipe,
        "_trigger_alert",
        lambda frame, alert_type, class_name, confidence, bbox, zone_id, **_kw: alerts_fired.append(
            (alert_type, confidence)
        ),
    )
    published_packets: list[dict] = []
    pipe.live = SimpleNamespace(
        watched=lambda _cid: True,
        publish_packet=lambda _cid, pkt, force=False: published_packets.append(pkt),
    )

    def make_result(confs: list[float]):
        boxes = []
        for idx, c in enumerate(confs):
            x1 = 100.0 + idx * 140.0
            boxes.append(
                SimpleNamespace(
                    cls=[0],
                    conf=[c],
                    xyxy=[np.array([x1, 100.0, x1 + 80.0, 340.0])],
                )
            )
        return SimpleNamespace(boxes=boxes, names={0: "person"})

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    pipe.process_result(frame, make_result([0.85, 0.22]), seq=1, capture_ts=100.0)
    assert len(alerts_fired) == 1 and alerts_fired[0][1] == pytest.approx(0.85)
    assert len(published_packets[-1]["objs"]) == 1
    assert pipe._entered_count == 1

    alerts_fired.clear()
    pipe.process_result(frame, make_result([0.30]), seq=2, capture_ts=100.1)
    assert alerts_fired == []
    assert published_packets[-1]["objs"] == []
    assert pipe._exited_count == 0
    assert len(pipe.tracker.current()) == 1  # PatternStage still gets the confirmed track!


def test_pattern_stage_end_to_end_frame_loop_and_status_publish(tmp_path, monkeypatch):
    from sentinel.patterns.pose import PoseEngine, PoseWorker

    monkeypatch.setenv("SENTINEL_MASTER_KEY", "33" * 32)
    now = [1000.0]
    wall = [1_700_000_000.0]
    stream_events: list[tuple[str, dict]] = []
    kv: dict[str, str] = {}

    class FakeMainRedis:
        def xadd(self, stream, fields, maxlen=None, approximate=True):
            stream_events.append((stream, dict(fields)))
            return b"1-0"

        def xlen(self, _stream):
            return len(stream_events)

        def get(self, key):
            return kv.get(key)

        def set(self, key, val, ex=None):
            kv[key] = val
            return True

        def hset(self, *_a, **_k):
            return 1

        def expire(self, *_a, **_k):
            return True

    class FakePoseSession:
        def get_providers(self):
            return ["CUDAExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input")]

        def get_outputs(self):
            return [SimpleNamespace(name="simcc_x"), SimpleNamespace(name="simcc_y")]

        def run(self, _names, feeds):
            n = feeds["input"].shape[0]
            # Place confident SimCC peaks inside crop (192x256 -> split 2.0 -> bins 192, 256)
            sx = np.zeros((n, 17, 384), dtype=np.float32)
            sy = np.zeros((n, 17, 512), dtype=np.float32)
            sx[:, :, 192] = 0.95
            sy[:, 5:7, 150] = 0.95   # shoulders
            sy[:, 11:13, 280] = 0.95  # hips
            sy[:, 9:11, 100] = 0.95   # raised wrists (above shoulders!)
            sy[:, 15:17, 460] = 0.95  # ankles
            return [sx, sy]

    dummy = tmp_path / "pose.onnx"
    dummy.write_bytes(b"pose")
    engine = PoseEngine(dummy, session_factory=lambda _p: FakePoseSession(), verify=False)
    worker = PoseWorker(engine, clock=lambda: now[0], start=False)
    redis_client = FakeMainRedis()
    cfg = SentinelConfig()
    stage = PatternStage(
        worker=worker,
        config=cfg.patterns,
        redis_client=redis_client,
        spool_dir=tmp_path / "sp",
        clock=lambda: now[0],
        wall_clock=lambda: wall[0],
    )
    trace_lines: list[tuple[str, str]] = []
    trace = SimpleNamespace(
        emit=lambda stg, msg, **kw: trace_lines.append((stg, msg)),
        emit_throttled=lambda _k, _i, stg, msg, **kw: trace_lines.append((stg, msg)),
    )
    settings = EffectivePatternSettings(
        camera_id=1,
        enabled=True,
        patterns={k: True for k in ("rapid_approach", "contact_impulse", "weapon_near_hand", "person_down")},
        weapon_classes=frozenset({"knife"}),
    )
    stage.set_settings(1, settings, trace=trace)
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)

    # Drive 22 frames at 15 fps with two close approaching people + a knife box near person 1's hand!
    last_pt = None
    fired_total = 0
    for step in range(22):
        dt = 1.0 / 15.0
        now[0] += dt
        wall[0] += dt
        x1_a = 300.0 + step * 10.0
        t1 = SimpleNamespace(
            track_id=1, class_name="person", bbox=(x1_a, 180.0, x1_a + 90.0, 520.0),
            velocity=(150.0, 0.0), created_at=995.0, gate_violation=False,
        )
        t2 = SimpleNamespace(
            track_id=2, class_name="person", bbox=(540.0, 180.0, 630.0, 520.0),
            velocity=(0.0, 0.0), created_at=995.0, gate_violation=False,
        )
        knife_box = ("knife", (x1_a + 35.0, 210.0, x1_a + 65.0, 255.0), 0.45)
        pf = stage.process(1, trace, frame, [t1, t2], [knife_box], seq=step + 1, capture_ts=wall[0])
        while worker.run_once():
            pass
        fired_total += len(pf.events)
        if pf.pt is not None:
            last_pt = pf.pt

    assert fired_total >= 1
    assert len(stream_events) >= 1
    assert last_pt is not None and len(last_pt["sk"]) >= 1
    assert stage.publish_clip(1, "d" * 32, "/tmp/clip.mp4", "a" * 64, 5.0)
    stage.poll_throttle(redis_client, force=True)
    stage.publish_status(redis_client)
    assert "sentinel:patterns:status" in kv
    stage.stop()
    for _stg, msg in trace_lines:
        for w in catalog.BANNED_WORDS:
            assert w not in msg.lower()
