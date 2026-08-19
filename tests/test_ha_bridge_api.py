"""API integration tests for Home Assistant and Frigate Bridge endpoints."""

import pytest


@pytest.mark.asyncio
async def test_ha_bridge_api_lifecycle(authed_client):
    # 1. Create a camera
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "HA Bridge Test Cam",
            "source_type": "rtsp",
            "source_uri": "rtsp://192.168.1.150:554/stream1",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 2. Get bridge config
    cfg_res = await authed_client.get("/api/ha-bridge/config")
    assert cfg_res.status_code == 200
    assert cfg_res.json()["discovery_prefix"] == "homeassistant"

    # 3. Update bridge config
    upd_res = await authed_client.put(
        "/api/ha-bridge/config",
        json={
            "mqtt_broker_host": "mqtt.local",
            "mqtt_broker_port": 1883,
            "discovery_prefix": "homeassistant",
            "topic_prefix": "sentinel_custom",
            "is_enabled": True,
            "re_stream_base_url": "rtsp://edge.local:8554/live",
        },
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["mqtt_broker_host"] == "mqtt.local"
    assert upd_res.json()["topic_prefix"] == "sentinel_custom"

    # 4. Get discovery payload for camera
    disc_res = await authed_client.get(f"/api/ha-bridge/discovery/{cam_id}")
    assert disc_res.status_code == 200
    disc_data = disc_res.json()
    assert disc_data["total_topics"] == 5
    assert any("motion" in k for k in disc_data["topics"].keys())

    # 5. Test event generation
    evt_res = await authed_client.post(
        "/api/ha-bridge/test-event",
        json={"camera_id": cam_id, "alert_type": "person", "severity": "high"},
    )
    assert evt_res.status_code == 200
    evt_data = evt_res.json()
    assert evt_data["dispatched_messages_count"] >= 2
    assert any("motion" in m["topic"] for m in evt_data["messages"])
