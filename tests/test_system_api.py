"""Tests for system status and stats API endpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident

from tests.conftest import _setup_db, _seed_base, _make_client


# ---------------------------------------------------------------------------
# /api/system/info — requires auth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_system_info_reports_actual_profile(authed_client, monkeypatch):
    from sentinel.api import system as system_module
    from sentinel.main import app

    monkeypatch.setattr(system_module, "collect_hardware_info", lambda: {
        "hardware_profile": (
            "Intel Core Ultra 9 275HX · "
            "NVIDIA GeForce RTX 5090 Laptop GPU · 64 GB RAM"
        ),
        "cpu": "Intel Core Ultra 9 275HX",
        "gpu": "NVIDIA GeForce RTX 5090 Laptop GPU",
        "memory_gb": 64,
        "operating_system": "Windows 11",
    })

    resp = await authed_client.get("/api/system/info")

    assert resp.status_code == 200
    assert resp.json()["version"] == app.version
    assert "RTX 5090" in resp.json()["hardware_profile"]
    assert "Jetson" not in resp.json()["hardware_profile"]


@pytest.mark.asyncio
async def test_system_info_requires_auth():
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/system/info")

    assert resp.status_code == 401


def test_collect_hardware_info_builds_summary(monkeypatch):
    from sentinel.api import system as system_module

    system_module.collect_hardware_info.cache_clear()
    monkeypatch.setattr(system_module, "_get_cpu_name", lambda: "Test CPU")
    monkeypatch.setattr(system_module, "_get_gpu_name", lambda: "Test GPU")
    monkeypatch.setattr(system_module, "_get_device_model", lambda: None)
    monkeypatch.setattr(
        system_module.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=32 * 1024 ** 3),
    )

    info = system_module.collect_hardware_info()

    assert info["hardware_profile"] == "Test CPU · Test GPU · 32 GB RAM"
    assert info["memory_gb"] == 32
    system_module.collect_hardware_info.cache_clear()


def test_installed_memory_normalizes_hardware_reserved_capacity():
    from sentinel.api.system import _installed_memory_gb

    assert _installed_memory_gb(int(31.1 * 1024 ** 3)) == 32


# ---------------------------------------------------------------------------
# /api/system/status — no auth required
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_service_status_no_auth():
    """Status endpoint must respond without authentication."""
    engine = await _setup_db()
    await _seed_base(engine)

    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override
    # Simulate startup time
    app.state.started_at = __import__("time").monotonic() - 120

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/system/status")

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] in ("ok", "degraded")
        assert data["version"] == app.version
        assert isinstance(data["uptime_seconds"], int)
        assert data["uptime_seconds"] >= 100  # simulated 120s
        assert data["database"] == "connected"
        assert isinstance(data["cameras_total"], int)
        assert isinstance(data["cameras_online"], int)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_service_status_shows_camera_counts():
    """Status endpoint returns correct camera totals."""
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)

    # Add a second camera that is online
    async for session in get_session(engine):
        cam2 = Camera(
            tenant_id=tenant.id,
            name="Cam2",
            source_type="rtsp",
            source_uri="rtsp://192.168.1.2/stream",
            is_online=True,
        )
        session.add(cam2)
        await session.commit()

    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override
    app.state.started_at = __import__("time").monotonic()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/system/status")

        assert resp.status_code == 200
        data = resp.json()
        assert data["cameras_total"] == 2
        assert data["cameras_online"] == 1  # only cam2 is online
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_service_status_uptime_without_startup():
    """Status endpoint returns 0 uptime if started_at is missing."""
    engine = await _setup_db()
    await _seed_base(engine)

    from sentinel.main import app
    from sentinel.api.deps import get_db_session

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override

    # Remove started_at if it exists
    if hasattr(app.state, "started_at"):
        delattr(app.state, "started_at")

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/system/status")

        assert resp.status_code == 200
        assert resp.json()["uptime_seconds"] == 0
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


# ---------------------------------------------------------------------------
# /api/system/stats — requires auth
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stats_requires_auth():
    """Stats endpoint must reject unauthenticated requests."""
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/system/stats")

    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_stats_empty_database(authed_client):
    """Stats endpoint returns zeros for a fresh database."""
    resp = await authed_client.get("/api/system/stats")
    assert resp.status_code == 200
    data = resp.json()

    assert data["alerts"]["today"] == 0
    assert data["alerts"]["this_week"] == 0
    assert data["alerts"]["all_time"] == 0
    assert data["incidents"]["open"] == 0
    assert data["incidents"]["closed"] == 0
    assert data["cameras"]["total"] == 1  # seeded camera
    assert data["cameras"]["online"] == 0
    assert data["cameras"]["offline"] == 1
    assert isinstance(data["storage"]["database_size_bytes"], int)
    assert isinstance(data["storage"]["clips_dir_size_bytes"], int)


@pytest.mark.asyncio
async def test_stats_with_alerts(authed_client_full):
    """Stats endpoint counts alerts correctly."""
    client, tenant, camera, profile, alerts = authed_client_full
    resp = await client.get("/api/system/stats")
    assert resp.status_code == 200
    data = resp.json()

    # All 5 alerts are created "now" so today + this_week + all_time should all be 5
    assert data["alerts"]["today"] == 5
    assert data["alerts"]["this_week"] == 5
    assert data["alerts"]["all_time"] == 5


@pytest.mark.asyncio
async def test_stats_with_incidents():
    """Stats endpoint counts open and closed incidents correctly."""
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)

    async for session in get_session(engine):
        inc_open = Incident(
            tenant_id=tenant.id,
            title="Open Incident",
            status="open",
        )
        inc_investigating = Incident(
            tenant_id=tenant.id,
            title="Investigating Incident",
            status="investigating",
        )
        inc_closed = Incident(
            tenant_id=tenant.id,
            title="Closed Incident",
            status="closed",
            closed_at=datetime.now(timezone.utc),
        )
        session.add_all([inc_open, inc_investigating, inc_closed])
        await session.commit()

    client = await _make_client(engine)
    try:
        resp = await client.get("/api/system/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert data["incidents"]["open"] == 2  # open + investigating
        assert data["incidents"]["closed"] == 1
    finally:
        await client.aclose()
        from sentinel.main import app
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_stats_camera_online_offline():
    """Stats endpoint reports camera online/offline breakdown."""
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)

    async for session in get_session(engine):
        cam_online = Camera(
            tenant_id=tenant.id,
            name="Online Cam",
            source_type="rtsp",
            source_uri="rtsp://192.168.1.10/stream",
            is_online=True,
        )
        cam_online2 = Camera(
            tenant_id=tenant.id,
            name="Online Cam 2",
            source_type="rtsp",
            source_uri="rtsp://192.168.1.11/stream",
            is_online=True,
        )
        session.add_all([cam_online, cam_online2])
        await session.commit()

    client = await _make_client(engine)
    try:
        resp = await client.get("/api/system/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert data["cameras"]["total"] == 3  # 1 seeded + 2 added
        assert data["cameras"]["online"] == 2
        assert data["cameras"]["offline"] == 1
    finally:
        await client.aclose()
        from sentinel.main import app
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_stats_response_schema(authed_client):
    """Stats endpoint response has all required fields."""
    resp = await authed_client.get("/api/system/stats")
    assert resp.status_code == 200
    data = resp.json()

    # Verify top-level keys
    assert set(data.keys()) == {"alerts", "incidents", "storage", "cameras"}

    # Verify nested keys
    assert set(data["alerts"].keys()) == {"today", "this_week", "all_time"}
    assert set(data["incidents"].keys()) == {"open", "closed"}
    assert set(data["storage"].keys()) == {"database_size_bytes", "clips_dir_size_bytes"}
    assert set(data["cameras"].keys()) == {"total", "online", "offline"}


# ---------------------------------------------------------------------------
# /api/health — enhanced
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_returns_version():
    """Health endpoint version matches app version."""
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/health")

    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["version"] == app.version
