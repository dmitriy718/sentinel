"""Rank 28 replay-based optical tamper forensics & production pipeline tests."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
import torch.nn.functional as F

from sentinel.alert_worker import AlertEvent
from sentinel.capabilities import capability_manifest
from sentinel.config import SentinelConfig, TamperConfig
from sentinel.inference.gpu import STATUS_KEY, publish_status, read_status
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.inference.tamper_cuda import TamperForensicsStage


class _FakeRedis:
    """In-memory Redis stub supporting streams (xadd) and keys (set/get)."""

    def __init__(self) -> None:
        self.streams: dict[str, list[dict[str, str]]] = {}
        self.kv: dict[str, bytes] = {}

    def xadd(self, name: str, fields: dict[str, str], *_args, **_kwargs) -> str:
        bucket = self.streams.setdefault(name, [])
        bucket.append(dict(fields))
        return f"{len(bucket)}-0"

    def set(self, key: str, value: str | bytes, **_kwargs) -> bool:
        self.kv[key] = value.encode("utf-8") if isinstance(value, str) else bytes(value)
        return True

    def get(self, key: str) -> bytes | None:
        return self.kv.get(key)

    def lpush(self, *_args, **_kwargs) -> int:
        return 1

    def ltrim(self, *_args, **_kwargs) -> bool:
        return True

    def expire(self, *_args, **_kwargs) -> bool:
        return True

    def close(self) -> None:
        return None


def _textured_bgr(
    h: int = 128,
    w: int = 128,
    *,
    phase_x: float = 0.0,
    phase_y: float = 0.0,
    scale: float = 1.0,
    offset: float = 0.0,
) -> np.ndarray:
    """Generate a deterministic sharp scene with global illumination gradient + architectural edges."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Smooth illumination gradient (preserves entropy under heavy blur)
    grad = 45.0 + 130.0 * (xx / max(1, w - 1)) * 0.65 + 130.0 * (yy / max(1, h - 1)) * 0.35
    # Sharp high-frequency scene edges (pillars, windows, texture) so dusk scaling stays sharp
    edges = np.where((((xx + phase_x) // 8) + ((yy + phase_y) // 8)) % 2 == 0, 32.0, -32.0)
    fine = 20.0 * np.sin((xx + phase_x) * 0.9) * np.cos((yy + phase_y) * 0.9)
    luma = (grad + edges + fine) * scale + offset
    luma = np.clip(luma, 0.0, 255.0).astype(np.uint8)
    return np.stack([luma, luma, luma], axis=-1).copy()


def _redirected_scene_bgr(h: int = 128, w: int = 128) -> np.ndarray:
    """Generate a sharply different textured scene (low SSIM vs baseline, high Laplacian)."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    # Inverted illumination slope + different structural layout so 64x64 SSIM collapses
    grad = 225.0 - 150.0 * (xx / max(1, w - 1)) * 0.65 - 150.0 * (yy / max(1, h - 1)) * 0.35
    blocks = np.where(((xx // 20) % 2) == 0, 45.0, -45.0)
    fine = 25.0 * np.sin(xx * 1.1 + yy * 0.8)
    luma = np.clip(grad + blocks + fine, 0.0, 255.0).astype(np.uint8)
    luma[: h // 2, :] = 255 - luma[: h // 2, :]
    return np.stack([luma, luma, luma], axis=-1).copy()


def _heavily_blurred_bgr(frame_bgr: np.ndarray) -> np.ndarray:
    """Apply multi-pass box blur (Gaussian approximation) directly to the scene to simulate spray/defocus."""
    t = torch.from_numpy(frame_bgr[..., 0].astype(np.float32)).unsqueeze(0).unsqueeze(0)
    for _ in range(3):
        t = F.pad(t, (7, 7, 7, 7), mode="replicate")
        t = F.avg_pool2d(t, kernel_size=15, stride=1)
    u8 = np.clip(t.squeeze().numpy(), 0.0, 255.0).astype(np.uint8)
    return np.stack([u8, u8, u8], axis=-1).copy()


def _make_pipeline(
    tmp_path: Path,
    *,
    camera_id: int = 7,
    tamper_overrides: dict | None = None,
    clock_ref: list[float] | None = None,
) -> tuple[DetectionPipeline, _FakeRedis, TamperForensicsStage]:
    cfg = SentinelConfig(
        storage={
            "clips_dir": str(tmp_path / "clips"),
            "logs_dir": str(tmp_path / "logs"),
            "models_dir": str(tmp_path / "models"),
        },
        tamper={"device": "cpu", **(tamper_overrides or {})},
    )
    clock = (lambda: clock_ref[0]) if clock_ref is not None else None
    stage = (
        TamperForensicsStage.from_config(cfg, clock=clock)
        if clock is not None
        else TamperForensicsStage.from_config(cfg)
    )
    pipeline = DetectionPipeline(
        camera_id=camera_id,
        tenant_id=1,
        source_uri=f"rtsp://127.0.0.1/cam{camera_id}",
        source_type="rtsp",
        config=cfg,
        save_clips=False,
        tamper_stage=stage,
    )
    fake_redis = _FakeRedis()
    pipeline.redis_client = fake_redis
    pipeline.trace._redis = fake_redis
    return pipeline, fake_redis, stage


def _emitted_alerts(fake_redis: _FakeRedis) -> list[dict]:
    entries = fake_redis.streams.get("sentinel:alerts", [])
    return [json.loads(item["payload"]) for item in entries]


def _empty_yolo_result() -> SimpleNamespace:
    return SimpleNamespace(boxes=[], names={0: "person"})


def test_replay_blackout_emits_confirmed_camera_tamper_alert(tmp_path: Path):
    """a. Sustained blackout (>= hold_s) emits a validated camera_tamper alert to sentinel:alerts."""
    pipeline, fake_redis, stage = _make_pipeline(
        tmp_path, camera_id=11, tamper_overrides={"hold_s": 2.0, "check_hz": 2.0}
    )
    try:
        base = _textured_bgr()
        blackout = np.zeros((128, 128, 3), dtype=np.uint8)

        # Healthy baseline frame
        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=100.0)
        assert _emitted_alerts(fake_redis) == []

        # Sustained blackout frames over >= 2.0s
        for idx, ts in enumerate((101.0, 102.0, 103.1, 104.2), start=2):
            pipeline.process_result(blackout, _empty_yolo_result(), seq=idx, capture_ts=ts)

        alerts = _emitted_alerts(fake_redis)
        assert len(alerts) == 1, f"Expected exactly 1 coalesced blackout alert, got {len(alerts)}"
        payload = alerts[0]
        event = AlertEvent.model_validate(payload)
        assert event.alert_type == "camera_tamper"
        assert event.severity == "high"
        assert event.camera_id == 11
        assert event.metadata is not None
        assert event.metadata["tamper_kind"] == "blackout"
        assert event.metadata["entropy"] < 1.6
        assert event.metadata["device_used"] == "cpu"
        assert event.metadata["latency_ms"] >= 0.0
        assert stage.status()["confirmed_events_total"] == 1
    finally:
        pipeline.shutdown()


def test_replay_lens_occlusion_emits_confirmed_camera_tamper_alert(tmp_path: Path):
    """b. Sustained uniform lens occlusion (non-black cover >= hold_s) emits occlusion alert."""
    pipeline, fake_redis, _stage = _make_pipeline(
        tmp_path, camera_id=12, tamper_overrides={"hold_s": 2.0, "check_hz": 2.0}
    )
    try:
        base = _textured_bgr()
        # Uniform gray lens cap / hand cover (mean=128, zero edges, zero entropy)
        covered = np.full((128, 128, 3), 128, dtype=np.uint8)

        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=200.0)
        for idx, ts in enumerate((201.0, 202.0, 203.2), start=2):
            pipeline.process_result(covered, _empty_yolo_result(), seq=idx, capture_ts=ts)

        alerts = _emitted_alerts(fake_redis)
        assert len(alerts) == 1
        event = AlertEvent.model_validate(alerts[0])
        assert event.alert_type == "camera_tamper"
        assert event.severity == "high"
        assert event.metadata is not None
        assert event.metadata["tamper_kind"] == "occlusion"
        assert event.metadata["laplacian_var"] < 18.0
        assert event.metadata["entropy"] < 1.6
    finally:
        pipeline.shutdown()


def test_replay_spray_blur_emits_confirmed_camera_tamper_alert(tmp_path: Path):
    """c. Heavy spray/Gaussian blur (low Laplacian even with high entropy) emits spray_blur alert."""
    pipeline, fake_redis, _stage = _make_pipeline(
        tmp_path, camera_id=13, tamper_overrides={"hold_s": 2.0, "check_hz": 2.0}
    )
    try:
        base = _textured_bgr()
        blurred = _heavily_blurred_bgr(base)

        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=300.0)
        for idx, ts in enumerate((301.0, 302.0, 303.2), start=2):
            pipeline.process_result(blurred, _empty_yolo_result(), seq=idx, capture_ts=ts)

        alerts = _emitted_alerts(fake_redis)
        assert len(alerts) == 1
        event = AlertEvent.model_validate(alerts[0])
        assert event.alert_type == "camera_tamper"
        assert event.severity == "high"
        assert event.metadata is not None
        assert event.metadata["tamper_kind"] == "spray_blur"
        assert event.metadata["laplacian_var"] < 18.0
        assert event.metadata["entropy"] >= 1.6
    finally:
        pipeline.shutdown()


def test_replay_camera_redirect_emits_confirmed_camera_tamper_alert(tmp_path: Path):
    """d. Sharp scene switch with low SSIM vs baseline sustained >= hold_s emits redirect alert."""
    pipeline, fake_redis, _stage = _make_pipeline(
        tmp_path, camera_id=14, tamper_overrides={"hold_s": 2.0, "check_hz": 2.0}
    )
    try:
        base = _textured_bgr()
        redirected = _redirected_scene_bgr()

        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=400.0)
        for idx, ts in enumerate((401.0, 402.0, 403.2), start=2):
            pipeline.process_result(redirected, _empty_yolo_result(), seq=idx, capture_ts=ts)

        alerts = _emitted_alerts(fake_redis)
        assert len(alerts) == 1
        event = AlertEvent.model_validate(alerts[0])
        assert event.alert_type == "camera_tamper"
        assert event.severity == "high"
        assert event.metadata is not None
        assert event.metadata["tamper_kind"] == "redirect"
        assert event.metadata["ssim"] < 0.35
    finally:
        pipeline.shutdown()


def test_replay_transient_glitch_suppressed_by_hysteresis(tmp_path: Path):
    """e. Transient blackout shorter than hold_s produces ZERO tamper alerts."""
    pipeline, fake_redis, stage = _make_pipeline(
        tmp_path, camera_id=15, tamper_overrides={"hold_s": 2.0, "check_hz": 5.0}
    )
    try:
        base = _textured_bgr()
        black = np.zeros((128, 128, 3), dtype=np.uint8)

        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=500.0)
        # 1.2s transient glitch (< 2.0s hold_s)
        pipeline.process_result(black, _empty_yolo_result(), seq=2, capture_ts=500.5)
        pipeline.process_result(black, _empty_yolo_result(), seq=3, capture_ts=501.2)
        pipeline.process_result(black, _empty_yolo_result(), seq=4, capture_ts=501.7)
        # Recovers cleanly before hold_s elapses
        pipeline.process_result(base, _empty_yolo_result(), seq=5, capture_ts=502.2)
        pipeline.process_result(base, _empty_yolo_result(), seq=6, capture_ts=503.0)

        assert _emitted_alerts(fake_redis) == []
        assert stage.status()["confirmed_events_total"] == 0
    finally:
        pipeline.shutdown()


def test_replay_gradual_day_to_night_ramp_zero_false_alarms(tmp_path: Path):
    """f. Gradual day->night luminance ramp adapts 64x64 EMA reference with ZERO false alarms."""
    pipeline, fake_redis, stage = _make_pipeline(
        tmp_path, camera_id=16, tamper_overrides={"hold_s": 2.0, "check_hz": 1.0}
    )
    try:
        # 90-second dusk transition ramping brightness smoothly from 100% down to 28%
        scales = np.linspace(1.0, 0.28, 90)
        for idx, scale in enumerate(scales, start=1):
            frame = _textured_bgr(scale=float(scale))
            pipeline.process_result(frame, _empty_yolo_result(), seq=idx, capture_ts=1000.0 + idx)

        assert _emitted_alerts(fake_redis) == []
        st = stage.status()
        assert st["confirmed_events_total"] == 0
        assert st["frames_analyzed"] == 90
        assert st["cameras_monitored"] == 1
    finally:
        pipeline.shutdown()


def test_replay_ptz_slew_reset_reference_zero_false_redirect(tmp_path: Path):
    """g. Calling reset_reference(camera_id) on PTZ slew establishes a new baseline with ZERO alarms."""
    pipeline, fake_redis, stage = _make_pipeline(
        tmp_path, camera_id=17, tamper_overrides={"hold_s": 2.0, "check_hz": 2.0}
    )
    try:
        scene_a = _textured_bgr()
        scene_b = _redirected_scene_bgr()

        pipeline.process_result(scene_a, _empty_yolo_result(), seq=1, capture_ts=600.0)
        pipeline.process_result(scene_a, _empty_yolo_result(), seq=2, capture_ts=601.0)

        # PTZ slew / IR switch hook resets baseline cleanly
        stage.reset_reference(17)

        # Immediately stream the completely different scene for 5 seconds -> ZERO false redirect
        for idx, ts in enumerate((601.1, 602.2, 603.3, 604.4, 605.5), start=3):
            pipeline.process_result(scene_b, _empty_yolo_result(), seq=idx, capture_ts=ts)

        assert _emitted_alerts(fake_redis) == []
        assert stage.status()["confirmed_events_total"] == 0
    finally:
        pipeline.shutdown()


def test_cadence_throttle_skips_30fps_intermediate_frames_and_bounds_latency():
    """h. check_hz=1.0 skips intermediate 30 FPS frames (skipped_cadence=True) cleanly."""
    stage = TamperForensicsStage(check_hz=1.0, hold_s=2.0, device="cpu")
    frame = _textured_bgr()

    analyzed = 0
    skipped = 0
    # Replay 3.0 seconds at 30 FPS (91 frames: t=0.000 .. 3.000)
    for i in range(91):
        ts = i / 30.0
        res = stage.analyze(21, frame, ts=ts)
        if res.skipped_cadence:
            skipped += 1
            assert res.emit_alert is False
            assert res.reason == "cadence_throttled"
        else:
            analyzed += 1
            assert res.device_used == "cpu"
            assert res.latency_ms < 200.0

    # At 1.0 Hz over [0.0, 3.0], exactly 4 full evaluations (t=0, 1, 2, 3) and 87 skipped!
    assert analyzed == 4
    assert skipped == 87
    st = stage.status()
    assert st["check_hz"] == 1.0
    assert st["frames_analyzed"] == 4
    assert st["frames_skipped_cadence"] == 87
    assert st["avg_latency_ms"] >= 0.0


def test_device_policy_and_cuda_fallback_when_unavailable(monkeypatch: pytest.MonkeyPatch):
    """Explicit device='cuda' falls back cleanly to CPU with exact device_used telemetry."""
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    stage_cuda = TamperForensicsStage(device="cuda", check_hz=1.0)
    res = stage_cuda.analyze(31, _textured_bgr(), ts=10.0)
    assert res.device_used == "cpu"
    assert res.reason == "cuda_unavailable_cpu_fallback"
    assert stage_cuda.status()["device_policy"] == "cuda"
    assert stage_cuda.status()["last_device_used"] == "cpu"

    stage_cpu = TamperForensicsStage(device="cpu", check_hz=1.0)
    res_cpu = stage_cpu.analyze(32, _textured_bgr(), ts=10.0)
    assert res_cpu.device_used == "cpu"
    assert stage_cpu.status()["device_policy"] == "cpu"


def test_config_capabilities_and_production_runtime_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """i. TamperConfig, legacy env, capability probe, runtime factory, reconnect reset & status publishing."""
    from scripts.run_all_pipelines import (
        CameraDefinition,
        CameraRuntime,
        SharedInferenceRuntime,
        build_tamper_stage,
    )

    # 1. Config defaults + legacy env overrides
    monkeypatch.setenv("SENTINEL_TAMPER_CHECK_HZ", "2.5")
    monkeypatch.setenv("SENTINEL_TAMPER_HOLD_S", "3.0")
    monkeypatch.setenv("SENTINEL_TAMPER_DEVICE", "cpu")
    cfg = SentinelConfig(
        storage={
            "clips_dir": str(tmp_path / "clips"),
            "logs_dir": str(tmp_path / "logs"),
            "models_dir": str(tmp_path / "models"),
        }
    )
    assert isinstance(cfg.tamper, TamperConfig)
    assert cfg.tamper.enabled is True
    assert cfg.tamper.check_hz == 2.5
    assert cfg.tamper.hold_s == 3.0
    assert cfg.tamper.device == "cpu"

    # 2. Capability manifest reflects tamper.enabled and device="cuda" truthfully
    caps_on = {c["key"]: c for c in capability_manifest(cfg)["capabilities"]}
    assert caps_on["optical_tamper"]["available"] is True
    assert caps_on["optical_tamper"]["ready"] is True
    assert caps_on["optical_tamper"]["reason"] is None

    cfg_off = SentinelConfig(tamper={"enabled": False})
    caps_off = {c["key"]: c for c in capability_manifest(cfg_off)["capabilities"]}
    assert caps_off["optical_tamper"]["ready"] is False
    assert "tamper.enabled=false" in str(caps_off["optical_tamper"]["reason"])
    assert build_tamper_stage(cfg_off) is None

    # 3. build_tamper_stage + reconnect reset + sentinel:inference:status publishing
    stage = build_tamper_stage(cfg)
    assert stage is not None
    fake_redis = _FakeRedis()

    pipeline = DetectionPipeline(
        camera_id=99,
        tenant_id=1,
        source_uri="rtsp://127.0.0.1/cam99",
        source_type="rtsp",
        config=cfg,
        save_clips=False,
        tamper_stage=stage,
    )
    pipeline.redis_client = fake_redis
    pipeline.trace._redis = fake_redis

    try:
        base = _textured_bgr()
        blackout = np.zeros((128, 128, 3), dtype=np.uint8)
        pipeline.process_result(base, _empty_yolo_result(), seq=1, capture_ts=10.0)
        pipeline.process_result(blackout, _empty_yolo_result(), seq=2, capture_ts=11.0)
        pipeline.process_result(blackout, _empty_yolo_result(), seq=3, capture_ts=14.2)

        alerts = _emitted_alerts(fake_redis)
        assert len(alerts) == 1
        assert alerts[0]["alert_type"] == "camera_tamper"
        assert alerts[0]["severity"] == "high"
        assert alerts[0]["metadata"]["tamper_kind"] == "blackout"

        # Publish status snapshot into sentinel:inference:status
        publish_status(fake_redis, "running", tamper=stage.status())
        published = read_status(fake_redis.get(STATUS_KEY))
        assert published is not None
        assert "tamper" in published
        t_stat = published["tamper"]
        assert t_stat["enabled"] is True
        assert t_stat["device_policy"] == "cpu"
        assert t_stat["last_device_used"] == "cpu"
        assert t_stat["check_hz"] == 2.5
        assert t_stat["cameras_monitored"] == 1
        assert t_stat["confirmed_events_total"] == 1
        assert t_stat["avg_latency_ms"] >= 0.0

        # Verify SharedInferenceRuntime._sync_tamper_reconnects resets reference on disconnect
        fake_reader = SimpleNamespace(connected=True)
        runtime_stub = SimpleNamespace(
            tamper_stage=stage,
            cameras={
                99: CameraRuntime(
                    definition=CameraDefinition(
                        camera_id=99,
                        tenant_id=1,
                        source_uri="rtsp://127.0.0.1/cam99",
                        source_type="rtsp",
                        zones=[],
                        profile_config={},
                    ),
                    pipeline=pipeline,
                    reader=fake_reader,  # type: ignore[arg-type]
                )
            },
        )
        SharedInferenceRuntime._sync_tamper_reconnects(runtime_stub)  # type: ignore[arg-type]
        assert runtime_stub.cameras[99].was_connected is True
        assert stage.status()["cameras_monitored"] == 1

        # Simulate camera disconnect -> reference cleared so reconnect builds fresh baseline
        fake_reader.connected = False
        SharedInferenceRuntime._sync_tamper_reconnects(runtime_stub)  # type: ignore[arg-type]
        assert runtime_stub.cameras[99].was_connected is False
        assert stage.status()["cameras_monitored"] == 0
    finally:
        pipeline.shutdown()
