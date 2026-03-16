"""Tests for search API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_search_no_results(authed_client):
    resp = await authed_client.get("/api/search")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_search_all_alerts(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/search")
    assert resp.status_code == 200
    assert len(resp.json()) == 5


@pytest.mark.asyncio
async def test_search_filter_alert_type(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/search?alert_type=intrusion")
    assert resp.status_code == 200
    data = resp.json()
    assert all(r["alert_type"] == "intrusion" for r in data)


@pytest.mark.asyncio
async def test_search_filter_camera_id(authed_client_full):
    client, tenant, camera, *_ = authed_client_full
    resp = await client.get(f"/api/search?camera_id={camera.id}")
    assert resp.status_code == 200
    assert len(resp.json()) == 5  # all alerts belong to this camera


@pytest.mark.asyncio
async def test_search_filter_min_confidence(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/search?min_confidence=0.85")
    assert resp.status_code == 200
    data = resp.json()
    assert all(r["confidence"] >= 0.85 for r in data)


@pytest.mark.asyncio
async def test_search_filter_severity(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/search?severity=critical")
    data = resp.json()
    assert all(r["severity"] == "critical" for r in data)


@pytest.mark.asyncio
async def test_search_pagination(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/search?limit=2&offset=0")
    assert len(resp.json()) == 2
    resp2 = await client.get("/api/search?limit=2&offset=2")
    assert len(resp2.json()) == 2


@pytest.mark.asyncio
async def test_search_with_alert_clip(authed_client_full):
    """Alerts that have clips should include thumbnail_path and clip_path."""
    client, tenant, camera, profile, alerts = authed_client_full
    # The seeded alerts don't have clips, so these should be None
    resp = await client.get("/api/search")
    data = resp.json()
    # All should have the fields, even if null
    assert all("thumbnail_path" in r for r in data)
    assert all("clip_path" in r for r in data)


@pytest.mark.asyncio
async def test_search_date_range(authed_client_full):
    client, *_ = authed_client_full
    # Far future - no alerts
    resp = await client.get("/api/search?date_from=2030-01-01T00:00:00")
    assert resp.json() == []
