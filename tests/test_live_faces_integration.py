"""Faces ↔ AI Vision live view integration: names, sightings, faces status, enrollment chip."""

from __future__ import annotations

import json

import fakeredis
import pytest

from sentinel.services.live_relay import sanitize_packet

FACE = {"t": "f", "seq": 4, "ts": 1.0, "id": 3, "st": "known", "band": "strong", "fb": [0.3, 0.05, 0.4, 0.2],
        "q": 0.9, "n": "2/3", "provisional": True, "identity_id": 12, "name": "leak"}


def test_seen_today_only_for_owner_in_analyst_mode():
    names, seen = {12: "Dima"}, {12: 4}
    owner = sanitize_packet(FACE, role="owner", mode="analyst", names=names, seen=seen)
    admin = sanitize_packet(FACE, role="admin", mode="analyst", names=names, seen=seen)
    guard = sanitize_packet(FACE, role="owner", mode="guard", names=names, seen=seen)
    viewer = sanitize_packet(FACE, role="viewer", mode="analyst", names=names, seen=seen)
    assert owner["label"] == "Dima" and owner["seen_today"] == 4
    assert admin["label"] == "Dima" and "seen_today" not in admin
    for restricted in (guard, viewer):
        assert restricted["label"] == "Known" and "identity_id" not in restricted and "seen_today" not in restricted
    assert all("name" not in p for p in (owner, admin, guard, viewer))


@pytest.mark.asyncio
async def test_faces_state_ok_stale_or_not_applicable(monkeypatch):
    from sentinel.faces import messages
    from sentinel.faces.live import FACE_STATUS_KEY
    from sentinel.faces.service import HEARTBEAT_KEY
    from sentinel.services import live_relay

    server = fakeredis.FakeServer()
    monkeypatch.setattr(live_relay, "_main_redis_async", lambda: fakeredis.FakeAsyncRedis(server=server))
    sync = fakeredis.FakeRedis(server=server)
    assert await live_relay.faces_state_for(1) is None  # no face status at all
    sync.set(FACE_STATUS_KEY, json.dumps({"available": True, "open_cameras": [1]}))
    assert await live_relay.faces_state_for(1) == "stale"  # gate open but no faces service heartbeat
    assert await live_relay.faces_state_for(2) is None  # gate closed for this camera
    sync.set(HEARTBEAT_KEY, json.dumps(messages.build_envelope(
        messages.HEARTBEAT_PURPOSE, "heartbeat", 0, {"state": "ready"})))
    assert await live_relay.faces_state_for(1) == "ok"


def test_enrollment_chip_published_without_name(monkeypatch):
    from sentinel.faces import worker_loop
    from sentinel.faces.persist import PersistOutcome

    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server)
    monkeypatch.setattr("sentinel.utils.transient_redis.get_transient_redis",
                        lambda **_k: fakeredis.FakeRedis(server=server))
    pubsub = client.pubsub()
    pubsub.subscribe("sentinel:live:5:m")
    pubsub.get_message(timeout=0.1)
    worker_loop._announce_enrollment(5, PersistOutcome("persisted", enrolled_identity_id=9, track_id=2))
    msg = pubsub.get_message(timeout=0.5)
    packet = json.loads(msg["data"])
    assert packet["kind"] == "enroll" and packet["identity_id"] == 9 and "name" not in packet
    viewer = sanitize_packet(packet, role="viewer", mode="guard", names={9: "Dima"})
    assert "Dima" not in json.dumps(viewer) and "identity_id" not in viewer
