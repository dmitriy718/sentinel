"""Rank 17 tests: transactional outbox state machine for footage execution, cleanup & Merkle append."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import shutil

import fakeredis.aioredis
import pytest
from sqlalchemy import select

from sentinel.config import SentinelConfig
from sentinel.faces import media as face_media
from sentinel.faces.media import write_media
from sentinel.footage import wipe as wipe_mod
from sentinel.footage.changes import (
    EXECUTED,
    EXECUTED_PENDING_FINALIZATION,
    EXECUTING,
    approve_change_request,
    create_change_request,
)
from sentinel.footage.executor import (
    STUCK_EXECUTING_THRESHOLD_S,
    reconcile_footage_changes,
    run_due_footage_changes,
)
from sentinel.footage.policy import utcnow
from sentinel.maintenance import MaintenanceState, run_due_maintenance
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.face import FaceRecognitionLog
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.incident import Incident
from sentinel.models.outbox import CleanupOutboxItem
from sentinel.models.pattern import PatternEvent, PatternEventClip
from sentinel.security.merkle_audit import MerkleAuditEngine, global_merkle_engine
from sentinel.storage.cleanup_outbox import (
    STATUS_FAILED,
    cleanup_summary_for_action,
    enqueue_cleanup_items,
    process_cleanup_outbox,
)
from tests.conftest import _make_client, _setup_db
from tests.footage_helpers import load_user, seed_tenant


async def _merkle_executed_blocks(engine, tenant_id: int, request_id: int) -> list[MerkleAuditBlock]:
    async for session in get_session(engine):
        rows = (
            await session.execute(
                select(MerkleAuditBlock)
                .where(
                    MerkleAuditBlock.tenant_id == tenant_id,
                    MerkleAuditBlock.action == "footage.change_executed",
                )
                .order_by(MerkleAuditBlock.sequence_number.asc())
            )
        ).scalars().all()
        return [
            row
            for row in rows
            if isinstance(row.payload_json, dict)
            and row.payload_json.get("change_request_id") == request_id
        ]
    return []


@pytest.mark.asyncio
async def test_happy_path_atomic_outbox_and_finalization_verified(tmp_path):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(
            engine,
            "r17-happy",
            [("o1@happy.test", "owner"), ("o2@happy.test", "owner")],
        )
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")
        config.redis.url = "redis://127.0.0.1:1/0"

        thumb_ref = f"log:{cam_id}:happy-1"
        thumb_path = Path(
            write_media(config.storage.faces_dir, tenant_id, "log", thumb_ref, b"\xff\xd8happy")
        )
        clip_path = Path(config.storage.clips_dir) / str(tenant_id) / "happy_pattern.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"pattern-clip")

        async for session in get_session(engine):
            cam = await session.get(Camera, cam_id)
            cam.deleted_at = datetime.now(timezone.utc)
            session.add(
                FaceRecognitionLog(
                    tenant_id=tenant_id,
                    camera_id=cam_id,
                    confidence=0.91,
                    is_recognized=True,
                    thumbnail_path=thumb_ref,
                    legal_hold=False,
                )
            )
            pe = PatternEvent(
                tenant_id=tenant_id,
                camera_id=cam_id,
                source_msg_id="msg-r17-happy",
                pattern="contact_impulse",
                stage="timeline",
                severity="low",
                score=0.8,
                threshold=0.7,
                model="test-model",
                scorer_version="1.0",
                capture_ts=1_700_000_000.0,
            )
            session.add(pe)
            await session.flush()
            session.add(
                PatternEventClip(
                    tenant_id=tenant_id,
                    event_id=pe.id,
                    path=str(clip_path),
                    sha256="b" * 64,
                )
            )
            await session.commit()

        o1 = await load_user(engine, users["o1@happy.test"])
        o2 = await load_user(engine, users["o2@happy.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, o1, "camera.purge_deleted")
            await approve_change_request(session, o2, req.id)
            await session.commit()
            request_id = req.id

        assert await run_due_footage_changes(engine, config) == 1
        assert not thumb_path.exists()
        assert not clip_path.exists()

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored is not None
            assert stored.status == EXECUTED
            assert stored.resolved_at is not None
            assert stored.result["finalization_verified"] is True
            assert stored.result["pending_cleanup"] == 0
            assert stored.result["dead_letter_cleanup"] == 0
            assert stored.result["media_removed"] is True
            assert stored.result["merkle_block_seq"] is not None
            assert stored.result["merkle_block_hash"]

            summary = await cleanup_summary_for_action(session, request_id)
            assert summary["all_completed"] is True
            assert summary["total"] == 3
            assert {item["media_kind"] for item in summary["items"]} == {
                "face_log",
                "clip",
                "merkle_append",
            }
            assert summary["merkle_block_seq"] == stored.result["merkle_block_seq"]

            all_blocks = (
                await session.execute(
                    select(MerkleAuditBlock)
                    .where(MerkleAuditBlock.tenant_id == tenant_id)
                    .order_by(MerkleAuditBlock.sequence_number.asc())
                )
            ).scalars().all()
            ok, bad_seq, msg = MerkleAuditEngine.verify_chain_integrity(list(all_blocks))
            assert ok is True, f"seq={bad_seq}: {msg}"

        exec_blocks = await _merkle_executed_blocks(engine, tenant_id, request_id)
        assert len(exec_blocks) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_f12_injected_merkle_append_failure_stays_pending_and_advances_on_retry(
    tmp_path, monkeypatch
):
    engine = await _setup_db()
    try:
        tenant_id, users, _cam_id = await seed_tenant(
            engine, "r17-f12", [("o@f12.test", "owner")]
        )
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        config.storage.faces_dir = str(tmp_path / "faces")

        async for session in get_session(engine):
            incident = Incident(tenant_id=tenant_id, title="Door breach")
            session.add(incident)
            await session.commit()
            incident_id = incident.id

        t0 = utcnow()
        owner = await load_user(engine, users["o@f12.test"])
        async for session in get_session(engine):
            req = await create_change_request(
                session, owner, "incident.delete", {"incident_id": incident_id}, now=t0
            )
            await session.commit()
            request_id = req.id

        # Inject failure ONLY for the execution Merkle append on attempt 1.
        orig_append = global_merkle_engine.append_block
        fail_merkle = True
        append_attempts = 0

        async def flaky_append(db, *, tenant_id, action, payload, actor_id=None, commit=True):
            nonlocal append_attempts
            if action == "footage.change_executed":
                append_attempts += 1
                if fail_merkle:
                    raise RuntimeError("simulated merkle audit persistence error")
            return await orig_append(
                db,
                tenant_id=tenant_id,
                action=action,
                payload=payload,
                actor_id=actor_id,
                commit=commit,
            )

        monkeypatch.setattr(global_merkle_engine, "append_block", flaky_append)

        # Attempt 1: handler deletes incident, Merkle append fails -> MUST stay EXECUTED_PENDING_FINALIZATION!
        assert await run_due_footage_changes(engine, config, now=t0) == 1
        assert append_attempts == 1
        assert await _merkle_executed_blocks(engine, tenant_id, request_id) == []

        async for session in get_session(engine):
            assert await session.get(Incident, incident_id) is None
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored is not None
            assert stored.status == EXECUTED_PENDING_FINALIZATION
            assert stored.resolved_at is None
            assert stored.result["finalization_verified"] is False
            assert stored.result["pending_cleanup"] == 1
            assert stored.result["dead_letter_cleanup"] == 0
            assert "merkle_block_seq" not in stored.result

            summary = await cleanup_summary_for_action(session, request_id)
            assert summary["all_completed"] is False
            assert summary["failed"] == 1
            assert summary["items"][0]["media_kind"] == "merkle_append"
            assert summary["items"][0]["status"] == STATUS_FAILED
            assert "simulated merkle audit persistence error" in (
                summary["items"][0]["last_error"] or ""
            )

        # Clear injected failure; premature run before backoff expires must not finalize yet.
        fail_merkle = False
        assert (
            await run_due_footage_changes(engine, config, now=t0 + timedelta(seconds=5))
            == 0
        )
        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED_PENDING_FINALIZATION

        # Advance clock past exponential backoff -> reconciler appends Merkle block & finalizes to EXECUTED!
        assert (
            await run_due_footage_changes(engine, config, now=t0 + timedelta(minutes=2))
            == 1
        )
        assert append_attempts == 2

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED
            assert stored.resolved_at is not None
            assert stored.result["finalization_verified"] is True
            assert stored.result["pending_cleanup"] == 0
            assert stored.result["dead_letter_cleanup"] == 0
            assert stored.result["merkle_block_seq"] is not None
            assert stored.result["merkle_block_hash"]

            all_blocks = (
                await session.execute(
                    select(MerkleAuditBlock)
                    .where(MerkleAuditBlock.tenant_id == tenant_id)
                    .order_by(MerkleAuditBlock.sequence_number.asc())
                )
            ).scalars().all()
            ok, bad_seq, msg = MerkleAuditEngine.verify_chain_integrity(list(all_blocks))
            assert ok is True, f"seq={bad_seq}: {msg}"

        # Subsequent ticks must be complete no-ops and never double-append.
        assert (
            await run_due_footage_changes(engine, config, now=t0 + timedelta(minutes=5))
            == 0
        )
        assert len(await _merkle_executed_blocks(engine, tenant_id, request_id)) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_f03_injected_delete_media_permission_error_stays_pending_until_unlinked(
    tmp_path, monkeypatch
):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(
            engine, "r17-f03", [("o@f03sm.test", "owner")]
        )
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")

        thumb_ref = f"log:{cam_id}:perm-sm"
        thumb_path = Path(
            write_media(config.storage.faces_dir, tenant_id, "log", thumb_ref, b"\xff\xd8thumb")
        )
        assert thumb_path.is_file()

        async for session in get_session(engine):
            cam = await session.get(Camera, cam_id)
            cam.deleted_at = datetime.now(timezone.utc)
            session.add(
                FaceRecognitionLog(
                    tenant_id=tenant_id,
                    camera_id=cam_id,
                    confidence=0.95,
                    is_recognized=True,
                    thumbnail_path=thumb_ref,
                    legal_hold=False,
                )
            )
            await session.commit()

        t0 = utcnow()
        owner = await load_user(engine, users["o@f03sm.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, owner, "camera.purge_deleted", now=t0)
            await session.commit()
            request_id = req.id

        orig_delete_media = face_media.delete_media
        block_delete = True

        def flaky_delete_media(faces_dir, tid, kind, ref):
            if block_delete and ref == thumb_ref:
                raise PermissionError("simulated EACCES on face thumbnail")
            return orig_delete_media(faces_dir, tid, kind, ref)

        monkeypatch.setattr(face_media, "delete_media", flaky_delete_media)

        # Attempt 1: DB rows deleted & merkle appended, but face_log unlink fails -> stays EXECUTED_PENDING_FINALIZATION!
        assert await run_due_footage_changes(engine, config, now=t0) == 1
        assert thumb_path.exists()

        async for session in get_session(engine):
            assert await session.get(Camera, cam_id) is None
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED_PENDING_FINALIZATION
            assert stored.resolved_at is None
            assert stored.result["finalization_verified"] is False
            assert stored.result["media_removed"] is False
            assert stored.result["media_cleanup_failed"] == 1
            assert stored.result["pending_cleanup"] == 1
            assert stored.result["merkle_block_seq"] is not None

        # Clear failure and retry after backoff -> thumbnail unlinks & request advances to final EXECUTED!
        block_delete = False
        assert (
            await run_due_footage_changes(engine, config, now=t0 + timedelta(minutes=2))
            == 1
        )
        assert not thumb_path.exists()
        assert list((tmp_path / "faces").rglob("*.jpg.enc")) == []

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED
            assert stored.resolved_at is not None
            assert stored.result["finalization_verified"] is True
            assert stored.result["media_removed"] is True
            assert stored.result["media_cleanup_completed"] == 1
            assert stored.result["media_cleanup_failed"] == 0
            assert stored.result["pending_cleanup"] == 0
            assert stored.result["merkle_block_seq"] is not None

        # Merkle block must NEVER be double-appended during cleanup retry!
        assert len(await _merkle_executed_blocks(engine, tenant_id, request_id)) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_wipe_staged_dir_failure_stays_pending_until_maintenance_retry(
    tmp_path, monkeypatch
):
    engine = await _setup_db()
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        tenant_id, users, cam_id = await seed_tenant(
            engine,
            "r17-wipe",
            [("o1@wipe.test", "owner"), ("o2@wipe.test", "owner")],
        )
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        config.storage.faces_dir = str(tmp_path / "faces")
        config.redis.url = "redis://127.0.0.1:1/0"

        monkeypatch.setattr(wipe_mod.redis_async, "from_url", lambda *a, **kw: fake_redis)
        await fake_redis.set(f"sentinel:tenant:{tenant_id}:flag", "1")

        tenant_clip_dir = Path(config.storage.clips_dir) / str(tenant_id) / str(cam_id)
        tenant_clip_dir.mkdir(parents=True)
        (tenant_clip_dir / "evidence.mp4").write_bytes(b"video-bytes")

        orig_rmtree = shutil.rmtree
        fail_rmtree = True

        def flaky_rmtree(path, *args, **kwargs):
            if fail_rmtree and ".sentinel-deleting-" in str(path):
                raise PermissionError("busy staged directory")
            return orig_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", flaky_rmtree)

        t0 = utcnow()
        o1 = await load_user(engine, users["o1@wipe.test"])
        o2 = await load_user(engine, users["o2@wipe.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, o1, "tenant.wipe_footage", now=t0)
            await approve_change_request(session, o2, req.id, now=t0)
            await session.commit()
            request_id = req.id

        # Attempt 1: DB wiped, Redis purged, Merkle appended, staged_dir fails -> EXECUTED_PENDING_FINALIZATION!
        assert await run_due_footage_changes(engine, config, now=t0) == 1
        assert await fake_redis.get(f"sentinel:tenant:{tenant_id}:flag") is None
        staged_dirs = list((tmp_path / "clips").glob(f".sentinel-deleting-{tenant_id}-*"))
        assert len(staged_dirs) == 1

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED_PENDING_FINALIZATION
            assert stored.resolved_at is None
            assert stored.result["finalization_verified"] is False
            assert stored.result["media_removed"] is False
            assert stored.result["redis_purged"] is True
            assert stored.result["pending_cleanup"] == 1

            # Force due timestamp so run_due_maintenance picks it up right away.
            failed_rows = (
                await session.execute(
                    select(CleanupOutboxItem).where(
                        CleanupOutboxItem.action_request_id == request_id,
                        CleanupOutboxItem.status == STATUS_FAILED,
                    )
                )
            ).scalars().all()
            assert len(failed_rows) == 1
            assert failed_rows[0].media_kind == "staged_dir"
            failed_rows[0].next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await session.commit()

        # Restore permission and run periodic maintenance loop -> staged dir removed & request finalized!
        fail_rmtree = False
        state = MaintenanceState(
            vacuum_at=1e12,
            schedules_at=1e12,
            heatmaps_at=1e12,
            retention_at=1e12,
            footage_changes_at=1e12,
            cleanup_outbox_at=0.0,
        )
        await run_due_maintenance(state, engine, config)

        assert list((tmp_path / "clips").glob(f".sentinel-deleting-{tenant_id}-*")) == []
        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == EXECUTED
            assert stored.resolved_at is not None
            assert stored.result["finalization_verified"] is True
            assert stored.result["media_removed"] is True
            assert stored.result["redis_purged"] is True
            assert stored.result["cleanup_all_completed"] is True
            assert stored.result["merkle_block_seq"] is not None

        assert len(await _merkle_executed_blocks(engine, tenant_id, request_id)) == 1
    finally:
        await fake_redis.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_merkle_append_handler_is_idempotent_when_block_already_persisted():
    engine = await _setup_db()
    try:
        tenant_id, users, _ = await seed_tenant(
            engine, "r17-idem", [("o@idem.test", "owner")]
        )
        owner = await load_user(engine, users["o@idem.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, owner, "camera.purge_deleted")
            await session.flush()
            existing = await global_merkle_engine.append_block(
                session,
                tenant_id=tenant_id,
                action="footage.change_executed",
                payload={"change_request_id": req.id, "change_action": req.action},
                commit=False,
            )
            await enqueue_cleanup_items(
                session,
                tenant_id=tenant_id,
                action_request_id=req.id,
                items=[
                    {
                        "media_kind": "merkle_append",
                        "target_ref": f"footage.change_executed:{req.id}",
                        "payload_json": {
                            "action": "footage.change_executed",
                            "payload": {
                                "change_request_id": req.id,
                                "change_action": req.action,
                            },
                        },
                    }
                ],
            )
            await session.commit()
            req_id = req.id
            existing_seq = existing.sequence_number
            existing_hash = existing.block_hash

        async for session in get_session(engine):
            res = await process_cleanup_outbox(session, action_request_id=req_id)
            await session.commit()
            assert res == {"processed": 1, "completed": 1, "failed": 0, "dead_letter": 0}
            summary = await cleanup_summary_for_action(session, req_id)
            assert summary["all_completed"] is True
            assert summary["merkle_block_seq"] == existing_seq
            assert summary["merkle_block_hash"] == existing_hash

        # Still strictly ONE footage.change_executed block for this request.
        assert len(await _merkle_executed_blocks(engine, tenant_id, req_id)) == 1
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_stuck_executing_detection_and_api_health_tenant_isolation(caplog):
    engine = await _setup_db()
    clients = {}
    try:
        tenant_a, users_a, _ = await seed_tenant(
            engine, "r17-stuck-a", [("oa@a.test", "owner")]
        )
        tenant_b, users_b, _ = await seed_tenant(
            engine, "r17-stuck-b", [("ob@b.test", "owner")]
        )
        now = utcnow()
        old = now - timedelta(seconds=STUCK_EXECUTING_THRESHOLD_S + 120)
        fresh = now - timedelta(seconds=20)

        async for session in get_session(engine):
            stuck_a = FootageChangeRequest(
                tenant_id=tenant_a,
                action="camera.purge_deleted",
                params={},
                status=EXECUTING,
                requested_by=users_a["oa@a.test"],
                required_approvals=1,
                created_at=old,
                expires_at=now + timedelta(hours=24),
                approved_at=old,
                execute_after=old,
                result={"executing_started_at": old.isoformat()},
            )
            fresh_a = FootageChangeRequest(
                tenant_id=tenant_a,
                action="camera.purge_deleted",
                params={},
                status=EXECUTING,
                requested_by=users_a["oa@a.test"],
                required_approvals=1,
                created_at=fresh,
                expires_at=now + timedelta(hours=24),
                approved_at=fresh,
                execute_after=fresh,
                result={"executing_started_at": fresh.isoformat()},
            )
            pending_a = FootageChangeRequest(
                tenant_id=tenant_a,
                action="camera.purge_deleted",
                params={},
                status=EXECUTED_PENDING_FINALIZATION,
                requested_by=users_a["oa@a.test"],
                required_approvals=1,
                created_at=fresh,
                expires_at=now + timedelta(hours=24),
                approved_at=fresh,
                execute_after=fresh,
                result={"finalization_verified": False},
            )
            stuck_b = FootageChangeRequest(
                tenant_id=tenant_b,
                action="tenant.wipe_footage",
                params={},
                status=EXECUTING,
                requested_by=users_b["ob@b.test"],
                required_approvals=1,
                created_at=old,
                expires_at=now + timedelta(hours=24),
                approved_at=old,
                execute_after=old,
                result=None,  # exercises fallback to execute_after/approved_at
            )
            session.add_all([stuck_a, fresh_a, pending_a, stuck_b])
            await session.commit()
            stuck_a_id = stuck_a.id
            fresh_a_id = fresh_a.id
            pending_a_id = pending_a.id
            stuck_b_id = stuck_b.id

        # Reconciliation surfaces both stuck EXECUTING IDs (and NOT fresh_a) and logs warnings.
        config = SentinelConfig()
        with caplog.at_level(logging.WARNING, logger="sentinel.footage.executor"):
            # Do not let pending_a auto-finalize during this stuck check; inspect directly via reconcile.
            # Add a failed outbox item for pending_a so it stays pending finalization.
            async for session in get_session(engine):
                item = CleanupOutboxItem(
                    tenant_id=tenant_a,
                    action_request_id=pending_a_id,
                    media_kind="face_log",
                    target_ref="log:1:keep-pending",
                    status=STATUS_FAILED,
                    attempts=1,
                    max_attempts=10,
                    next_attempt_at=now + timedelta(minutes=10),
                    last_error="PermissionError: locked",
                )
                session.add(item)
                await session.commit()

            summary = await reconcile_footage_changes(engine, config, now=now)

        assert set(summary["stuck_executing_ids"]) == {stuck_a_id, stuck_b_id}
        assert fresh_a_id not in summary["stuck_executing_ids"]
        assert summary["pending_finalization_remaining"] == 1
        assert any("stuck in EXECUTING" in rec.message for rec in caplog.records)

        # HTTP API endpoints expose tenant-scoped counts without breaking list schema.
        clients["a"] = await _make_client(engine, email="oa@a.test")
        clients["b"] = await _make_client(engine, email="ob@b.test")

        list_a = await clients["a"].get("/api/footage/changes")
        assert list_a.status_code == 200
        body_a = list_a.json()
        assert body_a["can_approve"] is True
        assert body_a["pending_finalization_count"] == 1
        assert body_a["stuck_executing_count"] == 1
        assert body_a["stuck_executing_ids"] == [stuck_a_id]

        # Filtering by 29-char status executed_pending_finalization succeeds (status max_length=40).
        filtered_a = await clients["a"].get(
            f"/api/footage/changes?status={EXECUTED_PENDING_FINALIZATION}"
        )
        assert filtered_a.status_code == 200
        assert [r["id"] for r in filtered_a.json()["requests"]] == [pending_a_id]

        health_a = await clients["a"].get("/api/footage/changes/health")
        assert health_a.status_code == 200
        ha = health_a.json()
        assert ha["tenant_id"] == tenant_a
        assert ha["pending_finalization_count"] == 1
        assert ha["stuck_executing_count"] == 1
        assert ha["stuck_executing_ids"] == [stuck_a_id]
        assert ha["stuck_threshold_seconds"] == STUCK_EXECUTING_THRESHOLD_S

        health_b = await clients["b"].get("/api/footage/changes/health")
        assert health_b.status_code == 200
        hb = health_b.json()
        assert hb["tenant_id"] == tenant_b
        assert hb["pending_finalization_count"] == 0
        assert hb["stuck_executing_count"] == 1
        assert hb["stuck_executing_ids"] == [stuck_b_id]
    finally:
        for client in clients.values():
            await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()
        await engine.dispose()


@pytest.mark.asyncio
async def test_s3_reclaim_rollback_never_unlinks_local_clip_pre_commit(tmp_path, monkeypatch):
    from sentinel.footage import executor as executor_mod
    from sentinel.models.s3_archive import ArchivedClipMetadata
    from sentinel.storage.s3_archiver import global_s3_archiver

    engine = await _setup_db()
    try:
        tenant_id, users, _cam_id = await seed_tenant(
            engine,
            "r17-reclaim-rb",
            [("o1@reclaim.test", "owner"), ("o2@reclaim.test", "owner")],
        )
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        config.storage.faces_dir = str(tmp_path / "faces")

        clip_file = Path(config.storage.clips_dir) / str(tenant_id) / "archived_rollback.mp4"
        clip_file.parent.mkdir(parents=True, exist_ok=True)
        clip_file.write_bytes(b"EVIDENCE_CLIP_BYTES" * 16)

        async for session in get_session(engine):
            meta = await global_s3_archiver.record_archived_clip(session, tenant_id, clip_file)
            meta.uploaded_at = datetime.now(timezone.utc) - timedelta(days=14)
            await session.commit()
            meta_id = meta.id

        o1 = await load_user(engine, users["o1@reclaim.test"])
        o2 = await load_user(engine, users["o2@reclaim.test"])
        t0 = utcnow()
        async for session in get_session(engine):
            req = await create_change_request(
                session, o1, "storage.reclaim_archived", {"older_than_days": 7}, now=t0
            )
            await approve_change_request(session, o2, req.id, now=t0)
            await session.commit()
            failed_req_id = req.id

        # Inject a failure right after _reclaim_archived returns (before DB commit)
        # so the executor rolls back the transaction.
        orig_stage = executor_mod._stage_pending_finalization
        fail_stage = True

        async def boom_stage(tx_session, request_id, result):
            if fail_stage and request_id == failed_req_id:
                assert result["media_cleanup_deferred"] is True
                assert result["queued_count"] == 1
                assert clip_file.exists(), "Local clip must NOT be unlinked before DB commit"
                raise RuntimeError("simulated pre-commit DB failure")
            return await orig_stage(tx_session, request_id, result)

        monkeypatch.setattr(executor_mod, "_stage_pending_finalization", boom_stage)

        assert await run_due_footage_changes(engine, config, now=t0) == 0

        # Critical invariant: on transaction rollback, the local clip on disk is intact,
        # no cleanup outbox rows were committed, and ArchivedClipMetadata still shows local copy.
        assert clip_file.is_file()
        async for session in get_session(engine):
            stored_req = await session.get(FootageChangeRequest, failed_req_id)
            assert stored_req is not None
            assert stored_req.status == "failed"
            stored_meta = await session.get(ArchivedClipMetadata, meta_id)
            assert stored_meta is not None
            assert stored_meta.is_local_available is True
            assert stored_meta.local_path == str(clip_file)
            outbox_rows = (
                await session.execute(
                    select(CleanupOutboxItem).where(
                        CleanupOutboxItem.action_request_id == failed_req_id
                    )
                )
            ).scalars().all()
            assert outbox_rows == []

        # Now run a normal approved reclaim request without rollback -> post-commit finalization
        # unlinks the clip, updates metadata, appends Merkle block, and transitions to EXECUTED.
        fail_stage = False
        async for session in get_session(engine):
            req2 = await create_change_request(
                session, o1, "storage.reclaim_archived", {"older_than_days": 7}, now=t0
            )
            await approve_change_request(session, o2, req2.id, now=t0)
            await session.commit()
            ok_req_id = req2.id

        assert await run_due_footage_changes(engine, config, now=t0) == 1
        assert not clip_file.exists()

        async for session in get_session(engine):
            stored_req2 = await session.get(FootageChangeRequest, ok_req_id)
            assert stored_req2 is not None
            assert stored_req2.status == EXECUTED
            assert stored_req2.result["finalization_verified"] is True
            assert stored_req2.result["media_removed"] is True
            assert stored_req2.result["media_cleanup_completed"] == 1
            stored_meta = await session.get(ArchivedClipMetadata, meta_id)
            assert stored_meta is not None
            assert stored_meta.is_local_available is False
            assert stored_meta.local_path is None
    finally:
        await engine.dispose()
