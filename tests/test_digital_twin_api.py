"""API integration tests for Digital Twin and Floor Plan calibration."""

import pytest


@pytest.mark.asyncio
async def test_digital_twin_api_lifecycle(authed_client):
    # 1. Create a camera
    cam_res = await authed_client.post(
        "/api/cameras",
        json={
            "name": "Warehouse Cam 1",
            "source_type": "rtsp",
            "source_uri": "rtsp://192.168.1.120:554/live",
        },
    )
    assert cam_res.status_code == 201
    cam_id = cam_res.json()["id"]

    # 2. Create a floor plan
    fp_res = await authed_client.post(
        "/api/digital-twin/floor-plans",
        json={
            "name": "Main Logistics Floor",
            "image_url": "https://assets.local/blueprints/warehouse_main.png",
            "width_meters": 100.0,
            "height_meters": 60.0,
        },
    )
    assert fp_res.status_code == 201
    fp_id = fp_res.json()["id"]

    # 3. Calibrate camera to floor plan
    points_mapping = [
        {"src": [0.0, 0.0], "dst": [0.0, 30.0]},
        {"src": [1920.0, 0.0], "dst": [50.0, 30.0]},
        {"src": [1920.0, 1080.0], "dst": [40.0, 0.0]},
        {"src": [0.0, 1080.0], "dst": [10.0, 0.0]},
    ]
    calib_res = await authed_client.post(
        "/api/digital-twin/calibrate",
        json={
            "camera_id": cam_id,
            "floor_plan_id": fp_id,
            "points_mapping": points_mapping,
            "camera_position_xyz": [25.0, 15.0, 6.0],
        },
    )
    assert calib_res.status_code == 200
    calib_data = calib_res.json()
    assert calib_data["is_calibrated"] is True
    assert len(calib_data["homography_matrix"]) == 3

    # 4. Project bounding boxes
    proj_res = await authed_client.post(
        "/api/digital-twin/project",
        json={
            "camera_id": cam_id,
            "floor_plan_id": fp_id,
            "bboxes": [[200.0, 300.0, 400.0, 900.0]],
            "points": [[960.0, 540.0]],
        },
    )
    assert proj_res.status_code == 200
    proj_data = proj_res.json()
    assert len(proj_data["projected_bboxes"]) == 1
    assert len(proj_data["projected_points"]) == 1

    # 5. Get floor plan with calibrations
    get_res = await authed_client.get(f"/api/digital-twin/floor-plans/{fp_id}")
    assert get_res.status_code == 200
    assert len(get_res.json()["calibrations"]) == 1

    # 6. Delete floor plan
    del_res = await authed_client.delete(f"/api/digital-twin/floor-plans/{fp_id}")
    assert del_res.status_code == 200
