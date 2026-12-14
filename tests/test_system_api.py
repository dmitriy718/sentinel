"""Tests for system status and stats API endpoints."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident
from sentinel.inference.recommendation import HardwareSnapshot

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


@pytest.mark.asyncio
async def test_model_recommendation_requires_platform_admin(authed_client):
    response = await authed_client.get("/api/system/model-recommendation")

    assert response.status_code == 403


async def _platform_admin_client():
    engine = await _setup_db()
    tenant, user, camera = await _seed_base(engine)
    async for session in get_session(engine):
        stored = await session.get(type(user), user.id)
        stored.is_platform_admin = True
        await session.commit()
    return engine, await _make_client(engine)


@pytest.mark.asyncio
async def test_model_recommendation_uses_gpu_vram_and_camera_count(monkeypatch):
    from sentinel.api import system as system_module
    from sentinel.main import app

    engine, client = await _platform_admin_client()
    monkeypatch.setattr(
        system_module,
        "probe_hardware",
        lambda: HardwareSnapshot(
            architecture="amd64",
            system_memory_gb=32,
            gpu_name="NVIDIA GeForce RTX 5090 Laptop GPU",
            gpu_memory_mb=24_463,
            device_model=None,
        ),
    )
    monkeypatch.setattr(
        system_module,
        "model_is_provisioned",
        lambda _config, model_name=None: model_name == "yolo11x",
    )
    try:
        response = await client.get("/api/system/model-recommendation")
        assert response.status_code == 200
        data = response.json()
        assert data["recommendation"]["name"] == "yolo11x"
        assert data["recommendation"]["precision"] == "fp16"
        assert data["recommendation"]["camera_count"] == 1
        assert data["hardware"]["gpu_memory_mb"] == 24_463
        assert data["recommendation"]["installed"] is True
    finally:
        await client.aclose()
        app.dependency_overrides.clear()
        await engine.dispose()


class _ModelApplyRedis:
    def __init__(self):
        self.values = {}

    async def set(self, key, value, **_kwargs):
        self.values[key] = value
        return True

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_apply_model_recommendation_is_pinned_and_requests_restart(
    monkeypatch,
):
    from sentinel.api import system as system_module
    from sentinel.inference.engine import ModelManager
    from sentinel.main import app

    engine, client = await _platform_admin_client()
    hardware = HardwareSnapshot(
        architecture="amd64",
        system_memory_gb=32,
        gpu_name="NVIDIA GeForce RTX 5090 Laptop GPU",
        gpu_memory_mb=24_463,
        device_model=None,
    )
    monkeypatch.setattr(system_module, "probe_hardware", lambda: hardware)
    download_call = {}
    config_change = {}
    redis = _ModelApplyRedis()

    def fake_download(_manager, name, **kwargs):
        download_call.update({"name": name, **kwargs})

    monkeypatch.setattr(
        ModelManager,
        "__init__",
        lambda self, models_dir: setattr(self, "models_dir", Path(models_dir)),
    )
    monkeypatch.setattr(ModelManager, "download_model", fake_download)
    monkeypatch.setattr(
        system_module,
        "update_config_file",
        lambda changes: config_change.update(changes),
    )
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_args, **_kwargs: redis,
    )
    try:
        response = await client.post("/api/system/model-recommendation/apply")
        assert response.status_code == 200
        assert response.json()["model"] == "yolo11x"
        assert response.json()["restart_requested"] is True
        assert download_call["expected_sha256"]
        assert download_call["download_url"].endswith("/v8.3.0/yolo11x.pt")
        assert config_change["inference"]["model_name"] == "yolo11x"
        assert (
            redis.values["sentinel:control:restart_inference"] == "1"
        )
    finally:
        await client.aclose()
        app.dependency_overrides.clear()
        await engine.dispose()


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
    app.state.engine = engine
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
        assert set(data) == {
            "status", "version", "uptime_seconds", "redis", "database"
        }
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_service_status_does_not_expose_camera_counts():
    """Public readiness data must not expose customer fleet metadata."""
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
    app.state.engine = engine
    app.state.started_at = __import__("time").monotonic()

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get("/api/system/status")

        assert resp.status_code == 200
        data = resp.json()
        assert "cameras_total" not in data
        assert "cameras_online" not in data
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
    app.state.engine = engine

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
    assert data["status"] == "alive"
    assert data["version"] == app.version


class _ReadyRedis:
    async def ping(self):
        return True

    async def get(self, key):
        if key == "sentinel:inference:status":
            return (
                '{"state": "running", "gpu": {"name": "NVIDIA RTX Test", '
                '"cuda_version": "12.8"}}'
            )
        if key == "sentinel:faces:heartbeat":
            import json as _json

            from sentinel.faces import messages

            return _json.dumps(messages.build_envelope(
                messages.HEARTBEAT_PURPOSE, "heartbeat", 0, {"state": "ready", "models_verified": True}
            ))
        return None

    async def mget(self, _keys):
        return [b"ready"]

    async def xpending(self, _stream, _group):
        return {"pending": 0}

    async def xlen(self, _stream):
        return 0

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_edge_operations_reports_are_sanitized(
    authed_client,
    monkeypatch,
):
    from sentinel.api import system as system_module

    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_args, **_kwargs: _ReadyRedis(),
    )
    monkeypatch.setattr(
        system_module,
        "capability_manifest",
        lambda _config: {
            "model": "yolov8s",
            "precision": "fp16",
            "model_ready": True,
        },
    )
    monkeypatch.setattr(
        system_module,
        "collect_hardware_info",
        lambda: {
            "hardware_profile": "Test ARM64 · 8 GB RAM",
            "cpu": "Test ARM64",
            "gpu": None,
            "memory_gb": 8,
            "operating_system": "Linux",
        },
    )

    readiness = await authed_client.get("/api/system/readiness")
    assert readiness.status_code == 200
    assert readiness.json()["resource_mode"] in {
        "efficiency",
        "balanced",
        "detail",
    }
    assert all(check["ready"] for check in readiness.json()["checks"])

    continuity = await authed_client.get("/api/system/continuity")
    assert continuity.status_code == 200
    assert continuity.json()["alert_stream"]["reachable"] is True
    assert "payload" not in json.dumps(continuity.json()).lower()

    outbound = await authed_client.get("/api/system/outbound-map")
    assert outbound.status_code == 200
    assert outbound.json()["local_processing"] is True

    report = await authed_client.get("/api/system/commissioning-report")
    assert report.status_code == 200
    assert "attachment" in report.headers["content-disposition"]
    assert report.json()["version"]

    bundle = await authed_client.get("/api/system/support-bundle")
    assert bundle.status_code == 200
    with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
        assert set(archive.namelist()) == {
            "readiness.json",
            "continuity.json",
            "outbound-map.json",
            "safe-config.json",
            "hardware.json",
        }
        text = "\n".join(
            archive.read(name).decode("utf-8")
            for name in archive.namelist()
        )
        assert "password_hash" not in text
        assert "test@test.com" not in text


def test_production_disables_interactive_api_schema():
    environment = os.environ.copy()
    environment["SENTINEL_ENVIRONMENT"] = "production"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from sentinel.main import app; "
                "print(app.openapi_url, app.docs_url, app.redoc_url)"
            ),
        ],
        cwd=os.getcwd(),
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert result.stdout.strip() == "None None None"


@pytest.mark.asyncio
async def test_readiness_flags_missing_faces_service(authed_client, monkeypatch):
    from sentinel.api import system as system_module

    class _NoFaces(_ReadyRedis):
        async def get(self, key):
            if key == "sentinel:faces:heartbeat":
                return None
            return await super().get(key)

    monkeypatch.setattr(system_module.redis_async, "from_url", lambda *_a, **_k: _NoFaces())
    checks = (await authed_client.get("/api/system/readiness")).json()["checks"]
    faces = next(c for c in checks if c["key"] == "faces")
    assert faces["ready"] is False and "faces service" in faces["action"]
