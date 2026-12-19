"""Tests for cross-track NovelFaceClusterQueue and FacesService integration (Item 7)."""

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
    NovelFaceCluster,
    NovelFaceClusterQueue,
    Sample,
    l2n,
)


def _vec(seed: int) -> np.ndarray:
    r = np.random.default_rng(seed)
    return l2n(r.normal(size=128).astype(np.float32))


def _near(base: np.ndarray, sim: float, seed: int = 123) -> np.ndarray:
    r = np.random.default_rng(seed)
    noise = l2n(r.normal(size=base.shape[0]).astype(np.float32))
    noise = l2n(noise - float(np.dot(noise, base)) * base)
    return l2n(sim * base + float(np.sqrt(max(0.0, 1.0 - sim * sim))) * noise)


def _basis(idx: int, dim: int = 128) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[idx] = 1.0
    return v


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


# ── Pure NovelFaceClusterQueue unit tests ────────────────────────────────


def test_cluster_queue_tier_b_three_samples_tier_a_two_samples_and_spacing():
    q = NovelFaceClusterQueue(cluster_match=0.52, ttl_s=180.0, max_clusters_per_camera=48)
    assert isinstance(NovelFaceCluster(cluster_id=1, camera_id=1), NovelFaceCluster)

    # Tier B requires 3 spaced samples
    person_b = _vec(10)
    st, ready = q.offer(1, Sample(person_b, TIER_B_QUALITY, 100.0, b"b1"), tier="tier_b")
    assert (st, ready) == ("queued", None)
    assert len(q) == 1

    # Too soon (< 0.8 s)
    st, ready = q.offer(1, Sample(_near(person_b, 0.92, 1), TIER_B_QUALITY, 100.4, b"b_soon"), tier="tier_b")
    assert (st, ready) == ("too_soon", None)
    assert len(q) == 1

    # 2nd spaced sample -> still queued
    st, ready = q.offer(1, Sample(_near(person_b, 0.92, 2), TIER_B_QUALITY, 100.9, b"b2"), tier="tier_b")
    assert (st, ready) == ("queued", None)
    assert len(q) == 1

    # 3rd spaced sample -> ready and popped cleanly
    st, ready = q.offer(1, Sample(_near(person_b, 0.92, 3), TIER_B_QUALITY, 101.8, b"b3"), tier="tier_b")
    assert st == "ready"
    assert ready is not None and len(ready) == 3
    assert [s.thumb for s in ready] == [b"b1", b"b2", b"b3"]
    assert len(q) == 0

    # Pure Tier A completes at 2 spaced samples
    person_a = _vec(11)
    st, ready = q.offer(1, Sample(person_a, TIER_A_QUALITY, 200.0, b"a1"), tier="tier_a")
    assert (st, ready) == ("queued", None)
    st, ready = q.offer(1, Sample(_near(person_a, 0.93, 4), TIER_A_QUALITY, 200.85, b"a2"), tier="tier_a")
    assert st == "ready"
    assert ready is not None and len(ready) == 2
    assert [s.thumb for s in ready] == [b"a1", b"a2"]
    assert len(q) == 0


def test_cluster_queue_two_distinct_people_side_by_side_never_merge():
    q = NovelFaceClusterQueue()
    p1 = _basis(0)
    # Construct p2 with cosine ~ 0.10 to p1
    p2 = l2n(0.10 * _basis(0) + float(np.sqrt(1.0 - 0.10**2)) * _basis(1))
    assert float(np.dot(p1, p2)) == pytest.approx(0.10, abs=1e-4)

    # Interleave samples of both people on camera 1
    assert q.offer(1, Sample(p1, TIER_B_QUALITY, 10.0, b"p1_1"), tier="tier_b") == ("queued", None)
    assert q.offer(1, Sample(p2, TIER_B_QUALITY, 10.1, b"p2_1"), tier="tier_b") == ("queued", None)
    assert q.active_count(1) == 2

    assert q.offer(1, Sample(_near(p1, 0.94, 1), TIER_B_QUALITY, 11.0, b"p1_2"), tier="tier_b") == ("queued", None)
    assert q.offer(1, Sample(_near(p2, 0.94, 2), TIER_B_QUALITY, 11.1, b"p2_2"), tier="tier_b") == ("queued", None)
    assert q.active_count(1) == 2

    st1, samples1 = q.offer(1, Sample(_near(p1, 0.94, 3), TIER_B_QUALITY, 12.0, b"p1_3"), tier="tier_b")
    assert st1 == "ready" and samples1 is not None
    assert [s.thumb for s in samples1] == [b"p1_1", b"p1_2", b"p1_3"]
    assert q.active_count(1) == 1

    st2, samples2 = q.offer(1, Sample(_near(p2, 0.94, 4), TIER_B_QUALITY, 12.1, b"p2_3"), tier="tier_b")
    assert st2 == "ready" and samples2 is not None
    assert [s.thumb for s in samples2] == [b"p2_1", b"p2_2", b"p2_3"]
    assert q.active_count(1) == 0


def test_cluster_queue_ambiguous_crop_skips_without_spawning_third_cluster():
    q = NovelFaceClusterQueue()
    c1 = _basis(0)
    c2 = _basis(1)

    assert q.offer(1, Sample(c1, TIER_B_QUALITY, 10.0, b"c1_1"), tier="tier_b") == ("queued", None)
    assert q.offer(1, Sample(c2, TIER_B_QUALITY, 10.1, b"c2_1"), tier="tier_b") == ("queued", None)
    assert q.active_count(1) == 2

    # Crop equidistant within < 0.05 margin (dot c1 ~= 0.722, dot c2 ~= 0.692, margin ~= 0.030 < 0.05)
    ambiguous = l2n(0.72 * c1 + 0.69 * c2)
    d1 = float(np.dot(ambiguous, c1))
    d2 = float(np.dot(ambiguous, c2))
    assert d1 >= 0.52 and d2 >= 0.52 and abs(d1 - d2) < 0.05

    st, ready = q.offer(1, Sample(ambiguous, TIER_B_QUALITY, 11.5, b"amb"), tier="tier_b")
    assert (st, ready) == ("skipped_ambiguous", None)
    # Critical invariant: no 3rd cluster spawned, and neither cluster gained the ambiguous crop
    assert q.active_count(1) == 2

    # Unambiguous crops still complete C1 cleanly (meaning C1 still only had 1 sample before)
    assert q.offer(1, Sample(_near(c1, 0.96, 1), TIER_B_QUALITY, 12.5, b"c1_2"), tier="tier_b") == ("queued", None)
    st_done, samples = q.offer(1, Sample(_near(c1, 0.96, 2), TIER_B_QUALITY, 13.5, b"c1_3"), tier="tier_b")
    assert st_done == "ready" and samples is not None
    assert [s.thumb for s in samples] == [b"c1_1", b"c1_2", b"c1_3"]
    assert q.active_count(1) == 1

    # Camera isolation: cluster on camera 2 never creates ambiguity for camera 1
    q2 = NovelFaceClusterQueue()
    assert q2.offer(1, Sample(c1, TIER_A_QUALITY, 10.0, b"cam1_1"), tier="tier_a") == ("queued", None)
    assert q2.offer(2, Sample(c2, TIER_A_QUALITY, 10.0, b"cam2_1"), tier="tier_a") == ("queued", None)
    st_iso, samples_iso = q2.offer(1, Sample(ambiguous, TIER_A_QUALITY, 11.0, b"cam1_2"), tier="tier_a")
    assert st_iso == "ready" and samples_iso is not None and len(samples_iso) == 2
    assert q2.active_count(2) == 1


def test_cluster_queue_pairwise_prevents_chaining_drift():
    q = NovelFaceClusterQueue()
    e0, e1 = _basis(0), _basis(1)

    s1 = e0
    # dot(s1, s2) = 0.56 >= 0.52
    s2 = l2n(0.56 * e0 + float(np.sqrt(1.0 - 0.56**2)) * e1)
    assert float(np.dot(s1, s2)) == pytest.approx(0.56, abs=1e-4)

    assert q.offer(1, Sample(s1, TIER_B_QUALITY, 10.0, b"s1"), tier="tier_b") == ("queued", None)
    assert q.offer(1, Sample(s2, TIER_B_QUALITY, 11.0, b"s2"), tier="tier_b") == ("queued", None)
    assert q.active_count(1) == 1

    # Drifted s3 strongly matches cluster mean (~0.78) and s2 (~0.98) but violates pairwise vs s1 (0.40 < 0.52)
    s3 = l2n(0.40 * e0 + float(np.sqrt(1.0 - 0.40**2)) * e1)
    mean_12 = l2n(s1 + s2)
    assert float(np.dot(s3, mean_12)) > 0.70
    assert float(np.dot(s3, s2)) > 0.90
    assert float(np.dot(s3, s1)) < 0.50

    st_drift, ready_drift = q.offer(1, Sample(s3, TIER_B_QUALITY, 12.0, b"s3_drift"), tier="tier_b")
    assert (st_drift, ready_drift) == ("skipped_ambiguous", None)
    # Still only 1 clean cluster (no rogue cluster spawned, drift not merged)
    assert q.active_count(1) == 1

    # A genuine consistent frame (pairwise >= 0.52 with BOTH s1 and s2) completes cleanly
    s4 = l2n(0.85 * e0 + float(np.sqrt(1.0 - 0.85**2)) * e1)
    assert float(np.dot(s4, s1)) >= 0.52 and float(np.dot(s4, s2)) >= 0.52
    st_ok, samples_ok = q.offer(1, Sample(s4, TIER_B_QUALITY, 13.0, b"s4_good"), tier="tier_b")
    assert st_ok == "ready" and samples_ok is not None
    assert [s.thumb for s in samples_ok] == [b"s1", b"s2", b"s4_good"]
    assert q.active_count(1) == 0


def test_cluster_queue_mixed_tier_b_and_tier_a_waits_for_three_samples():
    q = NovelFaceClusterQueue()
    base = _vec(30)

    # Order 1: Tier B first, then Tier A -> MUST NOT complete at 2
    assert q.offer(1, Sample(base, TIER_B_QUALITY, 10.0, b"m1"), tier="tier_b") == ("queued", None)
    assert q.offer(1, Sample(_near(base, 0.95, 1), TIER_A_QUALITY, 11.0, b"m2"), tier="tier_a") == ("queued", None)
    st, ready = q.offer(1, Sample(_near(base, 0.95, 2), TIER_A_QUALITY, 12.0, b"m3"), tier="tier_a")
    assert st == "ready" and ready is not None and len(ready) == 3

    # Order 2: Tier A first, then Tier B -> MUST NOT complete at 2
    base2 = _vec(31)
    assert q.offer(1, Sample(base2, TIER_A_QUALITY, 20.0, b"n1"), tier="tier_a") == ("queued", None)
    assert q.offer(1, Sample(_near(base2, 0.95, 3), TIER_B_QUALITY, 21.0, b"n2"), tier="tier_b") == ("queued", None)
    st2, ready2 = q.offer(1, Sample(_near(base2, 0.95, 4), TIER_A_QUALITY, 22.0, b"n3"), tier="tier_a")
    assert st2 == "ready" and ready2 is not None and len(ready2) == 3


def test_cluster_queue_ttl_expiry_and_per_camera_bounded_lru():
    # Sample-timestamp TTL expiry (no custom clock needed)
    q = NovelFaceClusterQueue(ttl_s=10.0, max_clusters_per_camera=3)
    p0 = _basis(0)
    assert q.offer(1, Sample(p0, TIER_A_QUALITY, 100.0, b"old"), tier="tier_a") == ("queued", None)
    # 15s later (> 10s ttl): old cluster expires, so same person starts fresh instead of completing
    assert q.offer(1, Sample(p0, TIER_A_QUALITY, 115.0, b"new1"), tier="tier_a") == ("queued", None)
    assert q.active_count(1) == 1

    # Clock-driven TTL expiry
    now = [0.0]
    qc = NovelFaceClusterQueue(ttl_s=10.0, max_clusters_per_camera=3, clock=lambda: now[0])
    assert qc.offer(1, Sample(_basis(0), TIER_B_QUALITY, 100.0, b"c0"), tier="tier_b") == ("queued", None)
    assert qc.offer(1, Sample(_basis(1), TIER_B_QUALITY, 100.1, b"c1"), tier="tier_b") == ("queued", None)
    assert qc.offer(1, Sample(_basis(2), TIER_B_QUALITY, 100.2, b"c2"), tier="tier_b") == ("queued", None)
    assert qc.active_count(1) == 3

    # Touch basis(0) so basis(1) becomes LRU
    now[0] = 2.0
    assert qc.offer(1, Sample(_basis(0), TIER_B_QUALITY, 101.5, b"c0_2"), tier="tier_b") == ("queued", None)
    # Adding 4th distinct person evicts basis(1), keeping basis(0), basis(2), basis(3)
    now[0] = 3.0
    assert qc.offer(1, Sample(_basis(3), TIER_B_QUALITY, 102.0, b"c3"), tier="tier_b") == ("queued", None)
    assert qc.active_count(1) == 3

    # basis(0) still completes on its 3rd sample (was NOT evicted because of LRU touch)
    now[0] = 4.0
    st0, s0 = qc.offer(1, Sample(_basis(0), TIER_B_QUALITY, 103.0, b"c0_3"), tier="tier_b")
    assert st0 == "ready" and s0 is not None and len(s0) == 3
    assert qc.active_count(1) == 2

    # Advance clock past TTL -> remaining clusters pruned
    now[0] = 20.0
    assert len(qc) == 0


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


def _make_service(gallery: Gallery, *, clock=None, wall=None):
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
        load_context=lambda cam: CameraFaceContext(cam, 1, _Gate(True), True, "on"),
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


def test_service_tracker_id_churn_enrolls_cleanly_without_double_propose():
    from sentinel.faces.service import read_heartbeat

    now = [1000.0]
    svc, emb, _t, main, _traces = _make_service(
        Gallery([], [], 1), clock=lambda: now[0], wall=lambda: now[0]
    )
    person = _vec(40)

    # Track #101 -> #102 -> #103 across 3 seconds (homeserv Tier B seated)
    emb.next = _near(person, 0.96, 1)
    svc.handle_crop(_crop_fields(1, 101, quality=TIER_B_QUALITY, ts=now[0]))
    assert _read_events(main, now=now[0]) == []
    assert svc.active_clusters == 1
    assert svc.active_clusters_by_camera() == {1: 1}

    svc.heartbeat()
    beat = read_heartbeat(main.get("sentinel:faces:heartbeat"), now=now[0])
    assert beat is not None
    assert beat["active_clusters"] == 1
    assert beat["active_clusters_by_camera"] == {"1": 1}

    now[0] += 1.0
    emb.next = _near(person, 0.96, 2)
    svc.handle_crop(_crop_fields(1, 102, quality=TIER_B_QUALITY, ts=now[0]))
    assert _read_events(main, now=now[0]) == []
    assert svc.active_clusters == 1

    now[0] += 1.0
    emb.next = _near(person, 0.96, 3)
    svc.handle_crop(_crop_fields(1, 103, quality=TIER_B_QUALITY, ts=now[0]))
    events = _read_events(main, now=now[0])
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert len(events[0].payload["samples"]) == 3
    assert svc.active_clusters == 0
    assert len(svc._provisional) == 1
    assert svc.metrics["enroll_proposed"] == 1
    assert svc.metrics["cluster_enrolled"] == 1
    # Partial samples on churned tracks #101 and #102 were cleared cleanly
    assert svc._tracks[(1, 101)].collected == []
    assert svc._tracks[(1, 102)].collected == []

    # Subsequent churned track #104 or returning to #101 does NOT double-propose
    for tid in (104, 101, 102, 103):
        now[0] += 1.0
        emb.next = _near(person, 0.95, tid)
        svc.handle_crop(_crop_fields(1, tid, quality=TIER_B_QUALITY, ts=now[0]))
    assert len(_read_events(main, now=now[0])) == 1
    assert svc.active_clusters == 0


def test_service_overlapping_and_box_jump_strictly_gated_out_of_cluster_queue():
    now = [2000.0]
    svc, emb, _t, main, _traces = _make_service(
        Gallery([], [], 1), clock=lambda: now[0], wall=lambda: now[0]
    )
    person = _vec(41)

    for idx, (ov, bj) in enumerate([(True, False), (False, True), (True, True)]):
        now[0] += 1.0
        emb.next = _near(person, 0.97, idx)
        svc.handle_crop(
            _crop_fields(1, 200 + idx, quality=TIER_A_QUALITY, ts=now[0], overlapping=ov, box_jump=bj)
        )
    assert svc.active_clusters == 0
    assert _read_events(main, now=now[0]) == []


def test_service_stable_track_completion_clears_cluster_and_never_double_proposes():
    now = [3000.0]
    svc, emb, _t, main, _traces = _make_service(
        Gallery([], [], 1), clock=lambda: now[0], wall=lambda: now[0]
    )
    person = _vec(42)

    # Stable track #12 completes via TrackState after 3 Tier B samples
    for i in range(3):
        now[0] += 1.0
        emb.next = _near(person, 0.96, i)
        svc.handle_crop(_crop_fields(1, 12, quality=TIER_B_QUALITY, ts=now[0]))

    events = _read_events(main, now=now[0])
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert events[0].payload["enroll_key"].startswith("1:12:")
    assert svc.active_clusters == 0
    assert svc.metrics["enroll_proposed"] == 1
    assert svc.metrics["cluster_enrolled"] == 0

    # New track ID #99 for the same person must NOT trigger a second proposal
    for i in range(3):
        now[0] += 1.0
        emb.next = _near(person, 0.96, 10 + i)
        svc.handle_crop(_crop_fields(1, 99, quality=TIER_A_QUALITY, ts=now[0]))
    assert len(_read_events(main, now=now[0])) == 1
    assert svc.active_clusters == 0


def test_service_two_people_with_churn_enroll_independently_and_recognized_clears_cluster():
    now = [4000.0]
    p1 = _basis(0)
    p2 = l2n(0.10 * _basis(0) + float(np.sqrt(1.0 - 0.10**2)) * _basis(1))
    svc, emb, _t, main, _traces = _make_service(
        Gallery([], [], 1), clock=lambda: now[0], wall=lambda: now[0]
    )

    for i in range(3):
        now[0] += 1.0
        emb.next = _near(p1, 0.96, 10 + i)
        svc.handle_crop(_crop_fields(1, 300 + i, quality=TIER_B_QUALITY, ts=now[0]))
        now[0] += 0.1
        emb.next = _near(p2, 0.96, 20 + i)
        svc.handle_crop(_crop_fields(1, 400 + i, quality=TIER_B_QUALITY, ts=now[0]))

    events = _read_events(main, now=now[0])
    assert len(events) == 2
    assert all(e.type == "enroll_new" for e in events)
    assert svc.active_clusters == 0
    assert svc.metrics["cluster_enrolled"] == 2

    # Recognized person clears any stale cluster queued before gallery reload
    p3 = _basis(2)
    svc2, emb2, _t2, _m2, _tr2 = _make_service(
        Gallery([], [], 1), clock=lambda: now[0], wall=lambda: now[0]
    )
    now[0] += 1.0
    emb2.next = p3
    svc2.handle_crop(_crop_fields(1, 500, quality=TIER_B_QUALITY, ts=now[0]))
    assert svc2.active_clusters == 1

    # Gallery reloads with p3 enrolled
    svc2._galleries[1] = Gallery([Identity(77, [p3])], [], 2)
    svc2._gallery_checked[1] = now[0]
    for _ in range(2):
        now[0] += 0.5
        emb2.next = _near(p3, 0.95, 50)
        svc2.handle_crop(_crop_fields(1, 501, quality=TIER_B_QUALITY, ts=now[0]))
    assert svc2.active_clusters == 0

    # prune_tracks also reclaims TTL-expired novel clusters
    now[0] += 1.0
    emb2.next = _basis(3)
    svc2.handle_crop(_crop_fields(1, 502, quality=TIER_B_QUALITY, ts=now[0]))
    assert svc2.active_clusters == 1
    now[0] += 200.0
    svc2.prune_tracks()
    assert svc2.active_clusters == 0
