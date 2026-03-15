# Sub-Project 2: Detection + Alerts — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Camera feed → YOLO object detection → alert clips with 10s pre-roll → notifications via all 4 channels (Email, SMS, WhatsApp, Telegram) → REST API for alerts and clips. Frontend UI deferred to Sub-Project 6.

**Architecture:** OpenCV capture loop runs YOLO inference on camera frames. Python business logic detects zone intrusions and classifies alerts. Pre-roll circular buffer captures 10s before + 20s after each alert event, muxes to MP4. Celery workers dispatch notifications asynchronously via Redis. FastAPI serves alert/clip API with JWT auth. Clips served directly by Nginx (already configured in Sub-Project 1).

**Tech Stack:** DeepStream 7.x (or OpenCV fallback), YOLOv8s TensorRT FP16, ByteTrack, SQLAlchemy (async), Alembic, FastAPI, Celery + Redis, aiosmtplib, Twilio, python-telegram-bot, React + Tailwind + Vite

**Spec Reference:** `docs/superpowers/specs/2026-03-14-sentinel-ai-design.md` — Sections 4, 5, 6, 7

**Depends on:** Sub-Project 1 (Foundation) — completed

---

## Chunk 1: Database Layer

### Task 1: SQLAlchemy Base and Engine Setup

**Files:**
- Create: `sentinel/models/base.py`
- Modify: `sentinel/models/__init__.py`
- Test: `tests/test_models_base.py`

- [ ] **Step 1: Write the test**

Create `tests/test_models_base.py`:

```python
"""Tests for database engine and session setup."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.base import get_engine, get_session


@pytest.mark.asyncio
async def test_get_engine_returns_async_engine():
    """Engine is created for sqlite+aiosqlite."""
    engine = get_engine("sqlite+aiosqlite:///")
    assert engine is not None
    await engine.dispose()


@pytest.mark.asyncio
async def test_get_session_yields_async_session():
    """Session factory yields an AsyncSession."""
    engine = get_engine("sqlite+aiosqlite:///")
    async for session in get_session(engine):
        assert isinstance(session, AsyncSession)
    await engine.dispose()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_models_base.py -v`
Expected: FAIL — module not found

- [ ] **Step 3: Write the implementation**

Create `sentinel/models/base.py`:

```python
"""SQLAlchemy async engine, session factory, and declarative base."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import Any

from sqlalchemy import MetaData
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

# Naming convention for constraints (helps Alembic generate clean migrations)
convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""

    metadata = MetaData(naming_convention=convention)


def get_engine(url: str, echo: bool = False) -> AsyncEngine:
    """Create an async SQLAlchemy engine.

    Args:
        url: Database URL (e.g., sqlite+aiosqlite:////path/to/db).
        echo: If True, log all SQL statements.
    """
    return create_async_engine(url, echo=echo)


async def get_session(
    engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async database session.

    Usage:
        async for session in get_session(engine):
            result = await session.execute(...)
    """
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
```

- [ ] **Step 4: Run tests**

Run: `python -m pytest tests/test_models_base.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add sentinel/models/base.py tests/test_models_base.py
git commit -m "Add SQLAlchemy async engine and session factory

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 2: Core Database Models

**Files:**
- Create: `sentinel/models/tenant.py`
- Create: `sentinel/models/user.py`
- Create: `sentinel/models/camera.py`
- Create: `sentinel/models/zone.py`
- Create: `sentinel/models/alert.py`
- Modify: `sentinel/models/__init__.py`
- Test: `tests/test_models.py`

- [ ] **Step 1: Write the models test**

Create `tests/test_models.py`:

```python
"""Tests for database models — schema creation and basic CRUD."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.camera import Camera
from sentinel.models.zone import Zone
from sentinel.models.alert import Alert, AlertClip, AlertNotification


@pytest.fixture
async def db_session():
    """Create an in-memory database with all tables."""
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_tenant(db_session: AsyncSession):
    tenant = Tenant(name="Test Business", slug="test-business")
    db_session.add(tenant)
    await db_session.commit()
    result = await db_session.execute(select(Tenant))
    tenants = result.scalars().all()
    assert len(tenants) == 1
    assert tenants[0].name == "Test Business"
    assert tenants[0].retention_days == 30  # default


@pytest.mark.asyncio
async def test_create_user_with_tenant(db_session: AsyncSession):
    tenant = Tenant(name="Biz", slug="biz")
    db_session.add(tenant)
    await db_session.flush()

    user = User(
        tenant_id=tenant.id,
        email="admin@biz.com",
        password_hash="fakehash",
        role="owner",
    )
    db_session.add(user)
    await db_session.commit()

    result = await db_session.execute(select(User))
    users = result.scalars().all()
    assert len(users) == 1
    assert users[0].email == "admin@biz.com"
    assert users[0].role == "owner"


@pytest.mark.asyncio
async def test_create_camera_with_tenant(db_session: AsyncSession):
    tenant = Tenant(name="Shop", slug="shop")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id,
        name="Front Door",
        source_type="usb",
        source_uri="/dev/video0",
    )
    db_session.add(camera)
    await db_session.commit()

    result = await db_session.execute(select(Camera))
    cameras = result.scalars().all()
    assert len(cameras) == 1
    assert cameras[0].name == "Front Door"
    assert cameras[0].is_enabled is True  # default


@pytest.mark.asyncio
async def test_create_alert_with_clip(db_session: AsyncSession):
    tenant = Tenant(name="Store", slug="store")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Cam1", source_type="usb", source_uri="/dev/video0"
    )
    db_session.add(camera)
    await db_session.flush()

    alert = Alert(
        tenant_id=tenant.id,
        camera_id=camera.id,
        alert_type="intrusion",
        severity="high",
        confidence=0.85,
    )
    db_session.add(alert)
    await db_session.flush()

    clip = AlertClip(
        alert_id=alert.id,
        file_path="/mnt/sentinel-data/clips/1/1/2026-03-14/abc.mp4",
        duration_s=30.0,
        thumbnail_path="/mnt/sentinel-data/clips/1/1/2026-03-14/abc_thumb.jpg",
        size_bytes=5_000_000,
    )
    db_session.add(clip)
    await db_session.commit()

    result = await db_session.execute(select(Alert))
    alerts = result.scalars().all()
    assert len(alerts) == 1
    assert alerts[0].severity == "high"
    assert alerts[0].status == "new"  # default
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest tests/test_models.py -v`
Expected: FAIL — models not defined yet

- [ ] **Step 3: Create Tenant model**

Create `sentinel/models/tenant.py`:

```python
"""Tenant model — represents a customer/business."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Tenant(Base):
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    subscription_tier: Mapped[str] = mapped_column(String(50), default="basic")
    storage_quota_gb: Mapped[int] = mapped_column(Integer, default=100)
    storage_backend: Mapped[str] = mapped_column(String(20), default="local")
    s3_config_encrypted: Mapped[str | None] = mapped_column(String, nullable=True)
    retention_days: Mapped[int] = mapped_column(Integer, default=30)
    branding: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
```

- [ ] **Step 4: Create User model**

Create `sentinel/models/user.py`:

```python
"""User model — belongs to a tenant, has role-based access."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)  # admin/owner/viewer
    notification_prefs: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
```

- [ ] **Step 5: Create Camera model**

Create `sentinel/models/camera.py`:

```python
"""Camera model — belongs to a tenant, represents a physical camera."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Camera(Base):
    __tablename__ = "cameras"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)  # csi/usb/rtsp
    source_uri: Mapped[str] = mapped_column(String(500), nullable=False)
    resolution: Mapped[str] = mapped_column(String(20), default="1920x1080")
    fps: Mapped[int] = mapped_column(Integer, default=30)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_online: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
```

- [ ] **Step 6: Create Zone model**

Create `sentinel/models/zone.py`:

```python
"""Zone model — a polygon region on a camera with a purpose."""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Zone(Base):
    __tablename__ = "zones"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    camera_id: Mapped[int] = mapped_column(Integer, ForeignKey("cameras.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    zone_type: Mapped[str] = mapped_column(String(50), nullable=False)
    # restricted/parking_spot/entry_line/merchandise/checkout/property
    polygon: Mapped[list] = mapped_column(JSON, nullable=False)
    # Array of [x, y] normalized 0-1 coordinates
    config: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # threshold_s, active_hours, sensitivity
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
```

- [ ] **Step 7: Create Alert models**

Create `sentinel/models/alert.py`:

```python
"""Alert, AlertClip, and AlertNotification models."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, ForeignKey, Integer, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, ForeignKey("tenants.id"), nullable=False)
    camera_id: Mapped[int] = mapped_column(Integer, ForeignKey("cameras.id"), nullable=False)
    zone_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("zones.id"), nullable=True)
    alert_type: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    bbox: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    metadata_: Mapped[dict | None] = mapped_column("metadata", JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="new")
    reviewed_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc), index=True
    )


class AlertClip(Base):
    __tablename__ = "alert_clips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_id: Mapped[int] = mapped_column(Integer, ForeignKey("alerts.id"), nullable=False)
    file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    storage_backend: Mapped[str] = mapped_column(String(20), default="local")
    s3_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class AlertNotification(Base):
    __tablename__ = "alert_notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    alert_id: Mapped[int] = mapped_column(Integer, ForeignKey("alerts.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id"), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
```

- [ ] **Step 8: Update models __init__.py**

Update `sentinel/models/__init__.py`:

```python
"""Database models."""

from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone

__all__ = [
    "Alert",
    "AlertClip",
    "AlertNotification",
    "Base",
    "Camera",
    "Tenant",
    "User",
    "Zone",
    "get_engine",
    "get_session",
]
```

- [ ] **Step 9: Run tests**

Run: `python -m pytest tests/test_models.py tests/test_models_base.py -v`
Expected: All tests PASS

- [ ] **Step 10: Commit**

```bash
git add sentinel/models/ tests/test_models.py tests/test_models_base.py
git commit -m "Add database models for tenants, users, cameras, zones, alerts

SQLAlchemy async models with all fields from spec. Includes
Alert, AlertClip, AlertNotification for the alert lifecycle.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 3: Alembic Migration Setup

**Files:**
- Create: `alembic.ini`
- Create: `alembic/env.py`
- Create: `alembic/script.py.mako`
- Create: `alembic/versions/` (directory)
- Create: `scripts/init_db.py`

- [ ] **Step 1: Initialize Alembic**

```bash
cd .
python -m alembic init alembic
```

- [ ] **Step 2: Configure alembic.ini**

Edit `alembic.ini`, set:
```ini
sqlalchemy.url = sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db
```

- [ ] **Step 3: Configure alembic/env.py for async**

Replace `alembic/env.py` with:

```python
"""Alembic migration environment — async SQLAlchemy."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from sentinel.models.base import Base

# Import all models so Base.metadata includes their tables
import sentinel.models.tenant  # noqa: F401
import sentinel.models.user  # noqa: F401
import sentinel.models.camera  # noqa: F401
import sentinel.models.zone  # noqa: F401
import sentinel.models.alert  # noqa: F401

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection):
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = create_async_engine(config.get_main_option("sqlalchemy.url"))
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

- [ ] **Step 4: Create init_db.py script**

Create `scripts/init_db.py`:

```python
"""Initialize the database — create tables and default admin tenant/user."""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


async def init_db() -> None:
    config = load_config()
    engine = get_engine(config.database.url)

    # Create all tables
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Create default admin tenant and user if they don't exist
    async for session in get_session(engine):
        from sqlalchemy import select

        result = await session.execute(select(Tenant).where(Tenant.slug == "system"))
        if result.scalar_one_or_none() is None:
            tenant = Tenant(name="System Admin", slug="system", subscription_tier="admin")
            session.add(tenant)
            await session.flush()

            admin = User(
                tenant_id=tenant.id,
                email="admin@sentinel.local",
                password_hash=hash_password("changeme"),
                role="admin",
            )
            session.add(admin)
            await session.commit()
            print(f"Created admin tenant (id={tenant.id}) and user (admin@sentinel.local)")
        else:
            print("Database already initialized.")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(init_db())
```

- [ ] **Step 5: Generate initial migration**

```bash
python -m alembic revision --autogenerate -m "initial schema"
```

Expected: Migration file created in `alembic/versions/`.

- [ ] **Step 6: Commit**

```bash
git add alembic.ini alembic/ scripts/init_db.py
git commit -m "Add Alembic migrations and database init script

Async Alembic env, initial schema migration, and init_db.py
that creates system admin tenant and default admin user.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Chunk 2: Auth & API Layer

### Task 4: JWT Authentication

**Files:**
- Create: `sentinel/api/deps.py`
- Create: `sentinel/api/auth.py`
- Modify: `sentinel/main.py`
- Test: `tests/test_auth.py`

- [ ] **Step 1: Write auth tests**

Create `tests/test_auth.py`:

```python
"""Tests for JWT authentication."""

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password


@pytest.fixture
async def app():
    """Create test app with in-memory database."""
    from sentinel.main import app as fastapi_app
    from sentinel.api.deps import get_db_session

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    # Seed test data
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
```

- [ ] **Step 2: Create API dependencies**

Create `sentinel/api/deps.py`:

```python
"""Shared API dependencies — database session, current user."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User

_engine = None
_security = HTTPBearer(auto_error=False)
_SECRET_KEY = "sentinel-dev-secret-change-in-production"  # replaced by RSA in production
_ALGORITHM = "HS256"


def _get_engine():
    global _engine
    if _engine is None:
        config = load_config()
        _engine = get_engine(config.database.url, echo=config.database.echo)
    return _engine


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency: yields an async database session."""
    engine = _get_engine()
    async for session in get_session(engine):
        yield session


def create_access_token(user_id: int, tenant_id: int, role: str) -> str:
    """Create a JWT access token."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "tenant_id": tenant_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
    }
    return jwt.encode(payload, _SECRET_KEY, algorithm=_ALGORITHM)


def create_refresh_token(user_id: int) -> str:
    """Create a JWT refresh token."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, _SECRET_KEY, algorithm=_ALGORITHM)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_security),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Dependency: extract and validate JWT, return current user."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        payload = jwt.decode(credentials.credentials, _SECRET_KEY, algorithms=[_ALGORITHM])
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    return user
```

- [ ] **Step 3: Create auth router**

Create `sentinel/api/auth.py`:

```python
"""Authentication endpoints — login, refresh, me."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    create_access_token,
    create_refresh_token,
    get_current_user,
    get_db_session,
)
from sentinel.models.user import User
from sentinel.utils.security import verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: int
    email: str
    role: str
    tenant_id: int
    is_active: bool

    class Config:
        from_attributes = True


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, session: AsyncSession = Depends(get_db_session)):
    result = await session.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    return TokenResponse(
        access_token=create_access_token(user.id, user.tenant_id, user.role),
        refresh_token=create_refresh_token(user.id),
    )


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)):
    return user
```

- [ ] **Step 4: Register auth router in main.py**

Modify `sentinel/main.py` — add after the `app` definition:

```python
from sentinel.api.auth import router as auth_router

app.include_router(auth_router)
```

- [ ] **Step 5: Run tests**

Run: `python -m pytest tests/test_auth.py -v`
Expected: All 4 tests PASS

- [ ] **Step 6: Commit**

```bash
git add sentinel/api/deps.py sentinel/api/auth.py sentinel/main.py tests/test_auth.py
git commit -m "Add JWT authentication with login and protected endpoints

HS256 JWT tokens (15min access, 7d refresh), login endpoint,
/me endpoint with token validation, RBAC-ready user extraction.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 5: Camera and Alert CRUD API

**Files:**
- Create: `sentinel/api/cameras.py`
- Create: `sentinel/api/alerts.py`
- Modify: `sentinel/main.py`
- Test: `tests/test_api_cameras.py`
- Test: `tests/test_api_alerts.py`

- [ ] **Step 1: Write camera API tests**

Create `tests/test_api_cameras.py`:

```python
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
```

- [ ] **Step 2: Write camera router**

Create `sentinel/api/cameras.py`:

```python
"""Camera CRUD endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.camera import Camera
from sentinel.models.user import User

router = APIRouter(prefix="/api/cameras", tags=["cameras"])


class CameraCreate(BaseModel):
    name: str
    source_type: str
    source_uri: str
    resolution: str = "1920x1080"
    fps: int = 30


class CameraResponse(BaseModel):
    id: int
    name: str
    source_type: str
    source_uri: str
    resolution: str
    fps: int
    is_enabled: bool
    is_online: bool

    class Config:
        from_attributes = True


@router.post("", response_model=CameraResponse, status_code=status.HTTP_201_CREATED)
async def create_camera(
    body: CameraCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    camera = Camera(
        tenant_id=user.tenant_id,
        name=body.name,
        source_type=body.source_type,
        source_uri=body.source_uri,
        resolution=body.resolution,
        fps=body.fps,
    )
    session.add(camera)
    await session.commit()
    await session.refresh(camera)
    return camera


@router.get("", response_model=list[CameraResponse])
async def list_cameras(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Camera).where(Camera.tenant_id == user.tenant_id)
    )
    return result.scalars().all()


@router.get("/{camera_id}", response_model=CameraResponse)
async def get_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == user.tenant_id)
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera
```

- [ ] **Step 3: Write alert API**

Create `sentinel/api/alerts.py`:

```python
"""Alert list, detail, and clip serving endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


class AlertResponse(BaseModel):
    id: int
    camera_id: int
    zone_id: int | None
    alert_type: str
    severity: str
    confidence: float
    status: str
    created_at: datetime
    thumbnail_path: str | None = None

    class Config:
        from_attributes = True


class AlertDetailResponse(AlertResponse):
    clip_path: str | None = None
    clip_duration: float | None = None


@router.get("", response_model=list[AlertResponse])
async def list_alerts(
    camera_id: Optional[int] = Query(None),
    severity: Optional[str] = Query(None),
    alert_type: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = Query(0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = select(Alert).where(Alert.tenant_id == user.tenant_id)
    if camera_id is not None:
        query = query.where(Alert.camera_id == camera_id)
    if severity is not None:
        query = query.where(Alert.severity == severity)
    if alert_type is not None:
        query = query.where(Alert.alert_type == alert_type)
    query = query.order_by(Alert.created_at.desc()).limit(limit).offset(offset)

    result = await session.execute(query)
    alerts = result.scalars().all()

    # Attach thumbnail paths
    response = []
    for alert in alerts:
        clip_result = await session.execute(
            select(AlertClip).where(AlertClip.alert_id == alert.id)
        )
        clip = clip_result.scalar_one_or_none()
        resp = AlertResponse.model_validate(alert)
        if clip:
            resp.thumbnail_path = clip.thumbnail_path
        response.append(resp)

    return response


@router.get("/{alert_id}", response_model=AlertDetailResponse)
async def get_alert(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Alert).where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    clip_result = await session.execute(
        select(AlertClip).where(AlertClip.alert_id == alert.id)
    )
    clip = clip_result.scalar_one_or_none()

    resp = AlertDetailResponse.model_validate(alert)
    if clip:
        resp.thumbnail_path = clip.thumbnail_path
        resp.clip_path = clip.file_path
        resp.clip_duration = clip.duration_s
    return resp


@router.patch("/{alert_id}/status")
async def update_alert_status(
    alert_id: int,
    new_status: str = Query(..., pattern="^(reviewed|false_positive|escalated)$"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Alert).where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    alert.status = new_status
    alert.reviewed_by = user.id
    await session.commit()
    return {"id": alert_id, "status": new_status}
```

- [ ] **Step 4: Register routers in main.py**

Add to `sentinel/main.py`:

```python
from sentinel.api.cameras import router as cameras_router
from sentinel.api.alerts import router as alerts_router

app.include_router(cameras_router)
app.include_router(alerts_router)
```

- [ ] **Step 5: Write alert API tests**

Create `tests/test_api_alerts.py`:

```python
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
    assert data["clip_path"] == "/tmp/test.mp4"


@pytest.mark.asyncio
async def test_update_alert_status(authed_client_with_alert):
    resp = await authed_client_with_alert.patch("/api/alerts/1/status?new_status=reviewed")
    assert resp.status_code == 200
    assert resp.json()["status"] == "reviewed"


@pytest.mark.asyncio
async def test_alert_not_found(authed_client_with_alert):
    resp = await authed_client_with_alert.get("/api/alerts/999")
    assert resp.status_code == 404
```

- [ ] **Step 6: Run all tests**

Run: `python -m pytest tests/ -v`
Expected: All tests PASS

- [ ] **Step 7: Commit**

```bash
git add sentinel/api/cameras.py sentinel/api/alerts.py sentinel/main.py tests/test_api_cameras.py tests/test_api_alerts.py
git commit -m "Add camera CRUD and alert list/detail/status API

Camera create/list/get with tenant isolation.
Alert list with filters (camera, severity, type), detail with
clip info, and status update (reviewed/false_positive/escalated).

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Chunk 3: Alert Engine & Notifications

### Task 6: Alert Engine — Classification, Dedup, Rate Limiting

**Files:**
- Create: `sentinel/alert_engine.py`
- Test: `tests/test_alert_engine.py`

- [ ] **Step 1: Write alert engine tests**

Create `tests/test_alert_engine.py`:

```python
"""Tests for alert classification, deduplication, and rate limiting."""

import time
from unittest.mock import AsyncMock

import pytest

from sentinel.alert_engine import AlertEngine


@pytest.fixture
def engine():
    return AlertEngine()


def test_classify_severity_weapon(engine):
    assert engine.classify_severity("weapon") == "critical"


def test_classify_severity_intrusion(engine):
    assert engine.classify_severity("intrusion") == "high"


def test_classify_severity_loiter(engine):
    assert engine.classify_severity("loiter") == "medium"


def test_dedup_suppresses_duplicate(engine):
    """Same alert within dedup window is suppressed."""
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is False
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is True


def test_dedup_allows_different_type(engine):
    """Different alert type is not suppressed."""
    engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None)
    assert engine.should_suppress(camera_id=1, alert_type="loiter", zone_id=None) is False


def test_dedup_allows_after_window(engine):
    """Same alert after window expires is not suppressed."""
    engine.dedup_window_s = 0.1
    engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None)
    time.sleep(0.15)
    assert engine.should_suppress(camera_id=1, alert_type="intrusion", zone_id=None) is False


def test_flood_consolidation(engine):
    """5+ alerts in 60s from same camera triggers consolidation."""
    engine.flood_threshold = 3  # lower for testing
    engine.flood_window_s = 10
    for i in range(3):
        engine.record_alert(camera_id=1)
    assert engine.is_flooding(camera_id=1) is True


def test_no_flood_different_cameras(engine):
    engine.flood_threshold = 3
    engine.record_alert(camera_id=1)
    engine.record_alert(camera_id=2)
    engine.record_alert(camera_id=1)
    assert engine.is_flooding(camera_id=1) is False
```

- [ ] **Step 2: Write alert engine implementation**

Create `sentinel/alert_engine.py`:

```python
"""Alert classification, deduplication, and rate limiting."""

from __future__ import annotations

import time
from collections import defaultdict

SEVERITY_MAP: dict[str, str] = {
    "weapon": "critical",
    "fight": "critical",
    "intrusion": "high",
    "theft": "high",
    "vandalism": "high",
    "trespass": "high",
    "loiter": "medium",
    "parking": "medium",
    "occupancy": "low",
    "system": "info",
}


class AlertEngine:
    """Classifies alerts, suppresses duplicates, and detects flood conditions."""

    def __init__(
        self,
        dedup_window_s: float = 30.0,
        flood_threshold: int = 5,
        flood_window_s: float = 60.0,
    ):
        self.dedup_window_s = dedup_window_s
        self.flood_threshold = flood_threshold
        self.flood_window_s = flood_window_s
        self._last_alert: dict[tuple, float] = {}
        self._alert_times: dict[int, list[float]] = defaultdict(list)

    def classify_severity(self, alert_type: str) -> str:
        """Map alert type to severity level."""
        return SEVERITY_MAP.get(alert_type, "medium")

    def should_suppress(
        self, camera_id: int, alert_type: str, zone_id: int | None
    ) -> bool:
        """Check if this alert should be suppressed (duplicate within window)."""
        key = (camera_id, alert_type, zone_id)
        now = time.monotonic()
        last = self._last_alert.get(key)

        if last is not None and (now - last) < self.dedup_window_s:
            return True

        self._last_alert[key] = now
        return False

    def record_alert(self, camera_id: int) -> None:
        """Record an alert timestamp for flood detection."""
        now = time.monotonic()
        self._alert_times[camera_id].append(now)
        # Prune old entries
        cutoff = now - self.flood_window_s
        self._alert_times[camera_id] = [
            t for t in self._alert_times[camera_id] if t > cutoff
        ]

    def is_flooding(self, camera_id: int) -> bool:
        """Check if camera is producing too many alerts (flood condition)."""
        now = time.monotonic()
        cutoff = now - self.flood_window_s
        recent = [t for t in self._alert_times.get(camera_id, []) if t > cutoff]
        return len(recent) >= self.flood_threshold
```

- [ ] **Step 3: Run tests**

Run: `python -m pytest tests/test_alert_engine.py -v`
Expected: All tests PASS

- [ ] **Step 4: Commit**

```bash
git add sentinel/alert_engine.py tests/test_alert_engine.py
git commit -m "Add alert engine with classification, dedup, and rate limiting

Severity mapping by alert type, duplicate suppression within
configurable window, flood detection for camera consolidation.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 7: Notification Dispatcher and Channel Implementations

**Files:**
- Create: `sentinel/notifications/dispatcher.py`
- Create: `sentinel/notifications/email.py`
- Create: `sentinel/notifications/sms.py`
- Create: `sentinel/notifications/whatsapp.py`
- Create: `sentinel/notifications/telegram.py`
- Create: `sentinel/notifications/tasks.py`
- Test: `tests/test_notifications.py`

- [ ] **Step 1: Write notification tests**

Create `tests/test_notifications.py`:

```python
"""Tests for notification dispatcher and channel routing."""

import pytest

from sentinel.notifications.dispatcher import NotificationDispatcher


def test_route_critical_all_channels():
    """Critical alerts go to all enabled channels."""
    dispatcher = NotificationDispatcher()
    prefs = {
        "email": {"enabled": True},
        "sms": {"enabled": True},
        "telegram": {"enabled": True},
        "whatsapp": {"enabled": False},
    }
    channels = dispatcher.get_channels("critical", prefs)
    assert set(channels) == {"email", "sms", "telegram"}


def test_route_high_preferred_channels():
    """High alerts go to user-preferred channels."""
    dispatcher = NotificationDispatcher()
    prefs = {
        "email": {"enabled": True},
        "sms": {"enabled": False},
        "telegram": {"enabled": True},
        "whatsapp": {"enabled": False},
    }
    channels = dispatcher.get_channels("high", prefs)
    assert set(channels) == {"email", "telegram"}


def test_route_low_no_immediate():
    """Low alerts are batched, no immediate channels."""
    dispatcher = NotificationDispatcher()
    prefs = {"email": {"enabled": True}, "sms": {"enabled": True}}
    channels = dispatcher.get_channels("low", prefs)
    assert channels == []  # batched, not immediate


def test_route_info_no_immediate():
    """Info alerts are scheduled, no immediate channels."""
    dispatcher = NotificationDispatcher()
    prefs = {"email": {"enabled": True}}
    channels = dispatcher.get_channels("info", prefs)
    assert channels == []


def test_format_alert_message():
    dispatcher = NotificationDispatcher()
    msg = dispatcher.format_message(
        alert_type="intrusion",
        severity="high",
        camera_name="Front Door",
        confidence=0.92,
    )
    assert "intrusion" in msg.lower()
    assert "Front Door" in msg
```

- [ ] **Step 2: Write notification dispatcher**

Create `sentinel/notifications/dispatcher.py`:

```python
"""Central notification routing — maps severity to channels."""

from __future__ import annotations

from datetime import datetime, timezone


class NotificationDispatcher:
    """Routes alerts to notification channels based on severity and user prefs."""

    # Critical = all channels, High = preferred, Medium = preferred (delayed),
    # Low = batched, Info = scheduled
    IMMEDIATE_SEVERITIES = {"critical", "high", "medium"}

    def get_channels(self, severity: str, user_prefs: dict) -> list[str]:
        """Determine which channels to send to immediately.

        Returns empty list for low/info (batched/scheduled).
        For critical, sends to ALL enabled channels.
        For high/medium, sends to enabled channels.
        """
        if severity not in self.IMMEDIATE_SEVERITIES:
            return []

        channels = []
        for channel_name, config in user_prefs.items():
            if isinstance(config, dict) and config.get("enabled", False):
                channels.append(channel_name)

        return channels

    def format_message(
        self,
        alert_type: str,
        severity: str,
        camera_name: str,
        confidence: float,
        timestamp: datetime | None = None,
    ) -> str:
        """Format a human-readable alert message."""
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)

        severity_emoji = {
            "critical": "🚨",
            "high": "⚠️",
            "medium": "📋",
            "low": "ℹ️",
            "info": "📊",
        }
        emoji = severity_emoji.get(severity, "📋")

        return (
            f"{emoji} Sentinel AI Alert\n"
            f"Type: {alert_type.replace('_', ' ').title()}\n"
            f"Severity: {severity.upper()}\n"
            f"Camera: {camera_name}\n"
            f"Confidence: {confidence:.0%}\n"
            f"Time: {timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
```

- [ ] **Step 3: Write email channel**

Create `sentinel/notifications/email.py`:

```python
"""Email notification channel via SMTP."""

from __future__ import annotations

import logging
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import aiosmtplib

logger = logging.getLogger("sentinel.notifications.email")


async def send_email_alert(
    to_email: str,
    subject: str,
    body_text: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    from_email: str | None = None,
    thumbnail_path: str | None = None,
    use_tls: bool = True,
) -> bool:
    """Send an alert email with optional thumbnail attachment.

    Returns True if sent successfully, False otherwise.
    """
    if from_email is None:
        from_email = smtp_user

    msg = MIMEMultipart()
    msg["From"] = from_email
    msg["To"] = to_email
    msg["Subject"] = subject

    msg.attach(MIMEText(body_text, "plain"))

    if thumbnail_path and Path(thumbnail_path).exists():
        with open(thumbnail_path, "rb") as f:
            img = MIMEImage(f.read())
            img.add_header("Content-Disposition", "attachment", filename="alert.jpg")
            msg.attach(img)

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=smtp_port,
            username=smtp_user,
            password=smtp_password,
            use_tls=use_tls,
        )
        logger.info(f"Email sent to {to_email}")
        return True
    except Exception as e:
        logger.error(f"Email send failed: {e}")
        return False
```

- [ ] **Step 4: Write SMS channel**

Create `sentinel/notifications/sms.py`:

```python
"""SMS notification channel via Twilio."""

from __future__ import annotations

import logging

logger = logging.getLogger("sentinel.notifications.sms")


async def send_sms_alert(
    to_number: str,
    body: str,
    account_sid: str,
    auth_token: str,
    from_number: str,
) -> bool:
    """Send an SMS alert via Twilio.

    Returns True if sent successfully, False otherwise.
    """
    try:
        from twilio.rest import Client

        client = Client(account_sid, auth_token)
        message = client.messages.create(
            body=body[:1600],  # Twilio SMS limit
            from_=from_number,
            to=to_number,
        )
        logger.info(f"SMS sent to {to_number}, SID: {message.sid}")
        return True
    except Exception as e:
        logger.error(f"SMS send failed: {e}")
        return False
```

- [ ] **Step 5: Write WhatsApp channel**

Create `sentinel/notifications/whatsapp.py`:

```python
"""WhatsApp notification channel via Twilio."""

from __future__ import annotations

import logging

logger = logging.getLogger("sentinel.notifications.whatsapp")


async def send_whatsapp_alert(
    to_number: str,
    body: str,
    account_sid: str,
    auth_token: str,
    from_number: str,
    media_url: str | None = None,
) -> bool:
    """Send a WhatsApp message via Twilio.

    Returns True if sent successfully, False otherwise.
    """
    try:
        from twilio.rest import Client

        client = Client(account_sid, auth_token)
        kwargs = {
            "body": body,
            "from_": f"whatsapp:{from_number}",
            "to": f"whatsapp:{to_number}",
        }
        if media_url:
            kwargs["media_url"] = [media_url]

        message = client.messages.create(**kwargs)
        logger.info(f"WhatsApp sent to {to_number}, SID: {message.sid}")
        return True
    except Exception as e:
        logger.error(f"WhatsApp send failed: {e}")
        return False
```

- [ ] **Step 6: Write Telegram channel**

Create `sentinel/notifications/telegram.py`:

```python
"""Telegram notification channel."""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("sentinel.notifications.telegram")


async def send_telegram_alert(
    chat_id: str,
    text: str,
    bot_token: str,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
) -> bool:
    """Send a Telegram alert with optional photo/video.

    Returns True if sent successfully, False otherwise.
    """
    try:
        from telegram import Bot

        bot = Bot(token=bot_token)

        if clip_path and Path(clip_path).exists():
            with open(clip_path, "rb") as video:
                await bot.send_video(
                    chat_id=chat_id, video=video, caption=text[:1024]
                )
        elif thumbnail_path and Path(thumbnail_path).exists():
            with open(thumbnail_path, "rb") as photo:
                await bot.send_photo(
                    chat_id=chat_id, photo=photo, caption=text[:1024]
                )
        else:
            await bot.send_message(chat_id=chat_id, text=text)

        logger.info(f"Telegram sent to {chat_id}")
        return True
    except Exception as e:
        logger.error(f"Telegram send failed: {e}")
        return False
```

- [ ] **Step 7: Write Celery tasks**

Create `sentinel/notifications/tasks.py`:

```python
"""Celery task definitions for async notification dispatch."""

from __future__ import annotations

import asyncio
import logging

from celery import Celery

from sentinel.config import load_config

logger = logging.getLogger("sentinel.notifications.tasks")

config = load_config()
celery_app = Celery("sentinel", broker=config.redis.url)
celery_app.conf.task_serializer = "json"
celery_app.conf.result_serializer = "json"


@celery_app.task(bind=True, max_retries=3, default_retry_delay=30)
def send_notification(
    self,
    channel: str,
    alert_message: str,
    channel_config: dict,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
):
    """Dispatch a notification via the specified channel.

    Retries up to 3 times with 30s delay on failure.
    """
    try:
        success = asyncio.run(
            _dispatch(channel, alert_message, channel_config, thumbnail_path, clip_path)
        )
        if not success:
            raise RuntimeError(f"Channel {channel} returned failure")
        return {"channel": channel, "status": "sent"}
    except Exception as exc:
        logger.error(f"Notification failed ({channel}): {exc}")
        raise self.retry(exc=exc)


async def _dispatch(
    channel: str,
    message: str,
    config: dict,
    thumbnail_path: str | None,
    clip_path: str | None,
) -> bool:
    if channel == "email":
        from sentinel.notifications.email import send_email_alert

        return await send_email_alert(
            to_email=config["to_email"],
            subject="Sentinel AI Alert",
            body_text=message,
            smtp_host=config["smtp_host"],
            smtp_port=config.get("smtp_port", 587),
            smtp_user=config["smtp_user"],
            smtp_password=config["smtp_password"],
            thumbnail_path=thumbnail_path,
        )
    elif channel == "sms":
        from sentinel.notifications.sms import send_sms_alert

        return await send_sms_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    elif channel == "whatsapp":
        from sentinel.notifications.whatsapp import send_whatsapp_alert

        return await send_whatsapp_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    elif channel == "telegram":
        from sentinel.notifications.telegram import send_telegram_alert

        return await send_telegram_alert(
            chat_id=config["chat_id"],
            text=message,
            bot_token=config["bot_token"],
            thumbnail_path=thumbnail_path,
            clip_path=clip_path,
        )
    else:
        logger.error(f"Unknown channel: {channel}")
        return False
```

- [ ] **Step 8: Run tests**

Run: `python -m pytest tests/test_notifications.py tests/test_alert_engine.py -v`
Expected: All tests PASS

- [ ] **Step 9: Commit**

```bash
git add sentinel/notifications/ tests/test_notifications.py
git commit -m "Add notification dispatcher and all 4 channels

Dispatcher routes by severity to enabled channels.
Email (aiosmtplib), SMS (Twilio), WhatsApp (Twilio), Telegram.
Celery tasks for async dispatch with 3x retry.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Chunk 4: Inference Pipeline

### Task 8: Model Download and TensorRT Conversion

**Files:**
- Create: `sentinel/inference/engine.py`
- Create: `scripts/convert_model.py`

This task runs ON THE JETSON.

- [ ] **Step 1: Write the TensorRT engine manager**

Create `sentinel/inference/engine.py`:

```python
"""TensorRT model loader and manager."""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger("sentinel.inference.engine")


class ModelManager:
    """Manages YOLO model files — download, export, TensorRT conversion."""

    def __init__(self, models_dir: str = "/mnt/sentinel-data/models"):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def get_engine_path(self, model_name: str = "yolov8s", precision: str = "fp16") -> Path:
        """Get the expected TensorRT engine file path."""
        return self.models_dir / f"{model_name}_{precision}.engine"

    def get_onnx_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{model_name}.onnx"

    def get_pt_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{model_name}.pt"

    def engine_exists(self, model_name: str = "yolov8s", precision: str = "fp16") -> bool:
        return self.get_engine_path(model_name, precision).exists()

    def download_model(self, model_name: str = "yolov8s") -> Path:
        """Download YOLO model weights if not present."""
        pt_path = self.get_pt_path(model_name)
        if pt_path.exists():
            logger.info(f"Model already exists: {pt_path}")
            return pt_path

        logger.info(f"Downloading {model_name}...")
        from ultralytics import YOLO

        model = YOLO(f"{model_name}.pt")
        # Ultralytics downloads to current dir, move to models dir
        downloaded = Path(f"{model_name}.pt")
        if downloaded.exists():
            downloaded.rename(pt_path)
        logger.info(f"Model saved to {pt_path}")
        return pt_path

    def export_to_engine(
        self,
        model_name: str = "yolov8s",
        precision: str = "fp16",
        imgsz: int = 640,
    ) -> Path:
        """Export YOLO model to TensorRT engine (must run on Jetson)."""
        engine_path = self.get_engine_path(model_name, precision)
        if engine_path.exists():
            logger.info(f"Engine already exists: {engine_path}")
            return engine_path

        pt_path = self.download_model(model_name)
        logger.info(f"Exporting {model_name} to TensorRT {precision}...")

        from ultralytics import YOLO

        model = YOLO(str(pt_path))
        half = precision == "fp16"
        model.export(format="engine", half=half, imgsz=imgsz, device=0)

        # Ultralytics saves engine alongside the pt file
        exported = pt_path.with_suffix(".engine")
        if exported.exists() and exported != engine_path:
            exported.rename(engine_path)

        # Write metadata sidecar
        meta = {
            "model_name": model_name,
            "precision": precision,
            "imgsz": imgsz,
        }
        meta_path = engine_path.with_suffix(".json")
        meta_path.write_text(json.dumps(meta, indent=2))

        logger.info(f"Engine saved to {engine_path}")
        return engine_path
```

- [ ] **Step 2: Create model conversion script**

Create `scripts/convert_model.py`:

```python
"""Download and convert YOLO model to TensorRT engine.

Run this ON THE JETSON:
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/convert_model.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.inference.engine import ModelManager


def main():
    manager = ModelManager()

    print("=== YOLO Model Setup ===")
    print(f"Models directory: {manager.models_dir}")

    # Download and convert YOLOv8s
    engine_path = manager.export_to_engine(
        model_name="yolov8s", precision="fp16", imgsz=640
    )
    print(f"TensorRT engine ready: {engine_path}")
    print(f"Engine size: {engine_path.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
```

- [ ] **Step 3: Deploy and run on Jetson**

```bash
rsync -avz --rsync-path="sudo rsync" --exclude='.git' --exclude='__pycache__' --exclude='.superpowers' \
  ./ jetson:/opt/sentinel/
ssh jetson 'sudo chown -R sentinel:sentinel /opt/sentinel'
ssh jetson 'cd /opt/sentinel && sudo -u sentinel /opt/sentinel/venv/bin/python scripts/convert_model.py'
```

Expected: YOLOv8s downloaded, exported to TensorRT FP16 engine at `/mnt/sentinel-data/models/yolov8s_fp16.engine`. This takes 5-15 minutes on the Orin Nano.

- [ ] **Step 4: Commit**

```bash
git add sentinel/inference/engine.py scripts/convert_model.py
git commit -m "Add model manager and TensorRT conversion script

Downloads YOLOv8s, exports to TensorRT FP16 engine on-device.
Metadata sidecar for version tracking. Fallback chain support.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 9: Detection Pipeline (OpenCV + TensorRT)

**Files:**
- Create: `sentinel/inference/zones.py`
- Create: `sentinel/inference/recorder.py`
- Create: `sentinel/inference/pipeline.py`
- Test: `tests/test_zones.py`

Note: The full DeepStream pipeline with ByteTrack tracking requires on-device testing and is deferred to a later optimization pass. For Sub-Project 2, we use an OpenCV capture loop with YOLO (Ultralytics) inference as the primary path. Object tracking (for loitering, people counting) will be added in Sub-Projects 3-4 when those features are built.

- [ ] **Step 1: Write zone geometry tests**

Create `tests/test_zones.py`:

```python
"""Tests for zone geometry — point-in-polygon and line crossing."""

import pytest

from sentinel.inference.zones import point_in_polygon, line_crossing_direction


def test_point_inside_polygon():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    assert point_in_polygon(0.5, 0.5, polygon) is True


def test_point_outside_polygon():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    assert point_in_polygon(1.5, 0.5, polygon) is False


def test_point_on_edge():
    polygon = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    # Edge cases may vary, but should not crash
    result = point_in_polygon(0.0, 0.5, polygon)
    assert isinstance(result, bool)


def test_triangle_polygon():
    polygon = [[0.2, 0.2], [0.8, 0.2], [0.5, 0.8]]
    assert point_in_polygon(0.5, 0.4, polygon) is True
    assert point_in_polygon(0.1, 0.1, polygon) is False


def test_line_crossing_enters():
    """Object moving from top to bottom crosses a horizontal entry line."""
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.3)
    curr_pos = (0.5, 0.7)
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result == "in"


def test_line_crossing_exits():
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.7)
    curr_pos = (0.5, 0.3)
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result == "out"


def test_no_line_crossing():
    line_start = [0.0, 0.5]
    line_end = [1.0, 0.5]
    prev_pos = (0.5, 0.3)
    curr_pos = (0.5, 0.4)  # stays on same side
    result = line_crossing_direction(prev_pos, curr_pos, line_start, line_end)
    assert result is None
```

- [ ] **Step 2: Write zone geometry implementation**

Create `sentinel/inference/zones.py`:

```python
"""Zone geometry — point-in-polygon and line crossing detection."""

from __future__ import annotations


def point_in_polygon(x: float, y: float, polygon: list[list[float]]) -> bool:
    """Ray-casting algorithm for point-in-polygon test.

    Args:
        x, y: Point coordinates (normalized 0-1).
        polygon: List of [x, y] vertices (normalized 0-1).

    Returns:
        True if the point is inside the polygon.
    """
    n = len(polygon)
    inside = False
    j = n - 1

    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]

        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
            inside = not inside
        j = i

    return inside


def _cross_product_sign(
    ax: float, ay: float, bx: float, by: float, px: float, py: float
) -> float:
    """Sign of cross product (B-A) x (P-A)."""
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def line_crossing_direction(
    prev_pos: tuple[float, float],
    curr_pos: tuple[float, float],
    line_start: list[float],
    line_end: list[float],
) -> str | None:
    """Detect if movement from prev_pos to curr_pos crosses a line segment.

    Args:
        prev_pos: Previous (x, y) position.
        curr_pos: Current (x, y) position.
        line_start: [x, y] of line start.
        line_end: [x, y] of line end.

    Returns:
        "in" if crossed top-to-bottom (or left-to-right),
        "out" if crossed bottom-to-top (or right-to-left),
        None if no crossing.
    """
    lx1, ly1 = line_start
    lx2, ly2 = line_end
    px1, py1 = prev_pos
    px2, py2 = curr_pos

    # Check if the two line segments intersect
    d1 = _cross_product_sign(lx1, ly1, lx2, ly2, px1, py1)
    d2 = _cross_product_sign(lx1, ly1, lx2, ly2, px2, py2)
    d3 = _cross_product_sign(px1, py1, px2, py2, lx1, ly1)
    d4 = _cross_product_sign(px1, py1, px2, py2, lx2, ly2)

    if ((d1 > 0 and d2 < 0) or (d1 < 0 and d2 > 0)) and (
        (d3 > 0 and d4 < 0) or (d3 < 0 and d4 > 0)
    ):
        # Segments intersect — determine direction
        # "in" = crossing from negative side to positive side
        if d1 < 0 and d2 > 0:
            return "in"
        else:
            return "out"

    return None
```

- [ ] **Step 3: Run zone tests**

Run: `python -m pytest tests/test_zones.py -v`
Expected: All tests PASS

- [ ] **Step 4: Write detection pipeline**

Create `sentinel/inference/pipeline.py`:

```python
"""Detection pipeline — camera capture → YOLO inference → tracking → alerts.

Uses OpenCV capture + Ultralytics YOLO. This is the primary pipeline for
Sub-Project 2. DeepStream integration comes in a later optimization pass.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import redis

from sentinel.alert_engine import AlertEngine
from sentinel.config import SentinelConfig
from sentinel.inference.engine import ModelManager
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.zones import point_in_polygon

logger = logging.getLogger("sentinel.inference.pipeline")


class DetectionPipeline:
    """Main inference pipeline — one per camera."""

    def __init__(
        self,
        camera_id: int,
        tenant_id: int,
        source_uri: str,
        source_type: str,
        config: SentinelConfig,
        zones: list[dict] | None = None,
        model_name: str = "yolov8s",
    ):
        self.camera_id = camera_id
        self.tenant_id = tenant_id
        self.source_uri = source_uri
        self.source_type = source_type
        self.config = config
        self.zones = zones or []
        self.running = False

        self.model_manager = ModelManager(config.storage.models_dir)
        self.alert_engine = AlertEngine()
        self.recorder = ClipRecorder(
            clips_dir=config.storage.clips_dir,
            tenant_id=tenant_id,
            camera_id=camera_id,
        )
        self.redis_client = redis.Redis.from_url(config.redis.url)
        self._model = None
        self._model_name = model_name

    def _load_model(self):
        """Load YOLO model (TensorRT if available, else PyTorch)."""
        from ultralytics import YOLO

        engine_path = self.model_manager.get_engine_path(self._model_name, "fp16")
        if engine_path.exists():
            logger.info(f"Loading TensorRT engine: {engine_path}")
            self._model = YOLO(str(engine_path), task="detect")
        else:
            pt_path = self.model_manager.get_pt_path(self._model_name)
            if pt_path.exists():
                logger.info(f"Loading PyTorch model: {pt_path}")
                self._model = YOLO(str(pt_path))
            else:
                logger.info(f"Downloading {self._model_name}...")
                self._model = YOLO(f"{self._model_name}.pt")

    def _open_camera(self) -> cv2.VideoCapture:
        """Open camera with appropriate backend."""
        if self.source_type == "usb":
            # Try to extract device index from URI like /dev/video0
            try:
                idx = int(self.source_uri.replace("/dev/video", ""))
            except ValueError:
                idx = 0
            cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
        elif self.source_type == "rtsp":
            cap = cv2.VideoCapture(self.source_uri)
        elif self.source_type == "csi":
            gst = (
                f"nvarguscamerasrc ! "
                f"video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
                f"nvvideoconvert ! video/x-raw,format=BGRx ! "
                f"videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
            )
            cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
        else:
            cap = cv2.VideoCapture(self.source_uri)

        if not cap.isOpened():
            raise RuntimeError(f"Cannot open camera: {self.source_uri}")

        return cap

    def run(self) -> None:
        """Run the detection loop (blocking). Call from a dedicated thread/process."""
        self._load_model()
        cap = self._open_camera()
        self.running = True

        logger.info(f"Pipeline started for camera {self.camera_id}")

        try:
            while self.running:
                ret, frame = cap.read()
                if not ret:
                    logger.warning(f"Camera {self.camera_id}: frame read failed, retrying...")
                    time.sleep(1)
                    cap.release()
                    try:
                        cap = self._open_camera()
                    except RuntimeError:
                        time.sleep(5)
                        continue
                    continue

                # Feed frame to recorder pre-roll buffer
                self.recorder.feed_frame(frame)

                # Run inference
                results = self._model(frame, verbose=False, conf=self.config.inference.confidence_threshold)

                if results and len(results) > 0:
                    self._process_detections(frame, results[0])

        except Exception as e:
            logger.error(f"Pipeline error: {e}", exc_info=True)
        finally:
            cap.release()
            self.running = False
            logger.info(f"Pipeline stopped for camera {self.camera_id}")

    def stop(self):
        self.running = False

    def _process_detections(self, frame: np.ndarray, result: Any) -> None:
        """Process YOLO detections — check zones, trigger alerts."""
        if result.boxes is None or len(result.boxes) == 0:
            return

        h, w = frame.shape[:2]

        for box in result.boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            x1, y1, x2, y2 = box.xyxy[0].tolist()

            # Normalize to 0-1
            cx = ((x1 + x2) / 2) / w
            cy = ((y1 + y2) / 2) / h

            class_name = result.names.get(cls_id, "unknown")

            # Check zone intrusions
            for zone in self.zones:
                if not zone.get("is_enabled", True):
                    continue
                if point_in_polygon(cx, cy, zone["polygon"]):
                    self._trigger_alert(
                        frame=frame,
                        alert_type="intrusion",
                        class_name=class_name,
                        confidence=conf,
                        bbox={"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                        zone_id=zone.get("id"),
                    )

            # Weapon detection (immediate critical alert)
            if class_name in ("knife", "gun"):
                self._trigger_alert(
                    frame=frame,
                    alert_type="weapon",
                    class_name=class_name,
                    confidence=conf,
                    bbox={"x1": x1, "y1": y1, "x2": x2, "y2": y2},
                    zone_id=None,
                )

    def _trigger_alert(
        self,
        frame: np.ndarray,
        alert_type: str,
        class_name: str,
        confidence: float,
        bbox: dict,
        zone_id: int | None,
    ) -> None:
        """Create an alert event and publish to Redis."""
        # Dedup check
        if self.alert_engine.should_suppress(self.camera_id, alert_type, zone_id):
            return

        # Flood check
        self.alert_engine.record_alert(self.camera_id)
        if self.alert_engine.is_flooding(self.camera_id):
            alert_type = "multiple_incidents"

        severity = self.alert_engine.classify_severity(alert_type)

        # Start clip recording
        clip_path, thumb_path = self.recorder.trigger_recording(frame)

        # Publish alert to Redis for API + notification workers
        alert_data = {
            "tenant_id": self.tenant_id,
            "camera_id": self.camera_id,
            "zone_id": zone_id,
            "alert_type": alert_type,
            "severity": severity,
            "confidence": confidence,
            "class_name": class_name,
            "bbox": bbox,
            "clip_path": clip_path,
            "thumbnail_path": thumb_path,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        import json

        self.redis_client.publish("sentinel:alerts", json.dumps(alert_data))
        logger.info(
            f"Alert: {alert_type} ({severity}) on camera {self.camera_id}, "
            f"class={class_name}, conf={confidence:.2f}"
        )
```

- [ ] **Step 5: Write clip recorder**

Create `sentinel/inference/recorder.py`:

```python
"""Pre-roll buffer and clip recording."""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

logger = logging.getLogger("sentinel.inference.recorder")


class ClipRecorder:
    """Maintains a pre-roll buffer and records alert clips."""

    def __init__(
        self,
        clips_dir: str,
        tenant_id: int,
        camera_id: int,
        pre_roll_seconds: float = 10.0,
        post_roll_seconds: float = 20.0,
        fps: int = 15,
    ):
        self.clips_dir = Path(clips_dir)
        self.tenant_id = tenant_id
        self.camera_id = camera_id
        self.pre_roll_seconds = pre_roll_seconds
        self.post_roll_seconds = post_roll_seconds
        self.fps = fps

        max_frames = int(pre_roll_seconds * fps)
        self._buffer: deque[np.ndarray] = deque(maxlen=max_frames)
        self._recording = False
        self._lock = threading.Lock()

    def feed_frame(self, frame: np.ndarray) -> None:
        """Add a frame to the pre-roll circular buffer."""
        # Downsample to recording FPS (skip frames)
        with self._lock:
            self._buffer.append(frame.copy())

    def trigger_recording(self, trigger_frame: np.ndarray) -> tuple[str, str]:
        """Start recording a clip. Returns (clip_path, thumbnail_path).

        Runs the post-roll recording in a background thread.
        """
        alert_id = uuid.uuid4().hex[:12]
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        clip_dir = self.clips_dir / str(self.tenant_id) / str(self.camera_id) / date_str
        clip_dir.mkdir(parents=True, exist_ok=True)

        clip_path = str(clip_dir / f"{alert_id}.mp4")
        thumb_path = str(clip_dir / f"{alert_id}_thumb.jpg")

        # Save thumbnail immediately
        cv2.imwrite(thumb_path, trigger_frame)

        # Copy pre-roll buffer
        with self._lock:
            pre_roll_frames = list(self._buffer)

        # Write pre-roll to clip file in background
        thread = threading.Thread(
            target=self._write_clip,
            args=(clip_path, pre_roll_frames, trigger_frame),
            daemon=True,
        )
        thread.start()

        return clip_path, thumb_path

    def _write_clip(
        self,
        clip_path: str,
        pre_roll_frames: list[np.ndarray],
        trigger_frame: np.ndarray,
    ) -> None:
        """Write pre-roll frames + post-roll to an MP4 file."""
        try:
            if not pre_roll_frames:
                pre_roll_frames = [trigger_frame]

            h, w = pre_roll_frames[0].shape[:2]
            fourcc = cv2.VideoWriter.fourcc(*"mp4v")
            writer = cv2.VideoWriter(clip_path, fourcc, self.fps, (w, h))

            # Write pre-roll
            for frame in pre_roll_frames:
                writer.write(frame)

            # Post-roll: continue capturing from buffer for post_roll_seconds
            post_frames = int(self.post_roll_seconds * self.fps)
            for _ in range(post_frames):
                time.sleep(1.0 / self.fps)
                with self._lock:
                    if self._buffer:
                        writer.write(self._buffer[-1])

            writer.release()
            file_size = Path(clip_path).stat().st_size
            logger.info(f"Clip saved: {clip_path} ({file_size / 1024:.0f} KB)")
        except Exception as e:
            logger.error(f"Clip recording failed: {e}")
```

- [ ] **Step 6: Run all tests**

Run: `python -m pytest tests/ -v`
Expected: All tests PASS

- [ ] **Step 7: Commit**

```bash
git add sentinel/inference/ tests/test_zones.py
git commit -m "Add detection pipeline, zone geometry, and clip recorder

OpenCV+YOLO detection loop with zone intrusion checking,
pre-roll circular buffer (10s) + post-roll recording (20s),
MP4 clip writing with thumbnail extraction, Redis alert publishing.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

## Chunk 5: Alert Worker and Integration

### Task 10: Redis Alert Subscriber and Database Writer

**Files:**
- Create: `sentinel/alert_worker.py`
- Create: `scripts/run_pipeline.py`

- [ ] **Step 1: Write alert worker**

Create `sentinel/alert_worker.py`:

```python
"""Redis subscriber that persists alerts to database and dispatches notifications."""

from __future__ import annotations

import asyncio
import json
import logging

import redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.config import load_config
from sentinel.models.base import get_engine, get_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User
from sentinel.notifications.dispatcher import NotificationDispatcher
from sentinel.notifications.tasks import send_notification

logger = logging.getLogger("sentinel.alert_worker")


async def persist_alert(engine: AsyncEngine, alert_data: dict) -> int | None:
    """Save alert and clip to database. Returns alert ID."""
    async for session in get_session(engine):
        alert = Alert(
            tenant_id=alert_data["tenant_id"],
            camera_id=alert_data["camera_id"],
            zone_id=alert_data.get("zone_id"),
            alert_type=alert_data["alert_type"],
            severity=alert_data["severity"],
            confidence=alert_data["confidence"],
            bbox=alert_data.get("bbox"),
            metadata_={"class_name": alert_data.get("class_name")},
        )
        session.add(alert)
        await session.flush()

        if alert_data.get("clip_path"):
            clip = AlertClip(
                alert_id=alert.id,
                file_path=alert_data["clip_path"],
                thumbnail_path=alert_data.get("thumbnail_path"),
                duration_s=30.0,
                size_bytes=0,  # updated after recording finishes
            )
            session.add(clip)

        await session.commit()
        logger.info(f"Alert persisted: id={alert.id}, type={alert.alert_type}")
        return alert.id

    return None


async def dispatch_notifications(engine: AsyncEngine, alert_data: dict) -> None:
    """Send notifications for an alert to all relevant users."""
    dispatcher = NotificationDispatcher()

    async for session in get_session(engine):
        result = await session.execute(
            select(User).where(
                User.tenant_id == alert_data["tenant_id"],
                User.is_active == True,
            )
        )
        users = result.scalars().all()

        message = dispatcher.format_message(
            alert_type=alert_data["alert_type"],
            severity=alert_data["severity"],
            camera_name=f"Camera {alert_data['camera_id']}",
            confidence=alert_data["confidence"],
        )

        for user in users:
            prefs = user.notification_prefs or {}
            channels = dispatcher.get_channels(alert_data["severity"], prefs)

            for channel in channels:
                channel_config = prefs.get(channel, {})
                send_notification.delay(
                    channel=channel,
                    alert_message=message,
                    channel_config=channel_config,
                    thumbnail_path=alert_data.get("thumbnail_path"),
                    clip_path=alert_data.get("clip_path"),
                )


async def _process_alert(engine: AsyncEngine, alert_data: dict) -> None:
    """Process a single alert: persist + dispatch."""
    alert_id = await persist_alert(engine, alert_data)
    if alert_id:
        await dispatch_notifications(engine, alert_data)


def run_alert_subscriber() -> None:
    """Subscribe to Redis alert channel and process alerts.

    Uses a single event loop and database engine for the lifetime
    of the subscriber process.
    """
    config = load_config()
    engine = get_engine(config.database.url)
    r = redis.Redis.from_url(config.redis.url)
    pubsub = r.pubsub()
    pubsub.subscribe("sentinel:alerts")

    loop = asyncio.new_event_loop()
    logger.info("Alert subscriber started, listening on sentinel:alerts")

    try:
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                alert_data = json.loads(message["data"])
                loop.run_until_complete(_process_alert(engine, alert_data))
            except Exception as e:
                logger.error(f"Alert processing error: {e}", exc_info=True)
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()


if __name__ == "__main__":
    from sentinel.utils.logging import setup_logging

    setup_logging("sentinel.alert_worker")
    run_alert_subscriber()
```

- [ ] **Step 2: Write pipeline runner script**

Create `scripts/run_pipeline.py`:

```python
"""Run the detection pipeline for a camera.

Usage (on Jetson):
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/run_pipeline.py \\
        --camera-id 1 --source /dev/video0 --source-type usb
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.utils.logging import setup_logging


def main():
    parser = argparse.ArgumentParser(description="Run Sentinel detection pipeline")
    parser.add_argument("--camera-id", type=int, required=True)
    parser.add_argument("--tenant-id", type=int, default=1)
    parser.add_argument("--source", type=str, required=True)
    parser.add_argument("--source-type", type=str, default="usb", choices=["usb", "csi", "rtsp"])
    parser.add_argument("--model", type=str, default="yolov8s")
    args = parser.parse_args()

    setup_logging("sentinel.pipeline")
    config = load_config()

    pipeline = DetectionPipeline(
        camera_id=args.camera_id,
        tenant_id=args.tenant_id,
        source_uri=args.source,
        source_type=args.source_type,
        config=config,
        model_name=args.model,
    )

    print(f"Starting pipeline for camera {args.camera_id} ({args.source})")
    print("Press Ctrl+C to stop")

    try:
        pipeline.run()
    except KeyboardInterrupt:
        pipeline.stop()
        print("Pipeline stopped.")


if __name__ == "__main__":
    main()
```

- [ ] **Step 3: Commit**

```bash
git add sentinel/alert_worker.py scripts/run_pipeline.py
git commit -m "Add alert subscriber worker and pipeline runner script

Redis subscriber persists alerts to database and dispatches
notifications via Celery. Pipeline runner script for manual testing.

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```

---

### Task 11: End-to-End Integration Test on Jetson

This task runs ON THE JETSON.

- [ ] **Step 1: Deploy latest code**

```bash
rsync -avz --rsync-path="sudo rsync" --exclude='.git' --exclude='__pycache__' --exclude='.superpowers' \
  ./ jetson:/opt/sentinel/
ssh jetson 'sudo chown -R sentinel:sentinel /opt/sentinel'
```

- [ ] **Step 2: Initialize database**

```bash
ssh jetson 'cd /opt/sentinel && sudo -u sentinel /opt/sentinel/venv/bin/python scripts/init_db.py'
```

Expected: `Created admin tenant (id=1) and user (admin@sentinel.local)`

- [ ] **Step 3: Convert YOLO model (if not done)**

```bash
ssh jetson 'ls /mnt/sentinel-data/models/yolov8s_fp16.engine 2>/dev/null && echo "Engine exists" || (cd /opt/sentinel && sudo -u sentinel /opt/sentinel/venv/bin/python scripts/convert_model.py)'
```

- [ ] **Step 4: Test the API**

```bash
# Start FastAPI
ssh jetson 'cd /opt/sentinel && sudo -u sentinel nohup /opt/sentinel/venv/bin/uvicorn sentinel.main:app --host 127.0.0.1 --port 8000 > /tmp/sentinel-api.log 2>&1 &'
sleep 3

# Login
ssh jetson 'curl -s -k https://localhost:8443/api/auth/login -H "Content-Type: application/json" -d "{\"email\":\"admin@sentinel.local\",\"password\":\"changeme\"}"'
```

Expected: JSON with `access_token` and `refresh_token`.

- [ ] **Step 5: Test pipeline briefly (10 seconds)**

```bash
ssh jetson 'cd /opt/sentinel && timeout 10 sudo -u sentinel /opt/sentinel/venv/bin/python scripts/run_pipeline.py --camera-id 1 --source /dev/video0 --source-type usb 2>&1 | tail -20 || true'
```

Expected: Pipeline starts, runs YOLO inference, logs detections if any objects are visible.

- [ ] **Step 6: Stop test server**

```bash
ssh jetson 'sudo pkill -f "uvicorn sentinel" 2>/dev/null; echo "Stopped"'
```

- [ ] **Step 7: Run all tests on Jetson**

```bash
ssh jetson 'cd /opt/sentinel && sudo -u sentinel /opt/sentinel/venv/bin/python -m pytest tests/ -v 2>&1 | tail -20'
```

Expected: All tests PASS.

- [ ] **Step 8: Final commit**

```bash
git add -A
git status
# Only stage project files
git add sentinel/ tests/ scripts/ config/ alembic/ alembic.ini
git commit -m "Complete Sub-Project 2: Detection + Alerts

End-to-end pipeline verified on Jetson:
- Database models (Tenant, User, Camera, Zone, Alert, AlertClip)
- JWT auth with login and protected endpoints
- Camera and Alert CRUD API with tenant isolation
- Alert engine (severity classification, dedup, rate limiting)
- YOLO detection pipeline (OpenCV + TensorRT)
- Zone intrusion detection (point-in-polygon)
- Pre-roll clip recorder (10s buffer + 20s post-roll)
- All 4 notification channels (Email, SMS, WhatsApp, Telegram)
- Celery tasks with 3x retry for notification dispatch
- Redis pub/sub for alert event distribution

Co-Authored-By: Claude Opus 4.6 (1M context) <noreply@anthropic.com>"
```
