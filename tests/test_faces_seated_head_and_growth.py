"""Tests for Task 9: seated head geometry, 8-sample multi-angle growth, and fast 0.5s provisional sync."""

from __future__ import annotations

import base64
import json
import time

import cv2
import fakeredis
import numpy as np
import pytest
from sqlalchemy import select

from sentinel.compliance.gate import AUDIENCE_CONSENTED_POPULATION
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import messages
from sentinel.faces.engine import Face
from sentinel.faces.gallery import gallery_version_key, load_gallery
from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION, CameraFaceContext
from sentinel.faces.live import PersonBox, head_region, pick_face_for_person
from sentinel.faces.matching import (
    GROWTH_MIN,
    GROWTH_POSE_DELTA_DEG,
    MAX_SAMPLES_PER_IDENTITY,
    UNCERTAIN_FLOOR,
    Gallery,
    Identity,
    ProvisionalMap,
    l2n,
)
from sentinel.faces.service import GALLERY_POLL_S, FacesService


def _vec(seed: int) -> np.ndarray:
    return l2n(np.random.default_rng(seed).normal(size=128).astype(np.float32))


def _near(base: np.ndarray, sim: float, seed: int) -> np.ndarray:
    noise = l2n(np.random.default_rng(seed).normal(size=128).astype(np.float32))
    noise = l2n(noise - np.dot(noise, base) * base)
    return l2n(sim * base + np.sqrt(max(0.0, 1.0 - sim * sim)) * noise)


def _ortho_basis(count: int, seed: int = 100) -> list[np.ndarray]:
    """Return ``count`` mutually orthogonal unit vectors in R^128."""
    rng = np.random.default_rng(seed)
    basis: list[np.ndarray] = []
    for _ in range(count):
        v = rng.normal(size=128).astype(np.float64)
        for b in basis:
            v = v - np.dot(v, b) * b
        v = v / np.linalg.norm(v)
        basis.append(v)
    return [b.astype(np.float32) for b in basis]


# ── 1. Seated head geometry ──────────────────────────────────────────────


def test_seated_head_geometry_accepts_lower_face_and_preserves_tall_rejection():
    # Seated person at a desk: bw=180, bh=260 (aspect = 0.692 >= 0.55), NOT touching frame bottom.
    seated = PersonBox(track_id=10, x1=400, y1=200, x2=580, y2=460, confidence=0.92)
    ph = seated.y2 - seated.y1  # 260
    region = head_region(seated, 1280, 720)
    assert region is not None
    rx1, ry1, _, _ = region

    # Face center at 0.48 * ph (124.8 px below y1) -> previously rejected at 0.40, now accepted (<= 0.58).
    fh = 60.0
    fw = 50.0
    cy_48 = seated.y1 + 0.48 * ph
    cx = (seated.x1 + seated.x2) / 2
    face_48 = Face(
        box=(cx - fw / 2 - rx1, cy_48 - fh / 2 - ry1, fw, fh),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.91,
    )
    best, why = pick_face_for_person([face_48], seated, region, frame_height=720)
    assert best is face_48, why

    # Face center at 0.62 * ph -> still too low even for seated (> 0.58).
    cy_62 = seated.y1 + 0.62 * ph
    face_62 = Face(
        box=(cx - fw / 2 - rx1, cy_62 - fh / 2 - ry1, fw, fh),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.91,
    )
    best_low, why_low = pick_face_for_person([face_62], seated, region, frame_height=720)
    assert best_low is None
    assert "belongs to someone else" in why_low

    # Regression check from tests/test_faces_live.py:311-313:
    # tall box (x1=520..860, y1=300..700, frame_height=1400) has face cy at 0.67125 * ph > 0.58 -> rejected.
    tall = PersonBox(track_id=2, x1=520, y1=300, x2=860, y2=700, confidence=0.9)
    tall_region = head_region(PersonBox(track_id=1, x1=520, y1=300, x2=860, y2=720, confidence=0.9), 1280, 720)
    assert tall_region is not None
    trx1, try1, _, _ = tall_region
    tall_face = Face(
        box=(600 - trx1, 455 - try1, 172, 227),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.86,
    )
    assert pick_face_for_person([tall_face], tall, tall_region, frame_height=1400)[0] is None


def test_standing_box_uses_044_cutoff_and_seated_head_y_preference():
    # Standing box: bw=100, bh=300 (aspect = 0.333 < 0.55), not truncated.
    standing = PersonBox(track_id=11, x1=400, y1=100, x2=500, y2=400, confidence=0.9)
    region = (390, 80, 510, 300)
    rx1, ry1, _, _ = region
    cx = 450.0

    # cy = 0.43 * 300 = 129 below y1 -> accepted under 0.44
    face_ok = Face(
        box=(cx - 20 - rx1, standing.y1 + 0.43 * 300 - 20 - ry1, 40, 40),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.90,
    )
    assert pick_face_for_person([face_ok], standing, region, frame_height=720)[0] is face_ok

    # cy = 0.48 * 300 = 144 below y1 -> rejected for standing (> 0.44)
    face_too_low = Face(
        box=(cx - 20 - rx1, standing.y1 + 0.48 * 300 - 20 - ry1, 40, 40),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.90,
    )
    assert pick_face_for_person([face_too_low], standing, region, frame_height=720)[0] is None

    # Seated box head_y is at 0.22 * ph (vs 0.12 * ph standing): candidate at 0.23*ph beats 0.08*ph
    seated = PersonBox(track_id=12, x1=400, y1=200, x2=580, y2=460, confidence=0.9)
    s_region = (380, 180, 600, 460)
    srx1, sry1, _, _ = s_region
    scx = 490.0
    ph = 260.0
    # Score difference >= 0.1 so not rejected as ambiguous; closest to expected head_y wins.
    face_high = Face(
        box=(scx - 15 - srx1, seated.y1 + 0.08 * ph - 15 - sry1, 30, 30),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.95,
    )
    face_seated_mid = Face(
        box=(scx - 15 - srx1, seated.y1 + 0.23 * ph - 15 - sry1, 30, 30),
        landmarks=np.zeros((5, 2), np.float32),
        score=0.80,
    )
    winner, why = pick_face_for_person([face_high, face_seated_mid], seated, s_region, frame_height=720)
    assert winner is face_seated_mid, why


# ── 2. 8-sample multi-angle growth ───────────────────────────────────────


def test_growth_constants_and_eight_angle_accumulation():
    assert MAX_SAMPLES_PER_IDENTITY == 8
    assert GROWTH_POSE_DELTA_DEG == 8.0
    assert GROWTH_MIN == 0.50

    base = _vec(201)
    yaws = [-24.0, -15.5, -7.0, 1.5, 10.0, 18.5, 27.0]  # 7 samples, each 8.5 deg apart (> 8.0)
    ident = Identity(
        identity_id=7,
        samples=[_near(base, 0.9, 210 + i) for i in range(len(yaws))],
        sample_yaws=list(yaws),
    )
    gallery = Gallery([ident], [], version=1)

    # 8th sample at yaw=35.5 (delta 8.5 > 8.0) and similarity=0.50 (== GROWTH_MIN) is allowed.
    assert gallery.growth_allowed(7, similarity=0.50, margin=0.06, yaw=35.5) is True
    # Below GROWTH_MIN (0.49) is rejected.
    assert gallery.growth_allowed(7, similarity=0.49, margin=0.06, yaw=35.5) is False
    # Yaw delta <= 8.0 (e.g., 27.0 + 8.0 = 35.0) is rejected.
    assert gallery.growth_allowed(7, similarity=0.65, margin=0.06, yaw=35.0) is False

    # Once 8 samples exist, no further growth is allowed.
    ident.samples.append(_near(base, 0.9, 299))
    ident.sample_yaws.append(35.5)
    assert len(ident.samples) == 8
    assert gallery.growth_allowed(7, similarity=0.90, margin=0.20, yaw=-35.0) is False


async def _consented_setup(session, tenant, camera):
    from sentinel.models.face import FaceSettings, Site

    site = Site(tenant_id=tenant.id, name="Desk Lab", country="US", region="FL", site_type="residential")
    session.add(site)
    await session.flush()
    session.add(
        FaceSettings(
            tenant_id=tenant.id,
            onboarding_state="active",
            acknowledged_policy_hash=current_policy_hash(),
            auto_enroll_consented=True,
            auto_enroll_attestation_version=AUTO_ENROLL_ATTESTATION_VERSION,
        )
    )
    cam = await session.get(type(camera), camera.id)
    cam.site_id = site.id
    cam.audience = AUDIENCE_CONSENTED_POPULATION
    await session.commit()


def _enroll_envelope(camera_id: int, samples: list[tuple[np.ndarray, dict]], key: str) -> dict:
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "enroll_key": key,
        "track": 5,
        "first_ts": ts,
        "samples": [
            {
                "quality": q,
                "embedding": messages.seal_blob(
                    camera_id, msg_id, ts, f"enroll_new:{i}", e.astype("<f4").tobytes()
                ),
            }
            for i, (e, q) in enumerate(samples)
        ],
        "thumb": messages.seal_blob(camera_id, msg_id, ts, "enroll_new:thumb", b"\xff\xd8jpeg"),
    }
    return messages.build_envelope(messages.EVENT_PURPOSE, "enroll_new", camera_id, payload, msg_id=msg_id, ts=ts)


def _grow_envelope(camera_id: int, identity_id: int, emb: np.ndarray, yaw: float) -> dict:
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "identity_id": identity_id,
        "track": 5,
        "similarity": 0.55,
        "quality": {"score": 0.90, "iod_px": 42.0, "sharpness": 90.0, "yaw": yaw, "roll": 0.0, "pitch": 0.5},
        "embedding": messages.seal_blob(camera_id, msg_id, ts, "grow_sample", emb.astype("<f4").tobytes()),
    }
    return messages.build_envelope(messages.EVENT_PURPOSE, "grow_sample", camera_id, payload, msg_id=msg_id, ts=ts)


@pytest.mark.asyncio
async def test_persist_grows_identity_to_eight_samples_then_caps(db_engine, tmp_path):
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session
    from sentinel.models.face import KnownFaceSample

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
    base = _vec(300)
    tier_b_q = {"score": 0.85, "iod_px": 30.0, "sharpness": 80.0, "yaw": 0.0, "roll": 0.0, "pitch": 0.5}

    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        init_samples = [
            (_near(base, 0.95, 301 + i), {**tier_b_q, "yaw": float(-10 + i * 10)})
            for i in range(3)
        ]
        out = await persister.persist(session, await persister.open(_enroll_envelope(camera.id, init_samples, "k-8")))
        await session.commit()
        assert out.status == "persisted" and out.enrolled_identity_id is not None
        face_id = out.enrolled_identity_id

        # Grow 5 more samples -> total 8
        for idx, yaw in enumerate([-22.0, -18.0, 18.0, 22.0, -28.0]):
            g_out = await persister.persist(
                session,
                await persister.open(_grow_envelope(camera.id, face_id, _near(base, 0.85, 320 + idx), yaw)),
            )
            await session.commit()
            assert g_out.status == "persisted" and g_out.gallery_changed

        # 9th sample must hit the cap cleanly
        capped = await persister.persist(
            session,
            await persister.open(_grow_envelope(camera.id, face_id, _near(base, 0.85, 399), 30.0)),
        )
        await session.commit()
        assert capped.status == "skipped" and not capped.gallery_changed

        rows = (
            await session.execute(
                select(KnownFaceSample).where(
                    KnownFaceSample.known_face_id == face_id, KnownFaceSample.status == "ready"
                )
            )
        ).scalars().all()
        assert len(rows) == 8

        gallery = await load_gallery(session, tenant.id)
        assert len(gallery.identities[face_id].samples) == 8
        assert len(gallery.identities[face_id].sample_yaws) == 8
        break


# ── 3. ProvisionalMap multi-sample matching & version eviction ───────────


def test_provisional_map_bundle_matching_at_034_and_version_eviction():
    now = [10.0]
    pm = ProvisionalMap(cap=8, ttl=60.0, clock=lambda: now[0])

    # Three orthogonal directions to verify bundle stores *all* vectors (not just mean).
    e0, e1, e2, e_other = _ortho_basis(4, seed=401)
    # Unnormalized input vectors should be normalized internally.
    pm.add_bundle("k1", [e0 * 3.0, e1 * 2.0, e2 * 5.0], baseline_gallery_version=4, tenant_id=1)

    # Query vector with cosine 0.34 to e2 and 0.0 to e0, e1:
    # similarity to mean(e0,e1,e2) is only 0.34 / sqrt(3) ≈ 0.196 (< UNCERTAIN_FLOOR),
    # so only multi-sample bundle storage can match at 0.34!
    q_034 = l2n(0.34 * e2 + np.sqrt(1.0 - 0.34**2) * e_other)
    assert float(np.dot(q_034, e2)) == pytest.approx(0.34, abs=1e-4)
    assert UNCERTAIN_FLOOR == 0.30
    assert pm.matches(q_034) == "k1"
    assert pm.matches(q_034, tenant_id=1) == "k1"
    assert pm.matches(q_034, tenant_id=2) is None  # tenant isolation

    # Below UNCERTAIN_FLOOR (0.25) must not match.
    q_025 = l2n(0.25 * e2 + np.sqrt(1.0 - 0.25**2) * e_other)
    assert pm.matches(q_025) is None

    # Version eviction: same version or other tenant does not evict.
    assert pm.evict_below_version(1, 4) == 0
    assert pm.evict_below_version(2, 99) == 0
    assert len(pm) == 1

    # Advancing tenant 1 version beyond baseline (5 > 4) evicts cleanly.
    assert pm.evict_below_version(1, 5) == 1
    assert len(pm) == 0
    assert pm.matches(q_034) is None


def test_provisional_map_add_backwards_compat():
    now = [0.0]
    pm = ProvisionalMap(cap=2, ttl=10.0, clock=lambda: now[0])
    a, b, c = _ortho_basis(3, seed=450)
    pm.add("a", a)
    pm.add("b", b)
    pm.add("c", c)
    assert len(pm) == 2
    assert pm.matches(a) is None  # oldest evicted
    assert pm.matches(b) == "b"
    # Entry without baseline_gallery_version is unaffected by evict_below_version
    assert pm.evict_below_version(1, 100) == 0
    assert len(pm) == 2
    now[0] = 20.0
    assert len(pm) == 0


# ── 4. Fast 0.5s provisional sync & zero synthetic IDs in Gallery ────────


class _Gate:
    def __init__(self, open_: bool = True):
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


def _crop_fields(camera_id: int, track: int, *, quality: dict, ts: float) -> dict:
    ok, jpg = cv2.imencode(".jpg", np.full((112, 112, 3), 128, np.uint8))
    assert ok
    payload = {
        "aligned": base64.b64encode(jpg.tobytes()).decode(),
        "thumb": base64.b64encode(b"\xff\xd8thumb").decode(),
        "quality": quality,
        "fb": [0.3, 0.05, 0.4, 0.2],
        "overlapping": False,
        "box_jump": False,
    }
    msg_id = messages.new_msg_id()
    return {
        "msg_id": msg_id,
        "camera_id": str(camera_id),
        "track": str(track),
        "ts": f"{ts:.6f}",
        "blob": messages.seal_crop(camera_id, track, ts, msg_id, json.dumps(payload).encode()),
    }


def _events(main, *, now: float | None = None) -> list[messages.Envelope]:
    return [
        messages.open_envelope(messages.EVENT_PURPOSE, f, now=now)
        for _id, f in main.xrange("sentinel:faces:events")
    ]


def test_service_fast_05s_provisional_sync_and_no_synthetic_gallery_ids():
    from sentinel.faces.service import PROVISIONAL_GALLERY_POLL_S

    assert PROVISIONAL_GALLERY_POLL_S == 0.5
    assert GALLERY_POLL_S == 5.0

    clock = [100.0]
    wall = [time.time()]
    transient = fakeredis.FakeRedis()
    main = fakeredis.FakeRedis()
    main.set(gallery_version_key(1), "1")

    # Initial empty gallery at version 1; later "DB" commits real KnownFace.id=42 at version 2.
    # Guarantee pairwise cosine between sample_a and sample_b is >= 0.54 (Tier A needs >= 0.50).
    e0, e1, e2 = _ortho_basis(3, seed=504)
    sample_a = e0
    sample_b = l2n(0.55 * e0 + np.sqrt(1.0 - 0.55**2) * e1)
    assert float(np.dot(sample_a, sample_b)) >= 0.54

    galleries_by_ver = {
        1: Gallery([], [], version=1),
        2: Gallery([Identity(42, [sample_a, sample_b], [0.0, 12.0], provisional=True)], [], version=2),
        3: Gallery([Identity(42, [sample_a, sample_b], [0.0, 12.0], provisional=True)], [], version=3),
    }
    load_gallery_calls: list[int] = []

    def _load_gallery(tid: int) -> Gallery:
        ver = int(main.get(gallery_version_key(tid)) or 1)
        load_gallery_calls.append(ver)
        return galleries_by_ver[ver]

    embedder = _Embedder()
    traces: dict[int, _Trace] = {}
    svc = FacesService(
        embedder=embedder,
        transient=transient,
        main=main,
        load_context=lambda cam: CameraFaceContext(cam, 1, _Gate(True), True, "on"),
        load_gallery=_load_gallery,
        load_version=lambda tid: 1,
        trace_factory=lambda cam: traces.setdefault(cam, _Trace()),
        clock=lambda: clock[0],
        wall=lambda: wall[0],
    )

    tier_a_q = {"score": 0.95, "iod_px": 50.0, "sharpness": 120.0, "yaw": 2.0, "roll": 0.0, "pitch": 0.5}

    # 1. Propose new person with 2 Tier-A samples spaced by 0.9s.
    embedder.next = sample_a
    svc.handle_crop(_crop_fields(3, 10, quality=tier_a_q, ts=wall[0]))
    clock[0] += 0.9
    wall[0] += 0.9
    embedder.next = sample_b
    svc.handle_crop(_crop_fields(3, 10, quality=tier_a_q, ts=wall[0]))

    assert [e.type for e in _events(main, now=wall[0])] == ["enroll_new"]
    assert len(svc._provisional) == 1
    # ZERO synthetic/negative IDs injected into Gallery!
    assert svc._galleries[1].identities == {}
    assert all(iid > 0 for iid in svc._galleries[1].identities)
    assert load_gallery_calls == [1]

    # 2. Slight head turn on a *new* track (track #11) at cosine 0.34 to sample_b is suppressed
    #    by the multi-sample provisional bundle before DB commit — no 2nd enroll_new!
    #    Construct a vector with dot(q, sample_b) == 0.34 and small dot with sample_a.
    q_turned = l2n(0.34 * sample_b + np.sqrt(1.0 - 0.34**2) * e2)
    clock[0] += 0.2
    wall[0] += 0.2
    embedder.next = q_turned
    svc.handle_crop(_crop_fields(3, 11, quality=tier_a_q, ts=wall[0]))
    assert [e.type for e in _events(main, now=wall[0])] == ["enroll_new"]
    assert len(svc._tracks[(3, 11)].collected) == 0

    # 3. Worker commits KnownFace(id=42) and bumps Redis gallery_version to 2.
    main.set(gallery_version_key(1), "2")

    # At +0.2s after last gallery check (elapsed 0.2s < 0.5s), gallery does NOT poll yet.
    # Note: last check happened at t=100.0; at t=100.9 poll_interval was 5.0 (provisional added AFTER gallery() call);
    # at t=101.1 (0.2s after 100.9) elapsed since t=100.0 is 1.1s >= 0.5s so t=101.1 checked Redis (saw v1) and set _gallery_checked[1]=101.1.
    clock[0] += 0.2  # t=101.3 (0.2s since 101.1 < 0.5s)
    wall[0] += 0.2
    g_before = svc.gallery(1)
    assert g_before.version == 1
    assert load_gallery_calls == [1]

    # At +0.3s more (t=101.6 -> 0.5s since 101.1 >= PROVISIONAL_GALLERY_POLL_S), gallery refreshes!
    clock[0] += 0.3
    wall[0] += 0.3
    g_after = svc.gallery(1)
    assert g_after.version == 2
    assert set(g_after.identities.keys()) == {42}
    assert load_gallery_calls == [1, 2]
    # Provisional entry is automatically evicted once version advanced beyond baseline (2 > 1)!
    assert len(svc._provisional) == 0

    # 4. Now that _provisional is empty, polling returns to GALLERY_POLL_S (5.0s).
    main.set(gallery_version_key(1), "3")
    clock[0] += 2.0  # t=103.6 (2.0s < 5.0s)
    wall[0] += 2.0
    assert svc.gallery(1).version == 2
    assert load_gallery_calls == [1, 2]

    clock[0] += 3.0  # t=106.6 (5.0s >= 5.0s)
    wall[0] += 3.0
    assert svc.gallery(1).version == 3
    assert load_gallery_calls == [1, 2, 3]

    # 5. Track #12 immediately recognizes real Postgres KnownFace.id=42 after 2 frames.
    embedder.next = sample_a
    svc.handle_crop(_crop_fields(3, 12, quality=tier_a_q, ts=wall[0]))
    clock[0] += 0.1
    wall[0] += 0.1
    svc.handle_crop(_crop_fields(3, 12, quality=tier_a_q, ts=wall[0]))
    recognized_events = [e for e in _events(main, now=wall[0]) if e.type == "recognized"]
    assert len(recognized_events) == 1
    assert recognized_events[0].payload["identity_id"] == 42
