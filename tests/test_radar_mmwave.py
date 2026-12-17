"""Sentinel 4.0 Task 11 tests (F4.09): 60 GHz mmWave radar adapter, SSRF guard & radar_only_privacy."""

from __future__ import annotations

import pytest

from sentinel.constants import VALID_ZONE_TYPES
from sentinel.sensors.radar_mmwave import (
    RadarSensorAdapter,
    RadarTarget,
    sanitize_radar_alert_payload,
    validate_radar_endpoint,
)


def test_radar_valid_zone_type_and_endpoint_ssrf_guard():
    assert "radar_only_privacy" in VALID_ZONE_TYPES
    assert validate_radar_endpoint("serial:///dev/ttyUSB0") == "serial:///dev/ttyUSB0"
    assert validate_radar_endpoint("mqtt://192.168.1.50:1883/radar/1")
    with pytest.raises(ValueError, match="blocked"):
        validate_radar_endpoint("http://169.254.169.254/latest/meta-data")
    with pytest.raises(ValueError, match="blocked"):
        validate_radar_endpoint("http://8.8.8.8/radar")


def test_radar_fall_detection_and_privacy_only_scrubbing():
    clock = [0.0]
    adapter = RadarSensorAdapter(fall_hold_s=1.5, clock=lambda: clock[0])

    # Standing subject at z=1.65m
    r0 = adapter.ingest_points(
        sensor_id=1,
        targets=[RadarTarget(target_id=7, range_m=2.2, azimuth_deg=5.0, velocity_mps=0.1, snr_db=18.0, z_height_m=1.65)],
        privacy_only=True,
    )
    assert r0.fall_confirmed is False

    # Sudden vertical drop to z=0.25m sustained calmly >= 1.5s
    clock[0] = 0.8
    r1 = adapter.ingest_points(
        sensor_id=1,
        targets=[RadarTarget(target_id=7, range_m=2.2, azimuth_deg=5.0, velocity_mps=0.02, snr_db=19.0, z_height_m=0.25)],
        privacy_only=True,
    )
    assert r1.fall_confirmed is False

    clock[0] = 2.6
    r2 = adapter.ingest_points(
        sensor_id=1,
        targets=[RadarTarget(target_id=7, range_m=2.2, azimuth_deg=5.0, velocity_mps=0.01, snr_db=19.0, z_height_m=0.22)],
        privacy_only=True,
    )
    assert r2.fall_confirmed is True and r2.emit_alert is True and r2.optical_capture_allowed is False

    # Scrubbing strips any accidental visual keys when privacy_only=True
    cleaned = sanitize_radar_alert_payload(
        {"event": "fall", "thumbnail_path": "/bad.jpg", "frame": b"raw", "crop": b"x", "range_m": 2.2},
        privacy_only=True,
    )
    assert "thumbnail_path" not in cleaned and "frame" not in cleaned and "crop" not in cleaned
    assert cleaned["range_m"] == 2.2


@pytest.mark.asyncio
async def test_radar_sensor_api_lifecycle_and_privacy_enforcement(authed_client, viewer_client):
    viewer, _ = viewer_client
    denied = await viewer.post(
        "/api/sensors/radar",
        json={"name": "Restroom-60GHz", "endpoint": "serial:///dev/ttyUSB0", "camera_id": 1, "privacy_only": True},
    )
    assert denied.status_code == 403

    created = await authed_client.post(
        "/api/sensors/radar",
        json={"name": "Restroom-60GHz", "endpoint": "serial:///dev/ttyUSB0", "camera_id": 1, "privacy_only": True},
    )
    assert created.status_code == 201
    sid = created.json()["id"]
    assert created.json()["privacy_only"] is True

    # SSRF bad URI blocked
    bad_ssrf = await authed_client.post(
        "/api/sensors/radar",
        json={"name": "Cloud", "endpoint": "http://169.254.169.254/secret", "camera_id": 1, "privacy_only": True},
    )
    assert bad_ssrf.status_code == 422

    # Ingest radar point cloud calmly
    ing = await authed_client.post(
        f"/api/sensors/radar/{sid}/ingest",
        json={
            "targets": [
                {"target_id": 1, "range_m": 1.8, "azimuth_deg": 0.0, "velocity_mps": 0.05, "snr_db": 15.0, "z_height_m": 1.6}
            ]
        },
    )
    assert ing.status_code == 200
    assert ing.json()["optical_capture_allowed"] is False
