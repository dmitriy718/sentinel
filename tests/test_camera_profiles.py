import pytest
from datetime import datetime, timezone
from sqlalchemy import event, select, text
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.tenant import Tenant
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.zone import Zone
from sentinel.models.alert import Alert


@pytest.fixture
async def db_session():
    engine = get_engine("sqlite+aiosqlite:///")

    @event.listens_for(engine.sync_engine, "connect")
    def _enable_fk(dbapi_conn, connection_record):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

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


@pytest.mark.asyncio
async def test_zone_with_profile_id(db_session):
    tenant = Tenant(name="Test Co", slug="test-co-3")
    db_session.add(tenant)
    await db_session.flush()
    camera = Camera(tenant_id=tenant.id, name="Entrance", source_type="rtsp", source_uri="rtsp://10.0.0.1/stream")
    db_session.add(camera)
    await db_session.flush()
    profile = CameraProfile(camera_id=camera.id, name="Foot Traffic", template="foot_traffic", is_active=True)
    db_session.add(profile)
    await db_session.flush()
    zone = Zone(camera_id=camera.id, profile_id=profile.id, name="Main Door", zone_type="entry_line", polygon=[[0.2, 0.5], [0.8, 0.5]])
    db_session.add(zone)
    await db_session.commit()
    result = await db_session.execute(select(Zone).where(Zone.profile_id == profile.id))
    saved = result.scalar_one()
    assert saved.name == "Main Door"
    assert saved.profile_id == profile.id
    assert saved.camera_id == camera.id


@pytest.mark.asyncio
async def test_zone_profile_id_nullable(db_session):
    tenant = Tenant(name="Test Co", slug="test-co-4")
    db_session.add(tenant)
    await db_session.flush()
    camera = Camera(tenant_id=tenant.id, name="Lobby", source_type="usb", source_uri="/dev/video0")
    db_session.add(camera)
    await db_session.flush()
    zone = Zone(camera_id=camera.id, name="Legacy Zone", zone_type="restricted", polygon=[[0.1,0.1],[0.9,0.1],[0.9,0.9],[0.1,0.9]])
    db_session.add(zone)
    await db_session.commit()
    result = await db_session.execute(select(Zone))
    saved = result.scalar_one()
    assert saved.profile_id is None


@pytest.mark.asyncio
async def test_cascade_delete_camera(db_session):
    """Deleting a camera cascades to profiles, zones; alerts get null zone_id."""
    tenant = Tenant(name="Test", slug="cascade-test")
    db_session.add(tenant)
    await db_session.flush()
    camera = Camera(tenant_id=tenant.id, name="Cam", source_type="usb", source_uri="/dev/video0")
    db_session.add(camera)
    await db_session.flush()
    profile = CameraProfile(camera_id=camera.id, name="P", template="custom", is_active=True)
    db_session.add(profile)
    await db_session.flush()
    zone = Zone(camera_id=camera.id, profile_id=profile.id, name="Z", zone_type="restricted", polygon=[[0,0],[1,0],[1,1],[0,1]])
    db_session.add(zone)
    await db_session.flush()
    alert = Alert(tenant_id=tenant.id, camera_id=camera.id, zone_id=zone.id, alert_type="motion", severity="medium", confidence=0.9)
    db_session.add(alert)
    await db_session.commit()

    await db_session.delete(camera)
    await db_session.commit()

    # Expire all cached objects so the next queries fetch fresh data from DB
    # (DB-level CASCADE/SET NULL already executed, but ORM cache is stale)
    db_session.expire_all()

    assert (await db_session.execute(select(CameraProfile))).scalar_one_or_none() is None
    assert (await db_session.execute(select(Zone))).scalar_one_or_none() is None
    saved_alert = (await db_session.execute(select(Alert))).scalar_one()
    assert saved_alert.camera_id is None
    assert saved_alert.zone_id is None
