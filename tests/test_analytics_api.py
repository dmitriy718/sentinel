"""Tests for analytics API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_people_count_placeholder(authed_client):
    resp = await authed_client.get("/api/analytics/people-count")
    assert resp.status_code == 200
    data = resp.json()
    assert data["entered_today"] == 0
    assert data["exited_today"] == 0
    assert data["currently_inside"] == 0


@pytest.mark.asyncio
async def test_people_count_camera_id_passthrough(authed_client):
    resp = await authed_client.get("/api/analytics/people-count?camera_id=42")
    assert resp.status_code == 200
    assert resp.json()["camera_id"] == 42


@pytest.mark.asyncio
async def test_alert_summary_empty(authed_client):
    resp = await authed_client.get("/api/analytics/alert-summary")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_alert_summary_with_data(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/analytics/alert-summary")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) > 0
    assert all("alert_type" in item and "count" in item for item in data)


@pytest.mark.asyncio
async def test_alert_summary_custom_days(authed_client):
    resp = await authed_client.get("/api/analytics/alert-summary?days=30")
    assert resp.status_code == 200
