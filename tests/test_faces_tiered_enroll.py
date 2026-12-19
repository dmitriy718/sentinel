"""Tiered auto-enroll quality gate, weighted fusion, persist validation, and discard feedback."""

from __future__ import annotations

import base64
import json
import time

import cv2
import fakeredis
import numpy as np
import pytest

from sentinel.compliance.gate import AUDIENCE_CONSENTED_POPULATION
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import messages
from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION, CameraFaceContext
from sentinel.faces.matching import (
    ENROLL_SAMPLE_SPACING_S,
    ENROLL_SAMPLES,
    ENROLL_SAMPLES_FAST,
    Gallery,
    Identity,
    Sample,
    TrackState,
    auto_enroll_tier,
    l2n,
    passes_auto_enroll_gate,
    quality_weighted_mean,
    worker_enroll_decision,
)


def _vec(seed: int) -> np.ndarray:
    r = np.random.default_rng(seed)
    return l2n(r.normal(size=128).astype(np.float32))


def _near(base: np.ndarray, sim: float, seed: int = 123) -> np.ndarray:
    r = np.random.default_rng(seed)
    noise = l2n(r.normal(size=base.shape[0]).astype(np.float32))
    noise = l2n(noise - float(np.dot(noise, base)) * base)
    return l2n(sim * base + float(np.sqrt(max(0.0, 1.0 - sim * sim))) * noise)


TIER_A_QUALITY = {
    "score": 0.91,
    "iod_px": 44.0,
    "yaw": -5.0,
    "roll": 2.0,
    "pitch": 0.55,
    "sharpness": 180.0,
}

HOMESERV_TIER_B_QUALITY = {
    "score": 0.81,
    "iod_px": 27.1,
    "yaw": -19.9,
    "roll": 1.0,
    "pitch": 0.55,
    "sharpness": 167.0,
}


# ── tiered quality gate ──────────────────────────────────────────────────


def test_auto_enroll_tier_homeserv_seated_qualifies_tier_b():
    assert auto_enroll_tier(HOMESERV_TIER_B_QUALITY) == "tier_b"
    assert passes_auto_enroll_gate(HOMESERV_TIER_B_QUALITY) is True


def test_auto_enroll_tier_sharp_closeup_qualifies_tier_a():
    assert auto_enroll_tier(TIER_A_QUALITY) == "tier_a"
    assert passes_auto_enroll_gate(TIER_A_QUALITY) is True


def test_auto_enroll_tier_enforces_roll_pitch_blur_yaw_iod_score_and_nan():
    # Extreme roll rejects; moderate roll demotes from tier_a to tier_b
    assert auto_enroll_tier({**TIER_A_QUALITY, "roll": 22.0}) == "tier_b"
    assert auto_enroll_tier({**TIER_A_QUALITY, "roll": 26.0}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "roll": -25.5}) is None

    # Extreme pitch rejects; moderate pitch demotes from tier_a to tier_b
    assert auto_enroll_tier({**TIER_A_QUALITY, "pitch": 0.33}) == "tier_b"
    assert auto_enroll_tier({**TIER_A_QUALITY, "pitch": 0.76}) == "tier_b"
    assert auto_enroll_tier({**TIER_A_QUALITY, "pitch": 0.25}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "pitch": 0.85}) is None

    # Blur rejects below 38, demotes between 38 and 50
    assert auto_enroll_tier({**TIER_A_QUALITY, "sharpness": 45.0}) == "tier_b"
    assert auto_enroll_tier({**TIER_A_QUALITY, "sharpness": 37.9}) is None

    # Yaw / IOD / score bounds
    assert auto_enroll_tier({**TIER_A_QUALITY, "yaw": 24.5}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "iod_px": 23.9}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "score": 0.79}) is None

    # NaN or None in explicit fields rejects
    assert auto_enroll_tier({**TIER_A_QUALITY, "roll": float("nan")}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "pitch": float("nan")}) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "roll": None}) is None
    assert auto_enroll_tier({}) is None


def test_auto_enroll_tier_honors_optional_threshold_overrides():
    # Stricter min_iod tightens BOTH tier_a and tier_b
    assert auto_enroll_tier(TIER_A_QUALITY, min_iod=50.0) is None
    assert passes_auto_enroll_gate(TIER_A_QUALITY, min_iod=50.0) is False
    assert auto_enroll_tier({**TIER_A_QUALITY, "iod_px": 52.0}, min_iod=50.0) == "tier_a"

    # Stricter max_yaw tightens tier_a below 18°
    assert auto_enroll_tier({**TIER_A_QUALITY, "yaw": 15.0}, max_yaw=12.0) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "yaw": 10.0}, max_yaw=12.0) == "tier_a"

    # Stricter min_score tightens tier_a above 0.88
    assert auto_enroll_tier(TIER_A_QUALITY, min_score=0.93) is None
    assert auto_enroll_tier({**TIER_A_QUALITY, "score": 0.94}, min_score=0.93) == "tier_a"


# ── quality-weighted mean & TrackState ───────────────────────────────────


def test_quality_weighted_mean_uses_score_times_capped_iod():
    v1 = np.zeros(4, dtype=np.float32)
    v1[0] = 1.0
    v2 = np.zeros(4, dtype=np.float32)
    v2[1] = 1.0
    # iod_px=120 is capped at 60.0 -> w1 = 0.90 * 60 = 54.0; w2 = 0.80 * 30 = 24.0
    s1 = Sample(v1, {"score": 0.90, "iod_px": 120.0}, 1.0, b"")
    s2 = Sample(v2, {"score": 0.80, "iod_px": 30.0}, 2.0, b"")
    mean = quality_weighted_mean([s1, s2])
    expected = l2n(np.array([54.0, 24.0, 0.0, 0.0], dtype=np.float32))
    assert np.allclose(mean, expected, atol=1e-5)
    assert float(np.linalg.norm(mean)) == pytest.approx(1.0, abs=1e-5)

    # Graceful uniform fallback when quality metadata is missing
    fallback = quality_weighted_mean([Sample(v1, {}, 1.0, b""), Sample(v2, {}, 2.0, b"")])
    assert np.allclose(fallback, l2n(np.array([1.0, 1.0, 0.0, 0.0], dtype=np.float32)), atol=1e-5)


def test_track_state_dynamic_sample_target_spacing_and_pairwise():
    assert ENROLL_SAMPLES_FAST == 2
    assert ENROLL_SAMPLES == 3
    assert ENROLL_SAMPLE_SPACING_S == pytest.approx(0.8)

    base = _vec(10)
    # Tier A: 2 samples spaced >= 0.8s, pairwise >= 0.50
    st_a = TrackState()
    assert not st_a.offer_sample(Sample(base, TIER_A_QUALITY, 100.0, b""))
    assert st_a.target_samples == 2
    assert not st_a.offer_sample(Sample(_near(base, 0.9, 1), TIER_A_QUALITY, 100.6, b""))  # < 0.8s
    assert st_a.offer_sample(Sample(_near(base, 0.505, 2), TIER_A_QUALITY, 100.85, b""))

    # Tier B: 3 samples spaced >= 0.8s, pairwise >= 0.52 (0.505 must reset!)
    st_b = TrackState()
    assert not st_b.offer_sample(Sample(base, HOMESERV_TIER_B_QUALITY, 100.0, b""))
    assert st_b.target_samples == 3
    assert not st_b.offer_sample(Sample(_near(base, 0.505, 3), HOMESERV_TIER_B_QUALITY, 101.0, b""))
    assert len(st_b.collected) == 1  # reset because 0.505 < 0.52

    base2 = _vec(11)
    st_b2 = TrackState()
    assert not st_b2.offer_sample(Sample(base2, HOMESERV_TIER_B_QUALITY, 100.0, b""))
    assert not st_b2.offer_sample(Sample(_near(base2, 0.85, 4), HOMESERV_TIER_B_QUALITY, 100.85, b""))
    assert st_b2.offer_sample(Sample(_near(base2, 0.85, 5), HOMESERV_TIER_B_QUALITY, 101.70, b""))

    # Mixed Tier A + Tier B must NOT shortcut at 2 samples
    st_mix = TrackState()
    assert not st_mix.offer_sample(Sample(base2, TIER_A_QUALITY, 100.0, b""))
    assert st_mix.target_samples == 2
    assert not st_mix.offer_sample(Sample(_near(base2, 0.9, 6), HOMESERV_TIER_B_QUALITY, 101.0, b""))
    assert st_mix.target_samples == 3
    assert st_mix.offer_sample(Sample(_near(base2, 0.9, 7), TIER_A_QUALITY, 102.0, b""))


def test_worker_enroll_decision_quality_weighting_and_backwards_compat():
    a = _vec(20)
    other = _vec(21)
    gallery = Gallery([Identity(1, [a])], [], 1)
    # Backwards-compatible positional call without qualities
    assert worker_enroll_decision(gallery, [_near(a, 0.7, 1)] * 3)[:2] == ("attach", 1)

    # One sharp high-IOD sample near `a` (0.85) + two lower-quality slightly off samples:
    # unweighted mean drops below GROWTH_MIN (0.55), while quality-weighted mean stays >= 0.55.
    q_hi = {"score": 0.95, "iod_px": 60.0}
    q_lo = {"score": 0.80, "iod_px": 24.0}
    e_hi = _near(a, 0.90, 31)
    e_lo1 = _near(other, 0.95, 32)
    e_lo2 = _near(other, 0.95, 33)
    unweighted_decision, _, unw_sim = worker_enroll_decision(gallery, [e_hi, e_lo1, e_lo2])
    weighted_decision, _, w_sim = worker_enroll_decision(
        gallery, [e_hi, e_lo1, e_lo2], qualities=[q_hi, q_lo, q_lo]
    )
    assert w_sim > unw_sim
    assert unweighted_decision != weighted_decision or w_sim > unw_sim + 0.1


# ── FacesService tiered flow & dynamic trace copy ────────────────────────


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


def _crop_fields(camera_id: int, track: int, *, quality: dict, ts: float):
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


def _make_service(gallery: Gallery, *, main_redis=None, clock=None):
    from sentinel.faces.service import FacesService

    transient = fakeredis.FakeRedis()
    main = main_redis if main_redis is not None else fakeredis.FakeRedis()
    traces: dict[int, _Trace] = {}
    embedder = _Embedder()
    svc = FacesService(
        embedder=embedder,
        transient=transient,
        main=main,
        load_context=lambda cam: CameraFaceContext(cam, 1, _Gate(True), True, "on"),
        load_gallery=lambda tid: gallery,
        load_version=lambda tid: gallery.version,
        trace_factory=lambda cam: traces.setdefault(cam, _Trace()),
        **({"clock": clock} if clock else {}),
    )
    return svc, embedder, transient, main, traces


def _read_events(main):
    return [
        messages.open_envelope(messages.EVENT_PURPOSE, f)
        for _id, f in main.xrange("sentinel:faces:events")
    ]


def test_service_enrolls_tier_a_in_two_and_tier_b_in_three_with_dynamic_trace():
    svc, emb, _t, main, traces = _make_service(Gallery([], [], 1))
    t0 = time.time()

    # Track 1: Tier A close-up -> enrolls after 2 samples at 0.85s spacing
    base_a = _vec(40)
    emb.next = _near(base_a, 0.96, 1)
    svc.handle_crop(_crop_fields(1, 1, quality=TIER_A_QUALITY, ts=t0))
    assert any("1/2" in line and "0.8 s" in line for line in traces[1].lines)
    assert _read_events(main) == []

    emb.next = _near(base_a, 0.96, 2)
    svc.handle_crop(_crop_fields(1, 1, quality=TIER_A_QUALITY, ts=t0 + 0.85))
    events = _read_events(main)
    assert len(events) == 1 and events[0].type == "enroll_new"
    assert len(events[0].payload["samples"]) == 2

    # Track 2: homeserv Tier B seated -> enrolls after 3 samples at 0.85s spacing
    base_b = _vec(41)
    for i in range(2):
        emb.next = _near(base_b, 0.95, 10 + i)
        svc.handle_crop(_crop_fields(1, 2, quality=HOMESERV_TIER_B_QUALITY, ts=t0 + i * 0.85))
    assert len(_read_events(main)) == 1
    assert any("1/3" in line and "0.8 s" in line for line in traces[1].lines)

    emb.next = _near(base_b, 0.95, 12)
    svc.handle_crop(_crop_fields(1, 2, quality=HOMESERV_TIER_B_QUALITY, ts=t0 + 1.70))
    events = _read_events(main)
    assert len(events) == 2 and len(events[1].payload["samples"]) == 3

    # Track 3: low-quality crop -> trace references 24 px floor (not legacy 40 px)
    emb.next = _vec(42)
    svc.handle_crop(_crop_fields(1, 3, quality={**HOMESERV_TIER_B_QUALITY, "iod_px": 18.0}, ts=t0))
    assert any("24 px" in line for line in traces[1].lines)


# ── persist.py validation, MAX_SAMPLES slice & discard feedback ──────────


async def _consented_setup(session, tenant, camera):
    from sentinel.models.face import FaceSettings, Site

    site = Site(tenant_id=tenant.id, name="Home lab", country="US", region="FL", site_type="residential")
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


def _enroll_envelope(camera_id: int, items: list[tuple[np.ndarray, dict]], key: str, track: int = 5):
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "enroll_key": key,
        "track": track,
        "first_ts": ts,
        "samples": [
            {
                "quality": q,
                "embedding": messages.seal_blob(
                    camera_id, msg_id, ts, f"enroll_new:{i}", emb.astype("<f4").tobytes()
                ),
            }
            for i, (emb, q) in enumerate(items)
        ],
        "thumb": messages.seal_blob(camera_id, msg_id, ts, "enroll_new:thumb", b"\xff\xd8jpeg"),
    }
    return messages.build_envelope(messages.EVENT_PURPOSE, "enroll_new", camera_id, payload, msg_id=msg_id, ts=ts)


@pytest.mark.asyncio
async def test_persist_tier_a_two_sample_accepted_and_tier_b_two_sample_rejected(db_engine, tmp_path):
    from sqlalchemy import select

    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session
    from sentinel.models.face import KnownFace, KnownFaceSample

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)

    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)

        # 1-sample Tier A -> rejected
        b0 = _vec(50)
        out_one = await persister.persist(
            session, await persister.open(_enroll_envelope(camera.id, [(b0, TIER_A_QUALITY)], "k-one"))
        )
        assert out_one.status == "rejected"

        # 2-sample Tier B -> rejected cleanly!
        b1 = _vec(51)
        out_b2 = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(_near(b1, 0.95, 1), HOMESERV_TIER_B_QUALITY), (_near(b1, 0.95, 2), HOMESERV_TIER_B_QUALITY)],
                    "k-b2",
                )
            ),
        )
        assert out_b2.status == "rejected"

        # 2-sample mixed (Tier A + Tier B) -> rejected cleanly!
        b2 = _vec(52)
        out_mix = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(_near(b2, 0.95, 1), TIER_A_QUALITY), (_near(b2, 0.95, 2), HOMESERV_TIER_B_QUALITY)],
                    "k-mix",
                )
            ),
        )
        assert out_mix.status == "rejected"

        # 2-sample all Tier A -> persisted with 2 samples!
        b3 = _vec(53)
        out_a2 = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(_near(b3, 0.95, 1), TIER_A_QUALITY), (_near(b3, 0.95, 2), TIER_A_QUALITY)],
                    "k-a2",
                )
            ),
        )
        await session.commit()
        assert out_a2.status == "persisted" and out_a2.gallery_changed

        # 3-sample Tier B (homeserv) -> persisted with 3 samples!
        b4 = _vec(54)
        out_b3 = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(_near(b4, 0.95, i), HOMESERV_TIER_B_QUALITY) for i in range(3)],
                    "k-b3",
                )
            ),
        )
        await session.commit()
        assert out_b3.status == "persisted" and out_b3.gallery_changed

        # 4-sample bundle uses MAX_SAMPLES_PER_IDENTITY (not hardcoded [:3])
        b5 = _vec(55)
        out_4 = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(_near(b5, 0.95, i), HOMESERV_TIER_B_QUALITY) for i in range(4)],
                    "k-four",
                )
            ),
        )
        await session.commit()
        assert out_4.status == "persisted" and out_4.enrolled_identity_id is not None

        faces = (await session.execute(select(KnownFace))).scalars().all()
        assert len(faces) == 3
        samples_four = (
            await session.execute(
                select(KnownFaceSample).where(KnownFaceSample.known_face_id == out_4.enrolled_identity_id)
            )
        ).scalars().all()
        assert len(samples_four) == 4
        break


@pytest.mark.asyncio
async def test_worker_discard_feedback_clears_stale_provisional_block(db_engine, tmp_path):
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session

    engine, tenant, camera = db_engine
    server = fakeredis.FakeServer()
    sync_main = fakeredis.FakeRedis(server=server)
    async_main = fakeredis.FakeAsyncRedis(server=server)
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True, redis_client=async_main)

    existing_vec = _vec(70)
    ambiguous_vec = _near(existing_vec, 0.45, 71)  # >= UNCERTAIN_FLOOR (0.30) and < GROWTH_MIN (0.55) -> discard

    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        # Seed one enrolled identity in DB
        seed_out = await persister.persist(
            session,
            await persister.open(
                _enroll_envelope(
                    camera.id,
                    [(existing_vec, TIER_A_QUALITY), (_near(existing_vec, 0.99, 72), TIER_A_QUALITY)],
                    "k-seed",
                )
            ),
        )
        await session.commit()
        assert seed_out.status == "persisted"

        # FacesService has a stale empty gallery, so it proposes `ambiguous_vec` on track 9
        svc, emb, _t, _m, _tr = _make_service(Gallery([], [], 0), main_redis=sync_main)
        t0 = time.time()
        emb.next = ambiguous_vec
        svc.handle_crop(_crop_fields(camera.id, 9, quality=TIER_A_QUALITY, ts=t0))
        emb.next = _near(ambiguous_vec, 0.99, 73)
        svc.handle_crop(_crop_fields(camera.id, 9, quality=TIER_A_QUALITY, ts=t0 + 0.9))

        raw_entries = sync_main.xrange("sentinel:faces:events")
        assert len(raw_entries) == 1
        assert svc._tracks[(camera.id, 9)].enrolled is True
        assert len(svc._provisional) == 1

        # Worker processes the event -> discards due to ambiguity against DB gallery -> publishes discard feedback
        _eid, fields = raw_entries[0]
        out = await persister.persist(session, await persister.open(fields))
        await session.commit()
        assert out.status == "skipped" and "discarded" in out.detail

        # Next crop on track 9 should clear the stale provisional block and resume collection!
        emb.next = _vec(75)
        svc.handle_crop(_crop_fields(camera.id, 9, quality=TIER_A_QUALITY, ts=t0 + 2.0))
        assert svc._tracks[(camera.id, 9)].enrolled is False
        assert len(svc._provisional) == 0
        assert len(svc._tracks[(camera.id, 9)].collected) == 1
        break
