"""Rank 31 tests: MultiModalFusionEngine, HIL replay fixtures, thermal calibration,
per-sensor health, AcousticArrayStage persistence, and cross-tenant isolation.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import select

from sentinel.api.acoustic import reset_acoustic_stages
from sentinel.api.sensors import get_fusion_engine, reset_sensor_runtime_state
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.sensor import ThermalConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.sensors.fusion import (
    MultiModalFusionEngine,
    SensorObservation,
    evaluate_fusion_quality,
)
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "multimodal_hil_replay.json"


@pytest.fixture(autouse=True)
def _clean_sensor_state():
    reset_sensor_runtime_state()
    reset_acoustic_stages()
    yield
    reset_sensor_runtime_state()
    reset_acoustic_stages()


@pytest.fixture
async def two_tenant_clients():
    """Seed two completely separate tenants (A and B), each with an owner and camera."""
    engine = await _setup_db()
    tenant_a, _user_a, cam_a = await _seed_base(engine)

    async for session in get_session(engine):
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add(tenant_b)
        await session.flush()
        user_b = User(
            tenant_id=tenant_b.id,
            email="owner-b@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(user_b)
        cam_b = Camera(
            tenant_id=tenant_b.id,
            name="CamB1",
            source_type="usb",
            source_uri="/dev/video1",
        )
        session.add(cam_b)
        await session.commit()
        await session.refresh(tenant_b)
        await session.refresh(cam_b)

    client_a = await _make_client(engine, email="test@test.com")
    client_b = await _make_client(engine, email="owner-b@test.com")
    yield client_a, tenant_a, cam_a, client_b, tenant_b, cam_b, engine

    await client_a.aclose()
    await client_b.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


def test_hil_replay_fixtures_fusion_quality_metrics():
    """(a) Synchronized HIL replay achieves F1 >= 0.90, low FAR, and high degraded recall."""
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    defaults = fixture["engine_defaults"]
    metrics = evaluate_fusion_quality(
        fixture["trials"],
        max_skew_s=defaults["max_skew_s"],
        stale_after_s=defaults["stale_after_s"],
        trigger_threshold=defaults["trigger_threshold"],
    )
    assert metrics["total_trials"] == len(fixture["trials"])
    assert metrics["f1"] >= 0.90
    assert metrics["precision"] >= 0.90
    assert metrics["recall"] >= 0.90
    assert metrics["false_alarm_rate"] <= 0.05
    assert metrics["degraded_mode_trials"] >= 4
    assert metrics["degraded_mode_recall"] >= 0.90
    assert metrics["skew_rejections_total"] >= 2


def test_synchronized_fusion_boosts_confidence_over_single_modality():
    """(a) Corroborated radar + thermal + acoustic within max_skew_s boosts confidence cleanly."""
    engine = MultiModalFusionEngine(max_skew_s=2.0, stale_after_s=15.0, trigger_threshold=0.65)

    single = engine.fuse(
        tenant_id=1,
        camera_id=1,
        observations=[
            SensorObservation(1, 1, "radar:1", "radar", monotonic_ts=100.0, confidence=0.55),
        ],
    )
    assert single.triggered is False
    assert single.active_modalities == ("radar",)

    tri_modal = engine.fuse(
        tenant_id=1,
        camera_id=1,
        observations=[
            SensorObservation(1, 1, "radar:1", "radar", monotonic_ts=100.0, confidence=0.55),
            SensorObservation(1, 1, "thermal:1", "thermal", monotonic_ts=100.4, confidence=0.55),
            SensorObservation(1, 1, "acoustic:1", "acoustic", monotonic_ts=100.9, confidence=0.55),
        ],
    )
    assert tri_modal.triggered is True
    assert tri_modal.fused_confidence > single.fused_confidence
    assert tri_modal.active_modalities == ("acoustic", "radar", "thermal")
    assert tri_modal.degraded_modalities == ()
    assert tri_modal.rejected_stale_modalities == ()


def test_clock_skew_rejects_stale_correlation():
    """(b) Observations outside max_skew_s are rejected and never spuriously fused."""
    engine = MultiModalFusionEngine(max_skew_s=2.0, stale_after_s=15.0, trigger_threshold=0.65)
    fused = engine.fuse(
        tenant_id=1,
        camera_id=5,
        observations=[
            SensorObservation(1, 5, "radar:5", "radar", monotonic_ts=200.0, confidence=0.52),
            SensorObservation(1, 5, "thermal:5", "thermal", monotonic_ts=194.0, confidence=0.95),
            SensorObservation(1, 5, "acoustic:5", "acoustic", monotonic_ts=196.5, confidence=0.90),
        ],
    )
    assert fused.triggered is False
    assert fused.active_modalities == ("radar",)
    assert fused.rejected_stale_modalities == ("acoustic", "thermal")
    assert fused.fused_confidence == pytest.approx(0.85 * 0.52, abs=1e-4)


def test_degraded_mode_offline_stale_uncalibrated_and_radar_only_privacy():
    """(c) Missing/offline/stale/uncalibrated sensors degrade cleanly; radar_only_privacy strips optical."""
    now = [100.0]
    engine = MultiModalFusionEngine(
        max_skew_s=2.0, stale_after_s=15.0, trigger_threshold=0.65, clock=lambda: now[0]
    )
    engine.register_sensor(1, 9, "radar:9", "radar", calibrated=True, last_seen_ts=100.0)
    engine.register_sensor(1, 9, "thermal:9", "thermal", calibrated=False, last_seen_ts=100.0)
    engine.register_sensor(1, 9, "acoustic:9", "acoustic", calibrated=True, last_seen_ts=70.0)  # stale!
    engine.register_sensor(1, 9, "optical:9", "optical", calibrated=True, last_seen_ts=100.0)

    health = {h.sensor_id: h for h in engine.get_sensor_health(1, camera_id=9)}
    assert health["radar:9"].state == "online"
    assert health["thermal:9"].state == "uncalibrated"
    assert health["acoustic:9"].state == "stale"

    # Fuse under radar_only_privacy=True:
    # - optical must be excluded and its payload keys stripped everywhere
    # - uncalibrated thermal must be excluded and recorded in degraded_modalities
    # - stale acoustic must be recorded in degraded_modalities
    # - strong radar still triggers cleanly!
    fused = engine.fuse(
        1,
        9,
        observations=[
            SensorObservation(
                1, 9, "optical:9", "optical", monotonic_ts=100.0, confidence=0.99,
                payload={"frame": "raw_bytes", "thumbnail_path": "/secret/thumb.jpg", "face_id": 42},
            ),
            SensorObservation(
                1, 9, "thermal:9", "thermal", monotonic_ts=100.0, confidence=0.95,
                payload={"peak_temp_c": 92.0},
            ),
            SensorObservation(
                1, 9, "radar:9", "radar", monotonic_ts=100.0, confidence=0.90,
                event_type="radar_fall",
                payload={
                    "range_m": 2.1,
                    "thumbnail": "must_strip",
                    "crop": "must_strip",
                    "snapshot": "must_strip",
                    "nested": {"video": "must_strip", "snr_db": 18.0},
                },
            ),
        ],
        radar_only_privacy=True,
    )
    assert fused.radar_only_privacy is True
    assert fused.triggered is True
    assert fused.active_modalities == ("radar",)
    assert "thermal" in fused.degraded_modalities
    assert "acoustic" in fused.degraded_modalities
    assert "optical" not in fused.active_modalities
    assert "optical" in fused.details["privacy_suppressed_modalities"]

    radar_payload = fused.details["sensor_contributions"]["radar:9"]["payload"]
    assert radar_payload["range_m"] == 2.1
    assert radar_payload["nested"] == {"snr_db": 18.0}
    for forbidden in ("frame", "thumbnail", "thumbnail_path", "crop", "video", "snapshot", "face_id"):
        assert forbidden not in json.dumps(fused.details)

    # Mark radar offline too -> fail-safe zero confidence, no crash
    engine.set_offline(1, "radar:9", True)
    fused_all_down = engine.fuse(1, 9, reference_ts=100.5, radar_only_privacy=True)
    assert fused_all_down.triggered is False
    assert fused_all_down.fused_confidence == 0.0
    assert fused_all_down.active_modalities == ()
    assert set(fused_all_down.degraded_modalities) == {"acoustic", "radar", "thermal"}


@pytest.mark.asyncio
async def test_thermal_homography_calibration_workflow_and_health(authed_client):
    """(d) & (e) 4-point homography calibration computes RMSE, persists JSON, rejects collinear/singular,
    updates /api/sensors/health, and labels scalar vs 2D raw_frame probes honestly.
    """
    # Use authed_client directly (fresh DB with camera_id=1)
    # 1. Singular homography rejected on POST /api/sensors/thermal
    bad_h = await authed_client.post(
        "/api/sensors/thermal",
        json={
            "camera_id": 1,
            "alarm_temp_c": 65.0,
            "homography_to_optical": [[1.0, 0.0, 0.0], [2.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
        },
    )
    assert bad_h.status_code == 422

    # 2. Create thermal config without homography -> health reports uncalibrated
    created = await authed_client.post(
        "/api/sensors/thermal",
        json={"camera_id": 1, "radiometric_format": "flir_u16", "alarm_temp_c": 65.0},
    )
    assert created.status_code == 201
    assert created.json()["calibrated"] is False

    health_before = await authed_client.get("/api/sensors/health", params={"camera_id": 1})
    assert health_before.status_code == 200
    thermal_before = [s for s in health_before.json()["sensors"] if s["sensor_id"] == "thermal:1"]
    assert len(thermal_before) == 1
    assert thermal_before[0]["state"] == "uncalibrated"
    assert thermal_before[0]["calibrated"] is False

    # 3. Collinear 4-point calibration rejected (422)
    collinear = await authed_client.post(
        "/api/sensors/thermal/1/calibrate",
        json={
            "point_pairs": [
                {"thermal_xy": [0.1, 0.1], "optical_xy": [0.2, 0.2]},
                {"thermal_xy": [0.2, 0.2], "optical_xy": [0.3, 0.3]},
                {"thermal_xy": [0.3, 0.3], "optical_xy": [0.4, 0.4]},
                {"thermal_xy": [0.4, 0.4], "optical_xy": [0.5, 0.5]},
            ]
        },
    )
    assert collinear.status_code == 422

    # 4. Valid 4-point affine/projective mapping: optical = (0.5*x + 0.25, 0.5*y + 0.25)
    valid_pairs = [
        {"thermal_xy": [0.0, 0.0], "optical_xy": [0.25, 0.25]},
        {"thermal_xy": [1.0, 0.0], "optical_xy": [0.75, 0.25]},
        {"thermal_xy": [1.0, 1.0], "optical_xy": [0.75, 0.75]},
        {"thermal_xy": [0.0, 1.0], "optical_xy": [0.25, 0.75]},
    ]
    cal = await authed_client.post(
        "/api/sensors/thermal/1/calibrate",
        json={"point_pairs": valid_pairs},
    )
    assert cal.status_code == 200
    cal_body = cal.json()
    assert cal_body["calibrated"] is True
    assert cal_body["reprojection_rmse"] < 1e-4
    assert len(cal_body["homography_to_optical"]) == 3

    # Health now reports online + calibrated + RMSE
    health_after = await authed_client.get("/api/sensors/health", params={"camera_id": 1})
    assert health_after.status_code == 200
    thermal_after = [s for s in health_after.json()["sensors"] if s["sensor_id"] == "thermal:1"]
    assert thermal_after[0]["state"] == "online"
    assert thermal_after[0]["calibrated"] is True
    assert thermal_after[0]["calibration_rmse"] < 1e-4

    # 5. Scalar probe returns synthetic_probe=True
    ev_scalar = await authed_client.post(
        "/api/sensors/thermal/1/evaluate",
        json={"peak_raw_count": 9000},
    )
    assert ev_scalar.status_code == 200
    scalar_body = ev_scalar.json()
    assert scalar_body["synthetic_probe"] is True
    assert scalar_body["peak_temp_c"] > 80.0

    # 6. Real 2D raw_frame returns synthetic_probe=False and projects peak via persisted homography
    raw_frame = [[7329 for _ in range(4)] for _ in range(4)]
    raw_frame[0][0] = 9100  # top-left center -> thermal norm (0.125, 0.125) -> optical (0.3125, 0.3125)
    ev_real = await authed_client.post(
        "/api/sensors/thermal/1/evaluate",
        json={"raw_frame": raw_frame},
    )
    assert ev_real.status_code == 200
    real_body = ev_real.json()
    assert real_body["synthetic_probe"] is False
    assert real_body["peak_temp_c"] > 85.0
    assert real_body["peak_xy_norm"][0] == pytest.approx(0.3125, abs=0.01)
    assert real_body["peak_xy_norm"][1] == pytest.approx(0.3125, abs=0.01)


@pytest.mark.asyncio
async def test_thermal_calibration_persists_to_db_column(two_tenant_clients):
    """Verify homography_to_optical_json is persisted in the ThermalConfig DB row."""
    client_a, tenant_a, cam_a, _client_b, _tenant_b, _cam_b, engine = two_tenant_clients
    cal = await client_a.post(
        f"/api/sensors/thermal/{cam_a.id}/calibrate",
        json={
            "point_pairs": [
                {"thermal_xy": [0.1, 0.1], "optical_xy": [0.15, 0.2]},
                {"thermal_xy": [0.9, 0.1], "optical_xy": [0.85, 0.2]},
                {"thermal_xy": [0.9, 0.9], "optical_xy": [0.85, 0.8]},
                {"thermal_xy": [0.1, 0.9], "optical_xy": [0.15, 0.8]},
            ]
        },
    )
    assert cal.status_code == 200

    async for session in get_session(engine):
        row = (
            await session.execute(
                select(ThermalConfig).where(
                    ThermalConfig.tenant_id == tenant_a.id,
                    ThermalConfig.camera_id == cam_a.id,
                )
            )
        ).scalar_one()
        assert row.homography_to_optical_json is not None
        assert len(row.homography_to_optical_json) == 3
        assert len(row.homography_to_optical_json[0]) == 3


@pytest.mark.asyncio
async def test_acoustic_doa_persists_state_per_tenant_and_camera(two_tenant_clients):
    """(f) AcousticArrayStage persists QuietCoalescer cooldown per (tenant_id, camera_id)
    and isolates Tenant A from Tenant B.
    """
    client_a, _tenant_a, cam_a, client_b, _tenant_b, cam_b, _engine = two_tenant_clients

    # Loud stereo impulse exceeding rms_trigger_db (78 dB)
    t = np.arange(1024, dtype=np.float32) / 16000.0
    tone = (0.8 * np.sin(2 * np.pi * 1500 * t) * 32767).astype(np.int16)
    stereo = np.stack([tone, tone], axis=0)
    b64 = base64.b64encode(stereo.tobytes()).decode("ascii")

    # Tenant A: 1st call emits alert; immediate 2nd call is suppressed by persisted QuietCoalescer!
    r1 = await client_a.post(
        "/api/acoustic/doa",
        json={"camera_id": cam_a.id, "stereo_pcm_base64": b64, "sample_rate": 16000, "mic_spacing_m": 0.12},
    )
    assert r1.status_code == 200
    assert r1.json()["emit_alert"] is True

    r2 = await client_a.post(
        "/api/acoustic/doa",
        json={"camera_id": cam_a.id, "stereo_pcm_base64": b64, "sample_rate": 16000, "mic_spacing_m": 0.12},
    )
    assert r2.status_code == 200
    assert r2.json()["emit_alert"] is False

    # Tenant B: completely isolated AcousticArrayStage -> 1st call emits alert, 2nd call suppresses!
    rb1 = await client_b.post(
        "/api/acoustic/doa",
        json={"camera_id": cam_b.id, "stereo_pcm_base64": b64, "sample_rate": 16000, "mic_spacing_m": 0.12},
    )
    assert rb1.status_code == 200
    assert rb1.json()["emit_alert"] is True

    rb2 = await client_b.post(
        "/api/acoustic/doa",
        json={"camera_id": cam_b.id, "stereo_pcm_base64": b64, "sample_rate": 16000, "mic_spacing_m": 0.12},
    )
    assert rb2.status_code == 200
    assert rb2.json()["emit_alert"] is False


@pytest.mark.asyncio
async def test_cross_tenant_isolation_on_sensors_health_and_fuse(two_tenant_clients):
    """(g) Strict tenant isolation across radar/thermal/acoustic adapters, /health, and /fuse."""
    client_a, tenant_a, cam_a, client_b, tenant_b, cam_b, engine = two_tenant_clients

    # Engine-level cross-tenant observation rejection
    fusion_eng = get_fusion_engine()
    with pytest.raises(ValueError, match="Cross-tenant"):
        fusion_eng.fuse(
            tenant_id=tenant_a.id,
            camera_id=cam_a.id,
            observations=[
                SensorObservation(tenant_b.id, cam_a.id, "radar:x", "radar", monotonic_ts=10.0, confidence=0.9),
            ],
        )

    # Tenant A registers radar + calibrated thermal + ingests observations
    r_a = await client_a.post(
        "/api/sensors/radar",
        json={"name": "A-Radar", "endpoint": "serial:///dev/ttyUSB0", "camera_id": cam_a.id, "privacy_only": True},
    )
    assert r_a.status_code == 201
    radar_a_id = r_a.json()["id"]

    ing_a = await client_a.post(
        f"/api/sensors/radar/{radar_a_id}/ingest",
        json={"targets": [{"target_id": 1, "range_m": 2.0, "z_height_m": 1.6}]},
    )
    assert ing_a.status_code == 200

    # Tenant B cannot ingest into Tenant A's radar sensor or calibrate Tenant A's camera
    cross_ing = await client_b.post(
        f"/api/sensors/radar/{radar_a_id}/ingest",
        json={"targets": [{"target_id": 1, "range_m": 2.0, "z_height_m": 1.6}]},
    )
    assert cross_ing.status_code == 404

    cross_cal = await client_b.post(
        f"/api/sensors/thermal/{cam_a.id}/calibrate",
        json={
            "point_pairs": [
                {"thermal_xy": [0.0, 0.0], "optical_xy": [0.0, 0.0]},
                {"thermal_xy": [1.0, 0.0], "optical_xy": [1.0, 0.0]},
                {"thermal_xy": [1.0, 1.0], "optical_xy": [1.0, 1.0]},
                {"thermal_xy": [0.0, 1.0], "optical_xy": [0.0, 1.0]},
            ]
        },
    )
    assert cross_cal.status_code == 404

    cross_fuse = await client_b.post(
        "/api/sensors/fuse",
        json={
            "camera_id": cam_a.id,
            "observations": [
                {"sensor_id": "radar:b", "modality": "radar", "monotonic_ts": 500.0, "confidence": 0.9}
            ],
        },
    )
    assert cross_fuse.status_code == 404

    # Tenant B registers its own radar sensor and checks /api/sensors/health sees ONLY Tenant B
    r_b = await client_b.post(
        "/api/sensors/radar",
        json={"name": "B-Radar", "endpoint": "serial:///dev/ttyUSB1", "camera_id": cam_b.id, "privacy_only": False},
    )
    assert r_b.status_code == 201
    radar_b_id = r_b.json()["id"]

    health_a = await client_a.get("/api/sensors/health")
    health_b = await client_b.get("/api/sensors/health")
    assert health_a.status_code == 200 and health_b.status_code == 200
    a_ids = {s["sensor_id"] for s in health_a.json()["sensors"]}
    b_ids = {s["sensor_id"] for s in health_b.json()["sensors"]}
    assert f"radar:{radar_a_id}" in a_ids
    assert f"radar:{radar_b_id}" not in a_ids
    assert f"radar:{radar_b_id}" in b_ids
    assert f"radar:{radar_a_id}" not in b_ids

    # Seed a radar_only_privacy zone on Tenant B's camera and verify /api/sensors/fuse respects it automatically
    async for session in get_session(engine):
        session.add(
            Zone(
                camera_id=cam_b.id,
                name="PrivacyZone",
                zone_type="radar_only_privacy",
                polygon=[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]],
                is_enabled=True,
                sensor_source="radar",
            )
        )
        await session.commit()

    fuse_b = await client_b.post(
        "/api/sensors/fuse",
        json={
            "camera_id": cam_b.id,
            "observations": [
                {
                    "sensor_id": f"optical:{cam_b.id}",
                    "modality": "optical",
                    "monotonic_ts": 1000.0,
                    "confidence": 0.95,
                    "payload": {"frame": "secret_frame", "thumbnail_path": "/leak.jpg"},
                },
                {
                    "sensor_id": f"radar:{radar_b_id}",
                    "modality": "radar",
                    "monotonic_ts": 1000.1,
                    "confidence": 0.85,
                    "event_type": "radar_fall",
                    "payload": {"range_m": 1.9, "crop": "strip_me"},
                },
                {
                    "sensor_id": f"acoustic:{cam_b.id}",
                    "modality": "acoustic",
                    "monotonic_ts": 1000.3,
                    "confidence": 0.65,
                    "event_type": "impact",
                    "payload": {"rms_db": 84.0},
                },
            ],
        },
    )
    assert fuse_b.status_code == 200
    fb = fuse_b.json()
    assert fb["tenant_id"] == tenant_b.id
    assert fb["radar_only_privacy"] is True
    assert fb["triggered"] is True
    assert fb["active_modalities"] == ["acoustic", "radar"]
    assert "optical" not in fb["active_modalities"]
    assert "secret_frame" not in json.dumps(fb)
    assert "strip_me" not in json.dumps(fb)


@pytest.mark.asyncio
async def test_adapter_scoping_direct_homography_and_live_buffer_fuse(authed_client):
    """Verify tenant-scoped adapter isolation, direct homography upload, and live-buffer /fuse."""
    from sentinel.api.sensors import _get_radar_adapter, _get_thermal_detector

    assert _get_radar_adapter(1, 7) is not _get_radar_adapter(2, 7)
    assert _get_thermal_detector(1, 7) is not _get_thermal_detector(2, 7)

    # Direct invertible 3x3 homography upload in POST /api/sensors/thermal
    res_t = await authed_client.post(
        "/api/sensors/thermal",
        json={
            "camera_id": 1,
            "alarm_temp_c": 65.0,
            "homography_to_optical": [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
        },
    )
    assert res_t.status_code == 201
    assert res_t.json()["calibrated"] is True

    # Register radar linked to camera 1 and ingest presence
    res_r = await authed_client.post(
        "/api/sensors/radar",
        json={"name": "Cam1-Radar", "endpoint": "serial:///dev/ttyUSB0", "camera_id": 1, "privacy_only": False},
    )
    assert res_r.status_code == 201
    sid = res_r.json()["id"]
    ing = await authed_client.post(
        f"/api/sensors/radar/{sid}/ingest",
        json={"targets": [{"target_id": 1, "range_m": 2.0, "z_height_m": 1.6}]},
    )
    assert ing.status_code == 200

    # Evaluate real 2D hotspot frame on camera 1
    hot_frame = [[7329, 7329, 7329], [7329, 9000, 7329], [7329, 7329, 7329]]
    ev = await authed_client.post(
        "/api/sensors/thermal/1/evaluate",
        json={"raw_frame": hot_frame},
    )
    assert ev.status_code == 200
    assert ev.json()["synthetic_probe"] is False

    # Fuse buffered live observations (empty observations list fuses live sensor buffer)
    fused = await authed_client.post("/api/sensors/fuse", json={"camera_id": 1})
    assert fused.status_code == 200
    body = fused.json()
    assert body["triggered"] is True
    assert set(body["active_modalities"]) == {"radar", "thermal"}
    assert body["degraded_modalities"] == []

    # Skewed explicit observations via /api/sensors/fuse populate rejected_stale_modalities
    skewed = await authed_client.post(
        "/api/sensors/fuse",
        json={
            "camera_id": 1,
            "observations": [
                {"sensor_id": f"radar:{sid}", "modality": "radar", "monotonic_ts": 500.0, "confidence": 0.50},
                {"sensor_id": "thermal:1", "modality": "thermal", "monotonic_ts": 490.0, "confidence": 0.95},
            ],
        },
    )
    assert skewed.status_code == 200
    sbody = skewed.json()
    assert sbody["triggered"] is False
    assert sbody["rejected_stale_modalities"] == ["thermal"]

