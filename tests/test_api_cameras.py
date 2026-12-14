"""Tests for camera CRUD API."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from sentinel.api import cameras as cameras_module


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
async def test_camera_commissioning_uses_runtime_status(
    authed_client,
    monkeypatch,
):
    create = await authed_client.post("/api/cameras", json={
        "name": "Laptop Camera",
        "source_type": "usb",
        "source_uri": "0@dshow",
    })
    camera_id = create.json()["id"]

    class ReadyRedis:
        def __init__(self):
            self.keys: list[str] = []

        async def ping(self):
            return True

        async def get(self, key):
            self.keys.append(key)
            return b"heartbeat"

        async def aclose(self):
            return None

    class TransientRedis:
        async def exists(self, key):
            return 1 if key == f"sentinel:frame:{camera_id}" else 0

        async def aclose(self):
            return None

    main = ReadyRedis()
    monkeypatch.setattr(
        cameras_module.redis_async,
        "from_url",
        lambda *_args, **_kwargs: main,
    )
    # Live stills only ever live in the non-persistent redis-transient.
    monkeypatch.setattr(
        cameras_module, "get_transient_redis_async", lambda *_a, **_k: TransientRedis()
    )
    response = await authed_client.get(
        f"/api/cameras/{camera_id}/commissioning"
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert all(check["passed"] for check in response.json()["checks"])
    assert main.keys == [f"sentinel:heartbeat:{camera_id}"]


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


@pytest.mark.asyncio
async def test_detect_cameras_returns_prefill_details(authed_client, monkeypatch):
    await authed_client.post("/api/cameras", json={
        "name": "Laptop Camera",
        "source_type": "usb",
        "source_uri": "0",
    })

    monkeypatch.setattr(cameras_module, "_is_windows", lambda: True)

    def fake_detect(configured_uris):
        return [cameras_module.DetectedDevice(
            path="0",
            name="Integrated Webcam",
            resolution="1280x720",
            fps=30,
            in_use="0" in configured_uris,
        )]

    monkeypatch.setattr(cameras_module, "_detect_windows_devices", fake_detect)

    resp = await authed_client.get("/api/cameras/detect")

    assert resp.status_code == 200
    assert resp.json() == [{
        "path": "0",
        "name": "Integrated Webcam",
        "source_type": "usb",
        "resolution": "1280x720",
        "fps": 30,
        "in_use": True,
    }]


def test_capture_details_uses_frame_size_and_camera_fps():
    class FakeCapture:
        def get(self, _property):
            return 29.97

    class FakeFrame:
        shape = (720, 1280, 3)

    assert cameras_module._capture_details(FakeCapture(), FakeFrame()) == (
        "1280x720",
        30,
    )
