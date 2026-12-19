"""Task 5 tests: Multi-Cue Precursor Chaining & E-Net Hard-Negative Feedback Mining."""

from __future__ import annotations

import ast
import json
import math
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from sentinel.config import SentinelConfig
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternEvent,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.patterns import catalog, messages
from sentinel.patterns.chaining import CHAIN_TRANSITIONS, ChainMatch, PrecursorChainTracker
from sentinel.patterns.persist import PatternEventPersister
from sentinel.patterns.scoring import FireDecision, ScoreResult, Signal
from sentinel.patterns.settings import EffectivePatternSettings
from sentinel.patterns.stage import PatternStage
from sentinel.utils import envelope as envelopes
from sentinel.utils.security import hash_password

ROOT = Path(__file__).resolve().parent.parent


def _base_payload_dict(**overrides) -> dict:
    payload = {
        "v": 1,
        "msg_id": "a" * 32,
        "camera_id": 1,
        "pattern": "concealment_egress",
        "stage": "alert",
        "score": 0.84,
        "threshold": 0.72,
        "calibrated": False,
        "shadow": False,
        "signals": [{"name": "pocket_tuck_ratio", "level": "high"}],
        "features": {
            "pocket_tuck_ratio": 0.78,
            "wrist_torso_dwell_s": 1.1,
            "egress_accel": 2.1,
        },
        "group_size": 1,
        "effective_fps": 10.0,
        "model": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION,
        "capture_ts": 1_700_000_000.0,
        "seq": 10,
        "dedupe_cell": 5,
    }
    payload.update(overrides)
    return payload


# ── 1. PrecursorChainTracker unit tests ───────────────────────────────────


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("evasive_shielding", "concealment_egress"),
        ("evasive_shielding", "rapid_approach"),
        ("rapid_approach", "contact_impulse"),
        ("concealment_egress", "multi_person_rapid_movement"),
    ],
)
def test_chain_tracker_supported_transitions_within_window(first: str, second: str):
    tracker = PrecursorChainTracker(window_s=45.0, min_chain_len=2)
    assert second in CHAIN_TRANSITIONS[first]

    first_match = tracker.observe(camera_id=7, pattern=first, score=0.75, ts=100.0, subject_keys=(42,))
    assert first_match is None

    second_match = tracker.observe(camera_id=7, pattern=second, score=0.82, ts=125.0, subject_keys=(42, 99))
    assert isinstance(second_match, ChainMatch)
    assert list(second_match.chain_stages) == [first, second]
    assert 0.82 < second_match.compound_confidence <= 1.0
    assert math.isclose(second_match.span_s, 25.0, rel_tol=1e-6)


def test_chain_tracker_multi_hop_and_sliding_window_expiry():
    tracker = PrecursorChainTracker(window_s=45.0, min_chain_len=2)

    # 3-stage chain within 45 s: evasive_shielding -> rapid_approach -> contact_impulse
    assert tracker.observe(1, "evasive_shielding", 0.72, ts=10.0, subject_keys=(10,)) is None
    m2 = tracker.observe(1, "rapid_approach", 0.78, ts=25.0, subject_keys=(10, 11))
    assert m2 is not None
    assert list(m2.chain_stages) == ["evasive_shielding", "rapid_approach"]

    m3 = tracker.observe(1, "contact_impulse", 0.85, ts=48.0, subject_keys=(10, 11))
    assert m3 is not None
    assert list(m3.chain_stages) == ["evasive_shielding", "rapid_approach", "contact_impulse"]
    assert m3.compound_confidence > m2.compound_confidence

    # Beyond window_s (45 s) -> expires cleanly, no chain emitted
    tracker_exp = PrecursorChainTracker(window_s=45.0, min_chain_len=2)
    assert tracker_exp.observe(1, "evasive_shielding", 0.80, ts=100.0, subject_keys=(5,)) is None
    assert tracker_exp.observe(1, "concealment_egress", 0.85, ts=145.1, subject_keys=(5,)) is None

    # Sliding window trim: stage 1 expired (>45 s), stage 2 still fresh (<=45 s)
    tracker_slide = PrecursorChainTracker(window_s=45.0, min_chain_len=2)
    assert tracker_slide.observe(2, "evasive_shielding", 0.75, ts=0.0, subject_keys=(7,)) is None
    assert tracker_slide.observe(2, "rapid_approach", 0.80, ts=30.0, subject_keys=(7, 8)) is not None
    trimmed = tracker_slide.observe(2, "contact_impulse", 0.85, ts=50.0, subject_keys=(7, 8))
    assert trimmed is not None
    assert list(trimmed.chain_stages) == ["rapid_approach", "contact_impulse"]
    assert math.isclose(trimmed.span_s, 20.0, rel_tol=1e-6)


def test_chain_tracker_recency_decay_isolation_and_invalid_transitions():
    # Recency decay: closer cues yield higher compound confidence than nearly-expired cues
    t_near = PrecursorChainTracker(window_s=45.0)
    t_near.observe(1, "evasive_shielding", 0.75, ts=0.0, subject_keys=(1,))
    m_near = t_near.observe(1, "concealment_egress", 0.80, ts=5.0, subject_keys=(1,))

    t_far = PrecursorChainTracker(window_s=45.0)
    t_far.observe(1, "evasive_shielding", 0.75, ts=0.0, subject_keys=(1,))
    m_far = t_far.observe(1, "concealment_egress", 0.80, ts=42.0, subject_keys=(1,))
    assert m_near is not None and m_far is not None
    assert m_near.compound_confidence > m_far.compound_confidence > 0.80

    # Isolation across subjects and cameras; unrelated cue does not break pending chain
    tracker = PrecursorChainTracker(window_s=45.0)
    tracker.observe(1, "evasive_shielding", 0.76, ts=10.0, subject_keys=(101,))
    # Different subject on same camera -> no chain
    assert tracker.observe(1, "concealment_egress", 0.80, ts=15.0, subject_keys=(202,)) is None
    # Different camera, same numeric track id -> no chain
    assert tracker.observe(2, "concealment_egress", 0.80, ts=15.0, subject_keys=(101,)) is None
    # Unrelated pattern on same subject -> no chain and preserves prior evasive_shielding
    assert tracker.observe(1, "person_down", 0.80, ts=16.0, subject_keys=(101,)) is None
    # Self-repeat -> refreshes timestamp, does not chain to itself
    assert tracker.observe(1, "evasive_shielding", 0.79, ts=18.0, subject_keys=(101,)) is None
    # Now valid transition fires cleanly!
    matched = tracker.observe(1, "concealment_egress", 0.82, ts=25.0, subject_keys=(101,))
    assert matched is not None
    assert list(matched.chain_stages) == ["evasive_shielding", "concealment_egress"]


def test_chain_tracker_privacy_bounds_and_banned_words():
    # AST check: sentinel/patterns/chaining.py must never import sentinel.faces
    chaining_path = ROOT / "sentinel" / "patterns" / "chaining.py"
    tree = ast.parse(chaining_path.read_text(encoding="utf-8"), filename=str(chaining_path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")

    tracker = PrecursorChainTracker(window_s=45.0, max_entries_per_camera=8, max_cameras=4)
    raw_secret_track = 987654321
    tracker.observe(1, "evasive_shielding", 0.75, ts=10.0, subject_keys=(raw_secret_track,))
    match = tracker.observe(1, "concealment_egress", 0.85, ts=20.0, subject_keys=(raw_secret_track,))
    assert match is not None

    # Raw track ID must not appear anywhere in serialized tracker state or trace output
    state_repr = repr(tracker._cameras)  # noqa: SLF001
    assert str(raw_secret_track) not in state_repr
    trace_text = match.format_trace()
    assert str(raw_secret_track) not in trace_text
    assert "%" not in trace_text
    lowered = trace_text.lower()
    for banned in catalog.BANNED_WORDS:
        assert banned not in lowered, f"Banned word {banned!r} in chain trace: {trace_text!r}"

    # Bounded memory across tokens and cameras
    for cam_id in range(1, 10):
        for tk in range(20):
            tracker.observe(cam_id, "evasive_shielding", 0.7, ts=100.0 + tk * 0.1, subject_keys=(tk,))
    assert len(tracker._cameras) <= 4  # noqa: SLF001
    for entries in tracker._cameras.values():  # noqa: SLF001
        assert len(entries) <= 8

    # forget_camera clears state
    some_cam = next(iter(tracker._cameras))  # noqa: SLF001
    tracker.forget_camera(some_cam)
    assert some_cam not in tracker._cameras  # noqa: SLF001


# ── 2. PatternEventPayload & PatternEventPersister tests ──────────────────


def test_pattern_event_payload_chain_fields_and_extra_forbid():
    # Valid chained payload
    chained = messages.PatternEventPayload.model_validate(
        _base_payload_dict(
            chain_stages=["evasive_shielding", "concealment_egress"],
            compound_confidence=0.9312,
        )
    )
    assert chained.chain_stages == ["evasive_shielding", "concealment_egress"]
    assert math.isclose(chained.compound_confidence or 0.0, 0.9312, rel_tol=1e-6)

    # Unchained payload still omits optional chain fields on exclude_none dump
    plain = messages.PatternEventPayload.model_validate(_base_payload_dict())
    dumped = plain.model_dump(exclude_none=True)
    assert "chain_stages" not in dumped
    assert "compound_confidence" not in dumped

    # extra="forbid" must remain strictly enforced
    for forbidden in ({"track_id": 42}, {"tenant_id": 1}, {"bbox": [0, 0, 10, 10]}, {"unknown_field": "x"}):
        with pytest.raises(ValidationError):
            messages.PatternEventPayload.model_validate(_base_payload_dict(**forbidden))

    # Invalid chain_stages (unknown pattern, too short, too long) rejected
    for bad_stages in (
        [],
        ["evasive_shielding"],
        ["evasive_shielding", "not_a_real_pattern"],
        ["evasive_shielding"] * 7,
    ):
        with pytest.raises(ValidationError):
            messages.PatternEventPayload.model_validate(_base_payload_dict(chain_stages=bad_stages))

    # Invalid compound_confidence rejected
    for bad_conf in (-0.01, 1.01, float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            messages.PatternEventPayload.model_validate(_base_payload_dict(compound_confidence=bad_conf))


@pytest.mark.asyncio
async def test_persister_accepts_chained_pattern_event_payload(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "33" * 32)
    db_path = tmp_path / "chain_persist.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    now = 1_700_000_000.0
    async for session in get_session(engine):
        t = Tenant(name="ChainCo", slug="chainco")
        session.add(t)
        await session.flush()
        site = Site(tenant_id=t.id, name="FL Store", country="US", region="FL", site_type="retail")
        session.add(site)
        await session.flush()
        cam = Camera(
            tenant_id=t.id,
            site_id=site.id,
            name="Aisle 1",
            source_type="rtsp",
            source_uri="rtsp://127.0.0.1/c1",
            audience="public_facing",
            is_enabled=True,
        )
        session.add(cam)
        await session.commit()
        cam_id = cam.id

    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    persister = PatternEventPersister(cfg, clock=lambda: now, notifications_enabled=False)

    payload = _base_payload_dict(
        camera_id=cam_id,
        capture_ts=now - 1.0,
        chain_stages=["evasive_shielding", "concealment_egress"],
        compound_confidence=0.925,
    )
    raw_fields = envelopes.build_envelope(
        messages.PURPOSE, messages.TYPE_EVENT, cam_id, payload, msg_id=payload["msg_id"], ts=now
    )
    env = persister.open(raw_fields)

    async for session in get_session(engine):
        res = await persister.persist_event(session, env)
        assert res.status == "persisted", f"Expected persisted, got {res}"
        assert res.event_id is not None

    await engine.dispose()


# ── 3. PatternStage chaining hook test ────────────────────────────────────


def test_pattern_stage_attaches_chain_and_clean_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "44" * 32)

    class _Trace:
        def __init__(self):
            self.lines: list[tuple[str, str, dict]] = []

        def emit(self, kind: str, text: str, **kwargs):
            self.lines.append((kind, text, kwargs))

        def emit_throttled(self, _key: str, _s: float, kind: str, text: str, **kwargs):
            self.lines.append((kind, text, kwargs))

    class _DummyRedis:
        def __init__(self):
            self.sent = []

        def xadd(self, stream, fields, **_kw):
            self.sent.append((stream, fields))

    clock_t = [1000.0]
    cfg = SentinelConfig()
    stage = PatternStage(
        config=cfg.patterns,
        redis_client=_DummyRedis(),
        spool_dir=tmp_path / "sp",
        clock=lambda: clock_t[0],
        wall_clock=lambda: clock_t[0],
    )
    settings = EffectivePatternSettings(
        camera_id=1,
        enabled=True,
        shadow=False,
        patterns={"evasive_shielding": True, "concealment_egress": True},
    )
    stage.set_settings(1, settings)
    cam = stage._cams.setdefault(1, stage._new_cam())  # noqa: SLF001
    cam.effective_fps = 12.0
    trace = _Trace()

    res1 = ScoreResult(
        pattern="evasive_shielding",
        score=0.78,
        threshold=0.68,
        calibrated=False,
        signals=(Signal("crouch_shield_ratio", "high"),),
        features={"pacing_reversals": 3.0, "crouch_shield_ratio": 0.72},
    )
    dec1 = FireDecision(
        fire=True,
        reason="fired",
        e_value=12.0,
        log_e=3.2,
        threshold_log_e=3.0,
        conformal_p=0.02,
        epistemic_sd=0.1,
    )
    p1 = stage._fire(  # noqa: SLF001
        1,
        settings,
        res1,
        "early_warning",
        (10, 10, 120, 300),
        1,
        clock_t[0],
        1,
        640,
        480,
        cam,
        trace,
        False,
        dec1,
        group_key=frozenset({555}),
    )
    assert p1 is not None
    assert "chain_stages" not in p1
    assert "compound_confidence" not in p1

    # Second cue within 45 s on same subject -> chains!
    clock_t[0] += 18.0
    res2 = ScoreResult(
        pattern="concealment_egress",
        score=0.84,
        threshold=0.72,
        calibrated=False,
        signals=(Signal("pocket_tuck_ratio", "high"),),
        features={"pocket_tuck_ratio": 0.80, "wrist_torso_dwell_s": 1.2, "egress_accel": 2.2},
    )
    dec2 = FireDecision(
        fire=True,
        reason="fired",
        e_value=18.0,
        log_e=3.5,
        threshold_log_e=3.0,
        conformal_p=0.01,
        epistemic_sd=0.1,
    )
    p2 = stage._fire(  # noqa: SLF001
        1,
        settings,
        res2,
        "alert",
        (20, 10, 130, 300),
        1,
        clock_t[0],
        2,
        640,
        480,
        cam,
        trace,
        False,
        dec2,
        group_key=frozenset({555}),
    )
    assert p2 is not None
    assert p2["chain_stages"] == ["evasive_shielding", "concealment_egress"]
    assert 0.84 < p2["compound_confidence"] <= 1.0
    # Validates cleanly under strict PatternEventPayload
    validated = messages.PatternEventPayload.model_validate(p2)
    assert validated.chain_stages == ["evasive_shielding", "concealment_egress"]

    # Trace line must have zero banned words, zero '%', and zero raw track IDs
    last_stage, last_text, last_kw = trace.lines[-1]
    assert last_stage == "pattern"
    assert "555" not in last_text
    assert "%" not in last_text
    for banned in catalog.BANNED_WORDS:
        assert banned not in last_text.lower()
    assert last_kw.get("chain_stages") == ["evasive_shielding", "concealment_egress"]

    # Firing beyond 45 s window omits chain fields
    clock_t[0] += 50.0
    p3 = stage._fire(  # noqa: SLF001
        1,
        settings,
        res2,
        "alert",
        (25, 10, 135, 300),
        1,
        clock_t[0],
        3,
        640,
        480,
        cam,
        trace,
        False,
        dec2,
        group_key=frozenset({555}),
    )
    assert p3 is not None
    assert "chain_stages" not in p3
    assert "compound_confidence" not in p3

    # forget(camera_id) clears chain state
    stage.forget(1)
    assert stage.chain_tracker.observe(1, "multi_person_rapid_movement", 0.9, ts=clock_t[0] + 5.0, subject_keys=(555,)) is None


# ── 4. export_false_positives.py --format training-json mining tests ──────


@pytest.mark.asyncio
async def test_export_false_positives_training_json_for_enet(tmp_path):
    from scripts.export_false_positives import export_enet_training_json
    from scripts.train_enet_conformal import PROVENANCE_CLEAN, load_exported_json_dataset

    db_path = tmp_path / "mining.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = get_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        t = Tenant(name="MineCo", slug="mineco")
        session.add(t)
        await session.flush()
        pw = hash_password("TestPass123!")
        owner1 = User(tenant_id=t.id, email="o1@mine.test", password_hash=pw, role="owner", is_active=True)
        owner2 = User(tenant_id=t.id, email="o2@mine.test", password_hash=pw, role="owner", is_active=True)
        admin1 = User(tenant_id=t.id, email="a1@mine.test", password_hash=pw, role="admin", is_active=True)
        session.add_all([owner1, owner2, admin1])
        await session.flush()

        site = Site(tenant_id=t.id, name="Store", country="US", region="FL", site_type="retail")
        session.add(site)
        await session.flush()
        cam = Camera(
            tenant_id=t.id,
            site_id=site.id,
            name="Entry",
            source_type="rtsp",
            source_uri="rtsp://127.0.0.1/e1",
            audience="public_facing",
            is_enabled=True,
        )
        session.add(cam)
        await session.flush()

        # Event 1: false_benign with stored multi-frame window_features (should get label=0, role_weight=2.0)
        ev_hn = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            source_msg_id="1" * 32,
            pattern="concealment_egress",
            stage="alert",
            severity="high",
            score=0.81,
            threshold=0.72,
            calibrated=False,
            shadow=False,
            delayed=False,
            signals_json=[{"name": "pocket_tuck_ratio", "level": "high"}],
            features_json={
                "pocket_tuck_ratio": 0.72,
                "wrist_torso_dwell_s": 1.0,
                "egress_accel": 1.9,
                "raw_skeleton_should_be_stripped": [[0.0, 0.0]],
                "window_features": [
                    {"pocket_tuck_ratio": 0.50, "wrist_torso_dwell_s": 0.6, "egress_accel": 1.1},
                    {"pocket_tuck_ratio": 0.62, "wrist_torso_dwell_s": 0.8, "egress_accel": 1.5},
                    {"pocket_tuck_ratio": 0.72, "wrist_torso_dwell_s": 1.0, "egress_accel": 1.9},
                ],
            },
            group_size=1,
            effective_fps=10.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=1000.0,
        )
        # Event 2: true_escalated with scalar-only features_json (label=1, role_weight=1.0)
        ev_pos = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            source_msg_id="2" * 32,
            pattern="evasive_shielding",
            stage="early_warning",
            severity="low",
            score=0.79,
            threshold=0.68,
            calibrated=False,
            shadow=False,
            delayed=False,
            signals_json=[{"name": "crouch_shield_ratio", "level": "high"}],
            features_json={"pacing_reversals": 3.0, "crouch_shield_ratio": 0.68},
            group_size=1,
            effective_fps=8.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=1010.0,
        )
        # Event 3: owner false_benign overrides admin true_escalated -> label=0, role_weight=2.0
        ev_override = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            source_msg_id="3" * 32,
            pattern="rapid_approach",
            stage="early_warning",
            severity="low",
            score=0.77,
            threshold=0.70,
            calibrated=False,
            shadow=False,
            delayed=False,
            features_json={"approach_speed": 1.4, "min_distance": 0.7, "motion_zscore": 1.1},
            group_size=2,
            effective_fps=10.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=1020.0,
        )
        # Event 4: unsure -> excluded
        ev_unsure = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            source_msg_id="4" * 32,
            pattern="rapid_approach",
            stage="early_warning",
            severity="low",
            score=0.75,
            threshold=0.70,
            calibrated=False,
            shadow=False,
            delayed=False,
            features_json={"approach_speed": 1.2, "min_distance": 0.9},
            group_size=2,
            effective_fps=10.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=1030.0,
        )
        # Event 5: equal-rank owner disagreement -> resolves to unsure -> excluded
        ev_tie = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            source_msg_id="5" * 32,
            pattern="contact_impulse",
            stage="alert",
            severity="high",
            score=0.80,
            threshold=0.75,
            calibrated=False,
            shadow=False,
            delayed=False,
            features_json={"wrist_peak_speed": 4.2, "reaction_impulse": 0.8},
            group_size=2,
            effective_fps=12.0,
            model=catalog.MODEL_ID,
            scorer_version=catalog.SCORER_VERSION,
            capture_ts=1040.0,
        )
        session.add_all([ev_hn, ev_pos, ev_override, ev_unsure, ev_tie])
        await session.flush()

        session.add_all(
            [
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_hn.id, label="false_benign",
                    reason_code="staff", reviewer_role="owner", user_id=owner1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_pos.id, label="true_escalated",
                    reviewer_role="owner", user_id=owner1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_override.id, label="true_escalated",
                    reviewer_role="admin", user_id=admin1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_override.id, label="false_benign",
                    reason_code="play", reviewer_role="owner", user_id=owner1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_unsure.id, label="unsure",
                    reviewer_role="owner", user_id=owner1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_tie.id, label="true_escalated",
                    reviewer_role="owner", user_id=owner1.id,
                ),
                PatternFeedback(
                    tenant_id=t.id, event_id=ev_tie.id, label="false_benign",
                    reviewer_role="owner", user_id=owner2.id,
                ),
                PatternFeatureSample(
                    tenant_id=t.id,
                    camera_id=cam.id,
                    pattern="tailgating_bypass",
                    features_json={"follow_distance": 1.8, "tandem_speed_corr": 0.15},
                    sampling_propensity=0.25,
                ),
            ]
        )
        await session.commit()

    out_file = tmp_path / "enet_feedback_training.json"
    async for session in get_session(engine):
        summary = await export_enet_training_json(session, out_file)

    assert out_file.is_file()
    raw = json.loads(out_file.read_text(encoding="utf-8"))
    assert raw["provenance"] == PROVENANCE_CLEAN
    assert raw["target"] == "enet_conformal"
    assert summary["exported"] == 4  # ev_hn, ev_pos, ev_override, 1 sample (ev_unsure & ev_tie excluded)
    assert summary["hard_negatives"] == 2
    assert summary["positives"] == 1
    assert summary["sampled_negatives"] == 1

    windows = raw["windows"]
    assert len(windows) == 4
    by_pat = {w["pattern"]: w for w in windows}

    # Verify hard-negative false_benign weight=2.0 & preserved multi-frame allowlisted window
    w_hn = by_pat["concealment_egress"]
    assert w_hn["provenance"] == PROVENANCE_CLEAN
    assert w_hn["label"] == 0
    assert math.isclose(w_hn["role_weight"], 2.0, rel_tol=1e-6)
    assert math.isclose(w_hn["sampling_propensity"], 1.0, rel_tol=1e-6)
    assert len(w_hn["frames"]) == 3
    for frame_f in w_hn["frames"]:
        assert set(frame_f) <= catalog.FEATURE_ALLOWLIST
        assert "raw_skeleton_should_be_stripped" not in frame_f

    # Owner override false_benign -> label=0, role_weight=2.0
    assert by_pat["rapid_approach"]["label"] == 0
    assert math.isclose(by_pat["rapid_approach"]["role_weight"], 2.0, rel_tol=1e-6)

    # Positive feedback -> label=1, role_weight=1.0
    assert by_pat["evasive_shielding"]["label"] == 1
    assert math.isclose(by_pat["evasive_shielding"]["role_weight"], 1.0, rel_tol=1e-6)

    # Sampled presumed negative -> label=0, role_weight=1.0, propensity=0.25
    assert by_pat["tailgating_bypass"]["label"] == 0
    assert math.isclose(by_pat["tailgating_bypass"]["role_weight"], 1.0, rel_tol=1e-6)
    assert math.isclose(by_pat["tailgating_bypass"]["sampling_propensity"], 0.25, rel_tol=1e-6)

    # Privacy: zero PII/IDs/skeletons in exported window dicts
    forbidden_keys = {"camera_id", "tenant_id", "user_id", "event_id", "track_id", "bbox", "skeleton", "keypoints"}
    for w in windows:
        assert forbidden_keys.isdisjoint(w.keys())

    # Validate exported JSON directly with train_enet_conformal.load_exported_json_dataset()!
    ds = load_exported_json_dataset(out_file)
    assert ds.sequences.shape == (4, 8, 25)
    assert ds.sequences.dtype == np.float16
    assert np.all(np.isfinite(ds.sequences.astype(np.float32)))

    # Verify relative HT weight: false_benign (2.0 / 1.0) is exactly 2x positive (1.0 / 1.0)
    idx_hn = next(i for i, w in enumerate(windows) if w["pattern"] == "concealment_egress")
    idx_pos = next(i for i, w in enumerate(windows) if w["pattern"] == "evasive_shielding")
    assert math.isclose(float(ds.ht_weights[idx_hn]) / float(ds.ht_weights[idx_pos]), 2.0, rel_tol=1e-5)

    # CLI test: python scripts/export_false_positives.py --format training-json --db-url ... --output ...
    cli_out = tmp_path / "cli_training.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "export_false_positives.py"),
            "--format",
            "training-json",
            "--db-url",
            db_url,
            "--output",
            str(cli_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"CLI failed: {proc.stderr}\n{proc.stdout}"
    assert cli_out.is_file()
    ds_cli = load_exported_json_dataset(cli_out)
    assert ds_cli.sequences.shape == (4, 8, 25)

    await engine.dispose()
