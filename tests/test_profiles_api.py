"""Tests for camera profiles API — CRUD, activation, limits."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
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

    # Seed tenant, user, and camera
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
        await session.flush()
        camera = Camera(
            tenant_id=tenant.id,
            name="Front Door",
            source_type="usb",
            source_uri="/dev/video0",
        )
        session.add(camera)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": "test@test.com", "password": "password123"},
        )
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_profile(authed_client):
    # Get the camera id first
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Foot Traffic"
    assert data["template"] == "foot_traffic"
    assert data["is_active"] is False
    assert data["camera_id"] == camera_id
    assert data["zone_count"] == 0


@pytest.mark.asyncio
async def test_template_catalog_keeps_unavailable_profiles_visible(
    authed_client,
    monkeypatch,
):
    from sentinel.api import profiles as profiles_module

    monkeypatch.setattr(
        profiles_module,
        "profile_availability",
        lambda _config, key: {
            "status": "ready" if key == "foot_traffic" else "module_required",
            "enabled": key == "foot_traffic",
            "required_capability": "test-capability",
            "requirement": None if key == "foot_traffic" else "Test module",
            "minimum_accelerator_memory_mb": None,
            "detail": "Ready" if key == "foot_traffic" else "Install module",
        },
    )

    response = await authed_client.get("/api/profile-templates")

    assert response.status_code == 200
    templates = response.json()
    assert len(templates) == 11
    assert {item["key"] for item in templates} >= {
        "foot_traffic",
        "weapons_scan",
        "face_recognition",
    }
    foot_traffic = next(
        item for item in templates if item["key"] == "foot_traffic"
    )
    weapons = next(item for item in templates if item["key"] == "weapons_scan")
    assert foot_traffic["enabled"] is True
    assert weapons["enabled"] is False
    assert weapons["status"] == "module_required"


@pytest.mark.asyncio
async def test_create_profile_custom_name(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "restricted_area", "name": "My Custom Name"},
    )
    assert resp.status_code == 201
    assert resp.json()["name"] == "My Custom Name"


@pytest.mark.asyncio
async def test_create_profile_invalid_template(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "nonexistent_template"},
    )
    assert resp.status_code == 400
    assert "Invalid template" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_list_profiles(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "restricted_area"},
    )

    resp = await authed_client.get(f"/api/cameras/{camera_id}/profiles")
    assert resp.status_code == 200
    assert len(resp.json()) == 2


@pytest.mark.asyncio
async def test_activate_profile(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    create_resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    profile_id = create_resp.json()["id"]

    resp = await authed_client.post(f"/api/profiles/{profile_id}/activate")
    assert resp.status_code == 200
    assert resp.json()["is_active"] is True


@pytest.mark.asyncio
async def test_activate_deactivates_previous(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    r1 = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    r2 = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "restricted_area"},
    )
    assert r2.status_code == 201
    pid1 = r1.json()["id"]
    pid2 = r2.json()["id"]

    # Activate first
    await authed_client.post(f"/api/profiles/{pid1}/activate")
    # Activate second — first should be deactivated
    await authed_client.post(f"/api/profiles/{pid2}/activate")

    profiles = await authed_client.get(f"/api/cameras/{camera_id}/profiles")
    data = {p["id"]: p["is_active"] for p in profiles.json()}
    assert data[pid1] is False
    assert data[pid2] is True


@pytest.mark.asyncio
async def test_delete_last_profile_rejected(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    create_resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    profile_id = create_resp.json()["id"]

    resp = await authed_client.delete(f"/api/profiles/{profile_id}")
    assert resp.status_code == 409
    assert "last profile" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_delete_profile_with_multiple(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    r1 = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    r2 = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "restricted_area"},
    )
    assert r2.status_code == 201
    pid1 = r1.json()["id"]

    resp = await authed_client.delete(f"/api/profiles/{pid1}")
    assert resp.status_code == 204

    profiles = await authed_client.get(f"/api/cameras/{camera_id}/profiles")
    assert len(profiles.json()) == 1


@pytest.mark.asyncio
async def test_max_10_profiles_enforced(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    templates = [
        "foot_traffic", "restricted_area", "property_boundary",
    ]

    for i in range(10):
        template = templates[i % len(templates)]
        resp = await authed_client.post(
            f"/api/cameras/{camera_id}/profiles",
            json={"template": template, "name": f"Profile {i+1}"},
        )
        assert resp.status_code == 201

    # 11th should be rejected
    resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic", "name": "Profile 11"},
    )
    assert resp.status_code == 409
    assert "Maximum" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_update_profile_name(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    create_resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    profile_id = create_resp.json()["id"]

    resp = await authed_client.patch(
        f"/api/profiles/{profile_id}",
        json={"name": "Updated Name"},
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Updated Name"


@pytest.mark.asyncio
async def test_update_profile_config(authed_client):
    cams = await authed_client.get("/api/cameras")
    camera_id = cams.json()[0]["id"]

    create_resp = await authed_client.post(
        f"/api/cameras/{camera_id}/profiles",
        json={"template": "foot_traffic"},
    )
    profile_id = create_resp.json()["id"]

    new_config = {"severity": "high", "custom_key": "custom_value"}
    resp = await authed_client.patch(
        f"/api/profiles/{profile_id}",
        json={"config": new_config},
    )
    assert resp.status_code == 200
    assert resp.json()["config"] == new_config
