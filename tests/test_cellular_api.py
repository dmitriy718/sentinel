"""API integration tests for Low-Bandwidth Cellular Mode endpoints."""

import pytest


@pytest.mark.asyncio
async def test_cellular_api_lifecycle(authed_client):
    # 1. Get initial cellular config
    cfg_res = await authed_client.get("/api/cellular/config")
    assert cfg_res.status_code == 200
    cfg_data = cfg_res.json()
    assert "monthly_quota_bytes" in cfg_data
    assert "is_in_sync_window_now" in cfg_data

    # 2. Update cellular config
    upd_res = await authed_client.put(
        "/api/cellular/config",
        json={
            "is_enabled": True,
            "monthly_quota_bytes": 10 * 1024 * 1024 * 1024,  # 10GB
            "quota_reset_day": 5,
            "sync_window_start_hour_utc": 1,
            "sync_window_end_hour_utc": 4,
            "allow_highres_on_demand": True,
            "max_thumbnail_width": 128,
            "max_thumbnail_quality": 50,
            "high_priority_severities_only": True,
        },
    )
    assert upd_res.status_code == 200
    upd_data = upd_res.json()
    assert upd_data["is_enabled"] is True
    assert upd_data["quota_reset_day"] == 5
    assert upd_data["max_thumbnail_width"] == 128

    # 3. Get bandwidth stats & efficiency
    stats_res = await authed_client.get("/api/cellular/stats")
    assert stats_res.status_code == 200
    stats_data = stats_res.json()
    assert stats_data["is_enabled"] is True
    assert "efficiency" in stats_data
    assert "quota_remaining_bytes" in stats_data

    # 4. Request high-res clip on-demand
    req_res = await authed_client.post(
        "/api/cellular/request-clip",
        json={"alert_id": 999, "camera_id": 1},
    )
    assert req_res.status_code == 200
    req_data = req_res.json()
    assert req_data["status"] == "queued"
    assert req_data["request"]["alert_id"] == 999

    # 5. List deferred requests
    list_res = await authed_client.get("/api/cellular/deferred-requests")
    assert list_res.status_code == 200
    list_data = list_res.json()
    assert list_data["total_requests"] >= 1
    assert list_data["requests"][0]["alert_id"] == 999
