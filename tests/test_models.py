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
    assert tenants[0].retention_days == 30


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
    assert cameras[0].is_enabled is True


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
    assert alerts[0].status == "new"
