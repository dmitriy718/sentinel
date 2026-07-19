"""Tests for camera CRUD API."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def authed_client():
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="Test", slug="test")
        session.add(tenant)
        await session.flush()
        user = User(
            tenant_id=tenant.id,
            email="test@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(user)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com", "password": "password123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_camera(authed_client):
    resp = await authed_client.post("/api/cameras", json={
        "name": "Front Door",
        "source_type": "usb",
        "source_uri": "/dev/video0",
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Front Door"
    assert data["is_enabled"] is True


@pytest.mark.asyncio
async def test_list_cameras(authed_client):
    await authed_client.post("/api/cameras", json={
        "name": "Cam 1", "source_type": "usb", "source_uri": "/dev/video0",
    })
    resp = await authed_client.get("/api/cameras")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_create_windows_camera_index(authed_client):
    resp = await authed_client.post("/api/cameras", json={
        "name": "Laptop Camera",
        "source_type": "usb",
        "source_uri": "0",
    })
    assert resp.status_code == 201
    assert resp.json()["source_uri"] == "0"


@pytest.mark.asyncio
async def test_reject_invalid_usb_camera_index(authed_client):
    resp = await authed_client.post("/api/cameras", json={
        "name": "Bad Camera",
        "source_type": "usb",
        "source_uri": "-1",
    })
    assert resp.status_code == 422
