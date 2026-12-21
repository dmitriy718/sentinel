"""Tests for Rank 5: startup validation, Redis secret enforcement, and truthful capabilities."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.capabilities import capability_manifest
from sentinel.config import InferenceConfig, RedisConfig, SentinelConfig
from sentinel.startup_validation import (
    StartupValidationReport,
    ValidationFinding,
    validate_startup_config,
)


def _valid_prod_config(tmp_path: Path, **overrides) -> SentinelConfig:
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir(exist_ok=True)
    redis_pw = tmp_path / "redis.pw"
    redis_pw.write_text("Tr0ng-R3dis-Secret-2026!\n", encoding="utf-8")
    db_pw = tmp_path / "postgres.pw"
    db_pw.write_text("Tr0ng-Pg-Secret-2026!\n", encoding="utf-8")
    base = {
        "environment": "production",
        "debug": False,
        "server": {"debug": False},
        "security": {"secret_dir": str(secret_dir)},
        "redis": {
            "url": "redis://redis:6379/0",
            "password_file": str(redis_pw),
        },
        "database": {
            "url": "postgresql+asyncpg://sentinel@postgres:5432/sentinel",
            "password_file": str(db_pw),
        },
        "storage": {
            "models_dir": str(tmp_path / "models"),
            "clips_dir": str(tmp_path / "clips"),
            "retention_days": 30,
        },
    }
    base.update(overrides)
    return SentinelConfig(**base)


# ── Cross-setting invariants ────────────────────────────────────────────────


def test_valid_production_config_passes_for_api_role(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    monkeypatch.delenv("SENTINEL_CORS_ALLOWED_ORIGINS", raising=False)

    cfg = _valid_prod_config(tmp_path)
    report = validate_startup_config(cfg, role="api")
    assert report.ok is True
    assert report.errors == []
    assert report.role == "api"
    assert report.environment == "production"
    # Models are absent on API node -> warnings, not errors
    warn_codes = {f.code for f in report.warnings}
    assert "DETECTOR_MODEL_NOT_PROVISIONED" in warn_codes
    assert "FACE_MODELS_NOT_PROVISIONED" in warn_codes
    # Default config should not emit deprecation warnings
    assert "DEPRECATED_INFERENCE_FACE_ENABLED" not in warn_codes
    assert "DEPRECATED_INFERENCE_FACE_MODEL" not in warn_codes
    payload = report.to_dict()
    assert payload["ok"] is True
    assert "capabilities" in payload and isinstance(payload["capabilities"], dict)


def test_production_debug_flags_fail_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg_root_debug = _valid_prod_config(tmp_path, debug=True)
    rep_root = validate_startup_config(cfg_root_debug, role="api", check_models=False)
    assert rep_root.ok is False
    assert any(f.code == "PROD_DEBUG_ENABLED" and f.severity == "error" for f in rep_root.findings)

    cfg_srv_debug = _valid_prod_config(tmp_path, server={"debug": True})
    rep_srv = validate_startup_config(cfg_srv_debug, role="api", check_models=False)
    assert rep_srv.ok is False
    assert any(f.code == "PROD_DEBUG_ENABLED" and f.severity == "error" for f in rep_srv.findings)


def test_cpu_hardware_acceleration_is_rejected_as_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg = _valid_prod_config(tmp_path, inference={"hardware_acceleration": "cpu"})
    report = validate_startup_config(cfg, role="api", check_models=False)
    assert report.ok is False
    assert any(f.code == "CPU_INFERENCE_FORBIDDEN" and f.severity == "error" for f in report.findings)


def test_retention_days_out_of_bounds_is_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg_low = _valid_prod_config(
        tmp_path,
        storage={"models_dir": str(tmp_path / "m"), "retention_days": 3},
    )
    rep_low = validate_startup_config(cfg_low, role="api", check_models=False)
    assert rep_low.ok is False
    assert any(f.code == "RETENTION_DAYS_OUT_OF_BOUNDS" for f in rep_low.errors)

    cfg_high = _valid_prod_config(
        tmp_path,
        storage={"models_dir": str(tmp_path / "m"), "retention_days": 999},
    )
    rep_high = validate_startup_config(cfg_high, role="api", check_models=False)
    assert rep_high.ok is False
    assert any(f.code == "RETENTION_DAYS_OUT_OF_BOUNDS" for f in rep_high.errors)


def test_whep_cross_setting_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg = _valid_prod_config(
        tmp_path,
        streaming={
            "whep_enabled": True,
            "live_nvenc_enabled": False,
            "whep_ice_servers": [],
        },
    )
    report = validate_startup_config(cfg, role="api", check_models=False)
    assert report.ok is True  # warnings only
    warn_codes = {f.code for f in report.warnings}
    assert "WHEP_WITHOUT_NVENC" in warn_codes
    assert "WHEP_ICE_SERVERS_EMPTY" in warn_codes


def test_production_wildcard_and_insecure_cors_are_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg_wild = _valid_prod_config(
        tmp_path,
        streaming={"live_allowed_origins": ["*"]},
    )
    rep_wild = validate_startup_config(cfg_wild, role="api", check_models=False)
    assert rep_wild.ok is False
    assert any(f.code == "PROD_WILDCARD_CORS" for f in rep_wild.errors)

    monkeypatch.setenv("SENTINEL_CORS_ALLOWED_ORIGINS", "http://dashboard.example.com")
    cfg_http = _valid_prod_config(tmp_path)
    rep_http = validate_startup_config(cfg_http, role="api", check_models=False)
    assert rep_http.ok is False
    assert any(f.code == "PROD_INSECURE_CORS_ORIGIN" for f in rep_http.errors)


def test_deprecated_inference_face_fields_emit_warnings_when_customized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    assert InferenceConfig.model_fields["face_recognition_enabled"].deprecated
    assert InferenceConfig.model_fields["face_model"].deprecated

    cfg = _valid_prod_config(
        tmp_path,
        inference={"face_recognition_enabled": True, "face_model": "buffalo_s"},
        faces={"enabled": False},
    )
    report = validate_startup_config(cfg, role="api", check_models=False)
    warn_codes = {f.code for f in report.warnings}
    assert "DEPRECATED_INFERENCE_FACE_ENABLED" in warn_codes
    assert "DEPRECATED_INFERENCE_FACE_MODEL" in warn_codes


# ── Secrets & credential checks ─────────────────────────────────────────────


def test_redis_password_file_strict_enforcement_in_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    missing_file = tmp_path / "does-not-exist.pw"
    empty_file = tmp_path / "empty.pw"
    empty_file.write_text("   \n", encoding="utf-8")

    # Non-production keeps dev/test ergonomics working cleanly
    dev_cfg = SentinelConfig(
        environment="test",
        redis={"password_file": str(missing_file), "transient_password_file": str(empty_file)},
    )
    assert dev_cfg.redis.url == "redis://127.0.0.1:6379/0"

    # Production MUST raise ValueError for missing or empty configured password_file
    with pytest.raises(ValueError, match="missing or unreadable"):
        SentinelConfig(
            environment="production",
            redis={"password_file": str(missing_file)},
        )
    with pytest.raises(ValueError, match="empty"):
        SentinelConfig(
            environment="production",
            redis={"password_file": str(empty_file)},
        )
    with pytest.raises(ValueError, match="missing or unreadable"):
        SentinelConfig(
            environment="production",
            redis={"transient_password_file": str(missing_file)},
        )
    with pytest.raises(ValueError, match="empty"):
        RedisConfig._url_with_password("redis://redis:6379/0", str(empty_file), strict=True)

    # Direct RedisConfig construction under SENTINEL_ENVIRONMENT=production also fails closed
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
    with pytest.raises(ValueError, match="missing or unreadable"):
        RedisConfig(password_file=str(missing_file))


def test_startup_validation_catches_missing_redis_db_secrets_and_unwritable_secret_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg = _valid_prod_config(tmp_path)
    # Simulate a secret file vanishing or being truncated after config load
    Path(cfg.redis.password_file).unlink()
    Path(cfg.database.password_file).write_text("changeme\n", encoding="utf-8")
    # Point secret_dir to a regular file so writability check fails deterministically
    bad_secret_dir = tmp_path / "not_a_dir"
    bad_secret_dir.write_text("file", encoding="utf-8")
    cfg.security.secret_dir = str(bad_secret_dir)

    report = validate_startup_config(cfg, role="api", check_models=False)
    assert report.ok is False
    error_codes = {f.code for f in report.errors}
    assert "REDIS_PASSWORD_FILE_UNREADABLE" in error_codes
    assert "DATABASE_PASSWORD_PLACEHOLDER" in error_codes
    assert "SECRET_DIR_NOT_WRITABLE" in error_codes


def test_model_availability_severity_depends_on_role_in_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    cfg = _valid_prod_config(tmp_path)
    inf_report = validate_startup_config(cfg, role="inference", check_models=True)
    assert inf_report.ok is False
    assert any(f.code == "DETECTOR_MODEL_NOT_PROVISIONED" for f in inf_report.errors)

    faces_report = validate_startup_config(cfg, role="faces", check_models=True)
    assert faces_report.ok is False
    assert any(f.code == "FACE_MODELS_NOT_PROVISIONED" for f in faces_report.errors)

    # If faces are disabled, faces role does not error on missing face models
    cfg_no_faces = _valid_prod_config(tmp_path, faces={"enabled": False})
    faces_disabled_report = validate_startup_config(cfg_no_faces, role="faces", check_models=True)
    assert faces_disabled_report.ok is True


# ── Lifespan startup gating & revocation listener ───────────────────────────


@pytest.mark.asyncio
async def test_lifespan_refuses_fatal_production_misconfiguration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import sentinel.main as main_module

    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    bad_cfg = _valid_prod_config(
        tmp_path,
        debug=True,
        database={"url": f"sqlite+aiosqlite:///{tmp_path / 'prod.db'}"},
    )
    assert bad_cfg.environment == "production"
    monkeypatch.setattr(main_module, "load_config", lambda: bad_cfg)

    with pytest.raises(RuntimeError, match="PROD_DEBUG_ENABLED"):
        async with main_module.lifespan(main_module.app):
            pass


@pytest.mark.asyncio
async def test_lifespan_attaches_startup_validation_and_manages_revocation_listener(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import sentinel.main as main_module
    from sentinel.services import session_revocation

    db_path = tmp_path / "valid_lifespan.db"
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    valid_cfg = SentinelConfig(
        environment="test",
        database={"url": f"sqlite+aiosqlite:///{db_path}"},
        security={"secret_dir": str(secret_dir)},
        storage={"models_dir": str(tmp_path / "models"), "clips_dir": str(tmp_path / "clips")},
    )
    monkeypatch.setattr(main_module, "load_config", lambda: valid_cfg)

    events: list[str] = []

    class _FakeHub:
        async def start_remote_listener(self, *, wait_ready_timeout: float = 0.0):
            events.append("started")
            return None

        async def stop_remote_listener(self):
            events.append("stopped")

    monkeypatch.setattr(session_revocation, "get_hub", lambda: _FakeHub())

    async with main_module.lifespan(main_module.app):
        report = getattr(main_module.app.state, "startup_validation", None)
        assert isinstance(report, StartupValidationReport)
        assert report.ok is True
        assert events == ["started"]

    assert events == ["started", "stopped"]


# ── Truthful capability manifest & API contracts ────────────────────────────


def test_capability_manifest_is_truthful_for_nl_search_and_4x_subsystems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("SENTINEL_SIGLIP_WEIGHTS", raising=False)
    monkeypatch.delenv("SENTINEL_CLIP_WEIGHTS", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_PUBLIC_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", raising=False)
    monkeypatch.setenv("SENTINEL_ENV", "production")

    cfg = _valid_prod_config(tmp_path)
    manifest = capability_manifest(cfg)
    caps = {c["key"]: c for c in manifest["capabilities"]}

    # nl_search must NOT be blindly hardcoded ready=True
    assert caps["nl_search"]["ready"] is False
    assert caps["nl_search"]["reason"]

    # Every new 4.0/4.5 capability must be present and truthful
    expected_4x = {
        "early_warning",
        "whep_live",
        "optical_tamper",
        "vlm_triage",
        "face_pad",
        "postgres_ha",
        "multi_modal_sensors",
        "plugins",
        "mesh",
        "ota",
    }
    assert expected_4x.issubset(set(caps))
    # Unconfigured / unprovisioned features must never claim ready=True
    for key in (
        "early_warning",
        "whep_live",
        "vlm_triage",
        "face_pad",
        "multi_modal_sensors",
        "plugins",
        "mesh",
        "ota",
    ):
        assert caps[key]["ready"] is False, f"{key} falsely reported ready=True"
        assert caps[key]["reason"]

    # optical_tamper is wired into the production stage graph and enabled by default
    import importlib.util

    assert caps["optical_tamper"]["ready"] is (importlib.util.find_spec("torch") is not None)
    cfg_tamper_off = _valid_prod_config(tmp_path, tamper={"enabled": False})
    caps_tamper_off = {c["key"]: c for c in capability_manifest(cfg_tamper_off)["capabilities"]}
    assert caps_tamper_off["optical_tamper"]["ready"] is False
    assert caps_tamper_off["optical_tamper"]["reason"]

    # postgres_ha reflects actual PostgreSQL URL + asyncpg driver
    # (in this config URL is postgresql+asyncpg)
    assert caps["postgres_ha"]["ready"] is (importlib.util.find_spec("asyncpg") is not None)

    # Provisioning OTA pubkey flips ota to ready=True
    ota_key = tmp_path / "ota_release_pub.pem"
    ota_key.write_text("-----BEGIN PUBLIC KEY-----\nTEST\n-----END PUBLIC KEY-----\n")
    monkeypatch.setenv("SENTINEL_OTA_PUBLIC_KEY_FILE", str(ota_key))
    caps_with_ota = {c["key"]: c for c in capability_manifest(cfg)["capabilities"]}
    assert caps_with_ota["ota"]["ready"] is True


@pytest.mark.asyncio
async def test_capabilities_status_and_ready_endpoints(
    authed_client, monkeypatch: pytest.MonkeyPatch
):
    from sentinel.api import system as system_module
    from sentinel.main import app

    # 1. GET /api/system/capabilities exposes truthful 4.0/4.5 entries + startup_validation
    cap_resp = await authed_client.get("/api/system/capabilities")
    assert cap_resp.status_code == 200
    cap_body = cap_resp.json()
    assert "startup_validation" in cap_body
    assert "ok" in cap_body["startup_validation"]
    cap_keys = {c["key"] for c in cap_body["capabilities"]}
    assert {
        "nl_search",
        "early_warning",
        "whep_live",
        "optical_tamper",
        "vlm_triage",
        "face_pad",
        "postgres_ha",
        "multi_modal_sensors",
        "plugins",
        "mesh",
        "ota",
    }.issubset(cap_keys)

    # 2. GET /api/system/status preserves exact 5-key contract
    class _OkRedis:
        async def ping(self):
            return True

        async def aclose(self):
            return None

    monkeypatch.setattr(system_module.redis_async, "from_url", lambda *_a, **_k: _OkRedis())

    from tests.conftest import _setup_db

    engine = await _setup_db()
    prev_engine = getattr(app.state, "engine", None)
    app.state.engine = engine

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            status_resp = await anon.get("/api/system/status")
            assert status_resp.status_code == 200
            assert set(status_resp.json()) == {
                "status",
                "version",
                "uptime_seconds",
                "redis",
                "database",
            }

            # 3. GET /api/ready returns 503 when startup_validation has fatal errors
            prev_report = getattr(app.state, "startup_validation", None)
            app.state.startup_validation = StartupValidationReport(
                ok=False,
                role="api",
                environment="production",
                checked_at="2026-12-19T00:00:00+00:00",
                findings=[
                    ValidationFinding(
                        code="PROD_DEBUG_ENABLED",
                        severity="error",
                        message="Debug mode must be disabled in production",
                        component="server",
                    )
                ],
            )
            try:
                ready_fail = await anon.get("/api/ready")
                assert ready_fail.status_code == 503
                ready_body = ready_fail.json()
                assert ready_body["status"] == "degraded"
                assert ready_body["startup_validation"]["ok"] is False
                assert ready_body["startup_validation"]["error_count"] == 1

                # 4. GET /api/ready returns 200 when startup_validation.ok is True and Redis+DB are connected
                app.state.startup_validation = StartupValidationReport(
                    ok=True,
                    role="api",
                    environment="test",
                    checked_at="2026-12-19T00:00:00+00:00",
                    findings=[],
                )
                ready_ok = await anon.get("/api/ready")
                assert ready_ok.status_code == 200
                ready_ok_body = ready_ok.json()
                assert ready_ok_body["status"] == "ok"
                assert ready_ok_body["startup_validation"]["ok"] is True
            finally:
                app.state.startup_validation = prev_report
    finally:
        app.state.engine = prev_engine
        await engine.dispose()

    # 5. GET /api/system/readiness exposes startup_validation summary and check
    readiness_resp = await authed_client.get("/api/system/readiness")
    assert readiness_resp.status_code == 200
    readiness_body = readiness_resp.json()
    assert "startup_validation" in readiness_body
    sv_check = next(c for c in readiness_body["checks"] if c["key"] == "startup_validation")
    assert sv_check["ready"] is True


# ── F-25 & OTA alias capability probes + worker/faces startup gates ─────────


def test_nl_search_capability_requires_cuda_and_matching_package_weights(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import importlib.util
    import sys
    import types
    from sentinel.capabilities import _probe_nl_search_capability, _probe_ota_capability

    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    siglip_weights = tmp_path / "siglip.pt"
    siglip_weights.write_bytes(b"siglip-weights")
    clip_weights = tmp_path / "clip.pt"
    clip_weights.write_bytes(b"clip-weights")
    cfg = _valid_prod_config(tmp_path, storage={"models_dir": str(tmp_path / "models"), "clips_dir": str(clips_dir), "retention_days": 30})

    def _fake_find_spec(present: set[str]):
        return lambda name: object() if name in present else None

    def _fake_torch(cuda_ok: bool):
        mod = types.ModuleType("torch")
        cuda_ns = types.SimpleNamespace(is_available=lambda: cuda_ok)
        mod.cuda = cuda_ns  # type: ignore[attr-defined]
        return mod

    # Case 1: open_clip installed + CLIP weights only (mismatched package/weights) -> not ready
    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec({"cv2", "numpy", "torch", "open_clip"}))
    monkeypatch.delenv("SENTINEL_SIGLIP_WEIGHTS", raising=False)
    monkeypatch.setenv("SENTINEL_CLIP_WEIGHTS", str(clip_weights))
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(True))
    avail, ready, reason = _probe_nl_search_capability(cfg)
    assert avail is True
    assert ready is False
    assert reason and "do not match" in reason

    # Case 2: open_clip + SigLIP weights properly paired, but CUDA unavailable -> not ready
    monkeypatch.setenv("SENTINEL_SIGLIP_WEIGHTS", str(siglip_weights))
    monkeypatch.delenv("SENTINEL_CLIP_WEIGHTS", raising=False)
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(False))
    avail, ready, reason = _probe_nl_search_capability(cfg)
    assert avail is True
    assert ready is False
    assert reason and "CUDA" in reason

    # Case 3: open_clip + SigLIP weights properly paired ON CUDA -> ready=True
    monkeypatch.setitem(sys.modules, "torch", _fake_torch(True))
    avail, ready, reason = _probe_nl_search_capability(cfg)
    assert (avail, ready, reason) == (True, True, None)

    # Case 4: clip + CLIP weights properly paired ON CUDA -> ready=True
    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec({"cv2", "numpy", "torch", "clip"}))
    monkeypatch.delenv("SENTINEL_SIGLIP_WEIGHTS", raising=False)
    monkeypatch.setenv("SENTINEL_CLIP_WEIGHTS", str(clip_weights))
    avail, ready, reason = _probe_nl_search_capability(cfg)
    assert (avail, ready, reason) == (True, True, None)

    # OTA capability honors all three release-authority env vars
    monkeypatch.delenv("SENTINEL_OTA_PUBLIC_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", raising=False)
    assert _probe_ota_capability()[1] is False

    pub_file = tmp_path / "ota_rel.pub"
    pub_file.write_text("-----BEGIN PUBLIC KEY-----\nTEST\n-----END PUBLIC KEY-----\n", encoding="utf-8")
    monkeypatch.setenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", str(pub_file))
    assert _probe_ota_capability() == (True, True, None)

    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.setenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", "-----BEGIN PUBLIC KEY-----\nTEST\n-----END PUBLIC KEY-----")
    assert _probe_ota_capability() == (True, True, None)


@pytest.mark.asyncio
async def test_alert_worker_and_faces_entrypoint_fail_closed_in_production(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from scripts import run_faces_service
    from sentinel import alert_worker

    monkeypatch.delenv("SENTINEL_ENV", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    bad_worker_cfg = _valid_prod_config(
        tmp_path,
        debug=True,
        database={"url": f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}"},
    )
    monkeypatch.setattr(alert_worker, "load_config", lambda: bad_worker_cfg)
    with pytest.raises(RuntimeError, match="PROD_DEBUG_ENABLED"):
        await alert_worker.run_alert_worker()

    bad_faces_cfg = _valid_prod_config(
        tmp_path,
        database={"url": f"sqlite+aiosqlite:///{tmp_path / 'faces.db'}"},
    )
    monkeypatch.setattr(run_faces_service, "load_config", lambda: bad_faces_cfg)
    with pytest.raises(RuntimeError, match="FACE_MODELS_NOT_PROVISIONED"):
        run_faces_service.main()
