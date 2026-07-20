"""Tests for zone endpoints with profile_id support."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def client():
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async def override_session():
        async for s in get_session(engine):
            yield s

    async for session in override_session():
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
        camera = Camera(
            tenant_id=tenant.id,
            name="Cam1",
            source_type="rtsp",
            source_uri="rtsp://10.0.0.1/stream",
        )
        session.add(camera)
        await session.flush()
        profile = CameraProfile(
            camera_id=camera.id,
            name="Foot Traffic",
            template="foot_traffic",
            is_active=True,
        )
        session.add(profile)
        await session.commit()

    app.dependency_overrides[get_db_session] = override_session

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        login = await c.post(
            "/api/auth/login",
            json={"email": "test@test.com", "password": "password123"},
        )
        token = login.json()["access_token"]
        c.headers["Authorization"] = f"Bearer {token}"
        yield c

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_zone_with_profile_id(client):
    resp = await client.post("/api/zones", json={
        "profile_id": 1, "camera_id": 1,
        "name": "Main Door", "zone_type": "entry_line",
        "polygon": [[0.2, 0.5], [0.8, 0.5]]
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["profile_id"] == 1
    assert data["camera_id"] == 1


@pytest.mark.asyncio
async def test_create_zone_auto_populates_camera_id(client):
    resp = await client.post("/api/zones", json={
        "profile_id": 1,
        "name": "Side Door", "zone_type": "entry_line",
        "polygon": [[0.1, 0.3], [0.9, 0.3]]
    })
    assert resp.status_code == 201
    assert resp.json()["camera_id"] == 1


@pytest.mark.asyncio
async def test_create_zone_rejects_profile_camera_mismatch(client):
    camera = await client.post("/api/cameras", json={
        "name": "Cam2",
        "source_type": "rtsp",
        "source_uri": "rtsp://10.0.0.2/stream",
    })
    assert camera.status_code == 201
    resp = await client.post("/api/zones", json={
        "profile_id": 1,
        "camera_id": camera.json()["id"],
        "name": "Wrong Camera",
        "zone_type": "entry_line",
        "polygon": [[0.2, 0.5], [0.8, 0.5]],
    })
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_list_zones_filter_by_profile(client):
    await client.post("/api/zones", json={
        "profile_id": 1, "camera_id": 1,
        "name": "Z1", "zone_type": "entry_line",
        "polygon": [[0.2, 0.5], [0.8, 0.5]]
    })
    resp = await client.get("/api/zones", params={"profile_id": 1})
    assert resp.status_code == 200
    assert len(resp.json()) == 1
