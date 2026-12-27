"""API integration tests for ONVIF Discovery and PTZ endpoints."""

import pytest


@pytest.mark.asyncio
async def test_onvif_api_discovery_and_ptz(authed_client, monkeypatch):
    monkeypatch.setenv("SENTINEL_ONVIF_MOCK_DISCOVERY", "1")
    # 1. Discover cameras
    disc_res = await authed_client.post("/api/onvif/discover", json={"timeout_seconds": 1.0})
    assert disc_res.status_code == 200
    disc_data = disc_res.json()
    assert disc_data["total_discovered"] >= 1
    sample_ip = disc_data["devices"][0]["ip_address"]

    # 2. Probe camera
    probe_res = await authed_client.post(
        "/api/onvif/probe",
        json={"ip_address": sample_ip, "port": 80, "username": "admin", "password": "password123"},
    )
    assert probe_res.status_code == 200
    probe_data = probe_res.json()
    assert "streams" in probe_data
    assert "main" in probe_data["streams"]
    assert "rtsp://" in probe_data["streams"]["main"]["rtsp_uri"]
    assert probe_data["ptz_capable"] is True

    # 3. PTZ continuous move
    cam_id = 1
    move_res = await authed_client.post(
        f"/api/onvif/cameras/{cam_id}/ptz/move",
        json={"pan_speed": 0.4, "tilt_speed": -0.2, "zoom_speed": 0.0},
    )
    assert move_res.status_code == 200
    assert move_res.json()["status"] == "moving"

    # 4. PTZ stop
    stop_res = await authed_client.post(f"/api/onvif/cameras/{cam_id}/ptz/stop")
    assert stop_res.status_code == 200
    assert stop_res.json()["status"] == "stopped"

    # 5. List presets
    presets_res = await authed_client.get(f"/api/onvif/cameras/{cam_id}/ptz/presets")
    assert presets_res.status_code == 200
    presets = presets_res.json()["presets"]
    assert len(presets) >= 1

    # 6. Goto preset
    first_preset_id = presets[0]["id"]
    goto_res = await authed_client.post(f"/api/onvif/cameras/{cam_id}/ptz/presets/{first_preset_id}/goto")
    assert goto_res.status_code == 200
    assert goto_res.json()["preset_id"] == first_preset_id
