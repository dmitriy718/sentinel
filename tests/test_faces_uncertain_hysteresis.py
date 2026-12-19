"""Tests for sliding-window uncertain hysteresis without duplicate enrollment (Item 8)."""

from __future__ import annotations

import base64
import json

import cv2
import fakeredis
import numpy as np
import pytest

from sentinel.faces import messages
from sentinel.faces.gates import CameraFaceContext
from sentinel.faces.matching import (
    Gallery,
    Identity,
    NovelFaceClusterQueue,
    Sample,
    TrackState,
    UNCERTAIN_HARD_ABORT,
    UNCERTAIN_WINDOW_ABORT_COUNT,
    UNCERTAIN_WINDOW_SIZE,
    l2n,
)


def _basis(idx: int, dim: int = 128) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[idx] = 1.0
    return v


def _subject_frame(
    anchor: np.ndarray,
    subject_orth: np.ndarray,
    sim_to_anchor: float,
    *,
    jitter_seed: int = 0,
    jitter_scale: float = 0.03,
) -> np.ndarray:
    """Unit vector with exact cosine ``sim_to_anchor`` to ``anchor`` along ``subject_orth``.

    Small orthogonal jitter keeps distinct frames of the same person highly consistent
    (pairwise cosine > 0.95) while controlling exact similarity against ``anchor``.
    """
    r = np.random.default_rng(jitter_seed)
    orth = subject_orth.astype(np.float32).copy()
    if jitter_seed:
        noise = r.normal(size=anchor.shape[0]).astype(np.float32)
        noise = noise - float(np.dot(noise, anchor)) * anchor
        orth = l2n(orth + jitter_scale * l2n(noise))
    orth = l2n(orth - float(np.dot(orth, anchor)) * anchor)
    vec = l2n(sim_to_anchor * anchor + float(np.sqrt(max(0.0, 1.0 - sim_to_anchor**2))) * orth)
    assert float(np.dot(vec, anchor)) == pytest.approx(sim_to_anchor, abs=1e-3)
    return vec


TIER_A_QUALITY = {
    "score": 0.91,
    "iod_px": 44.0,
    "yaw": -5.0,
    "roll": 2.0,
    "pitch": 0.55,
    "sharpness": 180.0,
}

TIER_B_QUALITY = {
    "score": 0.81,
    "iod_px": 27.1,
    "yaw": -19.9,
    "roll": 1.0,
    "pitch": 0.55,
    "sharpness": 167.0,
}

LOW_QUALITY = {
    "score": 0.72,
    "iod_px": 18.0,
    "yaw": -28.0,
    "roll": 5.0,
    "pitch": 0.55,
    "sharpness": 25.0,
}


# ── Pure TrackState sliding-window tests ─────────────────────────────────


def test_track_state_sliding_window_isolated_vs_hard_and_oscillating():
    assert UNCERTAIN_HARD_ABORT == pytest.approx(0.36)
    assert UNCERTAIN_WINDOW_SIZE == 5
    assert UNCERTAIN_WINDOW_ABORT_COUNT == 2

    # 1. Isolated uncertain in [0.30, 0.36) does not trip or clear collected
    st = TrackState()
    assert st.recent_uncertain.maxlen == 5
    visitor = _basis(0)
    person = _basis(1)

    st.record_novel_decision(0.18)
    assert not st.uncertain_tripped
    assert not st.offer_sample(Sample(_subject_frame(visitor, person, 0.18, jitter_seed=1), TIER_B_QUALITY, 1.0, b"1"))
    assert len(st.collected) == 1

    assert st.record_uncertain(0.33) is False
    assert not st.uncertain_tripped
    assert len(st.collected) == 1  # preserved!

    # Single novel does NOT clear recent_uncertain
    st.record_novel_decision(0.19)
    assert len(st.recent_uncertain) == 3
    assert st.uncertain_count == 1
    assert not st.uncertain_tripped

    # 2nd uncertain within 5 frames trips immediately even though < 0.36
    assert st.record_uncertain(0.34) is True
    assert st.uncertain_tripped

    # Full abort_collection() clears both collected and recent_uncertain
    st.abort_collection()
    assert st.collected == []
    assert len(st.recent_uncertain) == 0
    assert not st.uncertain_tripped

    # 2. Hard threshold (>= 0.36) trips immediately on first uncertain frame
    st2 = TrackState()
    st2.record_novel_decision(0.29)
    assert st2.record_uncertain(0.36) is True
    assert st2.uncertain_tripped

    # abort_collection(clear_uncertain=False) wipes samples while preserving sliding window
    st2.offer_sample(Sample(_subject_frame(visitor, person, 0.29, jitter_seed=2), TIER_B_QUALITY, 1.0, b"a"))
    st2.abort_collection(clear_uncertain=False)
    assert st2.collected == []
    assert st2.uncertain_tripped  # still remembers 0.36 in last 5

    # 5 consecutive clean novel decisions slide 0.36 out of the window
    for _ in range(4):
        st2.record_novel_decision(0.15)
        assert st2.uncertain_tripped
    st2.record_novel_decision(0.15)
    assert not st2.uncertain_tripped


# ── Pure NovelFaceClusterQueue uncertain guard tests ─────────────────────


def test_cluster_queue_uncertain_guard_survives_isolated_and_blocks_oscillation():
    now = [100.0]
    q = NovelFaceClusterQueue(ttl_s=30.0, clock=lambda: now[0])
    visitor = _basis(0)
    novel_p = _basis(1)
    osc_p = _basis(2)
    bystander = _basis(3)

    # 1. Truly novel person survives 1 isolated uncertain(0.33) across churn
    assert q.offer(1, Sample(_subject_frame(visitor, novel_p, 0.18, jitter_seed=1), TIER_B_QUALITY, 100.0, b"n1"), tier="tier_b", similarity=0.18) == ("queued", None)
    assert q.record_uncertain(1, _subject_frame(visitor, novel_p, 0.33, jitter_seed=2), 0.33, ts=101.0) is False
    assert q.active_count(1) == 1
    assert q.offer(1, Sample(_subject_frame(visitor, novel_p, 0.19, jitter_seed=3), TIER_B_QUALITY, 102.0, b"n2"), tier="tier_b", similarity=0.19) == ("queued", None)
    st, ready = q.offer(1, Sample(_subject_frame(visitor, novel_p, 0.20, jitter_seed=4), TIER_B_QUALITY, 103.0, b"n3"), tier="tier_b", similarity=0.20)
    assert st == "ready" and ready is not None and len(ready) == 3
    assert q.active_count(1) == 0

    # 2. Oscillating visitor: uncertain(0.34) -> novel(0.28) -> uncertain(0.34) -> novel(0.27)
    assert q.record_uncertain(1, _subject_frame(visitor, osc_p, 0.34, jitter_seed=10), 0.34, ts=110.0) is False
    assert q.offer(1, Sample(_subject_frame(visitor, osc_p, 0.28, jitter_seed=11), TIER_A_QUALITY, 111.0, b"o1"), tier="tier_a", similarity=0.28) == ("queued", None)
    assert q.active_count(1) == 1
    assert q.record_uncertain(1, _subject_frame(visitor, osc_p, 0.34, jitter_seed=12), 0.34, ts=112.0) is True
    assert q.active_count(1) == 0  # partial cluster cleared!
    # Subsequent novel crops stay blocked while window is tripped
    assert q.offer(1, Sample(_subject_frame(visitor, osc_p, 0.27, jitter_seed=13), TIER_A_QUALITY, 113.0, b"o2"), tier="tier_a", similarity=0.27) == ("skipped_uncertain", None)
    assert q.active_count(1) == 0

    # 3. Distinct bystander on same camera is completely unaffected
    assert q.offer(1, Sample(_subject_frame(visitor, bystander, 0.12, jitter_seed=20), TIER_A_QUALITY, 114.0, b"b1"), tier="tier_a", similarity=0.12) == ("queued", None)
    st_b, ready_b = q.offer(1, Sample(_subject_frame(visitor, bystander, 0.14, jitter_seed=21), TIER_A_QUALITY, 115.0, b"b2"), tier="tier_a", similarity=0.14)
    assert st_b == "ready" and ready_b is not None and len(ready_b) == 2

    # 4. Camera isolation: osc_p on camera 2 is unaffected by camera 1 guard
    assert q.offer(2, Sample(_subject_frame(visitor, osc_p, 0.27, jitter_seed=22), TIER_A_QUALITY, 116.0, b"c2_1"), tier="tier_a", similarity=0.27) == ("queued", None)
    assert q.active_count(2) == 1

    # 5. TTL expiry prunes guard cleanly
    now[0] = 200.0
    q.prune()
    assert q.offer(1, Sample(_subject_frame(visitor, osc_p, 0.27, jitter_seed=23), TIER_A_QUALITY, 200.0, b"o_after_ttl"), tier="tier_a", similarity=0.27) == ("queued", None)


# ── FacesService integration tests ───────────────────────────────────────


class _Gate:
    def __init__(self, open_: bool):
        self.open = open_


class _Embedder:
    def __init__(self):
        self.next = None

    def embed(self, aligned):
        assert aligned.shape == (112, 112, 3)
        return self.next


class _Trace:
    def __init__(self):
        self.lines: list[str] = []

    def emit(self, stage, msg, **data):
        self.lines.append(msg)

    def emit_throttled(self, key, interval, stage, msg, **data):
        self.lines.append(msg)


def _crop_fields(
    camera_id: int,
    track: int,
    *,
    quality: dict,
    ts: float,
    overlapping: bool = False,
    box_jump: bool = False,
):
    ok, jpg = cv2.imencode(".jpg", np.full((112, 112, 3), 128, np.uint8))
    assert ok
    payload = {
        "aligned": base64.b64encode(jpg.tobytes()).decode(),
        "thumb": base64.b64encode(f"thumb-{track}-{ts:.2f}".encode()).decode(),
        "quality": quality,
        "fb": [0.3, 0.05, 0.4, 0.2],
        "overlapping": overlapping,
        "box_jump": box_jump,
    }
    msg_id = messages.new_msg_id()
    return {
        "msg_id": msg_id,
        "camera_id": str(camera_id),
        "track": str(track),
        "ts": f"{ts:.6f}",
        "blob": messages.seal_crop(camera_id, track, ts, msg_id, json.dumps(payload).encode()),
    }


def _make_service(gallery: Gallery, *, auto_enroll: bool = True, clock=None, wall=None):
    from sentinel.faces.service import FacesService

    transient = fakeredis.FakeRedis()
    main = fakeredis.FakeRedis()
    traces: dict[int, _Trace] = {}
    embedder = _Embedder()
    kwargs = {}
    if clock is not None:
        kwargs["clock"] = clock
    if wall is not None:
        kwargs["wall"] = wall
    svc = FacesService(
        embedder=embedder,
        transient=transient,
        main=main,
        load_context=lambda cam: CameraFaceContext(
            cam, 1, _Gate(True), auto_enroll, "on" if auto_enroll else "automatic enrollment is not enabled"
        ),
        load_gallery=lambda tid: gallery,
        load_version=lambda tid: gallery.version,
        trace_factory=lambda cam: traces.setdefault(cam, _Trace()),
        **kwargs,
    )
    return svc, embedder, transient, main, traces


def _read_events(main, *, now: float | None = None):
    return [
        messages.open_envelope(messages.EVENT_PURPOSE, f, now=now)
        for _id, f in main.xrange("sentinel:faces:events")
    ]


def test_truly_novel_survives_isolated_uncertain_and_enrolls_in_one_pass():
    now = [1000.0]
    visitor = _basis(0)
    novel_person = _basis(1)
    svc, emb, _t, main, traces = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now[0],
        wall=lambda: now[0],
    )

    # novel(0.18) -> uncertain(0.33) -> novel(0.19) -> novel(0.20)
    sequence = [(0.18, 1), (0.33, 2), (0.19, 3), (0.20, 4)]
    for sim, seed in sequence:
        now[0] += 1.0
        emb.next = _subject_frame(visitor, novel_person, sim, jitter_seed=seed)
        svc.handle_crop(_crop_fields(1, 10, quality=TIER_B_QUALITY, ts=now[0]))

    events = _read_events(main, now=now[0])
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert len(events[0].payload["samples"]) == 3
    assert svc.metrics["uncertain"] == 1
    assert svc.metrics["uncertain_aborted"] == 0
    assert svc.metrics["enroll_proposed"] == 1
    assert svc.active_clusters == 0
    assert any("pausing enrollment" in line for line in traces[1].lines)


def test_truly_novel_survives_isolated_uncertain_with_track_churn():
    now = [1500.0]
    visitor = _basis(0)
    novel_person = _basis(1)
    svc, emb, _t, main, _traces = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now[0],
        wall=lambda: now[0],
    )

    # Different track ID every frame: T101 novel(0.18) -> T102 uncertain(0.33) -> T103 novel(0.19) -> T104 novel(0.20)
    sequence = [(101, 0.18, 1), (102, 0.33, 2), (103, 0.19, 3), (104, 0.20, 4)]
    for tid, sim, seed in sequence:
        now[0] += 1.0
        emb.next = _subject_frame(visitor, novel_person, sim, jitter_seed=seed)
        svc.handle_crop(_crop_fields(1, tid, quality=TIER_B_QUALITY, ts=now[0]))

    events = _read_events(main, now=now[0])
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert len(events[0].payload["samples"]) == 3
    assert svc.metrics["cluster_enrolled"] == 1
    assert svc.metrics["uncertain"] == 1
    assert svc.metrics["uncertain_aborted"] == 0
    assert svc.active_clusters == 0


def test_oscillating_existing_visitor_hard_uncertain_aborts_stable_and_churned():
    # Case 1: stable track novel(0.29) -> uncertain(0.38) -> novel(0.29) -> novel(0.29) (Tier A!)
    now = [2000.0]
    visitor = _basis(0)
    osc_person = _basis(1)
    svc, emb, _t, main, traces = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now[0],
        wall=lambda: now[0],
    )

    for idx, sim in enumerate([0.29, 0.38, 0.29, 0.29], start=1):
        now[0] += 1.0
        emb.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc.handle_crop(_crop_fields(1, 20, quality=TIER_A_QUALITY, ts=now[0]))

    assert _read_events(main, now=now[0]) == []
    assert svc._tracks[(1, 20)].collected == []
    assert svc.active_clusters == 0
    assert svc.metrics["uncertain"] == 1
    assert svc.metrics["uncertain_aborted"] == 1
    assert any("enrollment aborted" in line for line in traces[1].lines)

    # Case 2: churned tracks T201 novel(0.29) -> T202 uncertain(0.38) -> T203 novel(0.29) -> T203 novel(0.29)
    now2 = [2500.0]
    svc2, emb2, _t2, main2, _tr2 = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now2[0],
        wall=lambda: now2[0],
    )
    for idx, (tid, sim) in enumerate([(201, 0.29), (202, 0.38), (203, 0.29), (203, 0.29)], start=10):
        now2[0] += 1.0
        emb2.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc2.handle_crop(_crop_fields(1, tid, quality=TIER_A_QUALITY, ts=now2[0]))

    assert _read_events(main2, now=now2[0]) == []
    assert svc2.active_clusters == 0
    assert svc2.metrics["uncertain_aborted"] == 1


def test_oscillating_existing_visitor_two_in_five_aborts_stable_and_churned():
    visitor = _basis(0)
    osc_person = _basis(1)

    # Case 1 (exact brief pattern): uncertain(0.34) -> novel(0.28) -> uncertain(0.34) -> novel(0.27)
    now = [3000.0]
    svc, emb, _t, main, _tr = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now[0],
        wall=lambda: now[0],
    )
    for idx, sim in enumerate([0.34, 0.28, 0.34, 0.27, 0.27], start=1):
        now[0] += 1.0
        emb.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc.handle_crop(_crop_fields(1, 30, quality=TIER_A_QUALITY, ts=now[0]))

    assert _read_events(main, now=now[0]) == []
    assert svc._tracks[(1, 30)].collected == []
    assert svc.active_clusters == 0
    assert svc.metrics["uncertain"] == 2
    assert svc.metrics["uncertain_aborted"] == 1

    # Case 2 (novel-first oscillation): novel(0.28) -> uncertain(0.34) -> novel(0.28) -> uncertain(0.34) -> novel(0.28)
    now2 = [3500.0]
    svc2, emb2, _t2, main2, _tr2 = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now2[0],
        wall=lambda: now2[0],
    )
    for idx, sim in enumerate([0.28, 0.34, 0.28, 0.34, 0.28], start=20):
        now2[0] += 1.0
        emb2.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc2.handle_crop(_crop_fields(1, 31, quality=TIER_B_QUALITY, ts=now2[0]))

    assert _read_events(main2, now=now2[0]) == []
    assert svc2._tracks[(1, 31)].collected == []
    assert svc2.active_clusters == 0
    assert svc2.metrics["uncertain_aborted"] == 1

    # Case 3 (churned tracks oscillating across cluster queue):
    # T301 novel(0.28) -> T302 uncertain(0.34) -> T303 novel(0.28) -> T304 uncertain(0.34) -> T305 novel(0.28) -> T305 novel(0.28)
    now3 = [4000.0]
    svc3, emb3, _t3, main3, _tr3 = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now3[0],
        wall=lambda: now3[0],
    )
    churn_seq = [
        (301, 0.28),
        (302, 0.34),
        (303, 0.28),
        (304, 0.34),
        (305, 0.28),
        (305, 0.28),
    ]
    for idx, (tid, sim) in enumerate(churn_seq, start=40):
        now3[0] += 1.0
        emb3.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc3.handle_crop(_crop_fields(1, tid, quality=TIER_B_QUALITY, ts=now3[0]))

    assert _read_events(main3, now=now3[0]) == []
    assert svc3.active_clusters == 0
    assert svc3.metrics["uncertain_aborted"] == 1

    # Case 4 (churned tracks starting with uncertain):
    # T401 uncertain(0.34) -> T402 novel(0.28) -> T403 uncertain(0.34) -> T404 novel(0.27) -> T405 novel(0.27)
    now4 = [4500.0]
    svc4, emb4, _t4, main4, _tr4 = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now4[0],
        wall=lambda: now4[0],
    )
    churn_seq2 = [
        (401, 0.34),
        (402, 0.28),
        (403, 0.34),
        (404, 0.27),
        (405, 0.27),
    ]
    for idx, (tid, sim) in enumerate(churn_seq2, start=60):
        now4[0] += 1.0
        emb4.next = _subject_frame(visitor, osc_person, sim, jitter_seed=idx)
        svc4.handle_crop(_crop_fields(1, tid, quality=TIER_A_QUALITY, ts=now4[0]))

    assert _read_events(main4, now=now4[0]) == []
    assert svc4.active_clusters == 0
    assert svc4.metrics["uncertain_aborted"] == 1


def test_low_quality_novel_frames_do_not_flush_uncertain_window_and_bystander_unaffected():
    now = [5000.0]
    visitor = _basis(0)
    osc_person = _basis(1)
    bystander = _basis(2)
    svc, emb, _t, main, _tr = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        clock=lambda: now[0],
        wall=lambda: now[0],
    )

    # 1. uncertain(0.34) on track 50
    now[0] += 1.0
    emb.next = _subject_frame(visitor, osc_person, 0.34, jitter_seed=1)
    svc.handle_crop(_crop_fields(1, 50, quality=TIER_B_QUALITY, ts=now[0]))

    # 2. Five low-quality novel frames MUST NOT evict the uncertain(0.34) from the 5-frame window!
    for i in range(5):
        now[0] += 1.0
        emb.next = _subject_frame(visitor, osc_person, 0.18, jitter_seed=10 + i)
        svc.handle_crop(_crop_fields(1, 50, quality=LOW_QUALITY, ts=now[0]))

    # 3. Quality-passing novel(0.28) then uncertain(0.34) -> MUST abort!
    now[0] += 1.0
    emb.next = _subject_frame(visitor, osc_person, 0.28, jitter_seed=20)
    svc.handle_crop(_crop_fields(1, 50, quality=TIER_B_QUALITY, ts=now[0]))
    assert len(svc._tracks[(1, 50)].collected) == 1

    now[0] += 1.0
    emb.next = _subject_frame(visitor, osc_person, 0.34, jitter_seed=21)
    svc.handle_crop(_crop_fields(1, 50, quality=TIER_B_QUALITY, ts=now[0]))
    assert svc._tracks[(1, 50)].collected == []
    assert svc.active_clusters == 0
    assert svc.metrics["uncertain_aborted"] == 1

    # 4. Distinct bystander on same camera enrolls cleanly in 2 Tier A frames
    for i in range(2):
        now[0] += 1.0
        emb.next = _subject_frame(visitor, bystander, 0.12, jitter_seed=30 + i)
        svc.handle_crop(_crop_fields(1, 60 + i, quality=TIER_A_QUALITY, ts=now[0]))

    events = _read_events(main, now=now[0])
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert len(events[0].payload["samples"]) == 2


def test_rapid_too_soon_clean_novels_do_not_resurrect_stale_uncertain():
    visitor = _basis(0)
    novel_p = _basis(1)

    # Pure NovelFaceClusterQueue check:
    # novel(0.18) -> uncertain(0.33) -> 5 rapid clean novel ("too_soon") -> isolated uncertain(0.33)
    now = [100.0]
    q = NovelFaceClusterQueue(ttl_s=30.0, clock=lambda: now[0])
    assert q.offer(
        1,
        Sample(_subject_frame(visitor, novel_p, 0.18, jitter_seed=1), TIER_B_QUALITY, 100.0, b"n1"),
        tier="tier_b",
        similarity=0.18,
    ) == ("queued", None)
    assert q.record_uncertain(1, _subject_frame(visitor, novel_p, 0.33, jitter_seed=2), 0.33, ts=100.1) is False
    assert q.active_count(1) == 1

    # 5 rapid clean novel crops (< 0.8s spacing -> "too_soon") evict the old 0.33 from _UncertainGuard
    for i in range(5):
        ts = 100.2 + i * 0.1
        now[0] = ts
        assert q.offer(
            1,
            Sample(_subject_frame(visitor, novel_p, 0.18, jitter_seed=10 + i), TIER_B_QUALITY, ts, f"fast{i}".encode()),
            tier="tier_b",
            similarity=0.18,
        ) == ("too_soon", None)

    # A later isolated uncertain(0.33) MUST NOT resurrect the evicted 0.33 or abort the cluster
    now[0] = 100.75
    assert q.record_uncertain(1, _subject_frame(visitor, novel_p, 0.33, jitter_seed=20), 0.33, ts=100.75) is False
    assert q.active_count(1) == 1

    # Spaced clean novel crops complete enrollment without false abort
    now[0] = 101.0
    assert q.offer(
        1,
        Sample(_subject_frame(visitor, novel_p, 0.19, jitter_seed=21), TIER_B_QUALITY, 101.0, b"n2"),
        tier="tier_b",
        similarity=0.19,
    ) == ("queued", None)
    now[0] = 102.0
    st, ready = q.offer(
        1,
        Sample(_subject_frame(visitor, novel_p, 0.20, jitter_seed=22), TIER_B_QUALITY, 102.0, b"n3"),
        tier="tier_b",
        similarity=0.20,
    )
    assert st == "ready" and ready is not None and len(ready) == 3
    assert q.active_count(1) == 0


def test_recognize_only_camera_never_retains_uncertain_guard_embeddings():
    now = [6000.0]
    visitor = _basis(0)
    person = _basis(1)
    svc, emb, _t, main, traces = _make_service(
        Gallery([Identity(1, [visitor])], [], 1),
        auto_enroll=False,
        clock=lambda: now[0],
        wall=lambda: now[0],
    )

    for idx, sim in enumerate([0.34, 0.38], start=1):
        now[0] += 1.0
        emb.next = _subject_frame(visitor, person, sim, jitter_seed=idx)
        svc.handle_crop(_crop_fields(1, 70, quality=TIER_B_QUALITY, ts=now[0]))

    assert _read_events(main, now=now[0]) == []
    assert svc._novel_clusters._guards_by_camera == {}
    assert svc.active_clusters == 0
    assert svc.metrics["uncertain"] == 2
    assert svc.metrics["uncertain_aborted"] == 0
    assert any("not recognised, not enrolled" in line for line in traces[1].lines)
    assert not any("pausing enrollment" in line or "enrollment aborted" in line for line in traces[1].lines)

