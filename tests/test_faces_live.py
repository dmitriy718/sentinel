"""Live face stage: compliance gate per camera, GPU detection, quality, and trace output."""

from __future__ import annotations

import types

import fakeredis
import numpy as np
import pytest

from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    AUDIENCE_RESIDENTIAL_PRIVATE,
    CameraGateInput,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces.engine import Face
from sentinel.faces.live import FACE_STATUS_KEY, LiveFaceStage, PersonBox, head_region
from sentinel.inference.trace import InferenceTrace, read_trace


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _gate(open_: bool):
    base = dict(
        face_recognition_enabled=True,
        faces_enabled=True,
        onboarding_state="active",
        acknowledged_policy_hash=current_policy_hash(),
        current_policy_hash=current_policy_hash(),
        country="US",
        region="NY",
        city=None,
        site_type="retail",
        audience=AUDIENCE_CONSENTED_POPULATION if open_ else AUDIENCE_RESIDENTIAL_PRIVATE,
    )
    decision = evaluate_camera_gate(CameraGateInput(**base))
    assert decision.open is open_, decision
    return decision


def _frontal_face(score=0.95, scale=1.0):
    # Landmarks in crop pixels: right eye, left eye, nose, right mouth, left mouth.
    lm = np.array([[40, 50], [80, 50], [60, 72], [45, 92], [75, 92]], dtype=np.float32) * scale
    return Face(box=(25 * scale, 25 * scale, 70 * scale, 90 * scale), landmarks=lm, score=score)


class _Detector:
    def __init__(self, faces):
        self.faces = faces
        self.calls = 0

    def detect(self, image):
        self.calls += 1
        return list(self.faces)


def _trace():
    r = fakeredis.FakeRedis()
    return r, InferenceTrace(r, 9)


def _frame():
    rng = np.random.default_rng(0)
    return rng.integers(0, 255, size=(480, 640, 3), dtype=np.uint8)


PERSON = PersonBox(track_id=3, x1=200, y1=40, x2=360, y2=460, confidence=0.9)


def test_head_region_is_upper_part_of_person_and_clipped():
    x1, y1, x2, y2 = head_region(PERSON, 640, 480)
    assert x1 < PERSON.x1 and x2 > PERSON.x2  # padded sideways
    assert y1 <= PERSON.y1 and y2 < PERSON.y2  # upper part only
    assert head_region(PersonBox(None, 0, 0, 4, 4, 0.5), 640, 480) is None


def test_closed_gate_produces_no_detection_and_explains_why():
    r, trace = _trace()
    detector = _Detector([_frontal_face()])
    stage = LiveFaceStage(detector=detector, clock=_Clock(), pad_policy="disabled")
    stage.set_gate(9, _gate(False), trace)
    stage.process(9, trace, _frame(), [PERSON])
    assert detector.calls == 0
    msgs = [e["message"] for e in read_trace(r, 9, after=None)]
    assert len(msgs) == 1 and "residential-private" in msgs[0] and "next step" in msgs[0]


def test_open_gate_detects_on_gpu_and_reports_quality_rate_limited():
    r, trace = _trace()
    clock = _Clock()
    detector = _Detector([_frontal_face(score=0.95, scale=1.0)])
    stage = LiveFaceStage(detector=detector, live_fps=2.0, clock=clock, pad_policy="disabled")
    stage.set_gate(9, _gate(True), trace)
    frame = _frame()
    stage.process(9, trace, frame, [PERSON])
    clock.now += 0.1
    stage.process(9, trace, frame, [PERSON])  # within 500 ms -> skipped
    assert detector.calls == 1
    clock.now += 0.5
    stage.process(9, trace, frame, [PERSON])
    assert detector.calls == 2
    entries = read_trace(r, 9, after=None)
    assert "compliance gate open" in entries[0]["message"]
    face_line = entries[1]
    assert face_line["stage"] == "face"
    assert "track #3: face 0.95" in face_line["message"]
    assert "ms GPU" in face_line["message"]
    assert face_line["data"]["iod_px"] == pytest.approx(40, abs=1)
    assert "%" not in face_line["message"]  # never a percentage for an uncalibrated score
    assert "embedding" not in str(face_line["data"])


def test_small_face_fails_live_gate_with_reason():
    r, trace = _trace()
    stage = LiveFaceStage(
        detector=_Detector([_frontal_face(score=0.95, scale=0.4)]),
        clock=_Clock(),
        pad_policy="disabled",
    )
    stage.set_gate(9, _gate(True), trace)
    stage.process(9, trace, _frame(), [PERSON])
    line = read_trace(r, 9, after=None)[-1]["message"]
    assert "fails the live quality gate" in line and "iod" in line


def test_no_face_is_reported_once_per_track_window():
    r, trace = _trace()
    clock = _Clock()
    stage = LiveFaceStage(detector=_Detector([]), clock=clock, pad_policy="disabled")
    stage.set_gate(9, _gate(True), trace)
    for _ in range(4):
        stage.process(9, trace, _frame(), [PERSON])
        clock.now += 0.6
    msgs = [e["message"] for e in read_trace(r, 9, after=None) if "no face visible" in e["message"]]
    assert len(msgs) == 1


def test_unavailable_stage_never_runs_and_publishes_reason():
    r, trace = _trace()
    stage = LiveFaceStage(unavailable_reason="CUDAExecutionProvider is not available", clock=_Clock())
    stage.set_gate(9, _gate(True), trace)
    stage.process(9, trace, _frame(), [PERSON])
    msg = read_trace(r, 9, after=None)[-1]["message"]
    assert "not running on this device" in msg and "CUDAExecutionProvider" in msg
    stage.publish_status(r)
    import json

    status = json.loads(r.get(FACE_STATUS_KEY))
    assert status["available"] is False and status["open_cameras"] == [9]


def test_from_models_dir_without_models_reports_reason(tmp_path):
    stage = LiveFaceStage.from_models_dir(str(tmp_path), live_fps=2, max_people=4)
    assert not stage.available and stage.unavailable_reason


# ── gate loader (DB) ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_load_camera_gates_defaults_closed_until_onboarding(db_engine):
    from sentinel.faces.gates import load_camera_gates
    from sentinel.models.base import get_session
    from sentinel.models.face import FaceSettings, Site

    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        decisions = await load_camera_gates(session, faces_enabled=True)
        assert decisions[camera.id].open is False
        assert decisions[camera.id].reason_code == "onboarding_not_started"

        site = Site(tenant_id=tenant.id, name="Store", country="US", region="NY", site_type="retail")
        session.add(site)
        session.add(
            FaceSettings(
                tenant_id=tenant.id,
                onboarding_state="active",
                acknowledged_policy_hash=current_policy_hash(),
            )
        )
        await session.flush()
        cam = await session.get(type(camera), camera.id)
        cam.site_id = site.id
        cam.audience = AUDIENCE_CONSENTED_POPULATION
        await session.commit()

        decisions = await load_camera_gates(session, faces_enabled=True)
        assert decisions[camera.id].open is True
        killed = await load_camera_gates(session, faces_enabled=False)
        assert killed[camera.id].reason_code == "kill_switch"
        break


@pytest.mark.asyncio
async def test_load_camera_gates_ignores_another_tenants_site(db_engine):
    from sentinel.faces.gates import load_camera_gates
    from sentinel.models.base import get_session
    from sentinel.models.face import FaceSettings, Site
    from sentinel.models.tenant import Tenant

    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        other = Tenant(name="Other", slug="other")
        session.add(other)
        await session.flush()
        foreign = Site(tenant_id=other.id, name="Theirs", country="US", region="NY", site_type="retail")
        session.add(foreign)
        session.add(FaceSettings(tenant_id=tenant.id, onboarding_state="active",
                                 acknowledged_policy_hash=current_policy_hash()))
        await session.flush()
        cam = await session.get(type(camera), camera.id)
        cam.site_id = foreign.id
        cam.audience = AUDIENCE_CONSENTED_POPULATION
        await session.commit()
        decisions = await load_camera_gates(session, faces_enabled=True)
        assert decisions[camera.id].open is False
        assert decisions[camera.id].reason_code == "jurisdiction_incomplete"
        break


# ── pipeline integration ─────────────────────────────────────────────────


class _Box:
    def __init__(self, cls_id, conf, xyxy):
        self.cls = [cls_id]
        self.conf = [conf]
        self.xyxy = [types.SimpleNamespace(tolist=lambda xyxy=xyxy: list(xyxy))]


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
        camera_id=9, tenant_id=1, source_uri="rtsp://x", source_type="rtsp",
        config=config, save_clips=False, detect_all=False,
    )
    yield p
    p.recorder.shutdown(wait=True)


def test_pipeline_passes_current_person_tracks_to_face_stage(pipeline):
    detector = _Detector([_frontal_face()])
    stage = LiveFaceStage(detector=detector, clock=_Clock(), pad_policy="disabled")
    stage.set_gate(9, _gate(True), pipeline.trace)
    pipeline.face_stage = stage
    result = types.SimpleNamespace(
        boxes=[_Box(0, 0.9, (200, 40, 360, 460)), _Box(56, 0.8, (10, 10, 60, 60))],
        names={0: "person", 56: "chair"},
    )
    pipeline.process_result(_frame(), result, infer_ms=5.0)
    assert detector.calls == 1
    text = "\n".join(e["message"] for e in read_trace(pipeline.redis_client, 9, after=None))
    assert "track #" in text and "face 0.95" in text


@pytest.mark.asyncio
async def test_trace_api_reports_face_stage_only_for_open_cameras(authed_client, monkeypatch):
    import json

    from sentinel.api import inference_trace

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        inference_trace.redis_lib.Redis, "from_url",
        staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server)),
    )
    r = fakeredis.FakeRedis(server=server)
    r.set(FACE_STATUS_KEY, json.dumps({"available": True, "open_cameras": [1]}))
    body = (await authed_client.get("/api/inference/trace/1")).json()
    face = next(m for m in body["models"] if m["stage"] == "face")
    assert face == {"stage": "face", "name": "face detection", "available": True}
    r.set(FACE_STATUS_KEY, json.dumps({"available": True, "open_cameras": []}))
    body = (await authed_client.get("/api/inference/trace/1")).json()
    assert next(m for m in body["models"] if m["stage"] == "face")["available"] is False


def test_face_models_dir_defaults_under_models_dir(tmp_path):
    from sentinel.config import load_config
    from sentinel.faces.model_manifest import face_models_dir

    config = load_config()
    config.storage.models_dir = str(tmp_path)
    assert face_models_dir(config) == tmp_path / "face"


def test_close_up_person_cut_off_by_frame_bottom_keeps_their_face():
    from sentinel.faces.live import pick_face_for_person

    # Live case from the Brio: person box is head+shoulders, cut at the frame bottom (720).
    person = PersonBox(track_id=1, x1=520, y1=300, x2=860, y2=720, confidence=0.9)
    region = head_region(person, 1280, 720)
    rx1, ry1, _, _ = region
    face = Face(box=(600 - rx1, 455 - ry1, 172, 227), landmarks=np.zeros((5, 2), np.float32), score=0.86)
    best, why = pick_face_for_person([face], person, region, 720)
    assert best is face, why
    # The same box geometry not touching the frame bottom (a full person): face too low to be theirs.
    tall = PersonBox(track_id=2, x1=520, y1=300, x2=860, y2=700, confidence=0.9)
    assert pick_face_for_person([face], tall, region, 1400)[0] is None
