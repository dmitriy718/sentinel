"""API integration tests for Multi-Modal Acoustic Anomaly Detection endpoints."""

import base64
import numpy as np
import pytest


@pytest.mark.asyncio
async def test_acoustic_api_lifecycle(authed_client):
    # 1. Create test camera
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Audio Perimeter Mic Cam",
            "source_type": "rtsp",
            "source_uri": "rtsp://mock.audio.local/live",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 2. Get acoustic configuration
    cfg_res = await authed_client.get(f"/api/acoustic/config/{cam_id}")
    assert cfg_res.status_code == 200
    assert cfg_res.json()["camera_id"] == cam_id
    assert cfg_res.json()["sensitivity_level"] == "medium"

    # 3. Update acoustic configuration
    upd_res = await authed_client.put(
        f"/api/acoustic/config/{cam_id}",
        json={
            "is_enabled": True,
            "sensitivity_level": "high",
            "detect_gunshot": True,
            "detect_glass_break": True,
            "detect_alarm": True,
            "detect_screaming": True,
            "min_confidence_threshold": 0.70,
        },
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["sensitivity_level"] == "high"
    assert upd_res.json()["min_confidence_threshold"] == 0.70

    # 4. Generate synthetic 6kHz glass break audio signal and send to /api/acoustic/analyze
    t = np.linspace(0, 0.2, int(16000 * 0.2), endpoint=False)
    wave = (0.9 * np.sin(2 * np.pi * 6000 * t) * 32767).astype(np.int16)
    audio_b64 = base64.b64encode(wave.tobytes()).decode()

    analyze_res = await authed_client.post(
        "/api/acoustic/analyze",
        json={
            "camera_id": cam_id,
            "audio_pcm_base64": audio_b64,
            "sample_rate": 16000,
        },
    )
    assert analyze_res.status_code == 200
    analyze_data = analyze_res.json()
    assert analyze_data["anomalies_detected_count"] >= 1
    assert analyze_data["detections"][0]["anomaly_type"] == "glass_break"

    # 5. Retrieve logged acoustic events
    events_res = await authed_client.get("/api/acoustic/events")
    assert events_res.status_code == 200
    events_data = events_res.json()
    assert events_data["total_events"] >= 1
    assert events_data["events"][0]["anomaly_type"] == "glass_break"
