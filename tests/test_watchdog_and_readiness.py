"""Rank 39 tests: Watchdog mount checks, ProcessMonitor safe_mode wiring, /api/ready & /api/system/readiness."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.capabilities import capability_manifest
from sentinel.config import SentinelConfig, load_config
from sentinel.faces import messages as face_messages
from sentinel.metrics.exporter import global_metrics_registry
from sentinel.models.base import get_session
from sentinel.models.outbox import CleanupOutboxItem
from sentinel.services import live_metrics
from sentinel.startup_validation import StartupValidationReport
from sentinel.watchdog import health as watchdog_health
from sentinel.watchdog import runner as watchdog_runner
from sentinel.watchdog.monitor import ProcessMonitor
from tests.conftest import _make_client, _seed_base, _setup_db


# ---------------------------------------------------------------------------
# 1. Watchdog health: missing data_dir mount must NEVER be masked as 0.0%
# ---------------------------------------------------------------------------


def test_watchdog_health_missing_data_dir_sets_mount_missing_and_critical(tmp_path: Path):
    missing_mount = tmp_path / "unmounted-sentinel-volume"
    assert not missing_mount.exists()

    snap = watchdog_health.get_system_health(str(missing_mount))
    assert snap.mount_missing is True
    assert snap.disk_percent is None
    assert snap.disk_used_gb is None
    assert snap.disk_total_gb is None
    assert snap.status == "critical"
    assert "storage_mount_missing" in snap.degraded_reasons
    assert watchdog_health.check_disk_space(snap.disk_percent) == "mount_missing"


def test_watchdog_health_existing_data_dir_reports_real_disk_usage(tmp_path: Path):
    snap = watchdog_health.get_system_health(str(tmp_path))
    assert snap.mount_missing is False
    assert isinstance(snap.disk_percent, float)
    assert 0.0 <= snap.disk_percent <= 100.0
    assert snap.disk_total_gb is not None and snap.disk_total_gb > 0.0
    assert "storage_mount_missing" not in snap.degraded_reasons


# ---------------------------------------------------------------------------
# 2. Watchdog runner: ProcessMonitor wired for real safe_mode & crash counts
# ---------------------------------------------------------------------------


class _FakeSyncRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.published: list[tuple[str, str]] = []

    def get(self, key: str):
        return self.store.get(key)

    def set(self, key: str, value: str, ex: int | None = None):
        self.store[key] = value
        return True

    def delete(self, key: str):
        self.store.pop(key, None)
        return 1

    def publish(self, channel: str, message: str):
        self.published.append((channel, message))
        return 1

    def close(self) -> None:
        return None


def test_watchdog_runner_wires_process_monitor_safe_mode_and_crash_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_redis = _FakeSyncRedis()
    stop_event = threading.Event()

    monitor = ProcessMonitor(max_restarts=2, reset_window_s=600.0, backoff_delays=(0.0,))
    now_mono = time.monotonic()
    monitor._restart_counts["sentinel-inference"] = [now_mono - 5.0, now_mono - 1.0]

    def _fake_is_active(service: str) -> bool:
        return service != "sentinel-inference"

    monkeypatch.setattr(monitor, "is_service_active", _fake_is_active)

    cfg = SentinelConfig(
        environment="test",
        storage={"data_dir": str(tmp_path), "clips_dir": str(tmp_path / "clips")},
    )
    monkeypatch.setattr(watchdog_runner, "load_config", lambda: cfg)
    monkeypatch.setattr(watchdog_runner, "BACKUP_HOUR", -1)

    def _health_once(data_dir: str = str(tmp_path)):
        stop_event.set()
        return watchdog_health.SystemHealth(
            cpu_percent=10.0,
            memory_used_mb=1024.0,
            memory_total_mb=8192.0,
            memory_percent=12.5,
            disk_used_gb=20.0,
            disk_total_gb=100.0,
            disk_percent=20.0,
            gpu_temp_c=55.0,
            cpu_temp_c=42.0,
            uptime_seconds=300.0,
        )

    with (
        patch("redis.Redis.from_url", return_value=fake_redis),
        patch.object(watchdog_runner, "get_system_health", side_effect=_health_once),
    ):
        watchdog_runner.run_watchdog(stop_event=stop_event, process_monitor=monitor)

    assert monitor.safe_mode is True
    raw = fake_redis.store.get("sentinel:health")
    assert raw is not None
    payload = json.loads(raw)
    assert payload["safe_mode"] is True
    assert payload["status"] == "critical"
    assert "watchdog_safe_mode" in payload["degraded_reasons"]
    assert "service_safe_mode:sentinel-inference" in payload["degraded_reasons"]
    assert payload["service_states"]["sentinel-inference"] == "safe_mode"
    assert payload["worker_crash_counts"]["sentinel-inference"] == 2


def test_watchdog_runner_disables_clip_writes_on_missing_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake_redis = _FakeSyncRedis()
    stop_event = threading.Event()
    missing_dir = tmp_path / "missing-storage-mount"

    monitor = ProcessMonitor(max_restarts=3, reset_window_s=600.0, backoff_delays=(0.0,))
    monkeypatch.setattr(monitor, "is_service_active", lambda _svc: True)

    cfg = SentinelConfig(
        environment="test",
        storage={"data_dir": str(missing_dir), "clips_dir": str(missing_dir / "clips")},
    )
    monkeypatch.setattr(watchdog_runner, "load_config", lambda: cfg)
    monkeypatch.setattr(watchdog_runner, "BACKUP_HOUR", -1)

    orig_get_health = watchdog_health.get_system_health

    def _real_health_then_stop(data_dir: str = "/mnt/sentinel-data"):
        stop_event.set()
        return orig_get_health(data_dir)

    with (
        patch("redis.Redis.from_url", return_value=fake_redis),
        patch.object(watchdog_runner, "get_system_health", side_effect=_real_health_then_stop),
    ):
        watchdog_runner.run_watchdog(stop_event=stop_event, process_monitor=monitor)

    payload = json.loads(fake_redis.store["sentinel:health"])
    assert payload["mount_missing"] is True
    assert payload["disk_percent"] is None
    assert payload["status"] == "critical"
    assert "storage_mount_missing" in payload["degraded_reasons"]
    assert fake_redis.store.get("sentinel:control:disable_clip_writes") == "1"


# ---------------------------------------------------------------------------
# 3. Live metrics scrape wires sentinel:patterns:status["drift_summary"]
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_live_metrics_applies_risk_drift_summary_from_patterns_status(
    monkeypatch: pytest.MonkeyPatch,
):
    drift_payload = {
        "state": "running",
        "drift_summary": {
            "cameras": {
                "7": {
                    "patterns": {
                        "fight": {"state_code": 2},
                        "fall": {"state_code": 1},
                    }
                }
            }
        },
    }

    class _FakeMainAsyncRedis:
        async def get(self, key: str):
            if key == live_metrics.PATTERNS_STATUS_KEY:
                return json.dumps(drift_payload).encode("utf-8")
            return None

        async def hgetall(self, _key: str):
            return {}

        async def aclose(self):
            return None

    class _FakeTransientAsyncRedis:
        async def info(self, _section: str):
            return {"used_memory": 1024, "pubsub_clients": 0, "connected_clients": 1}

        async def pubsub_channels(self, _pattern: str):
            return []

        async def get(self, _key: str):
            return None

        async def aclose(self):
            return None

    monkeypatch.setattr(
        live_metrics, "get_main_redis_async", lambda **_k: _FakeMainAsyncRedis()
    )
    monkeypatch.setattr(
        live_metrics, "get_transient_redis_async", lambda **_k: _FakeTransientAsyncRedis()
    )

    await live_metrics.sample_live_metrics()
    rendered = global_metrics_registry.generate_prometheus_text()
    assert 'sentinel_risk_drift_state{camera_id="7",pattern="fight"} 2' in rendered
    assert 'sentinel_risk_drift_state{camera_id="7",pattern="fall"} 1' in rendered


# ---------------------------------------------------------------------------
# 4. GET /api/ready, GET /api/system/readiness & 5-key /api/system/status
# ---------------------------------------------------------------------------


class _HealthyAsyncRedis:
    def __init__(self, *, dead_letter_len: int = 0, include_workers: bool = True) -> None:
        self.dead_letter_len = dead_letter_len
        self.include_workers = include_workers

    async def ping(self) -> bool:
        return True

    async def get(self, key: str):
        if not self.include_workers:
            return None
        if key == "sentinel:inference:status":
            return json.dumps(
                {
                    "state": "running",
                    "gpu": {"name": "NVIDIA RTX Test", "cuda_version": "12.8"},
                    "updated_at": time.time(),
                }
            )
        if key == "sentinel:faces:heartbeat":
            return json.dumps(
                face_messages.build_envelope(
                    face_messages.HEARTBEAT_PURPOSE,
                    "heartbeat",
                    0,
                    {"state": "ready", "models_verified": True},
                )
            )
        return None

    async def mget(self, keys: list[str]):
        return [b"ready" for _ in keys]

    async def xlen(self, _stream: str) -> int:
        return self.dead_letter_len

    async def aclose(self) -> None:
        return None


EXPECTED_11_DEPENDENCY_KEYS = {
    "database",
    "redis_main",
    "redis_transient",
    "startup_validation",
    "camera_credentials",
    "cleanup_outbox",
    "storage_mount",
    "models_and_pad",
    "key_vault",
    "mediamtx_whep",
    "workers_and_queues",
}


@pytest.mark.asyncio
async def test_api_ready_healthy_and_system_status_preserves_5_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app
    import sentinel.main as main_module

    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    cfg = SentinelConfig(
        environment="test",
        storage={
            "data_dir": str(tmp_path),
            "clips_dir": str(tmp_path / "clips"),
            "models_dir": str(tmp_path / "models"),
        },
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: cfg)
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(),
    )

    engine = await _setup_db()
    await _seed_base(engine)
    prev_engine = getattr(app.state, "engine", None)
    prev_report = getattr(app.state, "startup_validation", None)
    app.state.engine = engine
    app.state.startup_validation = StartupValidationReport(
        ok=True,
        role="api",
        environment="test",
        checked_at="2026-12-19T00:00:00+00:00",
        findings=[],
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            # GET /api/system/status MUST keep exact 5-key contract
            status_resp = await anon.get("/api/system/status")
            assert status_resp.status_code == 200
            assert set(status_resp.json()) == {
                "status",
                "version",
                "uptime_seconds",
                "redis",
                "database",
            }

            # GET /api/ready returns 200 with all 11 dependency checks
            ready_resp = await anon.get("/api/ready")
            assert ready_resp.status_code == 200
            body = ready_resp.json()
            assert body["status"] == "ok"
            assert body["degraded_reasons"] == []
            assert set(body["checks"].keys()) == EXPECTED_11_DEPENDENCY_KEYS
            assert body["checks"]["key_vault"]["custody_assurance"] == "host_bound_only"
            assert body["checks"]["key_vault"]["tpm2_active"] is False
            assert body["checks"]["key_vault"]["status"] == "warning"
            assert body["checks"]["storage_mount"]["mount_missing"] is False
            assert body["checks"]["cleanup_outbox"]["dead_letter"] == 0
    finally:
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_ready_degrades_503_on_cleanup_outbox_dead_letter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app
    import sentinel.main as main_module

    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    cfg = SentinelConfig(
        environment="test",
        storage={"data_dir": str(tmp_path), "clips_dir": str(tmp_path / "clips")},
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: cfg)
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(),
    )

    engine = await _setup_db()
    tenant, _user, _cam = await _seed_base(engine)
    async for session in get_session(engine):
        session.add(
            CleanupOutboxItem(
                tenant_id=tenant.id,
                media_kind="face_crop",
                target_ref=str(tmp_path / "dead.enc"),
                status="dead_letter",
                attempts=5,
                max_attempts=5,
                last_error="permission denied",
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()

    prev_engine = getattr(app.state, "engine", None)
    prev_report = getattr(app.state, "startup_validation", None)
    app.state.engine = engine
    app.state.startup_validation = StartupValidationReport(
        ok=True,
        role="api",
        environment="test",
        checked_at="2026-12-19T00:00:00+00:00",
        findings=[],
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            resp = await anon.get("/api/ready")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert "cleanup_outbox_dead_letter" in body["degraded_reasons"]
            assert body["checks"]["cleanup_outbox"]["dead_letter"] == 1
            assert body["checks"]["cleanup_outbox"]["status"] == "critical"
    finally:
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_ready_degrades_503_on_missing_storage_data_dir_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app
    import sentinel.main as main_module

    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    missing_mount = tmp_path / "nonexistent-mount-point"
    cfg = SentinelConfig(
        environment="test",
        storage={
            "data_dir": str(missing_mount),
            "clips_dir": str(missing_mount / "clips"),
        },
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: cfg)
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(),
    )

    engine = await _setup_db()
    await _seed_base(engine)
    prev_engine = getattr(app.state, "engine", None)
    prev_report = getattr(app.state, "startup_validation", None)
    app.state.engine = engine
    app.state.startup_validation = StartupValidationReport(
        ok=True,
        role="api",
        environment="test",
        checked_at="2026-12-19T00:00:00+00:00",
        findings=[],
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            resp = await anon.get("/api/ready")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert "storage_mount_missing" in body["degraded_reasons"]
            assert body["checks"]["storage_mount"]["mount_missing"] is True
            assert body["checks"]["storage_mount"]["disk_percent"] is None
            assert body["checks"]["storage_mount"]["status"] == "critical"

        # Capability manifest also reflects missing explicit data_dir truthfully
        caps = {c["key"]: c for c in capability_manifest(cfg)["capabilities"]}
        assert caps["watchdog_readiness"]["ready"] is False
    finally:
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_ready_mediamtx_whep_unreachable_503_and_reachable_200(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app
    import sentinel.main as main_module

    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(),
    )

    engine = await _setup_db()
    await _seed_base(engine)
    prev_engine = getattr(app.state, "engine", None)
    prev_report = getattr(app.state, "startup_validation", None)
    app.state.engine = engine
    app.state.startup_validation = StartupValidationReport(
        ok=True,
        role="api",
        environment="test",
        checked_at="2026-12-19T00:00:00+00:00",
        findings=[],
    )

    # Start an ephemeral loopback TCP server to find a guaranteed-free port and also test reachable path
    async def _noop_client(_reader, writer):
        writer.close()

    server = await asyncio.start_server(_noop_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        # 1. Reachable MediaMTX -> 200
        cfg_ok = SentinelConfig(
            environment="test",
            storage={"data_dir": str(tmp_path), "clips_dir": str(tmp_path / "clips")},
            streaming={
                "whep_enabled": True,
                "mediamtx_rtsp_url": f"rtsp://127.0.0.1:{port}",
            },
        )
        monkeypatch.setattr(main_module, "load_config", lambda: cfg_ok)
        monkeypatch.setattr(system_module, "load_config", lambda: cfg_ok)

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            resp_ok = await anon.get("/api/ready")
            assert resp_ok.status_code == 200
            assert resp_ok.json()["checks"]["mediamtx_whep"]["reachable"] is True

        # 2. Close server -> unreachable MediaMTX -> 503 with mediamtx_unreachable
        server.close()
        await server.wait_closed()

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            resp_fail = await anon.get("/api/ready")
            assert resp_fail.status_code == 503
            body_fail = resp_fail.json()
            assert body_fail["status"] == "degraded"
            assert "mediamtx_unreachable" in body_fail["degraded_reasons"]
            assert body_fail["checks"]["mediamtx_whep"]["reachable"] is False
            assert body_fail["checks"]["mediamtx_whep"]["status"] == "degraded"
    finally:
        server.close()
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_ready_degrades_503_on_alert_stream_dead_letter_and_prod_missing_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app
    import sentinel.main as main_module

    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    cfg = SentinelConfig(
        environment="production",
        storage={
            "data_dir": str(tmp_path),
            "clips_dir": str(tmp_path / "clips"),
            "models_dir": str(tmp_path / "empty_models"),
        },
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: cfg)
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(dead_letter_len=3, include_workers=True),
    )

    engine = await _setup_db()
    await _seed_base(engine)
    prev_engine = getattr(app.state, "engine", None)
    prev_report = getattr(app.state, "startup_validation", None)
    app.state.engine = engine
    app.state.startup_validation = StartupValidationReport(
        ok=True,
        role="api",
        environment="production",
        checked_at="2026-12-19T00:00:00+00:00",
        findings=[],
    )

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            resp = await anon.get("/api/ready")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "degraded"
            assert "alert_stream_dead_letter" in body["degraded_reasons"]
            assert "detector_model_missing" in body["degraded_reasons"]
            assert "face_models_missing" in body["degraded_reasons"]
            assert "pad_model_missing" in body["degraded_reasons"]
            assert body["checks"]["workers_and_queues"]["alert_dead_letter"] == 3
            assert body["checks"]["models_and_pad"]["status"] == "degraded"
    finally:
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_system_readiness_returns_all_11_dependency_checks_with_status_and_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app

    monkeypatch.setenv("SENTINEL_KEY_VAULT_DIR", str(tmp_path / "kv"))
    cfg = SentinelConfig(
        environment="test",
        storage={
            "data_dir": str(tmp_path),
            "clips_dir": str(tmp_path / "clips"),
            "models_dir": str(tmp_path / "models"),
        },
        streaming={"whep_enabled": False},
    )
    monkeypatch.setattr(system_module, "load_config", lambda: cfg)
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_a, **_k: _HealthyAsyncRedis(),
    )

    engine = await _setup_db()
    await _seed_base(engine)
    client = await _make_client(engine)

    try:
        resp = await client.get("/api/system/readiness")
        assert resp.status_code == 200
        body = resp.json()

        # Verify canonical 11 dependency checks dict
        assert set(body["dependency_checks"].keys()) == EXPECTED_11_DEPENDENCY_KEYS
        valid_statuses = {"ok", "warning", "degraded", "critical"}
        for key, item in body["dependency_checks"].items():
            assert item["status"] in valid_statuses, f"{key} had invalid status {item}"
            assert isinstance(item["detail"], str) and item["detail"]

        # Verify operator checks list also surfaces the new checks with status & detail
        checks_by_key = {c["key"]: c for c in body["checks"]}
        for required_key in (
            "database",
            "redis",
            "redis_transient",
            "startup_validation",
            "camera_credentials",
            "cleanup_outbox",
            "storage_mount",
            "models_and_pad",
            "key_vault",
            "mediamtx_whep",
            "workers_and_queues",
        ):
            assert required_key in checks_by_key, f"missing {required_key} in /api/system/readiness"
            assert checks_by_key[required_key]["status"] in valid_statuses
            assert checks_by_key[required_key]["detail"]

        # KeyVault must never falsely claim tpm2_active in software host-bound mode
        assert body["dependency_checks"]["key_vault"]["custody_assurance"] == "host_bound_only"
        assert body["dependency_checks"]["key_vault"]["tpm2_active"] is False
    finally:
        await client.aclose()
        app.dependency_overrides.clear()
        await engine.dispose()


def test_load_config_supports_storage_data_dir_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SENTINEL_STORAGE__DATA_DIR", str(tmp_path))
    cfg = load_config()
    assert cfg.storage.data_dir == str(tmp_path)


def test_probe_key_vault_reports_ok_and_tpm2_active_for_hardware_tpm2(
    monkeypatch: pytest.MonkeyPatch,
):
    """Regression test (F-13 / Rank 37): custody_assurance='hardware_tpm2' must report status='ok' and tpm2_active=True."""
    from sentinel.api import system as system_module
    from sentinel.security import hardware_rot as rot_module

    class _FakeTPM2RoT:
        def status(self) -> dict:
            return {
                "custody_assurance": "hardware_tpm2",
                "backend_type": "tpm2_pcr_sealed",
                "tpm_sealed_active": True,
                "wrap_key_separated": True,
            }

    monkeypatch.setattr(rot_module, "HardwareRootOfTrust", _FakeTPM2RoT)
    tpm_probe = system_module._probe_key_vault()
    assert tpm_probe["status"] == "ok"
    assert tpm_probe["ready"] is True
    assert tpm_probe["custody_assurance"] == "hardware_tpm2"
    assert tpm_probe["backend_type"] == "tpm2_pcr_sealed"
    assert tpm_probe["tpm2_active"] is True
    assert tpm_probe["wrap_key_separated"] is True
    assert tpm_probe["degraded_reason"] is None

    class _FakeKMSRoT:
        def status(self) -> dict:
            return {
                "custody_assurance": "external_secret_kms",
                "backend_type": "external_secret_kek",
                "tpm_sealed_active": False,
                "wrap_key_separated": True,
            }

    monkeypatch.setattr(rot_module, "HardwareRootOfTrust", _FakeKMSRoT)
    kms_probe = system_module._probe_key_vault()
    assert kms_probe["status"] == "ok"
    assert kms_probe["ready"] is True
    assert kms_probe["custody_assurance"] == "external_secret_kms"
    assert kms_probe["tpm2_active"] is False
    assert kms_probe["wrap_key_separated"] is True

    class _FakeHostBoundRoT:
        def status(self) -> dict:
            return {
                "custody_assurance": "host_bound_only",
                "backend_type": "host_bound_software_ratchet",
                "tpm_sealed_active": False,
                "wrap_key_separated": False,
            }

    monkeypatch.setattr(rot_module, "HardwareRootOfTrust", _FakeHostBoundRoT)
    host_probe = system_module._probe_key_vault()
    assert host_probe["status"] == "warning"
    assert host_probe["ready"] is True
    assert host_probe["custody_assurance"] == "host_bound_only"
    assert host_probe["tpm2_active"] is False
