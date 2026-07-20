"""Tests for the optional natural-language search capability boundary."""

import pytest


@pytest.mark.asyncio
async def test_nl_search_reports_unavailable(authed_client):
    response = await authed_client.get("/api/nl-search?q=person+walking")
    assert response.status_code == 503
    assert "not enabled" in response.json()["detail"]
    assert "Smart Search" in response.json()["detail"]


@pytest.mark.asyncio
async def test_query_too_short(authed_client):
    response = await authed_client.get("/api/nl-search?q=ab")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_query_too_long(authed_client):
    response = await authed_client.get(f"/api/nl-search?q={'a' * 201}")
    assert response.status_code == 422
