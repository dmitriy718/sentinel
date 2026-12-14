"""Capture readers, live encoding gates, and perception packets (inference side)."""

from __future__ import annotations

import json
import threading
import time
import types

import fakeredis
import numpy as np
import pytest

from sentinel.inference.live import (
    FRAME_HEADER_SIZE,
    MAX_PACKET_BYTES,
    CaptureReader,
    EncodeBudget,
    LiveDemand,
    LiveOutput,
    LiveSettings,
    TrackKinematics,
    TrackView,
    TransientPublisher,
    build_alert_event,
    build_perception_packet,
    encode_packet,
    pack_frame,
    unpack_frame,
)
from sentinel.utils.transient_redis import (
    legacy_frame_demand_key,
    legacy_frame_key,
    live_demand_key,
    live_meta_channel,
    live_video_channel,
)


class _Clock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class _Demand:
    def __init__(self, levels=frozenset(), legacy=False):
        self._levels = frozenset(levels)
        self._legacy = legacy

    def levels(self, _camera_id):
        return self._levels

    def watched(self, camera_id):
        return bool(self.levels(camera_id))

    def legacy_fast(self, _camera_id):
        return self._legacy


class _Publisher:
    def __init__(self):
        self.frames: list[tuple[int, dict, bytes | None]] = []
        self.meta: list[tuple[int, bytes]] = []

    def available(self):
        return True

    def publish_frame(self, camera_id, variants, legacy_jpeg):
        self.frames.append((camera_id, dict(variants), legacy_jpeg))
        return True

    def publish_meta(self, camera_id, payload):
        self.meta.append((camera_id, payload))
        return True


def _frame(value: int = 0, shape=(720, 1280, 3)):
    return np.full(shape, value % 255, dtype=np.uint8)


def _reader(**kwargs):
    defaults = dict(
        open_capture=lambda *_a: None,
        encode=lambda image, quality: b"JPEG%d" % quality,
        resize=lambda image, _side: image,
    )
    defaults.update(kwargs)
    return CaptureReader(7, "rtsp://cam", "rtsp", **defaults)


# ── frame header ──────────────────────────────────────────────────────────


def test_frame_header_is_16_bytes_and_round_trips():
    data = pack_frame(1234, 1797240000.125, b"\xff\xd8jpeg")
    assert FRAME_HEADER_SIZE == 16
    assert len(data) == 16 + 6
    assert unpack_frame(data) == (1234, 1797240000.125, b"\xff\xd8jpeg")
    with pytest.raises(ValueError):
        unpack_frame(b"short")


# ── latest-frame slot ─────────────────────────────────────────────────────


def test_reader_keeps_only_the_latest_frame_and_counts_drops():
    reader = _reader()
    for value in range(5):
        reader._store(_frame(value))
    newest = reader.take_new(0)
    assert newest is not None and newest.seq == 5
    assert int(newest.frame[0, 0, 0]) == 4
    # Frames 1-4 were overwritten before anyone consumed them.
    assert reader.reader_drops == 4
    # Nothing newer: the inference loop never receives the same frame twice.
    assert reader.take_new(newest.seq) is None
    reader._store(_frame(9))
    assert reader.take_new(newest.seq).seq == 6
    assert reader.reader_drops == 4


def test_reader_thread_reconnects_with_backoff_and_reads_continuously():
    opened = []

    class _Capture:
        def __init__(self, frames):
            self.frames = frames
            self.released = False

        def isOpened(self):
            return self.frames is not None

        def read(self):
            if not self.frames:
                return False, None
            time.sleep(0.002)
            return True, self.frames.pop(0)

        def release(self):
            self.released = True

    def open_capture(_uri, _type):
        opened.append(time.monotonic())
        if len(opened) == 1:
            return _Capture(None)  # first open fails
        if len(opened) == 2:
            return _Capture([_frame(i) for i in range(3)])  # then the stream drops
        return _Capture([_frame(i) for i in range(1000)])

    reader = _reader(open_capture=open_capture, initial_backoff_s=0.01, max_backoff_s=0.05)
    reader.start()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline and (reader.latest() is None or reader.latest().seq < 20):
        time.sleep(0.01)
    reader.stop()
    reader.join(timeout=2)
    assert not reader.is_alive()
    assert len(opened) >= 3
    assert reader.latest().seq >= 20
    assert reader.connected is False  # released on stop


def test_paused_reader_releases_the_camera():
    released = threading.Event()

    class _Capture:
        def isOpened(self):
            return True

        def read(self):
            time.sleep(0.002)
            return True, _frame(1)

        def release(self):
            released.set()

    reader = _reader(open_capture=lambda *_a: _Capture())
    reader.start()
    time.sleep(0.05)
    reader.pause()
    assert released.wait(2)
    reader.stop()
    reader.join(timeout=2)


# ── demand-gated encoding ─────────────────────────────────────────────────


def test_no_live_encoding_without_viewers_only_the_idle_still():
    clock = _Clock()
    encoded = []
    publisher = _Publisher()
    reader = _reader(
        demand=_Demand(),
        publisher=publisher,
        clock=clock,
        encode=lambda image, q: encoded.append(q) or b"J",
    )
    for _ in range(20):  # 20 frames within 0.8 s
        reader._store(_frame(1))
        clock.now += 0.04
    # No live variants were produced; only one idle still per second.
    assert all(not variants for _cam, variants, _legacy in publisher.frames)
    assert len(encoded) == 1
    assert sum(1 for *_x, legacy in publisher.frames if legacy) == 1


def test_viewer_demand_encodes_at_source_rate_and_refreshes_the_still_at_5fps():
    clock = _Clock()
    publisher = _Publisher()
    reader = _reader(
        demand=_Demand({0}),
        publisher=publisher,
        clock=clock,
        settings=LiveSettings(max_fps=15),
        budget=EncodeBudget(60, clock=clock),
    )
    for _ in range(30):  # 2 s of 15 fps
        reader._store(_frame(2))
        clock.now += 1 / 15
    live = [variants for _c, variants, _l in publisher.frames if variants]
    assert 28 <= len(live) <= 30
    seq, _ts, jpeg = unpack_frame(live[0][0])
    assert seq == 1 and jpeg == b"JPEG72"
    stills = [legacy for *_x, legacy in publisher.frames if legacy]
    assert 9 <= len(stills) <= 11  # 5 fps over 2 s


def test_quality_variants_follow_demand_levels():
    clock = _Clock()
    publisher = _Publisher()
    reader = _reader(demand=_Demand({1, 2}), publisher=publisher, clock=clock)
    reader._store(_frame(3))
    _cam, variants, _legacy = publisher.frames[0]
    assert set(variants) == {1, 2}
    assert unpack_frame(variants[1])[2] == b"JPEG55"
    assert unpack_frame(variants[2])[2] == b"JPEG40"


def test_global_encode_budget_degrades_fps_evenly():
    clock = _Clock()
    budget = EncodeBudget(60, clock=clock)
    assert budget.interval(1, 1, 15) == pytest.approx(1 / 15)
    for camera_id in range(2, 9):  # 8 cameras watched
        budget.interval(camera_id, 1, 15)
    assert budget.interval(1, 1, 15) == pytest.approx(8 / 60)
    assert budget.active_variants() == 8
    budget.release(8)
    assert budget.interval(1, 1, 15) == pytest.approx(7 / 60)
    clock.now += 5  # cameras that stop asking fall out of the budget
    assert budget.interval(1, 1, 15) == pytest.approx(1 / 15)


def test_live_demand_polls_keys_on_transient_and_fails_closed():
    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server)
    demand = LiveDemand(lambda: fakeredis.FakeRedis(server=server))
    demand.register(4)
    demand.register(5)
    client.set(live_demand_key(4), b"1", ex=5)
    client.set(live_demand_key(5, 2), b"1", ex=5)
    client.set(legacy_frame_demand_key(5), b"1", ex=5)
    demand.poll_once()
    assert demand.levels(4) == {0}
    assert demand.levels(5) == {2}
    assert demand.watched(4) and not demand.legacy_fast(4)
    assert demand.legacy_fast(5)
    client.delete(live_demand_key(4))
    demand.poll_once()
    assert not demand.watched(4)

    broken = LiveDemand(lambda: (_ for _ in ()).throw(ConnectionError("down")))
    broken.register(4)
    with pytest.raises(ConnectionError):
        broken.poll_once()


def test_transient_publisher_writes_frames_meta_and_backs_off_on_failure():
    server = fakeredis.FakeServer()
    client = fakeredis.FakeRedis(server=server)
    pubsub = client.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(live_video_channel(3), live_meta_channel(3))
    publisher = TransientPublisher(lambda: fakeredis.FakeRedis(server=server))
    assert publisher.publish_frame(3, {0: pack_frame(1, 2.0, b"J")}, b"STILL")
    assert publisher.publish_meta(3, b'{"t":"p"}')
    assert client.get(legacy_frame_key(3)) == b"STILL"
    assert 0 < client.ttl(legacy_frame_key(3)) <= 5
    messages = [pubsub.get_message(timeout=0.2) for _ in range(4)]
    data = [m["data"] for m in messages if m]
    assert pack_frame(1, 2.0, b"J") in data and b'{"t":"p"}' in data

    clock = _Clock()

    def factory():
        raise ConnectionError("transient down")

    failing = TransientPublisher(factory, clock=clock, backoff_s=2.0)
    assert not failing.publish_meta(3, b"x")
    assert failing.errors == 1 and not failing.available()
    assert not failing.publish_meta(3, b"x")
    assert failing.errors == 1  # skipped during backoff
    clock.now += 2.1
    assert failing.available()


# ── perception packets ────────────────────────────────────────────────────


def test_velocity_is_ema_smoothed_capped_and_reset_after_gaps():
    kin = TrackKinematics()
    assert kin.update(1, 100, 100, 50, 10.0) == (0.0, 0.0)
    vx, _ = kin.update(1, 110, 100, 50, 10.1)
    assert 0 < vx < 100
    # A huge jump is capped at half a box width over the 300 ms window.
    vx, vy = kin.update(1, 5000, 100, 50, 10.2)
    assert (vx**2 + vy**2) ** 0.5 <= 0.5 * 50 / 0.3 + 1e-6
    # A long gap resets the estimate instead of producing a bogus velocity.
    assert kin.update(1, 120, 100, 50, 20.0) == (0.0, 0.0)
    kin.prune([])
    assert kin.update(1, 120, 100, 50, 20.1) == (0.0, 0.0)


def test_perception_packet_schema_zone_hits_and_focus():
    zones = [
        {"id": 2, "zone_type": "restricted", "polygon": [[0, 0], [0.5, 0], [0.5, 1], [0, 1]]},
        {"id": 3, "zone_type": "entry_line", "polygon": [[0, 0], [1, 0], [1, 1]]},
    ]
    tracks = [
        TrackView(3, "person", 0.913, (100.4, 50, 300, 700), 14.24, (12.34, -1.0)),
        TrackView(4, "car", 0.6, (900, 100, 1200, 400), 2.0),
    ]
    packet = build_perception_packet(
        seq=1234, ts=1797240000.1234, width=1280, height=720, infer_ms=6.14,
        ai_fps=11.83, tracks=tracks, zones=zones,
    )
    assert packet["t"] == "p" and packet["seq"] == 1234 and packet["ts"] == 1797240000.123
    assert packet["w"] == 1280 and packet["h"] == 720 and packet["ms"] == 6.1 and packet["fps"] == 11.8
    first = packet["objs"][0]
    assert first == {"id": 3, "c": "person", "p": 0.91, "b": [100, 50, 300, 700], "age": 14.2, "v": [12.3, -1.0]}
    assert packet["zones"] == [{"id": 2, "hit": [3]}]
    assert packet["focus"] == [3]
    json.loads(encode_packet(packet))


def test_perception_packet_never_exceeds_4kb():
    tracks = [
        TrackView(i, "person", 0.5 + i / 1000, (i, i, i + 100, i + 200), 1000.0, (999.9, 999.9))
        for i in range(200)
    ]
    packet = build_perception_packet(
        seq=1, ts=1.0, width=1920, height=1080, infer_ms=5.0, ai_fps=10, tracks=tracks,
    )
    assert len(encode_packet(packet)) <= MAX_PACKET_BYTES
    assert 20 <= len(packet["objs"]) < 200
    # Highest scores are kept when trimming.
    assert packet["objs"][0]["p"] == pytest.approx(0.70, abs=0.01)


def test_alert_event_carries_no_identity():
    event = build_alert_event(
        seq=5, ts=2.0, track_id=3, alert_type="intrusion", severity="critical",
        zone_name="Back door", event_id="abc", flood=False,
    )
    assert event["text"] == "ALERT · Intrusion · Back door"
    assert set(event) == {"t", "kind", "seq", "ts", "id", "sev", "type", "text", "event", "flood"}


# ── pipeline integration ──────────────────────────────────────────────────


class _Box:
    def __init__(self, cls_id, conf, xyxy):
        self.cls = [cls_id]
        self.conf = [conf]
        self.xyxy = [types.SimpleNamespace(tolist=lambda xyxy=xyxy: list(xyxy))]


class _Boxes(list):
    pass


def _result(boxes):
    return types.SimpleNamespace(boxes=_Boxes(boxes), names={0: "person"})


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    from sentinel.config import load_config
    from sentinel.inference import pipeline as pipeline_mod

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        pipeline_mod.redis.Redis, "from_url",
        staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server)),
    )
    config = load_config()
    config.storage.clips_dir = str(tmp_path / "clips")
    config.storage.logs_dir = str(tmp_path / "logs")
    config.storage.models_dir = str(tmp_path / "models")
    p = pipeline_mod.DetectionPipeline(
        camera_id=3, tenant_id=1, source_uri="rtsp://x", source_type="rtsp",
        config=config, save_clips=False, detect_all=True,
        zones=[{"id": 9, "name": "Lobby", "zone_type": "restricted",
                "polygon": [[0, 0], [1, 0], [1, 1], [0, 1]], "is_enabled": True}],
    )
    yield p
    p.recorder.shutdown(wait=True)


def test_pipeline_publishes_perception_and_alert_packets_when_watched(pipeline):
    publisher = _Publisher()
    pipeline.live = LiveOutput(publisher, _Demand({0}))
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    person = _Box(0, 0.91, (100, 100, 300, 460))
    pipeline.process_result(frame, _result([person]), infer_ms=8.0, seq=41, capture_ts=1000.5)
    packets = [json.loads(payload) for _cam, payload in publisher.meta]
    perception = [p for p in packets if p["t"] == "p"]
    alerts = [p for p in packets if p["t"] == "e"]
    assert perception[0]["seq"] == 41 and perception[0]["ts"] == 1000.5
    assert perception[0]["objs"][0]["c"] == "person"
    track_id = perception[0]["objs"][0]["id"]
    assert perception[0]["zones"] == [{"id": 9, "hit": [track_id]}]
    assert alerts and alerts[0]["id"] == track_id and alerts[0]["seq"] == 41
    assert "Lobby" in alerts[0]["text"]
    assert all(len(payload) <= MAX_PACKET_BYTES for _c, payload in publisher.meta)


def test_pipeline_skips_perception_when_nobody_watches(pipeline):
    publisher = _Publisher()
    pipeline.live = LiveOutput(publisher, _Demand())
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    pipeline.process_result(frame, _result([]), infer_ms=8.0, seq=1, capture_ts=1.0)
    assert publisher.meta == []


def test_alert_trace_line_links_to_the_track(pipeline):
    from sentinel.inference.trace import read_trace

    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    pipeline.process_result(frame, _result([_Box(0, 0.9, (100, 100, 300, 460))]))
    alerts = [e for e in read_trace(pipeline.redis_client, 3, after=None) if e["stage"] == "alert"]
    assert alerts and isinstance(alerts[0]["data"]["track"], int)
