"""Tests for JWT authentication."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def app():
    from sentinel.main import app as fastapi_app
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

    async def override_get_db():
        async for session in get_session(engine):
            yield session

    fastapi_app.dependency_overrides[get_db_session] = override_get_db
    yield fastapi_app
    fastapi_app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_login_success(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert "refresh_token" in data


@pytest.mark.asyncio
async def test_login_wrong_password(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "wrongpassword",
        })
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_protected_endpoint_requires_token(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/auth/me")
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_protected_endpoint_with_valid_token(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        token = login.json()["access_token"]
        resp = await client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert resp.status_code == 200
    assert resp.json()["email"] == "test@test.com"


@pytest.mark.asyncio
async def test_refresh_token_success(app):
    """Refresh token returns new access + refresh token pair."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        refresh_tok = login.json()["refresh_token"]

        resp = await client.post("/api/auth/refresh", json={
            "refresh_token": refresh_tok,
        })
    assert resp.status_code == 200
    data = resp.json()
    assert "access_token" in data
    assert "refresh_token" in data
    assert data["token_type"] == "bearer"


@pytest.mark.asyncio
async def test_refresh_token_yields_valid_access_token(app):
    """Access token from refresh can be used for protected endpoints."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        refresh_tok = login.json()["refresh_token"]

        refreshed = await client.post("/api/auth/refresh", json={
            "refresh_token": refresh_tok,
        })
        new_access = refreshed.json()["access_token"]

        resp = await client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {new_access}"},
        )
    assert resp.status_code == 200
    assert resp.json()["email"] == "test@test.com"


@pytest.mark.asyncio
async def test_refresh_token_rejects_access_token(app):
    """Using an access token in the refresh endpoint should fail."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        access_tok = login.json()["access_token"]

        resp = await client.post("/api/auth/refresh", json={
            "refresh_token": access_tok,
        })
    assert resp.status_code == 401
    assert "not a refresh token" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_refresh_token_rejects_invalid_token(app):
    """Invalid/garbage token should be rejected."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/auth/refresh", json={
            "refresh_token": "garbage.token.value",
        })
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_refresh_token_cannot_access_protected_endpoints(app):
    """Refresh tokens must not work as access tokens for API calls."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        refresh_tok = login.json()["refresh_token"]

        resp = await client.get(
            "/api/auth/me",
            headers={"Authorization": f"Bearer {refresh_tok}"},
        )
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_refresh_token_is_single_use(app):
    """A rotated refresh token cannot be replayed."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        refresh_tok = login.json()["refresh_token"]
        first = await client.post(
            "/api/auth/refresh", json={"refresh_token": refresh_tok}
        )
        replay = await client.post(
            "/api/auth/refresh", json={"refresh_token": refresh_tok}
        )
    assert first.status_code == 200
    assert replay.status_code == 401


@pytest.mark.asyncio
async def test_logout_revokes_refresh_session(app):
    """Logout prevents the associated refresh token from being reused."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        login = await client.post("/api/auth/login", json={
            "email": "test@test.com",
            "password": "password123",
        })
        tokens = login.json()
        logout = await client.post(
            "/api/auth/logout",
            json={"refresh_token": tokens["refresh_token"]},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        replay = await client.post(
            "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
        )
    assert logout.status_code == 204
    assert replay.status_code == 401
