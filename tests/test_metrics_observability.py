"""Rank 22 — Runtime Metrics, Label Safety & Operational Observability Tests."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.api.deps import get_db_session
from sentinel.gpu_runtime import nvml_governor
from sentinel.gpu_runtime.nvml_governor import GPUMetricsSnapshot
from sentinel.gpu_runtime.vram_ledger import (
    SLOT_FACE_ORT_P2,
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
    reset_default_vram_ledger,
)
from sentinel.main import app
from sentinel.metrics import exporter as exporter_mod
from sentinel.metrics.exporter import (
    FORBIDDEN_LABEL_KEYS,
    PrometheusMetricsRegistry,
    global_metrics_registry,
    record_pad_attempt,
    set_risk_drift_state,
)
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.outbox import CleanupOutboxItem
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.services import live_metrics
from sentinel.utils.security import hash_password


@pytest.fixture(autouse=True)
def _reset_metrics_and_ledger():
    global_metrics_registry.reset()
    reset_default_vram_ledger(None)
    yield
    global_metrics_registry.reset()
    reset_default_vram_ledger(None)


class _FakeAsyncRedis:
    """Minimal async Redis stub supporting strings, hashes, and info/pubsub."""

    def __init__(
        self,
        *,
        strings: dict[str, bytes | str] | None = None,
        hashes: dict[str, dict[str, str]] | None = None,
    ) -> None:
        self._strings = {
            k: (v.encode("utf-8") if isinstance(v, str) else v)
            for k, v in (strings or {}).items()
        }
        self._hashes = {
            k: {fk.encode("utf-8"): str(fv).encode("utf-8") for fk, fv in hv.items()}
            for k, hv in (hashes or {}).items()
        }

    async def get(self, key: str) -> bytes | None:
        return self._strings.get(key)

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        return dict(self._hashes.get(key, {}))

    async def info(self, section: str) -> dict[str, Any]:
        if section == "memory":
            return {"used_memory": 4096}
        if section == "clients":
            return {"pubsub_clients": 2, "connected_clients": 5}
        return {}

    async def pubsub_channels(self, _pattern: str) -> list[bytes]:
        return [b"sentinel:live:1:v"]

    async def aclose(self) -> None:
        return None


def test_prometheus_label_value_escaping_and_injection_prevention():
    """Prometheus 0.0.4 escaping must neutralize quotes, backslashes, and newlines."""
    reg = PrometheusMetricsRegistry()
    injected_val = 'quote" and back\\slash and line\nbreak\nsynthetic_pwned_metric{a="1"} 999'

    reg.increment_counter(
        "sentinel_alerts_triggered_total",
        1.0,
        labels={
            "severity": injected_val,
            "123invalid": "dropped",
            'bad}label\nfake_metric 1': "dropped",
            "has space": "dropped",
        },
    )

    prom_text = reg.generate_prometheus_text()
    lines = prom_text.splitlines()

    # No injected synthetic metric line may ever appear at line start.
    assert not any(line.startswith("synthetic_pwned_metric") for line in lines)
    assert not any(line.startswith("fake_metric") for line in lines)
    assert "123invalid" not in prom_text
    assert "has space" not in prom_text

    expected_escaped = (
        'severity="quote\\" and back\\\\slash and line\\nbreak\\n'
        'synthetic_pwned_metric{a=\\"1\\"} 999"'
    )
    matching = [
        line
        for line in lines
        if line.startswith("sentinel_alerts_triggered_total{")
    ]
    assert len(matching) == 1
    assert expected_escaped in matching[0]
    assert matching[0].endswith("} 1.0")

    with pytest.raises(ValueError):
        reg.register_gauge("bad metric name\ninjected 1", "nope")


def test_forbidden_pii_label_keys_are_stripped():
    """PII and unbounded cardinality label keys must never enter Prometheus or JSON summary."""
    reg = PrometheusMetricsRegistry()

    forbidden_samples = {
        "face_name": "Alice Vance",
        "identity_name": "Employee-42",
        "email": "alice@example.com",
        "ip_address": "10.0.0.42",
        "source_uri": "rtsp://admin:supersecret@10.0.0.50:554/stream1",
        "password": "s3cr3t-password",
        "token": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "embedding": "[0.123,0.456,0.789]",
        "Email": "upper@example.com",
        "Face_Name": "Bob",
    }
    for key in (
        "face_name",
        "identity_name",
        "email",
        "ip_address",
        "source_uri",
        "password",
        "token",
        "embedding",
    ):
        assert key in FORBIDDEN_LABEL_KEYS

    reg.set_gauge(
        "sentinel_fps",
        24.5,
        labels={"camera_id": "7", **forbidden_samples},
    )

    prom_text = reg.generate_prometheus_text()
    summary = reg.get_summary_dict()

    assert 'sentinel_fps{camera_id="7"} 24.5' in prom_text
    assert '{camera_id="7"}' in summary["gauges"]["sentinel_fps"]

    for forbidden_key, forbidden_val in forbidden_samples.items():
        assert forbidden_key not in prom_text
        assert forbidden_val not in prom_text
        assert forbidden_key not in json.dumps(summary)
        assert forbidden_val not in json.dumps(summary)


def test_nvml_gpu_probe_populates_real_gpu_gauges_and_vram_ledger(monkeypatch):
    """Mocked probe_nvidia_gpu and VRAMLedger must populate real GPU/VRAM gauges."""
    snap = GPUMetricsSnapshot(
        temp_c=71.5,
        power_w=118.0,
        vram_used_mb=2048.0,
        vram_total_mb=8192.0,
        source="pynvml",
    )
    monkeypatch.setattr(nvml_governor, "probe_nvidia_gpu", lambda _idx=0: snap)

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0, apply_hardware_caps=False)
    ledger.reserve(SLOT_YOLO_PYTORCH, "yolo_main", 1024)
    ledger.reserve(SLOT_FACE_ORT_P2, "face_embedder", 256)
    ledger.reconcile_with_nvml(probe_fn=lambda _idx: snap, drift_warn_mb=512)
    reset_default_vram_ledger(ledger)

    reg = PrometheusMetricsRegistry()
    prom_text = reg.generate_prometheus_text()
    summary = reg.get_summary_dict()

    # GPU gauges are real values, NOT hardcoded 0.0
    assert summary["gauges"]["sentinel_gpu_utilization_percent"][""] == pytest.approx(25.0)
    assert summary["gauges"]["sentinel_gpu_memory_used_bytes"][""] == pytest.approx(
        2048.0 * 1024.0 * 1024.0
    )
    assert summary["gauges"]["sentinel_gpu_memory_total_bytes"][""] == pytest.approx(
        8192.0 * 1024.0 * 1024.0
    )
    assert summary["gauges"]["sentinel_gpu_temperature_celsius"][""] == pytest.approx(71.5)

    # VRAM ledger slot ownership, drift, and untracked warning
    assert 'sentinel_vram_slot_used_mb{owner="yolo_main",slot="yolo_pytorch"} 1024.0' in prom_text
    assert 'sentinel_vram_slot_used_mb{owner="face_embedder",slot="face_ort_p2"} 256.0' in prom_text
    # Drift = 2048 - (1024 + 256) = 768.0 MB > warn 512 MB
    assert summary["gauges"]["sentinel_vram_drift_mb"][""] == pytest.approx(768.0)
    assert summary["gauges"]["sentinel_vram_untracked_warning"][""] == 1.0
    assert 'sentinel_health_threshold_breached{check="vram_untracked_warning"} 1.0' in prom_text
    assert "vram_untracked_warning" in summary["health_thresholds"]["breached_checks"]


@pytest.mark.asyncio
async def test_redis_inference_status_fallback_and_patterns_faces_summaries(monkeypatch):
    """When local NVML is absent, Redis sentinel:inference:status populates GPU gauges safely."""
    monkeypatch.setattr(
        nvml_governor,
        "probe_nvidia_gpu",
        lambda _idx=0: GPUMetricsSnapshot(None, None, None, None, "unavailable"),
    )

    fake_transient = _FakeAsyncRedis()
    fake_main = _FakeAsyncRedis(
        strings={
            "sentinel:inference:status": json.dumps(
                {
                    "state": "running",
                    "gpu": {
                        "name": "NVIDIA GeForce RTX 5060",
                        "total_memory_mb": 8192,
                        "used_memory_mb": 3072,
                        "utilization_percent": 61.5,
                        "temp_c": 69.0,
                    },
                }
            ),
            "sentinel:faces:status": json.dumps(
                {
                    "available": True,
                    "open_cameras": [1, 2],
                    "crops_sent": 420,
                    "crops_dropped": 3,
                    "pad_degraded": False,
                    # PII fields injected into status must be ignored!
                    "face_name": "Secret Person",
                    "email": "secret@example.com",
                }
            ),
        },
        hashes={
            "sentinel:patterns:metrics": {
                "pose_ms_p50": "8.4",
                "pose_ms_p95": "14.2",
                "crops_posed_total": "1500",
                "crops_dropped_budget": "12",
                "events_total": "9",
                "stream_len": "4",
                "face_name": "ShouldNotAppear",
            }
        },
    )

    monkeypatch.setattr(live_metrics, "get_transient_redis_async", lambda **_k: fake_transient)
    monkeypatch.setattr(live_metrics, "get_main_redis_async", lambda **_k: fake_main)

    await live_metrics.sample_live_metrics()
    prom_text = global_metrics_registry.generate_prometheus_text()
    summary = global_metrics_registry.get_summary_dict()

    # GPU fallback gauges survived sample_hardware_metrics() without being clobbered to 0.0!
    assert summary["gauges"]["sentinel_gpu_utilization_percent"][""] == pytest.approx(61.5)
    assert summary["gauges"]["sentinel_gpu_memory_used_bytes"][""] == pytest.approx(
        3072.0 * 1024.0 * 1024.0
    )
    assert summary["gauges"]["sentinel_gpu_memory_total_bytes"][""] == pytest.approx(
        8192.0 * 1024.0 * 1024.0
    )
    assert summary["gauges"]["sentinel_gpu_temperature_celsius"][""] == pytest.approx(69.0)

    # Pattern & face summary counters exported with zero PII
    assert "sentinel_patterns_pose_ms_p95 14.2" in prom_text
    assert "sentinel_patterns_crops_posed_total 1500.0" in prom_text
    assert 'sentinel_patterns_crops_dropped_total{reason="budget"} 12.0' in prom_text
    assert "sentinel_patterns_events_total 9.0" in prom_text
    assert "sentinel_faces_stage_available 1.0" in prom_text
    assert "sentinel_faces_open_cameras 2.0" in prom_text
    assert "sentinel_faces_crops_sent_total 420.0" in prom_text
    assert "sentinel_faces_crops_dropped_total 3.0" in prom_text
    assert "Secret Person" not in prom_text
    assert "secret@example.com" not in prom_text
    assert "ShouldNotAppear" not in prom_text


@pytest.mark.asyncio
async def test_metrics_and_summary_endpoints_export_full_observability_and_enforce_admin(
    tmp_path, monkeypatch
):
    """Both /metrics and /api/metrics/summary must export all Rank 22 metrics and gate non-admins."""
    db_file = tmp_path / "metrics_observability.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="ObsTenant", slug="obs-tenant")
        session.add(tenant)
        await session.flush()

        plat_admin = User(
            tenant_id=tenant.id,
            email="plat@obs.test",
            password_hash=hash_password("password123"),
            role="admin",
            is_platform_admin=True,
        )
        owner = User(
            tenant_id=tenant.id,
            email="owner@obs.test",
            password_hash=hash_password("password123"),
            role="owner",
            is_platform_admin=False,
        )
        # Plaintext RTSP URI triggers migration_007_camera_credentials unresolved_count = 1
        unprotected_cam = Camera(
            tenant_id=tenant.id,
            name="PlaintextCam",
            source_type="rtsp",
            source_uri="rtsp://user:pass@192.168.1.99:554/stream",
        )
        session.add_all([plat_admin, owner, unprotected_cam])
        await session.flush()

        # Seed cleanup outbox items in pending, failed, and dead_letter states
        session.add_all(
            [
                CleanupOutboxItem(
                    tenant_id=tenant.id,
                    media_kind="clip",
                    target_ref="clip_pending.mp4",
                    status="pending",
                ),
                CleanupOutboxItem(
                    tenant_id=tenant.id,
                    media_kind="clip",
                    target_ref="clip_failed.mp4",
                    status="failed",
                    attempts=2,
                ),
                CleanupOutboxItem(
                    tenant_id=tenant.id,
                    media_kind="clip",
                    target_ref="clip_dead.mp4",
                    status="dead_letter",
                    attempts=10,
                    last_error="disk_io_error",
                ),
            ]
        )
        await session.commit()
        break

    # Mock high GPU temp (>= 83C), high disk (>= 90%), and VRAM ledger with untracked drift
    hot_snap = GPUMetricsSnapshot(
        temp_c=86.0,
        power_w=145.0,
        vram_used_mb=4096.0,
        vram_total_mb=8192.0,
        source="pynvml",
    )
    monkeypatch.setattr(nvml_governor, "probe_nvidia_gpu", lambda _idx=0: hot_snap)
    monkeypatch.setattr(
        exporter_mod.psutil,
        "disk_usage",
        lambda _path="/": SimpleNamespace(percent=92.5),
    )
    monkeypatch.setattr(live_metrics, "get_transient_redis_async", lambda **_k: _FakeAsyncRedis())
    monkeypatch.setattr(live_metrics, "get_main_redis_async", lambda **_k: _FakeAsyncRedis())

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0, apply_hardware_caps=False)
    ledger.reserve(SLOT_YOLO_PYTORCH, "yolo_detector", 1536)
    ledger.reconcile_with_nvml(probe_fn=lambda _idx: hot_snap, drift_warn_mb=512)
    reset_default_vram_ledger(ledger)

    # Record PAD attempt and Risk Drift state via helper functions
    record_pad_attempt(tenant_id=1, outcome="spoof_rejected")
    set_risk_drift_state(camera_id=1, pattern="intrusion", state_code=2)

    async def override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override_db
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # Non-platform-admin (owner) gets 403 on BOTH /metrics and /api/metrics/summary
            owner_login = await client.post(
                "/api/auth/login",
                json={"email": "owner@obs.test", "password": "password123"},
            )
            owner_headers = {"Authorization": f"Bearer {owner_login.json()['access_token']}"}
            assert (await client.get("/metrics", headers=owner_headers)).status_code == 403
            assert (await client.get("/api/metrics/summary", headers=owner_headers)).status_code == 403

            # Platform admin gets 200 on BOTH /metrics and /api/metrics/summary
            plat_login = await client.post(
                "/api/auth/login",
                json={"email": "plat@obs.test", "password": "password123"},
            )
            plat_headers = {"Authorization": f"Bearer {plat_login.json()['access_token']}"}

            prom_res = await client.get("/metrics", headers=plat_headers)
            assert prom_res.status_code == 200
            prom_text = prom_res.text

            # Capability readiness
            assert 'sentinel_capability_ready{capability="live_view"} 1.0' in prom_text
            assert 'sentinel_capability_ready{capability="alerts"}' in prom_text

            # GPU & VRAM ledger
            assert "sentinel_gpu_temperature_celsius 86.0" in prom_text
            assert "sentinel_gpu_utilization_percent 50.0" in prom_text
            assert (
                'sentinel_vram_slot_used_mb{owner="yolo_detector",slot="yolo_pytorch"} 1536.0'
                in prom_text
            )
            assert "sentinel_vram_drift_mb 2560.0" in prom_text
            assert "sentinel_vram_untracked_warning 1.0" in prom_text

            # Cleanup outbox counts
            assert "sentinel_cleanup_outbox_pending 1.0" in prom_text
            assert "sentinel_cleanup_outbox_failed 1.0" in prom_text
            assert "sentinel_cleanup_outbox_dead_letter 1.0" in prom_text

            # Migration postconditions (unprotected RTSP camera URI caught)
            assert (
                'sentinel_migration_unresolved_rows{check="migration_007_camera_credentials"} 1.0'
                in prom_text
            )

            # PAD counter & risk drift gauge
            assert 'sentinel_pad_attempts_total{outcome="spoof_rejected",tenant_id="1"} 1.0' in prom_text
            assert 'sentinel_risk_drift_state{camera_id="1",pattern="intrusion"} 2.0' in prom_text

            # Actionable health threshold breaches
            for check_name in (
                "outbox_dead_letter",
                "migration_unresolved",
                "vram_untracked_warning",
                "gpu_temp",
                "disk_percent",
            ):
                assert (
                    f'sentinel_health_threshold_breached{{check="{check_name}"}} 1.0'
                    in prom_text
                )

            # Verify /api/metrics/summary matches and includes actionable health_thresholds
            summary_res = await client.get("/api/metrics/summary", headers=plat_headers)
            assert summary_res.status_code == 200
            summary = summary_res.json()

            assert summary["gauges"]["sentinel_cleanup_outbox_pending"][""] == 1.0
            assert summary["gauges"]["sentinel_cleanup_outbox_failed"][""] == 1.0
            assert summary["gauges"]["sentinel_cleanup_outbox_dead_letter"][""] == 1.0
            assert (
                summary["gauges"]["sentinel_migration_unresolved_rows"][
                    '{check="migration_007_camera_credentials"}'
                ]
                == 1.0
            )
            assert (
                summary["counters"]["sentinel_pad_attempts_total"][
                    '{outcome="spoof_rejected",tenant_id="1"}'
                ]
                == 1.0
            )
            assert (
                summary["gauges"]["sentinel_risk_drift_state"][
                    '{camera_id="1",pattern="intrusion"}'
                ]
                == 2.0
            )
            assert '{capability="live_view"}' in summary["gauges"]["sentinel_capability_ready"]
            assert (
                '{owner="yolo_detector",slot="yolo_pytorch"}'
                in summary["gauges"]["sentinel_vram_slot_used_mb"]
            )

            ht = summary["health_thresholds"]
            assert ht["overall_healthy"] is False
            assert set(ht["breached_checks"]) == {
                "outbox_dead_letter",
                "migration_unresolved",
                "vram_untracked_warning",
                "gpu_temp",
                "disk_percent",
            }
            assert ht["checks"]["gpu_temp"]["value"] == pytest.approx(86.0)
            assert ht["checks"]["disk_percent"]["value"] == pytest.approx(92.5)
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


def test_healthy_baseline_and_empty_pad_risk_drift_render_cleanly(monkeypatch):
    """When all thresholds are nominal and no PAD/drift traffic occurred, metrics stay healthy."""
    cool_snap = GPUMetricsSnapshot(
        temp_c=54.0,
        power_w=40.0,
        vram_used_mb=512.0,
        vram_total_mb=8192.0,
        source="pynvml",
    )
    monkeypatch.setattr(nvml_governor, "probe_nvidia_gpu", lambda _idx=0: cool_snap)
    monkeypatch.setattr(
        exporter_mod.psutil,
        "disk_usage",
        lambda _path="/": SimpleNamespace(percent=42.0),
    )

    reg = PrometheusMetricsRegistry()
    prom_text = reg.generate_prometheus_text()
    summary = reg.get_summary_dict()

    assert "sentinel_pad_attempts_total 0" in prom_text
    assert "sentinel_risk_drift_state 0.0" in prom_text
    assert summary["health_thresholds"]["overall_healthy"] is True
    assert summary["health_thresholds"]["breached_checks"] == []
    for check_name in (
        "outbox_dead_letter",
        "migration_unresolved",
        "vram_untracked_warning",
        "gpu_temp",
        "disk_percent",
    ):
        assert f'sentinel_health_threshold_breached{{check="{check_name}"}} 0.0' in prom_text


@pytest.mark.asyncio
async def test_database_observability_sampling_is_non_fatal_on_error(tmp_path):
    """Broken DB sessions or missing tables must never crash observability sampling."""
    reg = PrometheusMetricsRegistry()

    class _BrokenSession:
        async def execute(self, *_args, **_kwargs):
            raise RuntimeError("db unavailable")

        async def connection(self):
            raise RuntimeError("db unavailable")

    await live_metrics.sample_database_observability_metrics(
        _BrokenSession(), registry=reg, timeout=0.5
    )
    # Registry still renders cleanly without raising
    assert "sentinel_cleanup_outbox_dead_letter 0.0" in reg.generate_prometheus_text()

    # Also test AsyncEngine path with clean SQLite DB
    db_file = tmp_path / "clean_engine_obs.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await live_metrics.sample_database_observability_metrics(
            engine, registry=reg, timeout=1.5
        )
        summary = reg.get_summary_dict()
        assert summary["gauges"]["sentinel_cleanup_outbox_dead_letter"][""] == 0.0
        assert (
            summary["gauges"]["sentinel_migration_unresolved_rows"][
                '{check="migration_007_camera_credentials"}'
            ]
            == 0.0
        )
        assert (
            summary["gauges"]["sentinel_migration_unresolved_rows"][
                '{check="migration_011_merkle_integrity"}'
            ]
            == 0.0
        )
        assert summary["health_thresholds"]["checks"]["migration_unresolved"]["breached"] is False
    finally:
        await engine.dispose()
