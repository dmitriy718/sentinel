"""API integration tests for Virtual Stream Simulator."""

import pytest


@pytest.mark.asyncio
async def test_simulator_api_lifecycle(authed_client):
    # 1. Create a camera
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Simulated Perimeter Cam",
            "source_type": "rtsp",
            "source_uri": "rtsp://mock.local/live",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 2. List available scenarios
    sc_res = await authed_client.get("/api/simulator/scenarios")
    assert sc_res.status_code == 200
    assert sc_res.json()["total_scenarios"] >= 4

    # 3. Start virtual simulation
    start_res = await authed_client.post(
        "/api/simulator/start",
        json={
            "camera_id": cam_id,
            "scenario": "perimeter_intrusion",
            "fps": 15,
            "width": 1280,
            "height": 720,
        },
    )
    assert start_res.status_code == 200
    assert start_res.json()["status"] == "running"

    # 4. Grab simulated frame metadata & ground-truth annotations
    frame_res = await authed_client.get(f"/api/simulator/frame/{cam_id}")
    assert frame_res.status_code == 200
    frame_data = frame_res.json()
    assert frame_data["frame_shape"] == [720, 1280, 3]
    assert frame_data["ground_truth_annotations_count"] >= 1

    # 5. Stop virtual simulation
    stop_res = await authed_client.post(
        "/api/simulator/stop",
        json={"camera_id": cam_id},
    )
    assert stop_res.status_code == 200
    assert stop_res.json()["stopped"] is True
