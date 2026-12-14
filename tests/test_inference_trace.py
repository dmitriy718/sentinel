"""Live inference trace: writer, pipeline integration, and the tenant-scoped API."""

from __future__ import annotations

import types

import fakeredis
import numpy as np
import pytest

from sentinel.inference import trace as trace_mod
from sentinel.inference.trace import InferenceTrace, read_trace, trace_key


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _writer(clock=None):
    r = fakeredis.FakeRedis()
    return r, InferenceTrace(r, 7, clock=clock or _Clock())


def test_emit_writes_capped_stream_with_ttl():
    r, t = _writer()
    t.emit("system", "camera attached", zones=2)
    entries = read_trace(r, 7, after=None)
    assert [e["message"] for e in entries] == ["camera attached"]
    assert entries[0]["stage"] == "system" and entries[0]["data"] == {"zones": 2}
    assert 0 < r.ttl(trace_key(7)) <= trace_mod.TRACE_TTL_SECONDS


def test_emit_rejects_unknown_stage():
    _r, t = _writer()
    with pytest.raises(ValueError):
        t.emit("thoughts", "made up")


def test_emit_never_raises_when_redis_fails():
    class _Broken:
        def xadd(self, *a, **k):
            raise ConnectionError("down")

    InferenceTrace(_Broken(), 1).emit("detect", "still fine")


def test_detection_summary_is_rate_limited_until_scene_changes():
    clock = _Clock()
    r, t = _writer(clock)
    kw = dict(model="yolov8s", device="cuda:0 RTX", infer_ms=7.84, threshold=0.5)
    t.detections([("person", 0.91), ("person", 0.84), ("chair", 0.55)], **kw)
    clock.now = 0.1
    t.detections([("person", 0.9), ("person", 0.8), ("chair", 0.5)], **kw)  # same scene, too soon
    clock.now = 0.2
    t.detections([("person", 0.9)], **kw)  # scene changed -> immediate
    clock.now = 0.3
    t.detections([], **kw)  # empty scene -> changed -> immediate
    clock.now = 1.0
    t.detections([], **kw)  # idle, within idle interval -> skipped
    msgs = [e["message"] for e in read_trace(r, 7, after=None)]
    assert msgs == [
        "yolov8s: 2 person (0.91, 0.84); 1 chair (0.55) · 7.8 ms GPU",
        "yolov8s: 1 person (0.90) · 7.8 ms GPU",
        "yolov8s: nothing above confidence 0.50 · 7.8 ms GPU",
    ]


def test_emit_throttled_per_key():
    clock = _Clock()
    r, t = _writer(clock)
    t.emit_throttled("a", 10, "rule", "one")
    t.emit_throttled("a", 10, "rule", "two")
    t.emit_throttled("b", 10, "rule", "three")
    clock.now = 11
    t.emit_throttled("a", 10, "rule", "four")
    assert [e["message"] for e in read_trace(r, 7, after=None)] == ["one", "three", "four"]


def test_read_trace_after_cursor_returns_only_newer_entries():
    r, t = _writer()
    for i in range(5):
        t.emit("detect", f"m{i}")
    first = read_trace(r, 7, after=None, limit=2)
    assert [e["message"] for e in first] == ["m3", "m4"]  # newest N, oldest first
    all_entries = read_trace(r, 7, after=None)
    newer = read_trace(r, 7, after=all_entries[1]["id"])
    assert [e["message"] for e in newer] == ["m2", "m3", "m4"]


# ── pipeline integration ──────────────────────────────────────────────────


class _Box:
    def __init__(self, cls_id, conf, xyxy):
        self.cls = [cls_id]
        self.conf = [conf]
        self.xyxy = [types.SimpleNamespace(tolist=lambda xyxy=xyxy: list(xyxy))]


class _Boxes(list):
    pass


def _result(boxes):
    return types.SimpleNamespace(boxes=_Boxes(boxes), names={0: "person", 56: "chair"})


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    from sentinel.config import load_config
    from sentinel.inference import pipeline as pipeline_mod

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        pipeline_mod.redis.Redis, "from_url", staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server))
    )
    config = load_config()
    config.storage.clips_dir = str(tmp_path / "clips")
    config.storage.logs_dir = str(tmp_path / "logs")
    config.storage.models_dir = str(tmp_path / "models")
    p = pipeline_mod.DetectionPipeline(
        camera_id=3, tenant_id=1, source_uri="rtsp://x", source_type="rtsp",
        config=config, save_clips=False, detect_all=True,
    )
    yield p
    p.recorder.shutdown(wait=True)


def test_pipeline_traces_detections_tracks_and_alerts(pipeline):
    frame = np.zeros((480, 640, 3), dtype=np.uint8)
    person = _Box(0, 0.91, (100, 100, 300, 460))
    pipeline.process_result(frame, _result([person]), infer_ms=8.2, device="cuda:0 RTX 5060")
    entries = read_trace(pipeline.redis_client, 3, after=None)
    stages = [e["stage"] for e in entries]
    text = "\n".join(e["message"] for e in entries)
    assert stages[0] == "detect"
    assert "1 person (0.91) · 8.2 ms GPU" in text
    assert "track #" in text and "person appeared" in text
    assert "ALERT detection" in text and "clip saving off" in text

    # Same person again: the duplicate alert is suppressed and that decision is traced.
    pipeline.process_result(frame, _result([person]), infer_ms=8.0)
    text = "\n".join(e["message"] for e in read_trace(pipeline.redis_client, 3, after=None))
    assert "suppressed" in text


def test_pipeline_trace_never_contains_pixels(pipeline):
    frame = np.full((480, 640, 3), 200, dtype=np.uint8)
    pipeline.process_result(frame, _result([_Box(0, 0.8, (10, 10, 200, 400))]))
    raw = pipeline.redis_client.xrange(trace_key(3))
    for _id, fields in raw:
        assert set(fields) <= {b"ts", b"stage", b"msg", b"data"}
        assert sum(len(v) for v in fields.values()) < 3000


# ── API ──────────────────────────────────────────────────────────────────


@pytest.fixture
def trace_redis(monkeypatch):
    from sentinel.api import inference_trace

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        inference_trace.redis_lib.Redis, "from_url",
        staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server)),
    )
    return fakeredis.FakeRedis(server=server)


@pytest.mark.asyncio
async def test_trace_api_returns_entries_and_cursor(authed_client, trace_redis):
    t = InferenceTrace(trace_redis, 1)
    t.emit("system", "camera attached")
    t.emit("detect", "yolov8s: 1 person (0.91)")
    res = await authed_client.get("/api/inference/trace/1")
    assert res.status_code == 200
    body = res.json()
    assert [e["message"] for e in body["entries"]] == ["camera attached", "yolov8s: 1 person (0.91)"]
    assert body["cursor"] == body["entries"][-1]["id"]
    assert {m["stage"]: m["available"] for m in body["models"]} == {
        "detect": True, "face": False, "pattern": False,
    }
    t.emit("alert", "ALERT intrusion")
    res = await authed_client.get("/api/inference/trace/1", params={"after": body["cursor"]})
    assert [e["message"] for e in res.json()["entries"]] == ["ALERT intrusion"]


@pytest.mark.asyncio
async def test_trace_api_hides_other_tenants_cameras(authed_client, trace_redis):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from sentinel.models.camera import Camera
    from sentinel.models.tenant import Tenant

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        other = Tenant(name="Other", slug="other")
        session.add(other)
        await session.flush()
        cam = Camera(tenant_id=other.id, name="Theirs", source_type="usb", source_uri="/dev/video9")
        session.add(cam)
        await session.commit()
        other_cam_id = cam.id
        break
    InferenceTrace(trace_redis, other_cam_id).emit("detect", "secret")
    res = await authed_client.get(f"/api/inference/trace/{other_cam_id}")
    assert res.status_code == 404
    assert "secret" not in res.text


@pytest.mark.asyncio
async def test_trace_api_requires_auth_and_valid_cursor(authed_client, trace_redis):
    res = await authed_client.get("/api/inference/trace/1", params={"after": "1;DROP"})
    assert res.status_code == 422
    authed_client.headers.pop("Authorization")
    authed_client.cookies.clear()
    res = await authed_client.get("/api/inference/trace/1")
    assert res.status_code == 401
