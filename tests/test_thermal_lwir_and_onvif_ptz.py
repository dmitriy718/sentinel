"""Sentinel 4.0 Task 12 tests (F4.10): LWIR radiometry, WS-UsernameToken ONVIF SOAP & PTZ arbitration."""

from __future__ import annotations

import numpy as np
import pytest

from sentinel.sensors.thermal_lwir import (
    RadiometricConfig,
    ThermalHotspotDetector,
    counts_to_celsius,
    map_thermal_point_to_optical,
)
from sentinel.services.onvif_ptz import (
    PRIORITY_MANUAL,
    PRIORITY_THERMAL,
    PTZSlewArbitrator,
    build_absolute_move_soap,
    build_ws_username_token_header,
)


def test_radiometric_conversion_and_homography_projection():
    # T_K = 8532 * 0.04 = 341.28 K -> 68.13 C at emissivity=1.0
    cfg = RadiometricConfig(gain_k_per_count=0.04, offset_k=0.0, emissivity=1.0, alarm_temp_c=65.0)
    raw = np.array([[8532, 7329]], dtype=np.uint16)  # ~68.1C and ~20.0C
    temps_c = counts_to_celsius(raw, cfg)
    assert float(temps_c[0, 0]) == pytest.approx(68.13, abs=0.1)
    assert float(temps_c[0, 1]) == pytest.approx(20.01, abs=0.1)

    identity = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    ux, uy = map_thermal_point_to_optical(0.3, 0.7, identity)
    assert ux == pytest.approx(0.3) and uy == pytest.approx(0.7)


def test_ws_security_xml_escaping_and_ptz_slew_arbitration():
    # XML injection characters must be escaped safely
    hdr = build_ws_username_token_header("admin<script>", "p&w>\"'", nonce=b"1234567890abcdef", created="2026-12-17T00:00:00Z")
    assert "<script>" not in hdr and "&lt;script&gt;" in hdr
    assert "PasswordDigest" in hdr

    soap = build_absolute_move_soap("Profile_1", pan=0.25, tilt=-0.1, zoom=0.5, auth_header=hdr)
    assert "<tptz:AbsoluteMove>" in soap
    assert "<tt:PanTilt" in soap

    clock = [0.0]
    sent_soap: list[str] = []
    arb = PTZSlewArbitrator(
        operator_hold_s=30.0,
        min_slew_interval_s=2.0,
        transport=lambda url, xml_body: sent_soap.append(xml_body),
        clock=lambda: clock[0],
    )

    # Thermal slew succeeds initially
    d1 = arb.request_slew(
        camera_id=1,
        endpoint_url="http://192.168.1.20:80/onvif/ptz_service",
        profile_token="Profile_1",
        pan=0.4,
        tilt=0.1,
        zoom=0.3,
        priority=PRIORITY_THERMAL,
    )
    assert d1.executed is True and len(sent_soap) == 1

    # Immediate repeat within 2.0s rate limit is suppressed calmly (zero motor jitter!)
    clock[0] = 0.5
    d_rate = arb.request_slew(
        camera_id=1,
        endpoint_url="http://192.168.1.20:80/onvif/ptz_service",
        profile_token="Profile_1",
        pan=0.42,
        tilt=0.11,
        zoom=0.3,
        priority=PRIORITY_THERMAL,
    )
    assert d_rate.executed is False and d_rate.reason == "rate_limited"

    # Manual operator slew preempts cleanly and locks out auto thermal slew for 30s
    clock[0] = 3.0
    d_manual = arb.request_slew(
        camera_id=1,
        endpoint_url="http://192.168.1.20:80/onvif/ptz_service",
        profile_token="Profile_1",
        pan=-0.2,
        tilt=0.0,
        zoom=0.1,
        priority=PRIORITY_MANUAL,
    )
    assert d_manual.executed is True

    clock[0] = 10.0
    d_blocked = arb.request_slew(
        camera_id=1,
        endpoint_url="http://192.168.1.20:80/onvif/ptz_service",
        profile_token="Profile_1",
        pan=0.8,
        tilt=0.2,
        zoom=0.5,
        priority=PRIORITY_THERMAL,
    )
    assert d_blocked.executed is False and d_blocked.reason == "manual_hold_active"


def test_thermal_detector_calm_hysteresis_and_api_roundtrip_prep():
    clock = [0.0]
    detector = ThermalHotspotDetector(hold_s=1.5, clock=lambda: clock[0])
    cfg = RadiometricConfig(gain_k_per_count=0.04, offset_k=0.0, emissivity=1.0, alarm_temp_c=65.0)
    hot_raw = np.full((32, 32), 7329, dtype=np.uint16)
    hot_raw[16:20, 20:24] = 9000  # ~86.8 C localized hotspot

    # Brief hotspot < 1.5s does not fire slew immediately
    r0 = detector.evaluate(camera_id=1, raw_u16=hot_raw, cfg=cfg)
    assert r0.hotspot_confirmed is False and r0.peak_temp_c > 80.0

    clock[0] = 1.7
    r1 = detector.evaluate(camera_id=1, raw_u16=hot_raw, cfg=cfg)
    assert r1.hotspot_confirmed is True and r1.emit_alert is True


@pytest.mark.asyncio
async def test_thermal_config_and_evaluate_api(authed_client, viewer_client):
    viewer, _ = viewer_client
    denied = await viewer.post("/api/sensors/thermal", json={"camera_id": 1, "alarm_temp_c": 70.0})
    assert denied.status_code == 403

    created = await authed_client.post(
        "/api/sensors/thermal",
        json={"camera_id": 1, "radiometric_format": "flir_u16", "alarm_temp_c": 65.0},
    )
    assert created.status_code == 201
    ev = await authed_client.post(
        "/api/sensors/thermal/1/evaluate",
        json={"peak_raw_count": 9000},
    )
    assert ev.status_code == 200
    assert ev.json()["peak_temp_c"] > 80.0
