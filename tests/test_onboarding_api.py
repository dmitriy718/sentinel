"""API integration tests for Interactive Guided Onboarding Wizard endpoints."""

import pytest


@pytest.mark.asyncio
async def test_onboarding_api_flow(authed_client):
    # 1. Get initial status
    status_res = await authed_client.get("/api/onboarding/status")
    assert status_res.status_code == 200
    status_data = status_res.json()
    assert status_data["is_completed"] is False
    assert status_data["current_step"] == 1
    assert len(status_data["steps"]) == 5

    # 2. Submit Step 1: System setup
    s1_res = await authed_client.post(
        "/api/onboarding/step/1",
        json={"data": {"system_title": "Primary Edge", "edge_mode": "orin_auto"}},
    )
    assert s1_res.status_code == 200
    assert s1_res.json()["current_step"] == 2
    assert 1 in s1_res.json()["completed_steps"]

    # 3. Submit Step 2: Camera discovery
    s2_res = await authed_client.post(
        "/api/onboarding/step/2",
        json={"data": {"selected_camera": "Virtual Stream Simulator", "mode": "synthetic"}},
    )
    assert s2_res.status_code == 200
    assert s2_res.json()["current_step"] == 3

    # 4. Submit Step 3: Industry Profile
    s3_res = await authed_client.post(
        "/api/onboarding/step/3",
        json={"data": {"template_key": "warehouse", "sensitivity": "medium"}},
    )
    assert s3_res.status_code == 200
    assert s3_res.json()["current_step"] == 4

    # 5. Submit Step 4: Zone Calibration
    s4_res = await authed_client.post(
        "/api/onboarding/step/4",
        json={"data": {"zone_name": "Loading Dock Zone", "polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]}},
    )
    assert s4_res.status_code == 200
    assert s4_res.json()["current_step"] == 5

    # 6. Submit Step 5: Notification routing
    s5_res = await authed_client.post(
        "/api/onboarding/step/5",
        json={"data": {"webhook_url": "https://hooks.slack.com/services/mock", "enable_mqtt": True}},
    )
    assert s5_res.status_code == 200
    assert 5 in s5_res.json()["completed_steps"]

    # 7. Complete onboarding
    comp_res = await authed_client.post("/api/onboarding/complete")
    assert comp_res.status_code == 200
    assert comp_res.json()["status"] == "completed"
    assert comp_res.json()["progress"]["is_completed"] is True

    # 8. Verify status is now completed
    final_status = await authed_client.get("/api/onboarding/status")
    assert final_status.status_code == 200
    assert final_status.json()["is_completed"] is True

    # 9. Reset onboarding
    reset_res = await authed_client.post("/api/onboarding/reset")
    assert reset_res.status_code == 200
    assert reset_res.json()["progress"]["is_completed"] is False
    assert reset_res.json()["progress"]["current_step"] == 1
