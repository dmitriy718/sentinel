"""Tests for alert API endpoints."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.utils.security import hash_password


@pytest.fixture
async def authed_client_with_alert():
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
        camera = Camera(
            tenant_id=tenant.id, name="Cam1", source_type="usb", source_uri="/dev/video0"
        )
        session.add(camera)
        await session.flush()
        alert = Alert(
            tenant_id=tenant.id,
            camera_id=camera.id,
            alert_type="intrusion",
            severity="high",
            confidence=0.9,
        )
        session.add(alert)
        await session.flush()
        clip = AlertClip(
            alert_id=alert.id,
            file_path="/tmp/test.mp4",
            duration_s=30.0,
            thumbnail_path="/tmp/test_thumb.jpg",
            size_bytes=1000,
        )
        session.add(clip)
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
async def test_list_alerts(authed_client_with_alert):
    resp = await authed_client_with_alert.get("/api/alerts")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["alert_type"] == "intrusion"


@pytest.mark.asyncio
async def test_get_alert_detail(authed_client_with_alert):
    resp = await authed_client_with_alert.get("/api/alerts/1")
    assert resp.status_code == 200
    data = resp.json()
    assert data["severity"] == "high"
    assert data["clip_path"] == "/api/alerts/media/1/clip"


@pytest.mark.asyncio
async def test_update_alert_status(authed_client_with_alert):
    resp = await authed_client_with_alert.patch("/api/alerts/1/status?new_status=reviewed")
    assert resp.status_code == 200
    assert resp.json()["status"] == "reviewed"


@pytest.mark.asyncio
async def test_alert_not_found(authed_client_with_alert):
    resp = await authed_client_with_alert.get("/api/alerts/999")
    assert resp.status_code == 404
