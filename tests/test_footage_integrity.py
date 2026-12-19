"""Hardened retention, read-only evidence endpoints, and migration 011."""

from __future__ import annotations

import base64
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select, text

from sentinel.config import SentinelConfig
from sentinel.maintenance import enforce_tenant_retention
from sentinel.migrations.runner import run_migrations
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_engine, get_session
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.watchdog.recovery import cleanup_old_clips
from tests.conftest import _setup_db
from tests.footage_helpers import seed_tenant


def _age(path: Path, days: float) -> None:
    ts = time.time() - days * 86400
    os.utime(path, (ts, ts))


def _day_dir(root: Path, days_ago: int) -> Path:
    day = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%d")
    path = root / "5" / day
    path.mkdir(parents=True, exist_ok=True)
    return path


def test_retention_floor_cannot_be_bypassed(tmp_path):
    clip = _day_dir(tmp_path, 3) / "a.mp4"
    clip.write_bytes(b"x")
    _age(clip, 3)
    assert cleanup_old_clips(str(tmp_path), retention_days=1) == 0
    assert clip.exists()


def test_old_mtime_in_recent_date_folder_is_kept(tmp_path):
    clip = _day_dir(tmp_path, 1) / "touched.mp4"
    clip.write_bytes(b"x")
    _age(clip, 90)
    assert cleanup_old_clips(str(tmp_path), retention_days=30) == 0
    assert clip.exists()


def test_genuinely_old_clip_is_deleted(tmp_path):
    clip = _day_dir(tmp_path, 60) / "old.mp4"
    clip.write_bytes(b"x")
    _age(clip, 60)
    assert cleanup_old_clips(str(tmp_path), retention_days=30) == 1
    assert not clip.exists()


def test_symlinks_and_faces_are_never_deleted(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "precious.mp4"
    target.write_bytes(b"x")
    _age(target, 90)
    tenant = tmp_path / "clips"
    old_day = _day_dir(tenant, 60)
    link = old_day / "link.mp4"
    link.symlink_to(target)
    faces = tenant / "faces"
    faces.mkdir()
    face = faces / "enrolled.jpg"
    face.write_bytes(b"f")
    _age(face, 90)
    assert cleanup_old_clips(str(tenant), retention_days=30) == 0
    assert target.exists() and link.is_symlink() and face.exists()


@pytest.mark.asyncio
async def test_retention_protects_escalated_evidence_and_records_run(tmp_path):
    engine = await _setup_db()
    try:
        tenant_id, _, camera_id = await seed_tenant(engine, "ret", [("o@r.test", "owner")])
        clips = tmp_path / "clips"
        day = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%d")
        folder = clips / str(tenant_id) / str(camera_id) / day
        folder.mkdir(parents=True)
        escalated = folder / "escalated.mp4"
        ordinary = folder / "ordinary.mp4"
        for path in (escalated, ordinary):
            path.write_bytes(b"x")
            _age(path, 60)
        async for session in get_session(engine):
            alert = Alert(tenant_id=tenant_id, camera_id=camera_id, alert_type="person",
                          severity="high", confidence=0.9, status="escalated")
            session.add(alert)
            await session.flush()
            session.add(AlertClip(alert_id=alert.id, file_path=str(escalated), recording_status="ready", duration_s=5.0, size_bytes=1))
            await session.commit()
        config = SentinelConfig()
        config.storage.clips_dir = str(clips)
        assert await enforce_tenant_retention(engine, config) == 1
        assert escalated.exists() and not ordinary.exists()
        async for session in get_session(engine):
            actions = (await session.execute(
                select(MerkleAuditBlock.action).where(MerkleAuditBlock.tenant_id == tenant_id)
            )).scalars().all()
            assert "retention.run" in actions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_preroll_cannot_be_written_or_cleared(authed_client):
    push = await authed_client.post(
        "/api/preroll/cameras/1/push", json={"data_base64": base64.b64encode(b"x").decode()}
    )
    assert push.status_code in (404, 405)
    assert (await authed_client.post("/api/preroll/cameras/1/clear")).status_code in (404, 405)


@pytest.mark.asyncio
async def test_arbitrary_bytes_cannot_be_signed(authed_client):
    res = await authed_client.post(
        "/api/trust/sign",
        json={"evidence_type": "video_clip", "payload_base64": base64.b64encode(b"fake").decode()},
    )
    assert res.status_code in (404, 405)


@pytest.mark.asyncio
async def test_sign_stored_clip_and_receipt_is_read_only(db_engine, tmp_path, monkeypatch):
    from sentinel.api import alerts as alerts_api
    from sentinel.api import trust as trust_api
    from tests.conftest import _make_client

    engine, tenant, camera = db_engine
    clips = tmp_path / "clips"
    clip_file = clips / str(tenant.id) / "clip.mp4"
    clip_file.parent.mkdir(parents=True)
    clip_file.write_bytes(b"real footage")
    digest = hashlib.sha256(b"real footage").hexdigest()
    unsealed_file = clips / str(tenant.id) / "unsealed.mp4"
    unsealed_file.write_bytes(b"other")
    async for session in get_session(engine):
        sealed = Alert(tenant_id=tenant.id, camera_id=camera.id, alert_type="person", severity="high", confidence=0.9)
        unsealed = Alert(tenant_id=tenant.id, camera_id=camera.id, alert_type="person", severity="high", confidence=0.9)
        session.add_all([sealed, unsealed])
        await session.flush()
        session.add(AlertClip(alert_id=sealed.id, file_path=str(clip_file), recording_status="ready", sha256=digest, duration_s=5.0, size_bytes=12))
        session.add(AlertClip(alert_id=unsealed.id, file_path=str(unsealed_file), recording_status="ready", sha256=None, duration_s=5.0, size_bytes=5))
        await session.commit()
        sealed_id, unsealed_id = sealed.id, unsealed.id

    config = SentinelConfig()
    config.storage.clips_dir = str(clips)
    monkeypatch.setattr(trust_api, "load_config", lambda: config)
    monkeypatch.setattr(alerts_api, "load_config", lambda: config)
    client = await _make_client(engine)
    try:
        signed = await client.post(f"/api/trust/sign/alert/{sealed_id}")
        assert signed.status_code == 200
        assert signed.json()["evidence"]["payload_sha256"] == digest
        verify = await client.post("/api/trust/verify", json={"manifest": signed.json()})
        assert verify.json()["valid"] is True

        assert (await client.post(f"/api/trust/sign/alert/{unsealed_id}")).status_code == 404

        os.chmod(clip_file, 0o600)
        clip_file.write_bytes(b"tampered")
        assert (await client.post(f"/api/trust/sign/alert/{sealed_id}")).status_code == 409

        receipt = await client.get(f"/api/alerts/{unsealed_id}/receipt")
        assert receipt.status_code == 200
        assert receipt.json()["verified"] is False
        assert receipt.json()["recorded_sha256"] is None
        async for session in get_session(engine):
            stored = await session.scalar(select(AlertClip.sha256).where(AlertClip.alert_id == unsealed_id))
            assert stored is None
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_migration_011_rebuilds_legacy_chain_and_installs_triggers(tmp_path):
    engine = get_engine(f"sqlite+aiosqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at DATETIME NOT NULL)"
            )
            await connection.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(255))"
            )
            await connection.exec_driver_sql(
                "CREATE TABLE users (id INTEGER PRIMARY KEY, tenant_id INTEGER, email VARCHAR(255), "
                "role VARCHAR(20), is_active BOOLEAN)"
            )
            await connection.exec_driver_sql(
                """
                CREATE TABLE merkle_audit_blocks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    sequence_number INTEGER NOT NULL,
                    prev_hash VARCHAR(64) NOT NULL,
                    block_hash VARCHAR(64) NOT NULL,
                    actor_id INTEGER,
                    action VARCHAR(100) NOT NULL,
                    payload_json JSON NOT NULL,
                    timestamp_iso VARCHAR(40) NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            await connection.exec_driver_sql(
                "CREATE UNIQUE INDEX ix_merkle_audit_blocks_sequence_number ON merkle_audit_blocks (sequence_number)"
            )
            await connection.exec_driver_sql("INSERT INTO tenants VALUES (1, 'a', 'a'), (2, 'b', 'b')")
            await connection.execute(
                text("INSERT INTO schema_migrations VALUES (:v, '2026-01-01')"),
                [{"v": f"{v:03d}"} for v in range(2, 11)],
            )
        async for session in get_session(engine):
            await global_merkle_engine.append_block(session, tenant_id=1, action="legacy", payload={})

        assert await run_migrations(engine) == [
            "011", "012", "013", "014", "015", "016",
            "017", "018", "019", "020", "021", "022", "023",
        ]

        async for session in get_session(engine):
            # Second tenant can now start its own chain at sequence 1.
            block = await global_merkle_engine.append_block(session, tenant_id=2, action="new", payload={})
            assert block.sequence_number == 1
        async with engine.connect() as connection:
            rows = (await connection.exec_driver_sql(
                "SELECT tenant_id, action FROM merkle_audit_blocks ORDER BY id"
            )).fetchall()
            assert rows == [(1, "legacy"), (2, "new")]
            with pytest.raises(Exception):
                await connection.exec_driver_sql("DELETE FROM merkle_audit_blocks")
            tables = {r[0] for r in (await connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )).fetchall()}
            assert {"footage_change_requests", "footage_change_approvals"} <= tables
        assert await run_migrations(engine) == []
    finally:
        await engine.dispose()
