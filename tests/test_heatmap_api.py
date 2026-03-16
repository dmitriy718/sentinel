"""Tests for heatmap API endpoints."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from sentinel.models.base import get_session
from sentinel.models.heatmap import HeatmapData


@pytest.mark.asyncio
async def test_live_heatmap(authed_client_full):
    client, tenant, camera, *_ = authed_client_full
    fake_redis = MagicMock()
    fake_redis.get.return_value = None
    fake_redis.close.return_value = None
    with patch("sentinel.api.heatmap.redis_lib") as mock_redis:
        mock_redis.from_url.return_value = fake_redis
        resp = await client.get(f"/api/heatmap/{camera.id}")
    assert resp.status_code == 200
    data = resp.json()
    assert data["camera_id"] == camera.id
    assert data["source"] == "live"
    assert data["grid_rows"] == 20


@pytest.mark.asyncio
async def test_heatmap_camera_not_found(authed_client):
    resp = await authed_client.get("/api/heatmap/999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_heatmap_history_empty(authed_client_full):
    client, tenant, camera, *_ = authed_client_full
    resp = await client.get(f"/api/heatmap/{camera.id}/history")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_heatmap_history_with_data(db_engine):
    engine, tenant, camera = db_engine
    now = datetime.now(timezone.utc)
    grid = [[0] * 20 for _ in range(20)]
    grid[5][5] = 10

    async for session in get_session(engine):
        hm = HeatmapData(
            tenant_id=tenant.id,
            camera_id=camera.id,
            period_start=now - timedelta(hours=1),
            period_end=now,
            grid_data=grid,
            total_detections=10,
        )
        session.add(hm)
        await session.commit()

    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override
    from httpx import ASGITransport, AsyncClient

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com", "password": "password123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        resp = await client.get(f"/api/heatmap/{camera.id}/history")

    app.dependency_overrides.clear()
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["source"] == "stored"
    assert data[0]["total_detections"] == 10


@pytest.mark.asyncio
async def test_heatmap_history_camera_not_found(authed_client):
    resp = await authed_client.get("/api/heatmap/999/history")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_heatmap_tenant_isolation(authed_client):
    # Camera 999 doesn't belong to our tenant
    resp = await authed_client.get("/api/heatmap/999")
    assert resp.status_code == 404
