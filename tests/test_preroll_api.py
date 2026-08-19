"""API integration tests for Pre-Roll RAM Circular Buffer endpoints."""

import base64
import pytest


@pytest.mark.asyncio
async def test_preroll_api_lifecycle(authed_client):
    cam_id = 9

    # 1. Clear buffer
    clear_res = await authed_client.post(f"/api/preroll/cameras/{cam_id}/clear")
    assert clear_res.status_code == 200
    assert clear_res.json()["cleared"] is True

    # 2. Push 5 frames
    for i in range(5):
        raw_frame = f"JPEG_PIXEL_DATA_{i}".encode("utf-8")
        frame_b64 = base64.b64encode(raw_frame).decode("ascii")

        push_res = await authed_client.post(
            f"/api/preroll/cameras/{cam_id}/push",
            json={
                "data_base64": frame_b64,
                "is_keyframe": (i == 0),
                "metadata": {"frame_num": i},
            },
        )
        assert push_res.status_code == 200
        assert push_res.json()["camera_id"] == cam_id

    # 3. Extract pre-roll frames
    extract_res = await authed_client.get(f"/api/preroll/cameras/{cam_id}/extract?duration_seconds=5.0")
    assert extract_res.status_code == 200
    extract_data = extract_res.json()
    assert extract_data["frames_extracted"] >= 5
    assert len(extract_data["frames"]) >= 5

    first_frame = extract_data["frames"][0]
    assert first_frame["is_keyframe"] is True
    assert "data_base64" in first_frame

    # 4. Check telemetry
    telem_res = await authed_client.get("/api/preroll/telemetry")
    assert telem_res.status_code == 200
    telem_data = telem_res.json()
    assert telem_data["active_camera_buffers"] >= 1
    assert telem_data["total_frames_in_ram"] >= 5
