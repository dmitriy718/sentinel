"""Face identity pipeline: messages, matching bands, faces service, worker persistence."""

from __future__ import annotations

import base64
import json
import time

import cv2
import fakeredis
import numpy as np
import pytest

from sentinel.compliance.gate import AUDIENCE_CONSENTED_POPULATION, AUDIENCE_PUBLIC_FACING
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import messages
from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION, CameraFaceContext
from sentinel.faces.matching import (
    ENROLL_SAMPLE_SPACING_S,
    Gallery,
    Identity,
    ProvisionalMap,
    TrackState,
    Sample,
    band_for,
    l2n,
    worker_enroll_decision,
)

rng = np.random.default_rng(7)


def vec(seed=None):
    r = np.random.default_rng(seed) if seed is not None else rng
    return l2n(r.normal(size=128).astype(np.float32))


def near(base, sim):
    """A unit vector with cosine ``sim`` to ``base``."""
    noise = l2n(rng.normal(size=128).astype(np.float32))
    noise = l2n(noise - np.dot(noise, base) * base)
    return l2n(sim * base + np.sqrt(max(0.0, 1 - sim * sim)) * noise)


# ── messages ─────────────────────────────────────────────────────────────


def test_envelope_roundtrip_and_replay_rejected():
    store = fakeredis.FakeRedis()
    fields = messages.build_envelope(messages.EVENT_PURPOSE, "recognized", 4, {"identity_id": 9})
    env = messages.open_envelope(messages.EVENT_PURPOSE, fields, replay_store=store)
    assert (env.type, env.camera_id, env.payload) == ("recognized", 4, {"identity_id": 9})
    with pytest.raises(messages.MessageRejected, match="replayed"):
        messages.open_envelope(messages.EVENT_PURPOSE, fields, replay_store=store)


@pytest.mark.parametrize("field,value", [("camera_id", "5"), ("type", "enroll_new"), ("payload", '{"identity_id":10}'),
                                         ("ts", "1.000000")])
def test_envelope_tampering_rejected(field, value):
    fields = messages.build_envelope(messages.EVENT_PURPOSE, "recognized", 4, {"identity_id": 9})
    fields[field] = value
    with pytest.raises(messages.MessageRejected):
        messages.open_envelope(messages.EVENT_PURPOSE, fields)


def test_envelope_stale_and_wrong_purpose_rejected():
    fields = messages.build_envelope(messages.EVENT_PURPOSE, "recognized", 4, {}, ts=time.time() - 120)
    with pytest.raises(messages.MessageRejected, match="stale"):
        messages.open_envelope(messages.EVENT_PURPOSE, fields)
    fresh = messages.build_envelope(messages.HEARTBEAT_PURPOSE, "recognized", 4, {})
    with pytest.raises(messages.MessageRejected, match="signature"):
        messages.open_envelope(messages.EVENT_PURPOSE, fresh)


def test_crop_and_blob_aad_binding():
    blob = messages.seal_crop(1, 2, 100.5, "a" * 32, b"pixels")
    assert messages.open_crop(1, 2, 100.5, "a" * 32, blob) == b"pixels"
    with pytest.raises(messages.MessageRejected):
        messages.open_crop(1, 3, 100.5, "a" * 32, blob)  # another track
    sealed = messages.seal_blob(1, "b" * 32, 5.0, "recognized", b"jpeg")
    with pytest.raises(messages.MessageRejected):
        messages.open_blob(1, "b" * 32, 5.0, "enroll_new:thumb", sealed)


# ── matching ─────────────────────────────────────────────────────────────


def test_bands_and_identity_margin():
    a, b = vec(1), vec(2)
    gallery = Gallery([Identity(1, [a]), Identity(2, [b])], [], 1)
    assert gallery.match(near(a, 0.6)).kind == "candidate"
    assert gallery.match(near(a, 0.36)).kind == "uncertain"
    assert gallery.match(near(a, 0.1)).kind == "novel"
    twin = Gallery([Identity(1, [a]), Identity(2, [near(a, 0.98)])], [], 1)
    assert twin.match(a).kind == "uncertain"  # margin < 0.05 between identities
    assert band_for(0.6) == "strong" and band_for(0.45) == "possible" and band_for(0.2) == "weak"


def test_temporal_agreement_two_of_three():
    state = TrackState()
    assert state.record(5) is None
    assert state.record(None) is None
    assert state.record(5) == 5


def test_enrollment_samples_need_spacing_and_consistency():
    state = TrackState()
    base = vec(3)
    t = 100.0
    assert not state.offer_sample(Sample(base, {}, t, b""))
    assert not state.offer_sample(Sample(near(base, 0.9), {}, t + 0.2, b""))  # too soon
    assert not state.offer_sample(Sample(near(base, 0.9), {}, t + ENROLL_SAMPLE_SPACING_S, b""))
    assert not state.offer_sample(Sample(vec(99), {}, t + 2.5, b""))  # inconsistent -> restart
    assert len(state.collected) == 1


def test_provisional_map_cap_and_ttl():
    now = [0.0]
    pm = ProvisionalMap(cap=2, ttl=10, clock=lambda: now[0])
    a = vec(4)
    pm.add("a", a)
    pm.add("b", vec(5))
    pm.add("c", vec(6))
    assert len(pm) == 2 and pm.matches(a) is None  # oldest evicted
    now[0] = 20
    assert len(pm) == 0


def test_worker_dedup_bands():
    a = vec(8)
    gallery = Gallery([Identity(1, [a])], [], 1)
    assert worker_enroll_decision(gallery, [vec(9), vec(10), vec(11)])[0] == "create"
    assert worker_enroll_decision(gallery, [near(a, 0.45)] * 3)[0] == "discard"
    assert worker_enroll_decision(gallery, [near(a, 0.7)] * 3)[:2] == ("attach", 1)
    suppressed = Gallery([], [a], 1)
    assert worker_enroll_decision(suppressed, [near(a, 0.6)] * 3)[0] == "suppressed"


# ── faces service ────────────────────────────────────────────────────────


class _Gate:
    def __init__(self, open_):
        self.open = open_


class _Embedder:
    def __init__(self):
        self.next = None

    def embed(self, aligned):
        assert aligned.shape == (112, 112, 3)
        return self.next


class _Trace:
    def __init__(self):
        self.lines = []

    def emit(self, stage, msg, **data):
        self.lines.append(msg)

    def emit_throttled(self, key, interval, stage, msg, **data):
        self.lines.append(msg)


def _crop_fields(camera_id, track, *, quality=None, ts=None, overlapping=False, box_jump=False):
    ok, jpg = cv2.imencode(".jpg", np.full((112, 112, 3), 128, np.uint8))
    payload = {
        "aligned": base64.b64encode(jpg.tobytes()).decode(),
        "thumb": base64.b64encode(b"\xff\xd8thumb").decode(),
        "quality": quality or {"score": 0.95, "iod_px": 55, "sharpness": 120, "yaw": 3},
        "fb": [0.3, 0.05, 0.4, 0.2], "overlapping": overlapping, "box_jump": box_jump,
    }
    ts = time.time() if ts is None else ts
    msg_id = messages.new_msg_id()
    return {"msg_id": msg_id, "camera_id": str(camera_id), "track": str(track), "ts": f"{ts:.6f}",
            "blob": messages.seal_crop(camera_id, track, ts, msg_id, json.dumps(payload).encode())}


def _service(gallery, *, auto_enroll=True, gate_open=True, clock=None):
    from sentinel.faces.service import FacesService

    transient = fakeredis.FakeRedis()
    main = fakeredis.FakeRedis()
    traces = {}
    embedder = _Embedder()
    svc = FacesService(
        embedder=embedder, transient=transient, main=main,
        load_context=lambda cam: CameraFaceContext(cam, 1, _Gate(gate_open), auto_enroll,
                                                    "on" if auto_enroll else "automatic enrollment is not enabled"),
        load_gallery=lambda tid: gallery, load_version=lambda tid: gallery.version,
        trace_factory=lambda cam: traces.setdefault(cam, _Trace()),
        **({"clock": clock} if clock else {}),
    )
    return svc, embedder, transient, main, traces


def _events(main):
    return [
        messages.open_envelope(messages.EVENT_PURPOSE, f)
        for _id, f in main.xrange("sentinel:faces:events")
    ]


def test_service_recognizes_after_two_agreeing_frames_and_marks_resolved():
    a = vec(20)
    svc, emb, transient, main, traces = _service(Gallery([Identity(7, [a])], [], 1))
    pubsub = transient.pubsub()
    pubsub.subscribe("sentinel:live:3:m")
    pubsub.get_message(timeout=0.1)
    emb.next = near(a, 0.7)
    svc.handle_crop(_crop_fields(3, 11))
    assert _events(main) == []
    svc.handle_crop(_crop_fields(3, 11))
    events = _events(main)
    # A confident match on an identity with few samples also proposes a growth sample.
    assert [e.type for e in events] == ["recognized", "grow_sample"]
    assert events[0].payload["identity_id"] == 7 and "name" not in events[0].payload
    assert transient.get("sentinel:faces:resolved:3:11") == b"7"
    assert any("{identity}" in line for line in traces[3].lines)
    packets = []
    while (m := pubsub.get_message(timeout=0.1)) is not None:
        if m["type"] == "message":
            packets.append(json.loads(m["data"]))
    assert [p["st"] for p in packets] == ["matching", "known"]
    assert all("name" not in p for p in packets)


def test_service_auto_enrolls_new_person_once_with_three_spaced_samples():
    clock = [0.0]
    svc, emb, _t, main, traces = _service(Gallery([], [], 1), clock=lambda: clock[0])
    base = vec(30)
    t0 = time.time()
    tier_b_q = {"score": 0.85, "iod_px": 30, "sharpness": 120, "yaw": 3}
    for i in range(5):
        emb.next = near(base, 0.95)
        svc.handle_crop(_crop_fields(3, 12, ts=t0 + i * 1.1, quality=tier_b_q))
    events = _events(main)
    assert [e.type for e in events] == ["enroll_new"]
    assert len(events[0].payload["samples"]) == 3
    assert events[0].payload["enroll_key"].startswith("3:12:")


def test_service_never_enrolls_when_not_eligible_or_uncertain_or_low_quality():
    a = vec(40)
    svc, emb, _t, main, traces = _service(Gallery([Identity(1, [a])], [], 1), auto_enroll=False)
    t0 = time.time()
    for i in range(4):
        emb.next = vec(41 + i)
        svc.handle_crop(_crop_fields(3, 13, ts=t0 + i * 1.2))
    assert _events(main) == []
    assert any("nothing stored" in line for line in traces[3].lines)

    svc2, emb2, _t2, main2, _ = _service(Gallery([Identity(1, [a])], [], 1))
    for i in range(4):
        emb2.next = near(a, 0.36)  # uncertain band
        svc2.handle_crop(_crop_fields(3, 14, ts=t0 + i * 1.2))
        emb2.next = vec(60 + i)
        svc2.handle_crop(_crop_fields(3, 15, ts=t0 + i * 1.2,
                                      quality={"score": 0.95, "iod_px": 18, "sharpness": 120, "yaw": 3}))
    assert _events(main2) == []


def test_service_drops_stale_tampered_and_gate_closed_crops():
    svc, emb, _t, main, _ = _service(Gallery([], [], 1))
    emb.next = vec(70)
    svc.handle_crop(_crop_fields(3, 1, ts=time.time() - 5))
    bad = _crop_fields(3, 1)
    bad["track"] = "2"
    svc.handle_crop(bad)
    assert svc.metrics["crops_stale"] == 1 and svc.metrics["crops_rejected"] == 1
    closed, emb_c, _tc, main_c, _ = _service(Gallery([], [], 1), gate_open=False)
    emb_c.next = vec(71)
    closed.handle_crop(_crop_fields(3, 1))
    assert closed.metrics["crops_gate_closed"] == 1


def test_service_recreates_group_after_transient_restart_and_acks_crops():
    svc, emb, transient, _main, _ = _service(Gallery([], [], 1))
    svc.ensure_group()
    emb.next = vec(80)
    transient.xadd("sentinel:faces:crops", _crop_fields(3, 1))
    assert svc.poll_once(block_ms=10) == 1
    assert transient.xlen("sentinel:faces:crops") == 0  # XACK + XDEL
    transient.flushall()  # restart: stream and group vanish
    assert svc.poll_once(block_ms=10) == 0
    assert svc.metrics["nogroup_recreated"] == 1
    svc.heartbeat()
    from sentinel.faces.service import read_heartbeat

    beat = read_heartbeat(svc.main.get("sentinel:faces:heartbeat"))
    assert beat["state"] == "ready"
    assert read_heartbeat(b'{"type":"heartbeat"}') is None


# ── worker persistence (DB) ──────────────────────────────────────────────


async def _consented_setup(session, tenant, camera, *, auto_enroll=True, audience=AUDIENCE_CONSENTED_POPULATION):
    from sentinel.models.face import FaceSettings, Site

    site = Site(tenant_id=tenant.id, name="Home lab", country="US", region="FL", site_type="residential")
    session.add(site)
    await session.flush()
    session.add(FaceSettings(
        tenant_id=tenant.id, onboarding_state="active", acknowledged_policy_hash=current_policy_hash(),
        auto_enroll_consented=auto_enroll, auto_enroll_attestation_version=AUTO_ENROLL_ATTESTATION_VERSION,
    ))
    cam = await session.get(type(camera), camera.id)
    cam.site_id, cam.audience = site.id, audience
    await session.commit()


def _enroll_fields(camera_id, embeddings, key="k1"):
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "enroll_key": key, "track": 5, "first_ts": ts,
        "samples": [{"quality": {"yaw": 2.0},
                     "embedding": messages.seal_blob(camera_id, msg_id, ts, f"enroll_new:{i}",
                                                     e.astype("<f4").tobytes())}
                    for i, e in enumerate(embeddings)],
        "thumb": messages.seal_blob(camera_id, msg_id, ts, "enroll_new:thumb", b"\xff\xd8jpeg"),
    }
    return messages.build_envelope(messages.EVENT_PURPOSE, "enroll_new", camera_id, payload, msg_id=msg_id, ts=ts)


@pytest.mark.asyncio
async def test_persist_enroll_creates_provisional_identity_and_is_idempotent(db_engine, tmp_path):
    from sqlalchemy import select

    from sentinel.faces.gallery import load_gallery
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session
    from sentinel.models.face import KnownFace, KnownFaceSample

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
    base = vec(90)
    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        fields = _enroll_fields(camera.id, [near(base, 0.95) for _ in range(3)])
        out = await persister.persist(session, await persister.open(fields))
        await session.commit()
        assert out.status == "persisted" and out.gallery_changed
        face = (await session.execute(select(KnownFace))).scalar_one()
        assert face.provisional and face.name == "Visitor 1" and face.label == "visitor"
        assert face.source == "auto_consented" and face.expires_at is not None
        samples = (await session.execute(select(KnownFaceSample))).scalars().all()
        assert len(samples) == 3 and all(s.encrypted_embedding for s in samples)
        assert not any(base.astype("<f4").tobytes()[:16] in s.encrypted_embedding for s in samples)
        gallery = await load_gallery(session, tenant.id)
        assert face.id in gallery.identities and len(gallery.identities[face.id].samples) == 3
        assert list(tmp_path.rglob("*.jpg.enc"))
        again = await persister.persist(session, await persister.open(_enroll_fields(camera.id, [base] * 3)))
        assert again.status == "skipped"  # same enroll_key
        break


@pytest.mark.asyncio
async def test_persist_rejects_enroll_when_eligibility_changed(db_engine, tmp_path):
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera, audience=AUDIENCE_PUBLIC_FACING)
        out = await persister.persist(session, await persister.open(_enroll_fields(camera.id, [vec(1)] * 3)))
        assert out.status == "rejected"
        break


@pytest.mark.asyncio
async def test_persist_daily_cap_pauses_auto_enrollment(db_engine, tmp_path):
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.models.base import get_session
    from sentinel.models.face import FaceSettings

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        settings = await session.get(FaceSettings, tenant.id)
        settings.auto_enroll_daily_cap = 1
        await session.commit()
        first = await persister.persist(session, await persister.open(_enroll_fields(camera.id, [vec(2)] * 3, "a")))
        await session.commit()
        second = await persister.persist(session, await persister.open(_enroll_fields(camera.id, [vec(3)] * 3, "b")))
        await session.commit()
        assert first.status == "persisted" and second.status == "rejected"
        assert (await session.get(FaceSettings, tenant.id)).auto_enroll_paused_until is not None
        break


@pytest.mark.asyncio
async def test_persist_recognized_logs_once_per_ten_minutes_and_retention_expires_provisional(db_engine, tmp_path):
    from datetime import timedelta

    from sqlalchemy import func, select

    from sentinel.faces.persist import FaceEventPersister, apply_face_retention, utcnow
    from sentinel.models.base import get_session
    from sentinel.models.face import FaceRecognitionLog, KnownFace

    engine, tenant, camera = db_engine
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        await persister.persist(session, await persister.open(_enroll_fields(camera.id, [vec(4)] * 3)))
        await session.commit()
        face = (await session.execute(select(KnownFace))).scalar_one()
        for _ in range(2):
            msg_id, ts = messages.new_msg_id(), time.time()
            fields = messages.build_envelope(messages.EVENT_PURPOSE, "recognized", camera.id, {
                "identity_id": face.id, "similarity": 0.7, "band": "strong",
                "thumb": messages.seal_blob(camera.id, msg_id, ts, "recognized", b"\xff\xd8x"),
            }, msg_id=msg_id, ts=ts)
            await persister.persist(session, await persister.open(fields))
            await session.commit()
        logs = (await session.execute(select(func.count(FaceRecognitionLog.id)))).scalar_one()
        assert logs == 1  # enrollment sighting, then deduplicated within 10 min
        await session.refresh(face)
        assert face.sighting_count == 1  # repeated recognitions within 10 min are one sighting
        removed = await apply_face_retention(session, str(tmp_path), now=utcnow() + timedelta(days=8))
        await session.commit()
        assert removed["identities"] == 1
        assert (await session.execute(select(func.count(KnownFace.id)))).scalar_one() == 0
        assert not list(tmp_path.rglob("*.jpg.enc"))
        break


@pytest.mark.asyncio
async def test_worker_loop_acks_and_deletes_events(db_engine, tmp_path):
    from sentinel.faces.persist import FaceEventPersister
    from sentinel.faces.worker_loop import GROUP, handle_face_event
    from sentinel.models.base import get_session

    engine, tenant, camera = db_engine
    r = fakeredis.FakeAsyncRedis()
    async for session in get_session(engine):
        await _consented_setup(session, tenant, camera)
        break
    persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True, redis_client=r)
    await r.xgroup_create("sentinel:faces:events", GROUP, id="0", mkstream=True)
    fields = _enroll_fields(camera.id, [vec(5)] * 3)
    entry = await r.xadd("sentinel:faces:events", fields)
    await r.xreadgroup(GROUP, "c", {"sentinel:faces:events": ">"}, count=1)
    assert await handle_face_event(persister, engine, r, entry, fields) == "persisted"
    assert await r.xlen("sentinel:faces:events") == 0
    entry2 = await r.xadd("sentinel:faces:events", fields)  # replay of the same signed event
    await r.xreadgroup(GROUP, "c", {"sentinel:faces:events": ">"}, count=1)
    assert await handle_face_event(persister, engine, r, entry2, fields) == "rejected"
    assert await r.get("sentinel:faces:gallery_version:%d" % tenant.id) is not None
