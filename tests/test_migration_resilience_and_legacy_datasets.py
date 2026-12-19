"""Migration resilience, postconditions, repair plans, and legacy dataset regression tests (Rank 8)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

import sentinel.migrations.runner as runner_mod
from sentinel.cli.sentinelctl import main as sentinelctl_main
from sentinel.migrations.postconditions import (
    repair_migration_backfills,
    verify_migration_postconditions,
)
from sentinel.migrations.runner import (
    MIGRATION_006_TASK_NAME,
    MIGRATION_VERSIONS,
    run_migrations,
)
from sentinel.models.alert import Alert
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.face import KnownFace, KnownFaceSample
from sentinel.models.incident import Incident
from sentinel.models.tenant import Tenant
from sentinel.startup_validation import (
    postconditions_to_findings,
    validate_database_postconditions,
)
from sentinel.utils.camera_source import (
    is_camera_uri_protected,
    reveal_camera_uri,
    scan_unprotected_camera_uris,
)


async def _create_pre_006_legacy_db(engine) -> None:
    """Create a realistic pre-006 SQLite schema with migrations 002..005 applied."""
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
            [{"version": f"{v:03d}"} for v in range(2, 6)],
        )
        await conn.exec_driver_sql(
            "INSERT INTO tenants(id, name, slug) VALUES "
            "(1, 'Alpha', 'alpha'), (2, 'Beta', 'beta')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO users(id, tenant_id, email, role, is_platform_admin) VALUES "
            "(1, 1, 'owner@alpha.test', 'owner', 0)"
        )
        await conn.exec_driver_sql(
            "INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) VALUES "
            "(1, 1, 'Alpha Cam', 'usb', '/dev/video0'), "
            "(2, 2, 'Beta Cam', 'usb', '/dev/video1')"
        )
        await conn.exec_driver_sql(
            "INSERT INTO alerts(id, tenant_id, camera_id) VALUES "
            "(10, 1, 1), (11, 1, 1), (20, 2, 2), (21, 2, 2)"
        )


def test_is_camera_uri_protected_rules():
    assert is_camera_uri_protected("/dev/video0", "usb") is True
    assert is_camera_uri_protected("/tmp/sample.mp4", "file") is True
    assert is_camera_uri_protected(None, "usb") is True
    assert is_camera_uri_protected("enc:v1:gAAAAAB...", "rtsp") is True
    assert is_camera_uri_protected("enc:v1:gAAAAAB...", "RTSP") is True
    assert is_camera_uri_protected("rtsp://admin:secret@10.0.0.5/live", "rtsp") is False
    assert is_camera_uri_protected("", "rtsp") is False
    assert is_camera_uri_protected(None, "rtsp") is False


async def test_migration_006_legacy_multitenant_backfill_and_malformed_quarantine(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "legacy_pre_006.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        await _create_pre_006_legacy_db(engine)
        async with engine.begin() as conn:
            # Incident 1 (tenant 1): valid alerts 10, 11 PLUS cross-tenant alert 20 (MUST NOT link!)
            # Incident 2 (tenant 2): valid alert 20 and missing alert 999
            # Incident 3 (tenant 1): malformed JSON (MUST be quarantined in migration_checkpoints!)
            # Incident 4 (tenant 1): non-integer JSON payload (MUST also be quarantined!)
            await conn.exec_driver_sql(
                """
                INSERT INTO incidents(id, tenant_id, title, alert_ids) VALUES
                    (1, 1, 'Alpha breach', '[10, 11, 20]'),
                    (2, 2, 'Beta breach', '[20, 999]'),
                    (3, 1, 'Corrupt legacy row', '{not valid json'),
                    (4, 1, 'Wrong JSON type', '{"bad": true}')
                """
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("006") :])

        async with engine.connect() as conn:
            links = (
                await conn.exec_driver_sql(
                    "SELECT incident_id, alert_id FROM incident_alerts "
                    "ORDER BY incident_id, alert_id"
                )
            ).fetchall()
            # Same-tenant alerts linked; cross-tenant alert 20 rejected for incident 1!
            assert [tuple(r) for r in links] == [(1, 10), (1, 11), (2, 20)]

            cp = (
                await conn.execute(
                    text(
                        "SELECT status, cursor_id, total_rows, processed_rows, "
                        "failed_rows, details_json, last_error "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {"task": MIGRATION_006_TASK_NAME},
                )
            ).one()
            assert cp[0] == "completed_with_unresolved"
            assert cp[1] == 4
            assert cp[2] == 4
            assert cp[3] == 4
            assert cp[4] == 2
            assert cp[6] is None
            details = json.loads(cp[5])
            assert details["malformed_incident_ids"] == [3, 4]
            assert details["cross_tenant_skipped"] == 1
            assert details["missing_alert_skipped"] == 1

        report = await verify_migration_postconditions(engine)
        checks_by_name = {c.name: c for c in report.checks}
        c006 = checks_by_name["migration_006_incident_backfill"]
        assert c006.ok is False
        assert c006.unresolved_count == 2
        assert c006.details["missing_links_count"] == 0
        assert c006.details["malformed_incident_ids"] == [3, 4]
        assert checks_by_name["migration_007_camera_credentials"].ok is True
        assert checks_by_name["migration_011_merkle_integrity"].ok is True
        assert checks_by_name["migration_012_face_encryption"].ok is True
        assert checks_by_name["migration_017_24_schema_columns"].ok is True
    finally:
        await engine.dispose()


async def test_migration_006_resumes_cleanly_after_mid_backfill_db_error(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    monkeypatch.setattr(runner_mod, "MIGRATION_006_BATCH_SIZE", 2)

    db_path = tmp_path / "interrupted_006.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        await _create_pre_006_legacy_db(engine)
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                """
                INSERT INTO incidents(id, tenant_id, title, alert_ids) VALUES
                    (1, 1, 'Inc 1', '[10]'),
                    (2, 1, 'Inc 2', '[11]'),
                    (3, 2, 'Inc 3', '[20]'),
                    (4, 2, 'Inc 4', '[21]'),
                    (5, 1, 'Inc 5', '[10, 11]')
                """
            )

        real_batch = runner_mod._backfill_incident_alerts_batch
        call_count = 0

        async def _flaky_batch(connection, *, cursor_id, batch_size, has_alerts_table):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise OperationalError(
                    "SELECT id FROM incidents",
                    {},
                    Exception("simulated disk I/O failure on batch 2"),
                )
            return await real_batch(
                connection,
                cursor_id=cursor_id,
                batch_size=batch_size,
                has_alerts_table=has_alerts_table,
            )

        monkeypatch.setattr(runner_mod, "_backfill_incident_alerts_batch", _flaky_batch)

        with pytest.raises(OperationalError, match="simulated disk I/O failure"):
            await run_migrations(engine)

        # Verify '006' was NOT marked applied and batch 1 progress WAS checkpointed!
        async with engine.connect() as conn:
            applied_versions = {
                row[0]
                for row in (
                    await conn.exec_driver_sql("SELECT version FROM schema_migrations")
                ).fetchall()
            }
            assert "006" not in applied_versions

            cp = (
                await conn.execute(
                    text(
                        "SELECT status, cursor_id, processed_rows, last_error "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {"task": MIGRATION_006_TASK_NAME},
                )
            ).one()
            assert cp[0] == "failed"
            assert cp[1] == 2
            assert cp[2] == 2
            assert "simulated disk I/O failure" in (cp[3] or "")

            partial_links = (
                await conn.exec_driver_sql(
                    "SELECT incident_id, alert_id FROM incident_alerts ORDER BY incident_id, alert_id"
                )
            ).fetchall()
            assert [tuple(r) for r in partial_links] == [(1, 10), (2, 11)]

        # Postconditions MUST report incomplete 006 before resume
        mid_report = await verify_migration_postconditions(engine)
        c006_mid = {c.name: c for c in mid_report.checks}["migration_006_incident_backfill"]
        assert c006_mid.ok is False
        assert c006_mid.details["checkpoint_status"] == "failed"

        # Restore healthy batch runner and track cursor_ids queried on resume!
        observed_cursors: list[int] = []

        async def _tracking_batch(connection, *, cursor_id, batch_size, has_alerts_table):
            observed_cursors.append(cursor_id)
            return await real_batch(
                connection,
                cursor_id=cursor_id,
                batch_size=batch_size,
                has_alerts_table=has_alerts_table,
            )

        monkeypatch.setattr(runner_mod, "_backfill_incident_alerts_batch", _tracking_batch)

        resumed_applied = await run_migrations(engine)
        assert resumed_applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("006") :])
        # Must have resumed strictly from cursor_id=2 (never re-scanning 0..2)
        assert observed_cursors[0] == 2

        async with engine.connect() as conn:
            final_links = (
                await conn.exec_driver_sql(
                    "SELECT incident_id, alert_id FROM incident_alerts ORDER BY incident_id, alert_id"
                )
            ).fetchall()
            assert [tuple(r) for r in final_links] == [
                (1, 10),
                (2, 11),
                (3, 20),
                (4, 21),
                (5, 10),
                (5, 11),
            ]
            cp_final = (
                await conn.execute(
                    text(
                        "SELECT status, cursor_id, processed_rows, failed_rows, last_error "
                        "FROM migration_checkpoints "
                        "WHERE migration_version = '006' AND task_name = :task"
                    ),
                    {"task": MIGRATION_006_TASK_NAME},
                )
            ).one()
            assert tuple(cp_final) == ("completed", 5, 5, 0, None)

        # Idempotent re-run and full postconditions pass
        assert await run_migrations(engine) == []
        final_report = await verify_migration_postconditions(engine)
        assert final_report.ok is True
    finally:
        await engine.dispose()


async def test_legacy_plaintext_rtsp_postcondition_and_dry_run_vs_live_repair(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "legacy_pre_007.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    plaintext_uri = "rtsp://admin:secret@10.0.0.5/live"
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        # Simulate a legacy pre-007 camera row that bypassed encryption
        async for session in get_session(engine):
            tenant = Tenant(id=1, name="Site A", slug="site-a")
            session.add(tenant)
            await session.flush()
            session.add(
                Camera(
                    id=1,
                    tenant_id=tenant.id,
                    name="Front Gate",
                    source_type="rtsp",
                    source_uri=plaintext_uri,
                    source_fingerprint=None,
                )
            )
            await session.commit()

        # Scan must detect unprotected camera and redact the plaintext password
        unprotected = await scan_unprotected_camera_uris(engine)
        assert len(unprotected) == 1
        assert unprotected[0]["camera_id"] == 1
        assert unprotected[0]["uri_protected"] is False
        assert unprotected[0]["has_fingerprint"] is False
        assert "secret" not in json.dumps(unprotected)
        assert "***" in unprotected[0]["redacted_uri"]

        # Postconditions catch unprotected URI before repair
        before_report = await verify_migration_postconditions(engine)
        assert before_report.ok is False
        c007_before = {c.name: c for c in before_report.checks}["migration_007_camera_credentials"]
        assert c007_before.ok is False
        assert c007_before.unresolved_count == 1
        assert "secret" not in json.dumps(before_report.to_dict())

        # startup_validation hook surfaces the same report & findings
        sv_report = await validate_database_postconditions(engine)
        assert sv_report.ok is False
        sv_findings = postconditions_to_findings(sv_report)
        assert any(f.code == "DB_POSTCONDITION_MIGRATION_007_CAMERA_CREDENTIALS" for f in sv_findings)

        # Dry-run MUST report exact would_repair without mutating DB
        dry = await repair_migration_backfills(engine, dry_run=True)
        assert dry["dry_run"] is True
        assert dry["would_repair"] == 1
        assert dry["repaired"] == 0
        assert dry["migration_007"]["would_repair"] == 1
        assert "secret" not in json.dumps(dry)

        async with engine.connect() as conn:
            raw_after_dry = (
                await conn.exec_driver_sql(
                    "SELECT source_uri, source_fingerprint FROM cameras WHERE id = 1"
                )
            ).one()
            assert raw_after_dry[0] == plaintext_uri
            assert raw_after_dry[1] is None

        # Live repair encrypts URI and writes fingerprint
        live = await repair_migration_backfills(engine, dry_run=False)
        assert live["dry_run"] is False
        assert live["repaired"] == 1
        assert live["migration_007"]["repaired"] == 1
        assert live["migration_007"]["failed_camera_ids"] == []
        assert live["postconditions_after"]["ok"] is True

        async with engine.connect() as conn:
            stored_uri, stored_fp = (
                await conn.exec_driver_sql(
                    "SELECT source_uri, source_fingerprint FROM cameras WHERE id = 1"
                )
            ).one()
            assert stored_uri.startswith("enc:v1:")
            assert reveal_camera_uri(stored_uri) == plaintext_uri
            assert stored_fp and len(stored_fp) == 64

        after_report = await verify_migration_postconditions(engine)
        assert after_report.ok is True
    finally:
        await engine.dispose()


async def test_postconditions_detect_missing_merkle_trigger_face_plaintext_and_missing_outbox(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "legacy_pre_011_012_024.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        # Confirm healthy baseline first
        healthy = await verify_migration_postconditions(engine)
        assert healthy.ok is True

        # Tamper with schema/data to simulate legacy pre-011 / pre-012 / pre-024 states:
        # 1. Drop Merkle append-only delete trigger (pre-011)
        # 2. Insert legacy plaintext embedding into known_faces AND unencrypted blob in known_face_samples (pre-012)
        # 3. Drop outbox_jobs table (pre-024)
        async for session in get_session(engine):
            tenant = Tenant(id=1, name="T1", slug="t1")
            session.add(tenant)
            await session.flush()
            face = KnownFace(
                id=1,
                tenant_id=tenant.id,
                name="Legacy Person",
                label="employee",
                embedding=b"RAW_PLAINTEXT_VECTOR_BYTES",
            )
            session.add(face)
            await session.flush()
            session.add(
                KnownFaceSample(
                    id=1,
                    known_face_id=face.id,
                    tenant_id=tenant.id,
                    status="ready",
                    encrypted_embedding=b"UNENCRYPTED_SAMPLE_BYTES",
                )
            )
            await session.commit()

        async with engine.begin() as conn:
            await conn.exec_driver_sql("DROP TRIGGER IF EXISTS merkle_audit_blocks_no_delete")
            await conn.exec_driver_sql("DROP TABLE outbox_jobs")

        report = await verify_migration_postconditions(engine)
        assert report.ok is False
        checks = {c.name: c for c in report.checks}

        c011 = checks["migration_011_merkle_integrity"]
        assert c011.ok is False
        assert "merkle_audit_blocks_no_delete" in c011.details["missing_triggers"]

        c012 = checks["migration_012_face_encryption"]
        assert c012.ok is False
        assert c012.details["legacy_plaintext_known_faces"] == 1
        assert c012.details["unencrypted_samples_count"] == 1
        assert c012.unresolved_count == 2

        c017_24 = checks["migration_017_24_schema_columns"]
        assert c017_24.ok is False
        assert "outbox_jobs" in c017_24.details["missing_tables"]
    finally:
        await engine.dispose()


async def test_sentinelctl_db_verify_and_repair_cli_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "cli_db.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    engine = get_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await run_migrations(engine)

        # Seed both an unbackfilled 006 incident and a plaintext 007 RTSP camera
        async for session in get_session(engine):
            tenant = Tenant(id=1, name="T1", slug="t1")
            session.add(tenant)
            await session.flush()
            cam = Camera(
                id=1,
                tenant_id=tenant.id,
                name="Gate",
                source_type="rtsp",
                source_uri="rtsp://user:topsecret@10.0.0.9/stream",
                source_fingerprint=None,
            )
            session.add(cam)
            await session.flush()
            session.add(
                Alert(
                    id=100,
                    tenant_id=tenant.id,
                    camera_id=cam.id,
                    alert_type="intrusion",
                    severity="high",
                    confidence=0.95,
                    status="open",
                )
            )
            session.add(
                Incident(
                    id=50,
                    tenant_id=tenant.id,
                    title="Unbackfilled incident",
                    status="open",
                    severity="high",
                    alert_ids=[100],
                    camera_ids=[1],
                )
            )
            await session.commit()
    finally:
        await engine.dispose()

    # 1. sentinelctl db verify --json exits 1 when checks fail, and redacts password
    rc_verify_fail = sentinelctl_main(["db", "verify", "--database-url", db_url, "--json"])
    assert rc_verify_fail == 1
    out_verify_fail = capsys.readouterr().out
    assert "topsecret" not in out_verify_fail
    payload_fail = json.loads(out_verify_fail)
    assert payload_fail["ok"] is False
    assert set(payload_fail["failed_checks"]) == {
        "migration_006_incident_backfill",
        "migration_007_camera_credentials",
    }

    # 2. sentinelctl db repair --dry-run --json exits 0 without mutating DB
    rc_dry = sentinelctl_main(
        ["db", "repair", "--database-url", db_url, "--dry-run", "--json"]
    )
    assert rc_dry == 0
    out_dry = capsys.readouterr().out
    assert "topsecret" not in out_dry
    payload_dry = json.loads(out_dry)
    assert payload_dry["dry_run"] is True
    assert payload_dry["would_repair"] == 2
    assert payload_dry["repaired"] == 0
    assert payload_dry["migration_006"]["would_repair"] == 1
    assert payload_dry["migration_007"]["would_repair"] == 1

    # 3. sentinelctl db repair --json applies both repairs cleanly
    rc_repair = sentinelctl_main(["db", "repair", "--database-url", db_url, "--json"])
    assert rc_repair == 0
    out_repair = capsys.readouterr().out
    assert "topsecret" not in out_repair
    payload_repair = json.loads(out_repair)
    assert payload_repair["dry_run"] is False
    assert payload_repair["repaired"] == 2
    assert payload_repair["postconditions_after"]["ok"] is True

    # 4. sentinelctl db verify --json now exits 0
    rc_verify_ok = sentinelctl_main(["db", "verify", "--database-url", db_url, "--json"])
    assert rc_verify_ok == 0
    payload_ok = json.loads(capsys.readouterr().out)
    assert payload_ok["ok"] is True
    assert payload_ok["failed_checks"] == []


async def test_legacy_raw_pre_007_schema_without_source_fingerprint_column(
    tmp_path, monkeypatch
):
    """Ensure scan_unprotected_camera_uris and repair work on pre-007 schemas lacking source_fingerprint."""
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(tmp_path / "secrets"))
    db_path = tmp_path / "raw_pre_007.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    plaintext_uri = "rtsp://camuser:campass123@192.168.10.20:554/h264"
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE cameras ("
                "id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, "
                "name VARCHAR(255) NOT NULL, source_type VARCHAR(20) NOT NULL, "
                "source_uri VARCHAR(1000) NOT NULL)"
            )
            await conn.execute(
                text(
                    "INSERT INTO cameras(id, tenant_id, name, source_type, source_uri) "
                    "VALUES (1, 1, 'Legacy Cam', 'rtsp', :uri)"
                ),
                {"uri": plaintext_uri},
            )

        unprotected = await scan_unprotected_camera_uris(engine)
        assert len(unprotected) == 1
        assert unprotected[0]["reasons"] == [
            "unencrypted_rtsp_uri",
            "missing_source_fingerprint",
        ]
        assert "campass123" not in json.dumps(unprotected)

        dry = await repair_migration_backfills(engine, dry_run=True)
        assert dry["would_repair"] == 1
        assert dry["repaired"] == 0

        repaired = await repair_migration_backfills(engine, dry_run=False)
        assert repaired["repaired"] == 1
        assert await scan_unprotected_camera_uris(engine) == []

        async with engine.connect() as conn:
            row = (
                await conn.exec_driver_sql(
                    "SELECT source_uri, source_fingerprint FROM cameras WHERE id = 1"
                )
            ).one()
            assert row[0].startswith("enc:v1:")
            assert reveal_camera_uri(row[0]) == plaintext_uri
            assert row[1] and len(row[1]) == 64
    finally:
        await engine.dispose()

