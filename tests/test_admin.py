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
            email="admin@sentinel.com",
            password_hash=hash_password("admin123"),
            role="admin",
            is_platform_admin=True,
        )
        session.add(admin)
        await session.commit()

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@sentinel.com", "password": "admin123",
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
        "tenant_id": 1, "email": "new@test.com", "password": "ValidPass123!", "role": "owner",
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


async def test_tenant_admin_is_not_platform_admin():
    """The tenant role does not grant installation-wide fleet access."""
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        tenant = Tenant(name="Customer", slug="customer")
        session.add(tenant)
        await session.flush()
        session.add(User(
            tenant_id=tenant.id,
            email="admin@customer.com",
            password_hash=hash_password("admin123"),
            role="admin",
            is_platform_admin=False,
        ))
        await session.commit()

    async def override():
        async for db_session in get_session(engine):
            yield db_session

    app.dependency_overrides[get_db_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "admin@customer.com", "password": "admin123",
        })
        response = await client.get(
            "/api/admin/tenants",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
    app.dependency_overrides.clear()
    await engine.dispose()
    assert response.status_code == 403


# --- Audit Log ---

async def test_audit_log_created_on_user_create(admin_client):
    """Creating a user should produce an audit log entry."""
    # Create a user first (generates audit entry)
    resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "audited@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert resp.status_code == 201

    # Query audit logs
    resp = await admin_client.get("/api/admin/audit", params={"action": "user.create"})
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) >= 1
    assert logs[0]["action"] == "user.create"
    assert logs[0]["resource_type"] == "user"


async def test_audit_log_list_empty(admin_client):
    """Audit log endpoint returns empty list when no matching entries."""
    resp = await admin_client.get("/api/admin/audit", params={"action": "nonexistent.action"})
    assert resp.status_code == 200
    assert resp.json() == []


async def test_audit_log_filters(admin_client):
    """Audit log endpoint respects filtering parameters."""
    # Login already created audit entries, check resource_type filter
    resp = await admin_client.get("/api/admin/audit", params={"resource_type": "auth"})
    assert resp.status_code == 200
    logs = resp.json()
    # Login success entries should exist (from the admin_client fixture login)
    assert all(log["resource_type"] == "auth" for log in logs)


async def test_audit_log_viewer_forbidden(viewer_client):
    """Non-admin users cannot access audit logs."""
    resp = await viewer_client.get("/api/admin/audit")
    assert resp.status_code == 403


async def test_audit_log_on_user_deactivate(admin_client):
    """Removing a user should retain and audit the deactivated identity."""
    # Create then deactivate a user.
    create_resp = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "todelete@test.com", "password": "ValidPass123!", "role": "viewer",
    })
    assert create_resp.status_code == 201
    user_id = create_resp.json()["id"]

    delete_resp = await admin_client.delete(f"/api/admin/users/{user_id}")
    assert delete_resp.status_code == 204

    resp = await admin_client.get(
        "/api/admin/audit", params={"action": "user.deactivate"}
    )
    assert resp.status_code == 200
    logs = resp.json()
    assert len(logs) >= 1
    assert any(log["resource_id"] == str(user_id) for log in logs)


async def test_platform_admin_cannot_add_second_owner(admin_client):
    first = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "owner1@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert first.status_code == 201
    second = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "owner2@test.com", "password": "ValidPass123!", "role": "owner",
    })
    assert second.status_code == 403
    viewer = await admin_client.post("/api/admin/users", json={
        "tenant_id": 1, "email": "viewer2@test.com", "password": "ValidPass123!", "role": "viewer",
    })
    assert viewer.status_code == 201


async def test_platform_admin_cannot_collapse_dual_owner_control(admin_client):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        owners = [
            User(tenant_id=1, email=f"own{i}@test.com", password_hash="x", role="owner")
            for i in range(2)
        ]
        session.add_all(owners)
        await session.commit()
        owner_ids = [o.id for o in owners]
    resp = await admin_client.delete(f"/api/admin/users/{owner_ids[0]}")
    assert resp.status_code == 403


async def test_platform_admin_cannot_deactivate_the_only_owner(admin_client):
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    override = app.dependency_overrides[get_db_session]
    async for session in override():
        owner = User(tenant_id=1, email="solo@test.com", password_hash="x", role="owner")
        session.add(owner)
        await session.commit()
        owner_id = owner.id
    resp = await admin_client.delete(f"/api/admin/users/{owner_id}")
    assert resp.status_code == 403
