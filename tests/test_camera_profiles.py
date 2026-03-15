import pytest
from datetime import datetime, timezone
from sqlalchemy import select
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile


@pytest.fixture
async def db_session():
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async for session in get_session(engine):
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_create_camera_profile(db_session):
    tenant = Tenant(name="Test Co", slug="test-co")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Front Door",
        source_type="rtsp", source_uri="rtsp://10.0.0.1/stream"
    )
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(
        camera_id=camera.id,
        name="Foot Traffic",
        template="foot_traffic",
        is_active=True,
        config={"severity": "medium"},
    )
    db_session.add(profile)
    await db_session.commit()

    result = await db_session.execute(
        select(CameraProfile).where(CameraProfile.camera_id == camera.id)
    )
    saved = result.scalar_one()
    assert saved.name == "Foot Traffic"
    assert saved.template == "foot_traffic"
    assert saved.is_active is True
    assert saved.config == {"severity": "medium"}
    assert isinstance(saved.created_at, datetime)
    assert isinstance(saved.updated_at, datetime)


@pytest.mark.asyncio
async def test_profile_defaults(db_session):
    tenant = Tenant(name="Test Co", slug="test-co-2")
    db_session.add(tenant)
    await db_session.flush()

    camera = Camera(
        tenant_id=tenant.id, name="Back Door",
        source_type="usb", source_uri="/dev/video0"
    )
    db_session.add(camera)
    await db_session.flush()

    profile = CameraProfile(
        camera_id=camera.id, name="Default", template="custom"
    )
    db_session.add(profile)
    await db_session.commit()

    result = await db_session.execute(select(CameraProfile))
    saved = result.scalar_one()
    assert saved.is_active is False
    assert saved.config is None
