"""Shared test fixtures — reset global state between tests."""

import base64

import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient

import sentinel.api.deps as deps
import sentinel.api.auth as auth_mod
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.hotkey import HotkeyBinding  # noqa: F401
from sentinel.models.alert import Alert
from sentinel.utils.security import hash_password


@pytest.fixture(autouse=True)
def reset_global_state():
    """Reset cached state between tests to prevent cross-contamination."""
    from sentinel.services.live_identity import reset_identity_engine

    deps._engine = None
    deps._jwt_secret_cache = None
    auth_mod._login_attempts.clear()
    reset_identity_engine()
    yield
    deps._engine = None
    deps._jwt_secret_cache = None
    auth_mod._login_attempts.clear()
    reset_identity_engine()


def _fake_embedding(dim: int = 512) -> bytes:
    """Generate a random embedding as packed float32 bytes."""
    return np.random.randn(dim).astype(np.float32).tobytes()


def _fake_embedding_b64(dim: int = 512) -> str:
    """Generate a random embedding as base64-encoded string."""
    return base64.b64encode(_fake_embedding(dim)).decode()


async def _setup_db():
    """Create in-memory SQLite engine and tables."""
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine


async def _seed_base(engine):
    """Seed tenant, owner user, and camera. Returns (tenant, user, camera)."""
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
            tenant_id=tenant.id,
            name="Cam1",
            source_type="usb",
            source_uri="/dev/video0",
        )
        session.add(camera)
        await session.commit()
        return tenant, user, camera


async def _seed_viewer(engine, tenant_id: int):
    """Seed a viewer user. Returns the User."""
    async for session in get_session(engine):
        user = User(
            tenant_id=tenant_id,
            email="viewer@test.com",
            password_hash=hash_password("password123"),
            role="viewer",
        )
        session.add(user)
        await session.commit()
        return user


async def _seed_platform_admin(engine, tenant_id: int):
    """Seed a platform administrator user. Returns the User."""
    async for session in get_session(engine):
        user = User(
            tenant_id=tenant_id,
            email="platform-admin@test.com",
            password_hash=hash_password("password123"),
            role="admin",
            is_platform_admin=True,
        )
        session.add(user)
        await session.commit()
        return user


async def _seed_profile(engine, camera_id: int):
    """Seed a camera profile. Returns the CameraProfile."""
    async for session in get_session(engine):
        profile = CameraProfile(
            camera_id=camera_id,
            name="Default",
            template="general",
            is_active=True,
        )
        session.add(profile)
        await session.commit()
        return profile


async def _seed_alerts(engine, tenant_id: int, camera_id: int, count: int = 5):
    """Seed N alerts with varying severity. Returns list of Alert objects."""
    from datetime import datetime, timezone

    severities = ["critical", "high", "medium", "low", "info"]
    types = ["intrusion", "person", "vehicle", "loitering", "fire"]
    async for session in get_session(engine):
        alerts = []
        for i in range(count):
            alert = Alert(
                tenant_id=tenant_id,
                camera_id=camera_id,
                alert_type=types[i % len(types)],
                severity=severities[i % len(severities)],
                confidence=0.8 + (i * 0.02),
                created_at=datetime.now(timezone.utc),
            )
            session.add(alert)
            alerts.append(alert)
        await session.commit()
        return alerts


async def _make_client(engine, email="test@test.com"):
    """Create an authenticated AsyncClient."""
    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": "password123"},
    )
    token = login.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {token}"
    return client


@pytest.fixture
async def authed_client():
    """Tenant + User(owner) + Camera + JWT token."""
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)

    client = await _make_client(engine)
    yield client

    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def authed_client_full():
    """Tenant + User(owner) + Camera + CameraProfile + 5 Alerts + JWT token.

    Yields (client, tenant, camera, profile, alerts).
    """
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)
    profile = await _seed_profile(engine, camera.id)
    alerts = await _seed_alerts(engine, tenant.id, camera.id, count=5)

    client = await _make_client(engine)
    yield client, tenant, camera, profile, alerts

    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def viewer_client():
    """Tenant + User(owner) + User(viewer) + Camera + JWT token for viewer.

    Yields (viewer_client, owner_client).
    """
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)
    await _seed_viewer(engine, tenant.id)

    owner_client = await _make_client(engine, email="test@test.com")
    viewer = await _make_client(engine, email="viewer@test.com")
    yield viewer, owner_client

    await viewer.aclose()
    await owner_client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def platform_admin_clients():
    """Tenant + owner + viewer + platform admin sharing a single DB engine.

    Yields ``(platform_admin_client, owner_client, viewer_client)``.
    """
    engine = await _setup_db()
    tenant, _user, _camera = await _seed_base(engine)
    await _seed_viewer(engine, tenant.id)
    await _seed_platform_admin(engine, tenant.id)

    plat_client = await _make_client(engine, email="platform-admin@test.com")
    owner_client = await _make_client(engine, email="test@test.com")
    viewer = await _make_client(engine, email="viewer@test.com")
    yield plat_client, owner_client, viewer

    await plat_client.aclose()
    await owner_client.aclose()
    await viewer.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def db_engine():
    """Raw engine + seeded data for integration tests that need direct DB access.

    Yields (engine, tenant, camera).
    """
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)
    yield engine, tenant, camera
    await engine.dispose()
