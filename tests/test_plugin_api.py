"""API integration tests for Plugin Architecture endpoints."""

import pytest


@pytest.mark.asyncio
async def test_plugin_api_lifecycle(authed_client):
    # 1. Register custom vision detector plugin
    reg_res = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "test-wildlife-v1",
            "name": "Perimeter Wildlife Detector",
            "version": "1.0.0",
            "plugin_type": "vision_detector",
            "description": "Custom edge model detecting deer and coyotes.",
            "author": "BioEdge Labs",
            "output_classes": ["deer", "coyote", "bear"],
            "config": {"min_conf": 0.45},
        },
    )
    assert reg_res.status_code == 201
    assert reg_res.json()["plugin_id"] == "test-wildlife-v1"

    # 2. List installed plugins
    list_res = await authed_client.get("/api/plugins")
    assert list_res.status_code == 200
    plugins = list_res.json()["plugins"]
    assert any(p["plugin_id"] == "test-wildlife-v1" for p in plugins)

    # 3. Execute plugin detector
    exec_res = await authed_client.post(
        "/api/plugins/test-wildlife-v1/execute",
        json={"confidence_threshold": 0.4},
    )
    assert exec_res.status_code == 200
    exec_data = exec_res.json()
    assert exec_data["detection_count"] >= 1
    assert exec_data["detections"][0]["class_name"] == "deer"

    # 4. Deactivate and reactivate plugin
    deact_res = await authed_client.post("/api/plugins/test-wildlife-v1/deactivate")
    assert deact_res.status_code == 200
    assert deact_res.json()["is_active"] is False

    act_res = await authed_client.post("/api/plugins/test-wildlife-v1/activate")
    assert act_res.status_code == 200
    assert act_res.json()["is_active"] is True

    # 5. Uninstall plugin
    del_res = await authed_client.delete("/api/plugins/test-wildlife-v1")
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "uninstalled"
