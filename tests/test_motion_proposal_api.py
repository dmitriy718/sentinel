"""API integration tests for Adaptive Frame Sampling and Low-Res Motion Proposal endpoints."""

import base64
import cv2
import numpy as np
import pytest


@pytest.mark.asyncio
async def test_motion_proposal_api_lifecycle(authed_client):
    # 1. Create camera
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Hallway Motion Camera",
            "source_type": "rtsp",
            "source_uri": "rtsp://mock.hallway.local/live",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 2. Get motion proposal configuration
    cfg_res = await authed_client.get(f"/api/motion-proposal/config/{cam_id}")
    assert cfg_res.status_code == 200
    cfg_data = cfg_res.json()
    assert cfg_data["camera_id"] == cam_id
    assert cfg_data["grid_width"] == 64
    assert cfg_data["motion_energy_threshold"] == 0.015

    # 3. Update motion proposal configuration
    upd_res = await authed_client.put(
        f"/api/motion-proposal/config/{cam_id}",
        json={
            "is_enabled": True,
            "grid_width": 128,
            "grid_height": 72,
            "motion_energy_threshold": 0.02,
            "min_motion_area_pixels": 5,
            "force_keyframe_interval_sec": 3.0,
        },
    )
    assert upd_res.status_code == 200
    upd_data = upd_res.json()
    assert upd_data["grid_width"] == 128
    assert upd_data["grid_height"] == 72

    # 4. Evaluate frame 1 (bootstrap)
    eval_res1 = await authed_client.post(
        "/api/motion-proposal/evaluate",
        json={"camera_id": cam_id, "timestamp": 200.0},
    )
    assert eval_res1.status_code == 200
    assert eval_res1.json()["result"]["skip_inference"] is False

    # 5. Evaluate frame 2 (identical static frame)
    eval_res2 = await authed_client.post(
        "/api/motion-proposal/evaluate",
        json={"camera_id": cam_id, "timestamp": 200.1},
    )
    assert eval_res2.status_code == 200
    assert eval_res2.json()["result"]["skip_inference"] is True

    # 6. Evaluate frame 3 with base64 image containing moving shape
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    frame[50:200, 50:200] = 255
    _, enc = cv2.imencode(".jpg", frame)
    img_b64 = base64.b64encode(enc.tobytes()).decode()

    eval_res3 = await authed_client.post(
        "/api/motion-proposal/evaluate",
        json={"camera_id": cam_id, "image_base64": img_b64, "timestamp": 200.2},
    )
    assert eval_res3.status_code == 200
    assert eval_res3.json()["result"]["skip_inference"] is False
    assert len(eval_res3.json()["result"]["proposal_bboxes"]) > 0

    # 7. Get aggregate metrics
    metrics_res = await authed_client.get("/api/motion-proposal/metrics")
    assert metrics_res.status_code == 200
    metrics_data = metrics_res.json()
    assert metrics_data["total_frames_processed"] >= 3
    assert metrics_data["total_frames_skipped"] >= 1
