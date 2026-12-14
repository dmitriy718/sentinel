"""Live relay: packet whitelisting, identity policy, backpressure, quality."""

from __future__ import annotations

import asyncio
import json

import fakeredis
import fakeredis.aioredis
import pytest

from sentinel.services import live_relay
from sentinel.services.live_identity import present_trace_entries
from sentinel.services.live_relay import (
    QUALITY_STEPS,
    CameraChannel,
    LimitExceeded,
    LiveHub,
    LiveLimits,
    LiveViewer,
    coerce_mode,
    next_quality_step,
    origin_allowed,
    sanitize_packet,
)
from sentinel.utils.transient_redis import live_demand_key, live_meta_channel, live_video_channel

FACE = {
    "t": "f", "seq": 10, "ts": 1.5, "id": 3, "st": "known", "identity_id": 17,
    "provisional": True, "band": "strong", "fb": [0.2, 0.05, 0.3, 0.25], "q": 0.82, "n": "2/3",
    "name": "Upstream Leak", "embedding": [0.1] * 4,
}
PACKETS = [
    {"t": "p", "seq": 10, "ts": 1.5, "w": 1280, "h": 720, "ms": 6.1, "fps": 11.8,
     "objs": [{"id": 3, "c": "person", "p": 0.91, "b": [1, 2, 3, 4], "age": 1.0, "v": [0, 0],
               "name": "Upstream Leak"}],
     "zones": [{"id": 2, "hit": [3]}], "focus": [3], "name": "Upstream Leak"},
    FACE,
    {"t": "f", "seq": 11, "id": 4, "st": "new", "identity_id": 18, "name": "Upstream Leak"},
    {"t": "e", "kind": "enroll", "id": 4, "identity_id": 18, "name": "Upstream Leak",
     "text": "New person enrolled → Upstream Leak"},
    {"t": "e", "kind": "alert", "id": 3, "sev": "critical", "type": "intrusion",
     "text": "ALERT · Intrusion · Back door", "event": "e1", "flood": False, "name": "Upstream Leak"},
    {"t": "s", "faces": "ok", "faces_known": 3, "faces_new": 1, "name": "Upstream Leak"},
    {"t": "x", "name": "Upstream Leak"},
]


def _all_strings(value) -> str:
    return json.dumps(value)


@pytest.mark.parametrize("role,mode", [
    ("viewer", "guard"), ("viewer", "cinematic"), ("viewer", "analyst"),
    ("owner", "guard"), ("owner", "cinematic"), ("admin", "guard"),
])
def test_no_names_or_identity_ids_reach_restricted_sockets(role, mode):
    names = {17: "Visitor 2", 18: "Visitor 6"}
    for packet in PACKETS:
        clean = sanitize_packet(packet, role=role, mode=mode, names=names)
        text = _all_strings(clean)
        assert "Upstream Leak" not in text
        assert "Visitor" not in text
        assert "identity_id" not in text
        assert "embedding" not in text


def test_owner_and_admin_in_analyst_mode_get_resolved_names():
    for role in ("owner", "admin"):
        clean = sanitize_packet(FACE, role=role, mode="analyst", names={17: "Visitor 2"})
        assert clean["label"] == "Visitor 2" and clean["identity_id"] == 17
        assert "name" not in clean  # upstream name is never forwarded
        enroll = sanitize_packet(PACKETS[3], role=role, mode="analyst", names={18: "Visitor 6"})
        assert enroll["text"] == "New person enrolled → Visitor 6 (auto-enrolled · unverified)"
    # Without a resolved name the label falls back to the generic one.
    assert sanitize_packet(FACE, role="owner", mode="analyst", names={})["label"] == "Known"


def test_generic_labels_and_unknown_packets():
    assert sanitize_packet(FACE, role="viewer", mode="guard")["label"] == "Known"
    assert sanitize_packet(PACKETS[2], role="viewer", mode="guard")["label"] == "New"
    assert sanitize_packet({"t": "f", "st": "bogus"}, role="owner", mode="analyst") is None
    assert sanitize_packet({"t": "x"}, role="owner", mode="analyst") is None
    assert sanitize_packet({"t": "e", "kind": "trace"}, role="owner", mode="analyst") is None
    status = sanitize_packet(PACKETS[5], role="viewer", mode="cinematic")
    assert status == {"t": "s", "faces": "ok"}  # Cinematic never shows counts


def test_perception_packets_are_rebuilt_from_the_whitelist():
    clean = sanitize_packet(PACKETS[0], role="viewer", mode="guard")
    assert set(clean) == {"t", "seq", "ts", "w", "h", "ms", "fps", "objs", "zones", "focus"}
    assert set(clean["objs"][0]) == {"id", "c", "p", "b", "age", "v"}
    bad = {"t": "p", "objs": [{"id": "x", "b": [1, 2, 3, 4]}, {"id": 1, "b": [1, 2]}, "junk"]}
    assert sanitize_packet(bad, role="viewer", mode="guard")["objs"] == []


@pytest.mark.asyncio
async def test_trace_entries_hide_names_from_restricted_sessions(monkeypatch):
    async def resolver(_tenant, ids, session=None):
        return {i: f"Visitor {i}" for i in ids}

    monkeypatch.setattr("sentinel.services.live_identity.resolve_identity_names", resolver)

    def entries():
        return [
            {"id": "1-0", "message": "track #3 matched {identity} (strong, 2/3 agree)",
             "stage": "face", "data": {"identity_id": 17, "st": "known", "name": "Leak", "track": 3}},
            {"id": "2-0", "message": "track #4 {identity}", "stage": "face", "data": None},
        ]

    viewer = await present_trace_entries(entries(), tenant_id=1, role="viewer", mode="analyst")
    assert viewer[0]["message"] == "track #3 matched Known (strong, 2/3 agree)"
    assert "identity_id" not in viewer[0]["data"] and "name" not in viewer[0]["data"]
    assert viewer[1]["message"] == "track #4 person"
    guard = await present_trace_entries(entries(), tenant_id=1, role="owner", mode="guard")
    assert "Visitor" not in json.dumps(guard)
    analyst = await present_trace_entries(entries(), tenant_id=1, role="owner", mode="analyst")
    assert analyst[0]["message"] == "track #3 matched Visitor 17 (strong, 2/3 agree)"


def test_modes_and_origins():
    assert coerce_mode("viewer", "analyst") == "guard"
    assert coerce_mode("viewer", "cinematic") == "cinematic"
    assert coerce_mode("admin", "analyst") == "analyst"
    assert coerce_mode("owner", None) == "guard"
    assert origin_allowed("https://box:8443", "box:8443", [])
    assert not origin_allowed("https://evil.example", "box:8443", [])
    assert not origin_allowed(None, "box:8443", [])
    assert not origin_allowed("null", "box:8443", [])
    assert origin_allowed("https://wall.local:8443", "box:8443", ["https://wall.local:8443/"])


def test_quality_ladder_degrades_quality_then_fps_and_recovers():
    assert [step[0] for step in QUALITY_STEPS] == [0, 1, 2, 2, 2]
    assert [step[1] for step in QUALITY_STEPS] == [0, 0, 0, 10, 5]  # 0 = every frame (no cap)
    step, good = 0, 0
    for _ in range(10):
        step, good = next_quality_step(step, offered=30, dropped=10, client_rx_fps=None, sent_fps=10, good_windows=good)
    assert step == len(QUALITY_STEPS) - 1
    step, good = next_quality_step(1, offered=30, dropped=0, client_rx_fps=5, sent_fps=14, good_windows=0)
    assert step == 2  # browser received far fewer than sent
    step, good = 3, 0
    for _ in range(3):
        step, good = next_quality_step(step, offered=30, dropped=0, client_rx_fps=14, sent_fps=14, good_windows=good)
    assert step == 2


class _SlowSocket:
    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.texts: list[str] = []
        self.frames: list[bytes] = []

    async def send_text(self, text):
        await asyncio.sleep(self.delay)
        self.texts.append(text)

    async def send_bytes(self, data):
        await asyncio.sleep(self.delay)
        self.frames.append(data)


def _viewer(socket, *, role="viewer", user_id=1, camera_id=1, mode="guard"):
    return LiveViewer(websocket=socket, user_id=user_id, tenant_id=1, camera_id=camera_id, role=role, mode=mode)


@pytest.mark.asyncio
async def test_backpressure_drops_video_but_never_metadata():
    socket = _SlowSocket(delay=0.01)
    viewer = _viewer(socket)
    sender = asyncio.create_task(viewer.run_sender())
    now = 0.0
    for i in range(30):
        now += 1.0
        viewer.offer_video(b"frame%d" % i, now=now)
        viewer.offer_meta(json.dumps({"t": "p", "seq": i}))
    await asyncio.sleep(0.8)
    viewer.request_close(1000, "done")
    await sender
    assert len(socket.texts) == 30  # every metadata packet delivered
    assert len(socket.frames) < 30 and viewer.dropped_video > 0
    assert socket.frames[-1] == b"frame29"  # the newest frame always wins


@pytest.mark.asyncio
async def test_send_timeout_closes_the_socket(monkeypatch):
    monkeypatch.setattr(live_relay, "SEND_TIMEOUT_S", 0.05)
    viewer = _viewer(_SlowSocket(delay=1.0))
    sender = asyncio.create_task(viewer.run_sender())
    viewer.offer_meta("{}")
    await asyncio.wait_for(sender, 2)
    assert viewer.close_code == live_relay.CLOSE_SEND_TIMEOUT


@pytest.mark.asyncio
async def test_meta_queue_is_capped_drop_oldest():
    viewer = _viewer(_SlowSocket())
    for i in range(100):
        viewer.offer_meta(str(i))
    assert len(viewer.meta) == live_relay.META_QUEUE_PACKETS
    assert viewer.meta[0] == "36" and viewer.dropped_meta == 36


@pytest.mark.asyncio
async def test_fps_cap_skips_frames_for_slow_quality_steps():
    viewer = _viewer(_SlowSocket())
    viewer.step = len(QUALITY_STEPS) - 1  # 5 fps
    for i in range(150):  # 10 s of a 15 fps source
        viewer.offer_video(b"f", now=i / 15)
        viewer.video.clear()
    assert 50 <= viewer.offered <= 53  # average 5 fps plus the small jitter burst


@pytest.mark.asyncio
async def test_slow_viewer_does_not_hold_back_a_fast_viewer(monkeypatch):
    server = fakeredis.FakeServer()
    hub = LiveHub(lambda **_k: fakeredis.aioredis.FakeRedis(server=server))
    slow_socket, fast_socket = _SlowSocket(delay=0.05), _SlowSocket()
    slow, fast = _viewer(slow_socket, user_id=1), _viewer(fast_socket, user_id=2)
    limits = LiveLimits(per_camera=4, per_process=12, per_user=6)
    hub.admit(slow, limits)
    hub.admit(fast, limits)
    senders = [asyncio.create_task(v.run_sender()) for v in (slow, fast)]
    channel = hub.channels[1]
    for i in range(20):
        slow.video_tokens = fast.video_tokens = 3.0
        await channel.dispatch(live_video_channel(1), b"frame%d" % i)
        await asyncio.sleep(0.002)
    await asyncio.sleep(0.1)
    for viewer in (slow, fast):
        viewer.request_close(1000, "done")
    await asyncio.gather(*senders)
    assert len(fast_socket.frames) >= 15
    assert len(slow_socket.frames) < len(fast_socket.frames)
    for viewer in (slow, fast):
        await hub.release(viewer)
    assert not hub.channels


@pytest.mark.asyncio
async def test_hub_caps_per_camera_process_and_user():
    hub = LiveHub(lambda **_k: fakeredis.aioredis.FakeRedis())
    limits = LiveLimits(per_camera=2, per_process=3, per_user=2)
    a = _viewer(_SlowSocket(), user_id=1, camera_id=1)
    b = _viewer(_SlowSocket(), user_id=2, camera_id=1)
    hub.admit(a, limits)
    hub.admit(b, limits)
    with pytest.raises(LimitExceeded, match="camera"):
        hub.admit(_viewer(_SlowSocket(), user_id=3, camera_id=1), limits)
    c = _viewer(_SlowSocket(), user_id=1, camera_id=2)
    hub.admit(c, limits)
    with pytest.raises(LimitExceeded, match="server"):
        hub.admit(_viewer(_SlowSocket(), user_id=4, camera_id=3), limits)
    await hub.release(b)
    with pytest.raises(LimitExceeded, match="too many"):
        hub.admit(_viewer(_SlowSocket(), user_id=1, camera_id=3), limits)
    # A socket that is about to roll over does not count, so its
    # replacement can connect without a gap.
    a.expiring = True
    hub.admit(_viewer(_SlowSocket(), user_id=1, camera_id=1), limits)
    for viewer in list(hub.viewers):
        await hub.release(viewer)


@pytest.mark.asyncio
async def test_channel_relays_meta_per_audience_and_refreshes_demand(monkeypatch):
    async def resolver(_tenant, ids, session=None):
        return {i: "Visitor 2" for i in ids}

    monkeypatch.setattr(live_relay, "resolve_identity_names", resolver)
    server = fakeredis.FakeServer()
    hub = LiveHub(lambda **_k: fakeredis.aioredis.FakeRedis(server=server))
    owner = _viewer(_SlowSocket(), role="owner", user_id=1, mode="analyst")
    viewer = _viewer(_SlowSocket(), role="viewer", user_id=2)
    limits = LiveLimits(4, 12, 6)
    hub.admit(owner, limits)
    hub.admit(viewer, limits)
    sync = fakeredis.FakeRedis(server=server)
    for _ in range(50):
        if sync.exists(live_demand_key(1)) and sync.pubsub_numsub(live_meta_channel(1))[0][1]:
            break
        await asyncio.sleep(0.02)
    assert sync.ttl(live_demand_key(1)) > 0
    await fakeredis.aioredis.FakeRedis(server=server).publish(live_meta_channel(1), json.dumps(FACE))
    for _ in range(50):
        if any('"t":"f"' in m for m in owner.meta) and any('"t":"f"' in m for m in viewer.meta):
            break
        await asyncio.sleep(0.02)
    owner_face = [json.loads(m) for m in owner.meta if '"t":"f"' in m][0]
    viewer_face = [json.loads(m) for m in viewer.meta if '"t":"f"' in m][0]
    assert owner_face["label"] == "Visitor 2"
    assert viewer_face["label"] == "Known" and "identity_id" not in viewer_face
    await hub.release(owner)
    await hub.release(viewer)


@pytest.mark.asyncio
async def test_channel_drops_oversized_and_malformed_upstream_meta():
    hub = LiveHub(lambda **_k: fakeredis.aioredis.FakeRedis())
    viewer = _viewer(_SlowSocket())
    channel = CameraChannel(hub, 1, 1)
    channel.viewers.add(viewer)
    await channel.dispatch(live_meta_channel(1), b"not json")
    await channel.dispatch(live_meta_channel(1), b"[1,2]")
    await channel.dispatch(live_meta_channel(1), json.dumps({"t": "p", "pad": "x" * 20000}).encode())
    assert not viewer.meta
def test_full_quality_passes_every_frame_including_catch_up_bursts():
    """Steps 0-2 never cap: a camera's catch-up burst after a stall must not be cut."""
    viewer = _viewer(_SlowSocket(), user_id=9)
    assert viewer.fps_cap == 0
    t = 0.0
    for i in range(150):
        t += 0.005 if i % 15 < 4 else 0.08  # bursts of near-simultaneous frames
        viewer.offer_video(b"f", now=t)
        viewer.video.clear()
    assert viewer.offered == 150


def test_degraded_cap_absorbs_jitter_but_enforces_average():
    import random

    viewer = _viewer(_SlowSocket(), user_id=10)
    viewer.step = len(QUALITY_STEPS) - 2  # 10 fps
    rng = random.Random(1)
    t = 0.0
    for _ in range(300):  # ~10 s of a jittery 30 fps feed
        t += rng.uniform(0.02, 0.047)
        viewer.offer_video(b"f", now=t)
        viewer.video.clear()
    assert 0.9 * 10 * t <= viewer.offered <= 10 * t + 4
