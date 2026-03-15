"""Tests for admin API — tenant and user management."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def admin_client():
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="System", slug="system", subscription_tier="admin")
        session.add(tenant)
        await session.flush()
        admin = User(
            tenant_id=tenant.id,
            email="admin@sentinel.local",
            password_hash=hash_password("admin123"),
            role="admin",
        )
        session.add(admin)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@sentinel.local", "password": "admin123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def viewer_client():
    """Non-admin client for testing RBAC."""
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="Cust", slug="cust")
        session.add(tenant)
        await session.flush()
        viewer = User(
            tenant_id=tenant.id,
            email="viewer@test.com",
            password_hash=hash_password("viewer123"),
            role="viewer",
        )
        session.add(viewer)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "viewer@test.com", "password": "viewer123",
        })
        token = login.json()["access_token"]
        client.headers["Authorization"] = f"Bearer {token}"
        yield client

    app.dependency_overrides.clear()
    await engine.dispose()


async def test_create_tenant(admin_client):
    resp = await admin_client.post("/api/admin/tenants", json={
        "name": "Acme Corp", "slug": "acme", "subscription_tier": "standard",
    })
    assert resp.status_code == 201
    assert resp.json()["name"] == "Acme Corp"


async def test_list_tenants(admin_client):
    resp = await admin_client.get("/api/admin/tenants")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


async def test_create_user(admin_client):
    resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "new@test.com", "password": "pass123", "role": "owner",
    })
    assert resp.status_code == 201
    assert resp.json()["email"] == "new@test.com"


async def test_list_users(admin_client):
    resp = await admin_client.get("/api/admin/users")
    assert resp.status_code == 200
    assert len(resp.json()) >= 1


async def test_viewer_cannot_access_admin(viewer_client):
    resp = await viewer_client.get("/api/admin/tenants")
    assert resp.status_code == 403


async def test_viewer_cannot_create_tenant(viewer_client):
    resp = await viewer_client.post("/api/admin/tenants", json={
        "name": "Hack", "slug": "hack",
    })
    assert resp.status_code == 403
