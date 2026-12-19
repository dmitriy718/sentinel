"""Worker execution of approved footage changes, re-verified at run time."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from sentinel.config import SentinelConfig
from sentinel.footage.changes import approve_change_request, create_change_request
from sentinel.footage.executor import run_due_footage_changes
from sentinel.footage.policy import utcnow
from sentinel.models.alert import Alert
from sentinel.models.audit import AuditLog
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.incident import Incident
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.security.merkle_audit import MerkleAuditEngine
from sentinel.utils.audit import log_audit
from tests.conftest import _setup_db
from tests.footage_helpers import load_user, seed_tenant


@pytest.fixture
async def env(tmp_path):
    engine = await _setup_db()
    tenant_a, users_a, cam_a = await seed_tenant(
        engine, "alpha", [("o1@a.test", "owner"), ("o2@a.test", "owner")]
    )
    tenant_b, users_b, _ = await seed_tenant(engine, "bravo", [("o@b.test", "owner")])
    config = SentinelConfig()
    config.storage.clips_dir = str(tmp_path / "clips")
    config.redis.url = "redis://127.0.0.1:1/0"
    yield {
        "engine": engine,
        "config": config,
        "a": tenant_a,
        "b": tenant_b,
        "cam_a": cam_a,
        "users": {**users_a, **users_b},
        "tmp": tmp_path,
    }
    await engine.dispose()


async def _request(engine, user_id, action, params=None, now=None):
    user = await load_user(engine, user_id)
    async for session in get_session(engine):
        request = await create_change_request(session, user, action, params, now=now)
        await session.commit()
        return request.id


async def _approve(engine, user_id, request_id, now=None):
    user = await load_user(engine, user_id)
    async for session in get_session(engine):
        await approve_change_request(session, user, request_id, now=now)
        await session.commit()


async def _get(engine, model, ident):
    async for session in get_session(engine):
        return await session.get(model, ident)


@pytest.mark.asyncio
async def test_retention_decrease_applies_only_after_delay(env):
    engine, config = env["engine"], env["config"]
    request_id = await _request(engine, env["users"]["o@b.test"], "retention.decrease", {"retention_days": 10})

    assert await run_due_footage_changes(engine, config) == 0
    assert (await _get(engine, Tenant, env["b"])).retention_days == 30

    later = utcnow() + timedelta(days=7, seconds=5)
    assert await run_due_footage_changes(engine, config, now=later) == 1
    assert (await _get(engine, Tenant, env["b"])).retention_days == 10
    stored = await _get(engine, FootageChangeRequest, request_id)
    assert stored.status == "executed"
    assert stored.result["previous_retention_days"] == 30


@pytest.mark.asyncio
async def test_pending_two_owner_request_never_executes(env):
    engine, config = env["engine"], env["config"]
    request_id = await _request(engine, env["users"]["o1@a.test"], "tenant.wipe_footage")
    assert await run_due_footage_changes(engine, config) == 0
    assert (await _get(engine, FootageChangeRequest, request_id)).status == "pending"


@pytest.mark.asyncio
async def test_demoted_approver_invalidates_execution(env):
    engine, config = env["engine"], env["config"]
    request_id = await _request(engine, env["users"]["o1@a.test"], "camera.purge_deleted")
    await _approve(engine, env["users"]["o2@a.test"], request_id)
    async for session in get_session(engine):
        user = await session.get(User, env["users"]["o2@a.test"])
        user.role = "viewer"
        await session.commit()
    assert await run_due_footage_changes(engine, config) == 0
    stored = await _get(engine, FootageChangeRequest, request_id)
    assert stored.status == "failed"
    assert "1 of 2" in stored.failure_reason


@pytest.mark.asyncio
async def test_new_owner_added_after_single_owner_approval_requires_second(env):
    engine, config = env["engine"], env["config"]
    request_id = await _request(engine, env["users"]["o@b.test"], "camera.purge_deleted")
    async for session in get_session(engine):
        session.add(User(tenant_id=env["b"], email="o2@b.test", password_hash="x", role="owner"))
        await session.commit()
    assert await run_due_footage_changes(engine, config) == 0
    assert (await _get(engine, FootageChangeRequest, request_id)).status == "failed"


@pytest.mark.asyncio
async def test_wipe_executes_after_dual_approval_and_preserves_audit(env, monkeypatch):
    import fakeredis.aioredis
    from sentinel.footage import wipe as wipe_mod

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(wipe_mod.redis_async, "from_url", lambda *a, **kw: fake_redis)

    engine, config = env["engine"], env["config"]
    tenant_dir = Path(config.storage.clips_dir) / str(env["a"]) / str(env["cam_a"])
    tenant_dir.mkdir(parents=True)
    (tenant_dir / "clip.mp4").write_bytes(b"x")
    other_dir = Path(config.storage.clips_dir) / str(env["b"])
    other_dir.mkdir(parents=True)
    (other_dir / "keep.mp4").write_bytes(b"y")
    async for session in get_session(engine):
        session.add(Alert(tenant_id=env["a"], camera_id=env["cam_a"], alert_type="person", severity="high", confidence=0.9))
        await log_audit(session, env["a"], None, action="test.event", resource_type="test")
        await session.commit()

    request_id = await _request(engine, env["users"]["o1@a.test"], "tenant.wipe_footage")
    await _approve(engine, env["users"]["o2@a.test"], request_id)
    assert await run_due_footage_changes(engine, config) == 1

    async for session in get_session(engine):
        alerts = await session.scalar(select(func.count()).select_from(Alert).where(Alert.tenant_id == env["a"]))
        audits = await session.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.tenant_id == env["a"]))
        assert alerts == 0
        assert audits >= 1
    assert not (Path(config.storage.clips_dir) / str(env["a"])).exists()
    assert (other_dir / "keep.mp4").exists()
    stored = await _get(engine, FootageChangeRequest, request_id)
    assert stored.status == "executed"
    assert stored.result["audit_log_preserved"] is True
    assert stored.result["finalization_verified"] is True
    assert stored.result["merkle_block_seq"] is not None
    await fake_redis.aclose()


@pytest.mark.asyncio
async def test_incident_delete_executes_after_approval(env):
    engine, config = env["engine"], env["config"]
    async for session in get_session(engine):
        incident = Incident(tenant_id=env["b"], title="Theft")
        session.add(incident)
        await session.commit()
        incident_id = incident.id
    await _request(engine, env["users"]["o@b.test"], "incident.delete", {"incident_id": incident_id})
    assert await run_due_footage_changes(engine, config) == 1
    assert await _get(engine, Incident, incident_id) is None


@pytest.mark.asyncio
async def test_executor_expires_stale_requests(env):
    engine, config = env["engine"], env["config"]
    request_id = await _request(engine, env["users"]["o1@a.test"], "tenant.wipe_footage")
    await run_due_footage_changes(engine, config, now=utcnow() + timedelta(hours=73))
    assert (await _get(engine, FootageChangeRequest, request_id)).status == "expired"


@pytest.mark.asyncio
async def test_audit_chain_is_per_tenant_append_only_and_verifiable(env):
    engine, config = env["engine"], env["config"]
    await _request(engine, env["users"]["o1@a.test"], "tenant.wipe_footage")
    await _request(engine, env["users"]["o@b.test"], "camera.purge_deleted")
    await run_due_footage_changes(engine, config)
    async for session in get_session(engine):
        for tenant_id in (env["a"], env["b"]):
            blocks = (
                await session.execute(
                    select(MerkleAuditBlock).where(MerkleAuditBlock.tenant_id == tenant_id)
                )
            ).scalars().all()
            assert blocks, tenant_id
            valid, _, message = MerkleAuditEngine.verify_chain_integrity(list(blocks))
            assert valid, message
            # Removing the first block is detected (head truncation).
            valid, bad, _ = MerkleAuditEngine.verify_chain_integrity(list(blocks)[1:])
            assert not valid and bad == 1
        with pytest.raises(DBAPIError):
            await session.execute(text("DELETE FROM merkle_audit_blocks"))
        await session.rollback()
        with pytest.raises(DBAPIError):
            await session.execute(text("UPDATE merkle_audit_blocks SET action = 'x'"))
        await session.rollback()


@pytest.mark.asyncio
async def test_handler_failure_marks_failed_and_is_never_retried(env, monkeypatch):
    engine, config = env["engine"], env["config"]
    calls = []

    async def boom(session, request, cfg):
        calls.append(request.id)
        raise RuntimeError("disk exploded")

    monkeypatch.setitem(__import__("sentinel.footage.actions", fromlist=["HANDLERS"]).HANDLERS, "camera.purge_deleted", boom)
    request_id = await _request(engine, env["users"]["o@b.test"], "camera.purge_deleted")
    assert await run_due_footage_changes(engine, config) == 0
    assert await run_due_footage_changes(engine, config) == 0
    stored = await _get(engine, FootageChangeRequest, request_id)
    assert stored.status == "failed"
    assert "partially applied" in stored.failure_reason
    assert calls == [request_id]


@pytest.mark.asyncio
async def test_delayed_requests_cannot_starve_due_work(env):
    engine, config = env["engine"], env["config"]
    now = utcnow()
    async for session in get_session(engine):
        for i in range(60):
            session.add(FootageChangeRequest(
                tenant_id=env["b"], action="retention.decrease", params={"retention_days": 7 + i},
                status="approved", requested_by=env["users"]["o@b.test"], required_approvals=1,
                created_at=now, expires_at=now + timedelta(hours=72),
                approved_at=now, execute_after=now + timedelta(days=7),
            ))
        await session.commit()
    due_id = await _request(engine, env["users"]["o@b.test"], "camera.purge_deleted")
    assert await run_due_footage_changes(engine, config) == 1
    assert (await _get(engine, FootageChangeRequest, due_id)).status == "executed"
