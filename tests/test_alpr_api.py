"""Tests for ALPR API endpoints."""


import pytest
from sentinel.api.alpr import alpr_capability
from sentinel.main import app
from sentinel.models.base import get_session
from sentinel.models.plate_read import PlateRead


@pytest.fixture(autouse=True)
def enable_optional_alpr_api():
    """Exercise dormant CRUD code without weakening the production gate."""
    app.dependency_overrides[alpr_capability] = lambda: None
    yield
    app.dependency_overrides.pop(alpr_capability, None)


@pytest.mark.asyncio
async def test_list_plate_reads_empty(authed_client):
    resp = await authed_client.get("/api/alpr/reads")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_plate_reads_with_data(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="ABC123", confidence=0.95,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/alpr/reads")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["plate_text"] == "ABC123"


@pytest.mark.asyncio
async def test_list_plate_reads_filter_camera(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="XYZ789", confidence=0.9,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get(f"/api/alpr/reads?camera_id={camera.id}")
    resp_none = await client.get("/api/alpr/reads?camera_id=999")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert len(resp.json()) == 1
    assert len(resp_none.json()) == 0


@pytest.mark.asyncio
async def test_list_plate_reads_filter_plate(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="ABC123", confidence=0.9,
        ))
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="XYZ789", confidence=0.9,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/alpr/reads?plate=ABC")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_stats_empty(authed_client):
    resp = await authed_client.get("/api/alpr/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_reads_today"] == 0
    assert data["unique_plates_today"] == 0
    assert data["total_reads_week"] == 0
    assert data["voi_matches_today"] == 0


@pytest.mark.asyncio
async def test_stats_populated(db_engine):
    engine, tenant, camera = db_engine
    async for session in get_session(engine):
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="ABC123", confidence=0.9,
        ))
        session.add(PlateRead(
            tenant_id=tenant.id, camera_id=camera.id,
            plate_text="XYZ789", confidence=0.9,
        ))
        await session.commit()

    from tests.conftest import _make_client
    client = await _make_client(engine)
    resp = await client.get("/api/alpr/stats")
    await client.aclose()
    from sentinel.main import app
    app.dependency_overrides.clear()

    data = resp.json()
    assert data["total_reads_today"] == 2
    assert data["unique_plates_today"] == 2


@pytest.mark.asyncio
async def test_create_voi(authed_client):
    resp = await authed_client.post("/api/alpr/voi", json={
        "plate_text": "abc123",
        "label": "Suspicious",
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["plate_text"] == "ABC123"  # uppercased


@pytest.mark.asyncio
async def test_list_voi(authed_client):
    await authed_client.post("/api/alpr/voi", json={
        "plate_text": "ABC123", "label": "Test",
    })
    resp = await authed_client.get("/api/alpr/voi")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_delete_voi(authed_client):
    create = await authed_client.post("/api/alpr/voi", json={
        "plate_text": "DEL123", "label": "Delete Me",
    })
    vid = create.json()["id"]
    resp = await authed_client.delete(f"/api/alpr/voi/{vid}")
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_delete_voi_not_found(authed_client):
    resp = await authed_client.delete("/api/alpr/voi/999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_create_voi(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.post("/api/alpr/voi", json={
        "plate_text": "NOPE", "label": "Viewer",
    })
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_voi_alert_on_sight_default(authed_client):
    resp = await authed_client.post("/api/alpr/voi", json={
        "plate_text": "TEST", "label": "Test",
    })
    assert resp.json()["alert_on_sight"] is True
