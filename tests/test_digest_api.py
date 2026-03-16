"""Tests for digest API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_digest_empty(authed_client):
    resp = await authed_client.get("/api/digest")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_alerts"] == 0
    assert data["period_hours"] == 24


@pytest.mark.asyncio
async def test_digest_with_alerts(authed_client_full):
    client, *_ = authed_client_full
    resp = await client.get("/api/digest")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_alerts"] == 5


@pytest.mark.asyncio
async def test_digest_custom_hours(authed_client):
    resp = await authed_client.get("/api/digest?hours=48")
    assert resp.status_code == 200
    assert resp.json()["period_hours"] == 48


@pytest.mark.asyncio
async def test_digest_preview_text(authed_client):
    resp = await authed_client.get("/api/digest/preview/text")
    assert resp.status_code == 200
    data = resp.json()
    assert "text" in data
    assert "Sentinel Daily Digest" in data["text"]


@pytest.mark.asyncio
async def test_digest_preview_html(authed_client):
    resp = await authed_client.get("/api/digest/preview/html")
    assert resp.status_code == 200
    data = resp.json()
    assert "html" in data
    assert "<!DOCTYPE html>" in data["html"]


@pytest.mark.asyncio
async def test_digest_hours_capped(authed_client):
    resp = await authed_client.get("/api/digest?hours=999")
    assert resp.status_code == 422  # exceeds le=168
