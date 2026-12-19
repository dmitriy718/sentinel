"""Regression tests for Rank 20: Migration 007/027 camera credential protection, /api/ready gate, CLI & pipeline quarantine."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

import sentinel.migrations.runner as runner_mod
from sentinel.cli.sentinelctl import main as sentinelctl_main
from sentinel.migrations.postconditions import verify_and_repair_camera_credentials
from sentinel.migrations.runner import (
    MIGRATION_007_TASK_NAME,
    MIGRATION_027_TASK_NAME,
    MIGRATION_VERSIONS,
    run_migrations,
)
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.startup_validation import StartupValidationReport
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
    scan_unprotected_camera_uris,
)


async def _create_pre_007_legacy_db(engine) -> None:
    """Create a realistic pre-007 SQLite DB with migrations 002..006 already applied."""
    async with engine.begin() as conn:
        await conn.exec_driver_sql(
            "CREATE TABLE schema_migrations ("
            "version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE tenants ("
            "id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL, "
            "slug VARCHAR(63) NOT NULL, timezone VARCHAR(64) NOT NULL DEFAULT 'UTC')"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE users ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "email VARCHAR(255) NOT NULL, role VARCHAR(32) NOT NULL DEFAULT 'owner', "
            "is_platform_admin BOOLEAN NOT NULL DEFAULT 0, "
            "token_version INTEGER NOT NULL DEFAULT 1)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE cameras ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "name VARCHAR(255) NOT NULL, source_type VARCHAR(20) NOT NULL, "
            "source_uri VARCHAR(1000) NOT NULL, deleted_at DATETIME)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE alerts ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "camera_id INTEGER NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'open', "
            "source_event_id VARCHAR(64))"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE alert_clips ("
            "id INTEGER PRIMARY KEY, alert_id INTEGER NOT NULL, "
            "created_at DATETIME)"
        )
        await conn.exec_driver_sql(
            "CREATE TABLE incidents ("
            "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
            "title VARCHAR(200) NOT NULL, status VARCHAR(20) NOT NULL DEFAULT 'open', "
            "severity VARCHAR(20) NOT NULL DEFAULT 'medium', "
            "alert_ids TEXT)"
        )
        await conn.execute(
            text(
                "INSERT INTO schema_migrations(version, applied_at) "
                "VALUES (:version, '2026-01-01T00:00:00+00:00')"
            ),
            [{"version": f"{v:03d}"} for v in range(2, 7)],
        )
        await conn.exec_driver_sql(
            "INSERT INTO tenants(id, name, slug) VALUES (1, 'Alpha', 'alpha')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO users(id, tenant_id, email, role, is_platform_admin) "
            "VALUES (1, 1, 'owner@alpha.test', 'owner', 0)"
        )
        await conn.exec_driver_sql(
            """
            INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) VALUES
                (1, 1, 'Gate Cam', 'rtsp', 'rtsp://admin:gate-secret-1@10.0.0.10:554/stream1'),
                (2, 1, 'Dock Cam', 'rtsp', 'rtsp://admin:dock-secret-2@10.0.0.11:554/stream2'),
                (3, 1, 'Local USB', 'usb', '/dev/video0')
            """
        )


@pytest.mark.asyncio
async def test_migration_007_failure_blocks_completion_records_checkpoint_and_retries_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """F-05: A failed row must roll back 007, never mark 007 applied, record checkpoint, and retry cleanly."""
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "pre_007_fail.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")

    real_protect = runner_mod.protect_camera_uri

    def _flaky_protect(uri: str, source_type: str) -> str:
        if "10.0.0.11" in uri:
            raise RuntimeError("simulated HSM key failure for rtsp://admin:dock-secret-2@10.0.0.11:554/stream2")
        return real_protect(uri, source_type)

    try:
        await _create_pre_007_legacy_db(engine)
        monkeypatch.setattr(runner_mod, "protect_camera_uri", _flaky_protect)

        with pytest.raises(RuntimeError, match="Migration 007 failed"):
            await run_migrations(engine)

        async with engine.connect() as conn:
            applied_versions = {
                row[0]
                for row in (
                    await conn.exec_driver_sql("SELECT version FROM schema_migrations")
                ).fetchall()
            }
            assert "007" not in applied_versions

            # Atomic rollback: camera #1 was rolled back (not partially left inconsistent)
            cam1_uri = (
                await conn.exec_driver_sql("SELECT source_uri FROM cameras WHERE id = 1")
            ).scalar_one()
            assert cam1_uri == "rtsp://admin:gate-secret-1@10.0.0.10:554/stream1"

            # Checkpoint recorded failure with failed_camera_ids=[2] and redacted error!
            cp = (
                await conn.execute(
                    text(
                        "SELECT status, failed_rows, details_json, last_error "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '007' AND task_name = :task"
                    ),
                    {"task": MIGRATION_007_TASK_NAME},
                )
            ).one()
            assert cp[0] == "failed"
            assert cp[1] == 1
            details = json.loads(cp[2])
            assert details["failed_camera_ids"] == [2]
            assert "dock-secret-2" not in (cp[3] or "")
            assert "dock-secret-2" not in (cp[2] or "")

        # Clear injected failure and re-run migrations -> succeeds atomically & completely
        monkeypatch.setattr(runner_mod, "protect_camera_uri", real_protect)
        applied_second = await run_migrations(engine)
        assert applied_second == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("007"):])
        assert "007" in applied_second
        assert "027" in applied_second

        async with engine.connect() as conn:
            rows = (
                await conn.exec_driver_sql(
                    "SELECT id, source_type, source_uri, source_fingerprint "
                    "FROM cameras ORDER BY id"
                )
            ).fetchall()
            assert rows[0][2].startswith("enc:v1:")
            assert reveal_camera_uri(rows[0][2]) == "rtsp://admin:gate-secret-1@10.0.0.10:554/stream1"
            assert rows[0][3] and len(rows[0][3]) == 64

            assert rows[1][2].startswith("enc:v1:")
            assert reveal_camera_uri(rows[1][2]) == "rtsp://admin:dock-secret-2@10.0.0.11:554/stream2"
            assert rows[1][3] and len(rows[1][3]) == 64

            assert rows[2][2] == "/dev/video0"
            assert rows[2][3] and len(rows[2][3]) == 64

            cp_after = (
                await conn.execute(
                    text(
                        "SELECT status, failed_rows, last_error "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '007' AND task_name = :task"
                    ),
                    {"task": MIGRATION_007_TASK_NAME},
                )
            ).one()
            assert tuple(cp_after) == ("completed", 0, None)

        assert await scan_unprotected_camera_uris(engine, verify_decryptable=True) == []
        # Strictly idempotent on subsequent boots
        assert await run_migrations(engine) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_027_catches_legacy_db_with_007_already_applied_and_plaintext_rtsp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Migration 027 catches legacy DBs where 007 was already recorded while plaintext RTSP rows survived."""
    assert "027" in MIGRATION_VERSIONS
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "legacy_007_applied_plaintext.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")

    plaintext_uri = "rtsp://legacyuser:legacy-pass-77@192.168.50.9:554/live"
    real_protect = runner_mod.protect_camera_uri

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            # Mark 002..026 already applied (simulating pre-Rank-20 appliance that had 007 recorded)
            await conn.exec_driver_sql(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
            await conn.execute(
                text(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (:version, '2026-06-01T00:00:00+00:00')"
                ),
                [{"version": f"{v:03d}"} for v in range(2, 27)],
            )

        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Legacy Site", slug="legacy-site")
            session.add(tenant)
            await session.flush()
            session.add(
                Camera(
                    id=1,
                    tenant_id=tenant.id,
                    name="Legacy RTSP",
                    source_type="rtsp",
                    source_uri=plaintext_uri,
                    source_fingerprint=None,
                )
            )
            await session.commit()

        # Part 1: If encryption fails during 027, checkpoint records status='unresolved' and 027 is NOT marked applied
        def _boom_protect(_uri: str, _stype: str) -> str:
            raise RuntimeError("key vault temporarily locked")

        monkeypatch.setattr(runner_mod, "protect_camera_uri", _boom_protect)
        with pytest.raises(RuntimeError, match="Migration 027"):
            await run_migrations(engine)

        async with engine.connect() as conn:
            has_027 = (
                await conn.exec_driver_sql(
                    "SELECT 1 FROM schema_migrations WHERE version = '027'"
                )
            ).first()
            assert has_027 is None
            cp_fail = (
                await conn.execute(
                    text(
                        "SELECT status, failed_rows, details_json "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '027' AND task_name = :task"
                    ),
                    {"task": MIGRATION_027_TASK_NAME},
                )
            ).one()
            assert cp_fail[0] == "unresolved"
            assert cp_fail[1] == 1
            assert json.loads(cp_fail[2])["failed_camera_ids"] == [1]

        # Part 2: Restore healthy encryption -> Migration 027 encrypts plaintext row and completes cleanly
        monkeypatch.setattr(runner_mod, "protect_camera_uri", real_protect)
        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("027") :])

        async with engine.connect() as conn:
            stored_uri, stored_fp = (
                await conn.exec_driver_sql(
                    "SELECT source_uri, source_fingerprint FROM cameras WHERE id = 1"
                )
            ).one()
            assert stored_uri.startswith("enc:v1:")
            assert reveal_camera_uri(stored_uri) == plaintext_uri
            assert stored_fp and len(stored_fp) == 64

            cp_ok = (
                await conn.execute(
                    text(
                        "SELECT status, failed_rows, last_error, details_json "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '027' AND task_name = :task"
                    ),
                    {"task": MIGRATION_027_TASK_NAME},
                )
            ).one()
            assert cp_ok[0] == "completed"
            assert cp_ok[1] == 0
            assert cp_ok[2] is None
            assert json.loads(cp_ok[3])["repaired_camera_ids"] == [1]

        assert await run_migrations(engine) == []
    finally:
        await engine.dispose()


class _HealthyRedis:
    async def ping(self):
        return True

    async def get(self, _key):
        return None

    async def mget(self, _keys):
        return [b"ready"]

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_api_ready_blocks_on_unprotected_rtsp_and_recovers_while_status_keeps_5_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """GET /api/ready returns 503 on unprotected RTSP or unresolved checkpoint, 200 after repair; /api/system/status stays 5 keys."""
    from sentinel.api import system as system_module
    from sentinel.api.deps import get_db_session
    from sentinel.main import app
    from tests.conftest import _make_client, _seed_base

    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    monkeypatch.setattr(
        system_module.redis_async,
        "from_url",
        lambda *_args, **_kwargs: _HealthyRedis(),
    )

    db_path = tmp_path / "ready_gate.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await run_migrations(engine)
    tenant, _user, _cam = await _seed_base(engine)

    # Seed an unprotected plaintext RTSP camera
    async for session in get_session(engine):
        session.add(
            Camera(
                tenant_id=tenant.id,
                name="Exposed Gate",
                source_type="rtsp",
                source_uri="rtsp://admin:super-secret-999@10.10.0.5:554/stream",
                source_fingerprint=None,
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

    async def override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override_db
    authed = await _make_client(engine)

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as anon:
            # 1. /api/system/status MUST preserve its exact 5-key contract!
            status_resp = await anon.get("/api/system/status")
            assert status_resp.status_code == 200
            assert set(status_resp.json()) == {
                "status",
                "version",
                "uptime_seconds",
                "redis",
                "database",
            }

            # 2. /api/ready MUST return 503 with credential_protection="unresolved" and ZERO secret leaks!
            ready_blocked = await anon.get("/api/ready")
            assert ready_blocked.status_code == 503
            body_blocked = ready_blocked.json()
            assert body_blocked["status"] == "degraded"
            assert body_blocked["credential_protection"] == "unresolved"
            assert body_blocked["unresolved_camera_count"] == 1
            assert "super-secret-999" not in ready_blocked.text
            assert "Exposed Gate" not in ready_blocked.text

            # 3. /api/system/readiness MUST flag camera_credentials check as failed
            readiness_blocked = await authed.get("/api/system/readiness")
            assert readiness_blocked.status_code == 200
            rb_data = readiness_blocked.json()
            assert rb_data["credential_protection"] == "unresolved"
            cred_check = next(
                c for c in rb_data["checks"] if c["key"] == "camera_credentials"
            )
            assert cred_check["ready"] is False
            assert "verify-credentials --repair" in (cred_check["action"] or "")
            assert "super-secret-999" not in readiness_blocked.text

            # 4. Repair credentials -> /api/ready immediately returns 200 ("verified")
            repair_res = await verify_and_repair_camera_credentials(engine, repair=True)
            assert repair_res["ok"] is True
            assert repair_res["repaired"] == 1

            ready_ok = await anon.get("/api/ready")
            assert ready_ok.status_code == 200
            body_ok = ready_ok.json()
            assert body_ok["status"] == "ok"
            assert body_ok["credential_protection"] == "verified"
            assert body_ok["unresolved_camera_count"] == 0

            readiness_ok = await authed.get("/api/system/readiness")
            assert readiness_ok.status_code == 200
            ro_data = readiness_ok.json()
            assert ro_data["credential_protection"] == "verified"
            cred_check_ok = next(
                c for c in ro_data["checks"] if c["key"] == "camera_credentials"
            )
            assert cred_check_ok["ready"] is True

            # 5. Unresolved 027 checkpoint alone (even with 0 plaintext rows) also blocks /api/ready
            async with engine.begin() as conn:
                await conn.exec_driver_sql(
                    "UPDATE migration_checkpoints SET status = 'unresolved', failed_rows = 1 "
                    "WHERE migration_version = '027'"
                )
            ready_cp_blocked = await anon.get("/api/ready")
            assert ready_cp_blocked.status_code == 503
            assert ready_cp_blocked.json()["credential_protection"] == "unresolved"

            # Re-running repair clears the stale checkpoint -> back to 200
            clear_res = await verify_and_repair_camera_credentials(engine, repair=True)
            assert clear_res["ok"] is True
            ready_recovered = await anon.get("/api/ready")
            assert ready_recovered.status_code == 200
            assert ready_recovered.json()["credential_protection"] == "verified"
    finally:
        await authed.aclose()
        app.dependency_overrides.clear()
        app.state.engine = prev_engine
        app.state.startup_validation = prev_report
        await engine.dispose()


@pytest.mark.asyncio
async def test_sentinelctl_cameras_verify_credentials_cli_audit_dry_run_repair_and_corrupt_detection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """CLI detects plaintext & undecryptable enc:v1: rows, previews dry-run, repairs plaintext & clears 027 checkpoint."""
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "cli_cameras.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = get_engine(db_url)

    healthy_uri = "rtsp://user:healthy-pw@10.0.1.1:554/stream"
    plain_uri = "rtsp://user:plain-pw-leak@10.0.1.2:554/stream"

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Fleet", slug="fleet")
            session.add(tenant)
            await session.flush()
            session.add_all(
                [
                    Camera(
                        id=1,
                        tenant_id=tenant.id,
                        name="Healthy RTSP",
                        source_type="rtsp",
                        source_uri=protect_camera_uri(healthy_uri, "rtsp"),
                        source_fingerprint=camera_source_fingerprint(healthy_uri, "rtsp"),
                    ),
                    Camera(
                        id=2,
                        tenant_id=tenant.id,
                        name="Plaintext RTSP",
                        source_type="rtsp",
                        source_uri=plain_uri,
                        source_fingerprint=None,
                    ),
                    Camera(
                        id=3,
                        tenant_id=tenant.id,
                        name="Corrupt Ciphertext",
                        source_type="rtsp",
                        source_uri="enc:v1:not-a-valid-fernet-token",
                        source_fingerprint="a" * 64,
                    ),
                ]
            )
            await session.commit()
    finally:
        await engine.dispose()

    # 1. Audit mode detects both plaintext (#2) and corrupt ciphertext (#3), exits 1, leaks ZERO secrets
    rc_audit = sentinelctl_main(
        ["cameras", "verify-credentials", "--database-url", db_url, "--json"]
    )
    assert rc_audit == 1
    out_audit = capsys.readouterr().out
    assert "plain-pw-leak" not in out_audit
    assert "healthy-pw" not in out_audit
    audit_payload = json.loads(out_audit)
    assert audit_payload["ok"] is False
    assert audit_payload["rtsp_cameras"] == 3
    assert audit_payload["unresolved_count"] == 2
    assert audit_payload["unprotected_count"] == 1
    assert audit_payload["undecryptable_count"] == 1
    reasons_by_id = {f["camera_id"]: f["reasons"] for f in audit_payload["findings"]}
    assert "unencrypted_rtsp_uri" in reasons_by_id[2]
    assert "undecryptable_rtsp_uri" in reasons_by_id[3]

    # 2. Repair --dry-run reports would_repair=1 without mutating DB
    rc_dry = sentinelctl_main(
        [
            "cameras",
            "verify-credentials",
            "--repair",
            "--dry-run",
            "--database-url",
            db_url,
            "--json",
        ]
    )
    assert rc_dry == 0
    out_dry = capsys.readouterr().out
    assert "plain-pw-leak" not in out_dry
    dry_payload = json.loads(out_dry)
    assert dry_payload["dry_run"] is True
    assert dry_payload["would_repair"] == 1
    assert dry_payload["repaired"] == 0
    assert dry_payload["undecryptable_count"] == 1

    # Confirm camera #2 is still untouched after dry-run
    engine_check = get_engine(db_url)
    try:
        async with engine_check.connect() as conn:
            raw2 = (
                await conn.exec_driver_sql("SELECT source_uri FROM cameras WHERE id = 2")
            ).scalar_one()
            assert raw2 == plain_uri
    finally:
        await engine_check.dispose()

    # 3. Live --repair encrypts camera #2 without crashing on corrupt #3 (still exits 1 due to #3)
    rc_partial = sentinelctl_main(
        ["cameras", "verify-credentials", "--repair", "--database-url", db_url, "--json"]
    )
    assert rc_partial == 1
    out_partial = capsys.readouterr().out
    assert "plain-pw-leak" not in out_partial
    partial_payload = json.loads(out_partial)
    assert partial_payload["repaired"] == 1
    assert partial_payload["repaired_camera_ids"] == [2]
    assert partial_payload["unresolved_count"] == 1
    assert partial_payload["failed_camera_ids"] == [3]

    # 4. Operator fixes/re-enters corrupt camera #3 -> --repair clears 027 checkpoint & exits 0
    engine_fix = get_engine(db_url)
    try:
        fixed_uri = "rtsp://user:new-fixed-pw@10.0.1.3:554/stream"
        async with engine_fix.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE cameras SET source_uri = :uri, source_fingerprint = :fp WHERE id = 3"
                ),
                {
                    "uri": protect_camera_uri(fixed_uri, "rtsp"),
                    "fp": camera_source_fingerprint(fixed_uri, "rtsp"),
                },
            )
    finally:
        await engine_fix.dispose()

    rc_clear = sentinelctl_main(
        ["cameras", "verify-credentials", "--repair", "--database-url", db_url, "--json"]
    )
    assert rc_clear == 0
    clear_payload = json.loads(capsys.readouterr().out)
    assert clear_payload["ok"] is True
    assert clear_payload["unresolved_count"] == 0
    assert clear_payload["unresolved_checkpoints"] == []

    # 5. Final audit exits 0 cleanly
    rc_ok = sentinelctl_main(
        ["cameras", "verify-credentials", "--database-url", db_url, "--json"]
    )
    assert rc_ok == 0
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["ok"] is True
    assert ok_payload["unresolved_count"] == 0


@pytest.mark.asyncio
async def test_run_all_pipelines_quarantines_unprotected_and_corrupt_cameras_without_crashing_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
):
    """Inference loader quarantines unprotected RTSP (prod) and corrupt ciphertexts while loading healthy cameras."""
    import scripts.run_all_pipelines as pipelines_mod

    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    caplog.set_level(logging.WARNING, logger="sentinel.inference.runtime")

    healthy_rtsp = "rtsp://admin:healthy-cam-pw@10.20.0.1:554/live"
    unprotected_rtsp = "rtsp://admin:leaked-prod-pw@10.20.0.2:554/live"

    # Unit-check helper directly
    enc_uri = protect_camera_uri(healthy_rtsp, "rtsp")
    assert pipelines_mod.resolve_camera_source_for_inference(
        1, "rtsp", enc_uri, environment="production"
    ) == (healthy_rtsp, None)
    assert pipelines_mod.resolve_camera_source_for_inference(
        2, "rtsp", unprotected_rtsp, environment="production"
    ) == (None, "unprotected_rtsp_uri")
    assert pipelines_mod.resolve_camera_source_for_inference(
        3, "rtsp", "enc:v1:corrupted-payload", environment="production"
    ) == (None, "credential_decryption_failed")
    assert pipelines_mod.resolve_camera_source_for_inference(
        4, "usb", "/dev/video0", environment="production"
    ) == ("/dev/video0", None)
    # Non-production allows legacy plaintext with warning, but still quarantines corrupt enc:v1:
    assert pipelines_mod.resolve_camera_source_for_inference(
        2, "rtsp", unprotected_rtsp, environment="development"
    ) == (unprotected_rtsp, None)
    assert pipelines_mod.resolve_camera_source_for_inference(
        3, "rtsp", "enc:v1:corrupted-payload", environment="development"
    ) == (None, "credential_decryption_failed")

    # End-to-end DB load via load_camera_definitions under production config
    db_path = tmp_path / "pipelines_quarantine.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    monkeypatch.setattr(
        pipelines_mod,
        "validate_license",
        lambda: SimpleNamespace(valid=True, max_cameras=16, message="ok"),
    )

    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Prod Site", slug="prod-site")
            session.add(tenant)
            await session.flush()
            session.add_all(
                [
                    Camera(
                        id=1,
                        tenant_id=tenant.id,
                        name="Healthy RTSP",
                        source_type="rtsp",
                        source_uri=enc_uri,
                        source_fingerprint=camera_source_fingerprint(healthy_rtsp, "rtsp"),
                        is_enabled=True,
                    ),
                    Camera(
                        id=2,
                        tenant_id=tenant.id,
                        name="Unprotected RTSP",
                        source_type="rtsp",
                        source_uri=unprotected_rtsp,
                        is_enabled=True,
                    ),
                    Camera(
                        id=3,
                        tenant_id=tenant.id,
                        name="Corrupt RTSP",
                        source_type="rtsp",
                        source_uri="enc:v1:bad-ciphertext",
                        is_enabled=True,
                    ),
                    Camera(
                        id=4,
                        tenant_id=tenant.id,
                        name="Healthy USB",
                        source_type="usb",
                        source_uri="/dev/video0",
                        is_enabled=True,
                    ),
                ]
            )
            await session.commit()

        prod_cfg = SimpleNamespace(environment="production")
        definitions = await pipelines_mod.load_camera_definitions(prod_cfg, engine)
        # Cameras 2 and 3 quarantined; healthy cameras 1 and 4 still loaded cleanly!
        assert set(definitions.keys()) == {1, 4}
        assert definitions[1].source_uri == healthy_rtsp
        assert definitions[4].source_uri == "/dev/video0"

        # Verify zero credential leaks in logs!
        log_output = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "leaked-prod-pw" not in log_output
        assert "healthy-cam-pw" not in log_output
        assert "quarantined" in log_output.lower()
    finally:
        await engine.dispose()
