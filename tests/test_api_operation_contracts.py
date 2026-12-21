"""Tests for Rank 7: API operation contracts, Migration 024, honest S3 probe & tenant-scoped jobs API."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from sentinel.api.contracts import (
    DurableJobListResponse,
    DurableJobResponse,
    OperationResult,
)
from sentinel.migrations.runner import (
    MIGRATION_VERSIONS,
    _migrate_024_outbox_and_checkpoints,
    run_migrations,
)
from sentinel.models.base import get_engine, get_session
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.outbox import CleanupOutboxItem, DurableJob, MigrationCheckpoint
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _seed_viewer, _setup_db


def test_operation_result_and_durable_job_contracts():
    res = OperationResult(
        status="signed_only_not_probed",
        message="Local signature only",
        resource_type="s3_archive_config",
        resource_id="1",
        verified=False,
        details={"probed": False},
    )
    assert res.status == "signed_only_not_probed"
    assert res.verified is False
    assert res.job_id is None

    with pytest.raises(ValidationError):
        OperationResult(status="valid")  # type: ignore[arg-type]

    now = datetime.now(timezone.utc)
    fake_job = DurableJob(
        id=42,
        tenant_id=1,
        job_type="privacy.erase_identity",
        resource_type="known_face",
        resource_id="99",
        status="completed",
        attempts=1,
        max_attempts=5,
        payload_json='{"face_id": 99}',
        result_json='{"deleted_files": 3}',
        created_at=now,
        updated_at=now,
        completed_at=now,
    )
    dto = DurableJobResponse.from_orm_job(fake_job)
    assert dto.id == 42
    assert dto.status == "completed"
    assert dto.result == {"deleted_files": 3}

    # Malformed or scalar result_json does not crash serialization
    fake_job.result_json = "not-json"
    assert DurableJobResponse.from_orm_job(fake_job).result == {"raw": "not-json"}
    fake_job.result_json = "[1, 2]"
    assert DurableJobResponse.from_orm_job(fake_job).result == {"value": [1, 2]}
    fake_job.result_json = None
    assert DurableJobResponse.from_orm_job(fake_job).result is None

    listing = DurableJobListResponse(total=1, limit=50, offset=0, jobs=[dto])
    assert listing.total == 1
    assert len(listing.jobs) == 1


@pytest.mark.asyncio
async def test_migration_024_creates_outbox_tables_widens_status_and_preserves_children(tmp_path):
    assert MIGRATION_VERSIONS[0] == "002"
    assert "024" in MIGRATION_VERSIONS
    assert FootageChangeRequest.__table__.c.status.type.length == 40

    db_path = tmp_path / "pre_024.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, email VARCHAR(255) NOT NULL)"
            )
            # Legacy pre-024 footage_change_requests with VARCHAR(20) status
            await conn.exec_driver_sql(
                """
                CREATE TABLE footage_change_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
                    action VARCHAR(64) NOT NULL,
                    params JSON NOT NULL,
                    status VARCHAR(20) NOT NULL DEFAULT 'pending',
                    requested_by INTEGER NOT NULL REFERENCES users(id),
                    required_approvals INTEGER NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL,
                    expires_at DATETIME NOT NULL,
                    approved_at DATETIME,
                    execute_after DATETIME,
                    resolved_at DATETIME,
                    result JSON,
                    failure_reason VARCHAR(300)
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE footage_change_approvals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    request_id INTEGER NOT NULL REFERENCES footage_change_requests(id) ON DELETE CASCADE,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    decision VARCHAR(10) NOT NULL,
                    created_at DATETIME NOT NULL,
                    CONSTRAINT uq_footage_change_approval_user UNIQUE (request_id, user_id)
                )
                """
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE fleet_ota_bundles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL REFERENCES tenants(id),
                    bundle_id VARCHAR(64) NOT NULL UNIQUE,
                    ota_sequence INTEGER NOT NULL,
                    target_version VARCHAR(32) NOT NULL,
                    manifest_sha256 VARCHAR(64) NOT NULL,
                    signature_b64 TEXT NOT NULL,
                    status VARCHAR(24) NOT NULL DEFAULT 'pending_quorum',
                    change_request_id INTEGER REFERENCES footage_change_requests(id) ON DELETE SET NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            await conn.exec_driver_sql("INSERT INTO tenants (id, name, slug) VALUES (1, 'Acme', 'acme')")
            await conn.exec_driver_sql(
                "INSERT INTO users (id, tenant_id, email) VALUES (1, 1, 'owner@acme.test')"
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO footage_change_requests
                    (id, tenant_id, action, params, status, requested_by, required_approvals, created_at, expires_at)
                VALUES
                    (10, 1, 'camera.purge', '{}', 'approved', 1, 1, '2026-12-19T00:00:00Z', '2026-12-20T00:00:00Z')
                """
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO footage_change_approvals (id, request_id, user_id, decision, created_at)
                VALUES (100, 10, 1, 'approve', '2026-12-19T00:01:00Z')
                """
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO fleet_ota_bundles
                    (id, tenant_id, bundle_id, ota_sequence, target_version, manifest_sha256, signature_b64, status, change_request_id, created_at)
                VALUES
                    (200, 1, 'ota-1', 1, '4.5.0', 'abc', 'sig', 'pending_quorum', 10, '2026-12-19T00:02:00Z')
                """
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-19T00:00:00Z')"),
                [{"v": f"{v:03d}"} for v in range(2, 24)],
            )

        applied = await run_migrations(engine)
        assert applied == list(MIGRATION_VERSIONS[MIGRATION_VERSIONS.index("024"):])
        # Strictly idempotent on re-run
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            tables = set(await conn.run_sync(lambda sync: inspect(sync).get_table_names()))
            assert {"outbox_jobs", "cleanup_outbox_items", "migration_checkpoints"} <= tables

            # Verify footage_change_requests.status widened to VARCHAR(40)
            cols = await conn.run_sync(lambda sync: inspect(sync).get_columns("footage_change_requests"))
            status_col = next(c for c in cols if c["name"] == "status")
            assert getattr(status_col["type"], "length", None) == 40

            # Verify child rows and FK integrity were preserved across SQLite rebuild
            fk_violations = (await conn.exec_driver_sql("PRAGMA foreign_key_check")).fetchall()
            assert fk_violations == []
            approval_rows = (
                await conn.exec_driver_sql("SELECT id, request_id, decision FROM footage_change_approvals")
            ).fetchall()
            assert approval_rows == [(100, 10, "approve")]
            ota_rows = (
                await conn.exec_driver_sql("SELECT id, change_request_id FROM fleet_ota_bundles")
            ).fetchall()
            assert ota_rows == [(200, 10)]
            child_ddl = (
                await conn.exec_driver_sql(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='footage_change_approvals'"
                )
            ).scalar_one()
            assert "legacy_024" not in child_ddl
            assert "footage_change_requests" in child_ddl

        # Verify 29-char status value "executed_pending_finalization" persists cleanly
        long_status = "executed_pending_finalization"
        assert len(long_status) == 29
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE footage_change_requests SET status = :s WHERE id = 10"),
                {"s": long_status},
            )
            stored = (
                await conn.exec_driver_sql("SELECT status FROM footage_change_requests WHERE id = 10")
            ).scalar_one()
            assert stored == long_status

        # Verify MigrationCheckpoint unique constraint on (migration_version, task_name)
        async for session in get_session(engine):
            session.add(
                MigrationCheckpoint(
                    migration_version="006",
                    task_name="backfill_incident_alerts",
                    status="in_progress",
                )
            )
            await session.commit()

            session.add(
                MigrationCheckpoint(
                    migration_version="006",
                    task_name="backfill_incident_alerts",
                    status="completed",
                )
            )
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

            # Verify CleanupOutboxItem & DurableJob persistence
            item = CleanupOutboxItem(
                tenant_id=1,
                action_request_id=10,
                media_kind="face_log",
                target_ref="tenant_1/crop.enc",
            )
            job = DurableJob(
                tenant_id=1,
                job_type="footage.purge",
                resource_type="footage_change_request",
                resource_id="10",
            )
            session.add_all([item, job])
            await session.commit()
            assert item.id is not None and item.status == "pending" and item.max_attempts == 10
            assert job.id is not None and job.status == "queued" and job.max_attempts == 5
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_024_postgresql_branch_issues_alter_column():
    """PostgreSQL dialect widens footage_change_requests.status via ALTER COLUMN TYPE VARCHAR(40)."""
    executed_sql: list[str] = []

    class _FakeDialect:
        name = "postgresql"

    class _FakeConn:
        dialect = _FakeDialect()

        async def run_sync(self, fn):
            return None

        async def exec_driver_sql(self, sql):
            executed_sql.append(sql)

    with (
        patch("sentinel.migrations.runner._table_names", AsyncMock(return_value={"footage_change_requests"})),
        patch("sentinel.migrations.runner._column_length", AsyncMock(return_value=20)),
    ):
        await _migrate_024_outbox_and_checkpoints(_FakeConn())

    assert (
        "ALTER TABLE footage_change_requests ALTER COLUMN status TYPE VARCHAR(40)"
        in executed_sql
    )


@pytest.mark.asyncio
async def test_s3_test_connection_honest_signed_only_and_probed_outcomes():
    engine = await _setup_db()
    try:
        await _seed_base(engine)
        client = await _make_client(engine)
        try:
            upd = await client.put(
                "/api/s3-archive/config",
                json={
                    "endpoint_url": "https://minio.internal:9000",
                    "bucket_name": "sentinel-archive",
                    "region_name": "us-east-1",
                    "access_key_id": "KEY_REAL_1",
                    "secret_access_key": "SECRET_REAL_1",
                },
            )
            assert upd.status_code == 200

            # probe=False must NOT open an outbound HTTP client and must return signed_only_not_probed
            with patch("sentinel.api.s3_archive.httpx.AsyncClient") as client_cls:
                r = await client.post("/api/s3-archive/test-connection")
            assert r.status_code == 200
            data = r.json()
            assert data["status"] == "signed_only_not_probed"
            assert data["verified"] is False
            assert data["details"]["probed"] is False
            client_cls.assert_not_called()

            # probe=True with HTTP 200 -> completed, verified=True
            ok_client = AsyncMock()
            ok_client.head.return_value = MagicMock(status_code=200)
            ok_cm = MagicMock()
            ok_cm.__aenter__ = AsyncMock(return_value=ok_client)
            ok_cm.__aexit__ = AsyncMock(return_value=None)
            with patch("sentinel.api.s3_archive.httpx.AsyncClient", return_value=ok_cm) as cls_mock:
                r2 = await client.post("/api/s3-archive/test-connection?probe=true")
            assert r2.status_code == 200
            d2 = r2.json()
            assert d2["status"] == "completed"
            assert d2["verified"] is True
            assert d2["details"]["http_status"] == 200
            from sentinel.utils.network import PinnedPublicAsyncTransport

            cls_mock.assert_called_once()
            call_kwargs = cls_mock.call_args.kwargs
            assert isinstance(call_kwargs["transport"], PinnedPublicAsyncTransport)
            assert call_kwargs["follow_redirects"] is False
            assert call_kwargs["trust_env"] is False
            assert call_kwargs["timeout"] == 5.0

            # probe=True with HTTP 403 -> failed, verified=False
            denied_client = AsyncMock()
            denied_client.head.return_value = MagicMock(status_code=403)
            denied_cm = MagicMock()
            denied_cm.__aenter__ = AsyncMock(return_value=denied_client)
            denied_cm.__aexit__ = AsyncMock(return_value=None)
            with patch("sentinel.api.s3_archive.httpx.AsyncClient", return_value=denied_cm):
                r3 = await client.post(
                    "/api/s3-archive/test-connection", json={"probe": True}
                )
            assert r3.status_code == 200
            d3 = r3.json()
            assert d3["status"] == "failed"
            assert d3["verified"] is False
            assert d3["details"]["http_status"] == 403

            # probe=True with timeout -> failed, verified=False
            timeout_client = AsyncMock()
            timeout_client.head.side_effect = httpx.ConnectTimeout("timed out")
            timeout_cm = MagicMock()
            timeout_cm.__aenter__ = AsyncMock(return_value=timeout_client)
            timeout_cm.__aexit__ = AsyncMock(return_value=None)
            with patch("sentinel.api.s3_archive.httpx.AsyncClient", return_value=timeout_cm):
                r4 = await client.post("/api/s3-archive/test-connection?probe=true")
            assert r4.status_code == 200
            d4 = r4.json()
            assert d4["status"] == "failed"
            assert d4["verified"] is False
            assert d4["details"]["error_type"] == "ConnectTimeout"
        finally:
            await client.aclose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_system_jobs_api_tenant_isolation_filtering_and_rbac():
    engine = await _setup_db()
    try:
        tenant_a, _owner_a, _cam_a = await _seed_base(engine)
        await _seed_viewer(engine, tenant_a.id)

        async for session in get_session(engine):
            tenant_b = Tenant(name="Tenant B", slug="tenant-b")
            session.add(tenant_b)
            await session.flush()
            owner_b = User(
                tenant_id=tenant_b.id,
                email="owner-b@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add(owner_b)

            job_a1 = DurableJob(
                tenant_id=tenant_a.id,
                job_type="privacy.erase_identity",
                resource_type="known_face",
                resource_id="101",
                status="completed",
                attempts=1,
                max_attempts=5,
                payload_json=json.dumps({"face_id": 101}),
                result_json=json.dumps({"erased_crops": 4}),
            )
            job_a2 = DurableJob(
                tenant_id=tenant_a.id,
                job_type="s3.reclaim_storage",
                resource_type="s3_archive",
                resource_id="202",
                status="queued",
                attempts=0,
                max_attempts=5,
                payload_json=json.dumps({"older_than_days": 30}),
            )
            job_b1 = DurableJob(
                tenant_id=tenant_b.id,
                job_type="privacy.erase_identity",
                resource_type="known_face",
                resource_id="303",
                status="failed",
                attempts=3,
                max_attempts=5,
                last_error="disk busy",
            )
            session.add_all([job_a1, job_a2, job_b1])
            await session.commit()
            job_a1_id = job_a1.id
            job_a2_id = job_a2.id
            job_b1_id = job_b1.id

        client_a = await _make_client(engine, email="test@test.com")
        client_b = await _make_client(engine, email="owner-b@test.com")
        viewer_a = await _make_client(engine, email="viewer@test.com")
        try:
            # Viewer is forbidden (owner/admin only)
            assert (await viewer_a.get("/api/system/jobs")).status_code == 403
            assert (await viewer_a.get(f"/api/system/jobs/{job_a1_id}")).status_code == 403

            # Tenant A sees only Tenant A jobs
            res_a = await client_a.get("/api/system/jobs")
            assert res_a.status_code == 200
            body_a = res_a.json()
            assert body_a["total"] == 2
            assert {j["id"] for j in body_a["jobs"]} == {job_a1_id, job_a2_id}

            # Filtering by status
            res_queued = await client_a.get("/api/system/jobs?status=queued")
            assert res_queued.status_code == 200
            assert res_queued.json()["total"] == 1
            assert res_queued.json()["jobs"][0]["id"] == job_a2_id

            # Filtering by job_type
            res_type = await client_a.get("/api/system/jobs?job_type=privacy.erase_identity")
            assert res_type.status_code == 200
            assert res_type.json()["total"] == 1
            assert res_type.json()["jobs"][0]["id"] == job_a1_id
            assert res_type.json()["jobs"][0]["result"] == {"erased_crops": 4}

            # Pagination
            res_page = await client_a.get("/api/system/jobs?limit=1&offset=1")
            assert res_page.status_code == 200
            assert res_page.json()["total"] == 2
            assert res_page.json()["limit"] == 1
            assert res_page.json()["offset"] == 1
            assert len(res_page.json()["jobs"]) == 1

            # Detail lookup for own job
            detail_a = await client_a.get(f"/api/system/jobs/{job_a1_id}")
            assert detail_a.status_code == 200
            assert detail_a.json()["id"] == job_a1_id
            assert detail_a.json()["tenant_id"] == tenant_a.id
            assert detail_a.json()["result"] == {"erased_crops": 4}

            # Cross-tenant isolation: Tenant B gets 404 for Tenant A's job, and only sees Tenant B's job
            res_b = await client_b.get("/api/system/jobs")
            assert res_b.status_code == 200
            assert res_b.json()["total"] == 1
            assert [j["id"] for j in res_b.json()["jobs"]] == [job_b1_id]

            cross_b_to_a = await client_b.get(f"/api/system/jobs/{job_a1_id}")
            assert cross_b_to_a.status_code == 404

            cross_a_to_b = await client_a.get(f"/api/system/jobs/{job_b1_id}")
            assert cross_a_to_b.status_code == 404
        finally:
            await client_a.aclose()
            await client_b.aclose()
            await viewer_a.aclose()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_disclosure_pack_and_ota_stage_populate_system_jobs_lifecycle(
    tmp_path, monkeypatch
):
    """POST /api/privacy/disclosure-packs and POST /api/fleet/ota/bundles/{id}/stage persist real DurableJob rows visible via GET /api/system/jobs."""
    import hashlib
    import numpy as np
    from sentinel.fleet.ota import build_signed_ota_manifest
    from sentinel.models.incident import Incident
    from sentinel.security.hardware_rot import global_hardware_rot
    from sentinel.services.incident_frames import IncidentFrame

    monkeypatch.setenv("SENTINEL_OTA_STAGING_DIR", str(tmp_path / "ota_stage"))
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(tmp_path / "clips"))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(tmp_path / "exports"))
    (tmp_path / "clips").mkdir(parents=True, exist_ok=True)

    engine = await _setup_db()
    try:
        tenant, _owner, _cam = await _seed_base(engine)
        async for session in get_session(engine):
            inc = Incident(
                tenant_id=tenant.id,
                title="Lobby Disclosure Incident",
                severity="high",
                status="open",
            )
            session.add(inc)
            await session.commit()
            incident_id = inc.id

        client = await _make_client(engine)
        try:
            # 1a. Disclosure pack success -> DurableJob completed
            frame = np.full((64, 64, 3), 128, dtype=np.uint8)
            fake_frames = [
                IncidentFrame(
                    frame_bgr=frame,
                    alert_id=1,
                    source_path="frame-0.jpg",
                    face_boxes=[(8, 8, 32, 32)],
                )
            ]
            with patch(
                "sentinel.services.incident_frames.load_incident_retained_frames",
                AsyncMock(return_value=fake_frames),
            ):
                pack_ok = await client.post(
                    "/api/privacy/disclosure-packs",
                    json={
                        "incident_id": incident_id,
                        "legal_basis": "gdpr_subject_access",
                        "recipient_identifier": "counsel@example.com",
                    },
                )
            assert pack_ok.status_code == 201, pack_ok.text
            pack_body = pack_ok.json()
            assert isinstance(pack_body["job_id"], int)
            assert pack_body["operation"]["status"] == "completed"
            assert pack_body["operation"]["verified"] is True

            # 1b. Disclosure pack failure (no frames) -> DurableJob failed
            with patch(
                "sentinel.services.incident_frames.load_incident_retained_frames",
                AsyncMock(return_value=[]),
            ):
                pack_fail = await client.post(
                    "/api/privacy/disclosure-packs",
                    json={
                        "incident_id": incident_id,
                        "legal_basis": "foia_request",
                        "recipient_identifier": "auditor@example.com",
                    },
                )
            assert pack_fail.status_code == 422

            # 2. OTA bundle stage success -> DurableJob completed
            payload = b"sentinel-ota-verified-binary-payload-v450"
            bundle = build_signed_ota_manifest(
                bundle_id="ota-jobs-4.5.0",
                ota_sequence=1,
                target_version="4.5.0",
                artifact_sha256=hashlib.sha256(payload).hexdigest(),
                rot=global_hardware_rot,
            )
            created = await client.post("/api/fleet/ota/bundles", json=bundle)
            assert created.status_code == 201, created.text
            uploaded = await client.post(
                "/api/fleet/ota/bundles/ota-jobs-4.5.0/artifact",
                files={"file": ("ota.bin", payload, "application/octet-stream")},
            )
            assert uploaded.status_code == 200, uploaded.text
            staged = await client.post("/api/fleet/ota/bundles/ota-jobs-4.5.0/stage")
            assert staged.status_code == 200, staged.text
            staged_body = staged.json()
            assert isinstance(staged_body["job_id"], int)
            assert staged_body["operation"]["status"] == "completed"
            assert staged_body["operation"]["verified"] is True

            # Verify GET /api/system/jobs lists all 3 real durable jobs with truthful states
            jobs_resp = await client.get("/api/system/jobs")
            assert jobs_resp.status_code == 200
            jobs_data = jobs_resp.json()
            assert jobs_data["total"] == 3

            disc_jobs = (
                await client.get("/api/system/jobs?job_type=privacy.disclosure_pack")
            ).json()
            assert disc_jobs["total"] == 2
            statuses_by_id = {j["id"]: j["status"] for j in disc_jobs["jobs"]}
            assert statuses_by_id[pack_body["job_id"]] == "completed"
            assert "failed" in statuses_by_id.values()

            ota_jobs = (
                await client.get("/api/system/jobs?job_type=fleet.ota_stage")
            ).json()
            assert ota_jobs["total"] == 1
            ota_job = ota_jobs["jobs"][0]
            assert ota_job["id"] == staged_body["job_id"]
            assert ota_job["status"] == "completed"
            assert ota_job["resource_id"] == "ota-jobs-4.5.0"
            assert ota_job["result"]["verified"] is True
        finally:
            await client.aclose()
    finally:
        await engine.dispose()
