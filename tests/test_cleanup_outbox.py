"""Rank 12 tests: F-03 purge fix, durable cleanup outbox, retry/dead-letter, and prod clip scoping."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil

import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select

from sentinel.api.provenance import resolve_tenant_clip_path
from sentinel.config import SentinelConfig
from sentinel.faces.media import FaceMediaError, delete_media, write_media
from sentinel.faces.persist import apply_face_retention, erase_identity, utcnow as faces_utcnow
from sentinel.footage.changes import approve_change_request, create_change_request
from sentinel.footage.executor import run_due_footage_changes
from sentinel.footage.wipe import wipe_tenant_footage
from sentinel.maintenance import MaintenanceState, run_due_maintenance
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.face import FaceRecognitionLog, KnownFace
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.outbox import CleanupOutboxItem
from sentinel.models.pattern import PatternEvent, PatternEventClip
from sentinel.storage.cleanup_outbox import (
    STATUS_COMPLETED,
    STATUS_DEAD_LETTER,
    STATUS_FAILED,
    STATUS_PENDING,
    cleanup_summary_for_action,
    enqueue_cleanup_items,
    outbox_health_counts,
    process_cleanup_outbox,
)
from sentinel.storage.s3_archiver import S3ArchivalEngine
from tests.conftest import _seed_base, _setup_db
from tests.footage_helpers import load_user, seed_tenant


# ── 1. sentinel/faces/media.py hardening ─────────────────────────────────


def test_delete_media_idempotent_strict_scope_and_propagates_oserror(tmp_path, monkeypatch):
    faces_dir = str(tmp_path / "faces")
    written = Path(write_media(faces_dir, 1, "log", "log:10:evt1", b"\xff\xd8fake-jpeg"))
    assert written.is_file()

    # Happy path deletes and returns True; second call returns False idempotently.
    assert delete_media(faces_dir, 1, "log", "log:10:evt1") is True
    assert not written.exists()
    assert delete_media(faces_dir, 1, "log", "log:10:evt1") is False

    # Invalid / traversal / unknown kind refs raise FaceMediaError (never silently ignored).
    with pytest.raises(FaceMediaError):
        delete_media(faces_dir, 1, "log", "../escape")
    with pytest.raises(FaceMediaError):
        delete_media(faces_dir, 1, "unknown", "log:10:evt1")

    # Symlink target raises FaceMediaError.
    outside = tmp_path / "secret.bin"
    outside.write_bytes(b"do-not-touch")
    link_target = Path(faces_dir) / "1" / "log" / "symref.jpg.enc"
    link_target.parent.mkdir(parents=True, exist_ok=True)
    link_target.symlink_to(outside)
    with pytest.raises(FaceMediaError):
        delete_media(faces_dir, 1, "log", "symref")
    assert outside.exists()

    # PermissionError on unlink propagates (never swallowed).
    written2 = Path(write_media(faces_dir, 1, "enroll", "enroll:7:thumb", b"\xff\xd8fake-2"))
    orig_unlink = Path.unlink

    def deny_unlink(self: Path, *args, **kwargs):
        if self == written2:
            raise PermissionError("EACCES simulated")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", deny_unlink)
    with pytest.raises(PermissionError, match="EACCES simulated"):
        delete_media(faces_dir, 1, "enroll", "enroll:7:thumb")
    assert written2.exists()


# ── 2. Finding F-03: camera.purge_deleted happy path + PermissionError retry ─


@pytest.mark.asyncio
async def test_camera_purge_f03_actually_deletes_face_thumbs_and_clips(tmp_path):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(engine, "f03-ok", [("o@f03.test", "owner")])
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")
        config.redis.url = "redis://127.0.0.1:1/0"

        ref = f"log:{cam_id}:evt-f03-1"
        thumb_path = Path(write_media(config.storage.faces_dir, tenant_id, "log", ref, b"\xff\xd8face-crop"))
        clip_path = Path(config.storage.clips_dir) / str(tenant_id) / "pattern_evt.mp4"
        clip_path.parent.mkdir(parents=True, exist_ok=True)
        clip_path.write_bytes(b"mp4-bytes")
        assert thumb_path.is_file()
        assert clip_path.is_file()

        async for session in get_session(engine):
            cam = await session.get(Camera, cam_id)
            cam.deleted_at = datetime.now(timezone.utc)
            session.add(
                FaceRecognitionLog(
                    tenant_id=tenant_id,
                    camera_id=cam_id,
                    confidence=0.92,
                    is_recognized=True,
                    thumbnail_path=ref,
                    legal_hold=False,
                )
            )
            pe = PatternEvent(
                tenant_id=tenant_id,
                camera_id=cam_id,
                source_msg_id="msg-f03-pattern-1",
                pattern="contact_impulse",
                stage="timeline",
                severity="low",
                score=0.75,
                threshold=0.70,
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
                    sha256="a" * 64,
                )
            )
            await session.commit()

        owner = await load_user(engine, users["o@f03.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, owner, "camera.purge_deleted")
            await session.commit()
            request_id = req.id

        assert await run_due_footage_changes(engine, config) == 1

        # Both files must actually be deleted on disk (catching old broken sentinel.faces.crypto import).
        assert not thumb_path.exists()
        assert not clip_path.exists()

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == "executed"
            assert stored.result["purged"] == 1
            assert stored.result["media_cleanup_total"] == 2
            assert stored.result["media_cleanup_completed"] == 2
            assert stored.result["media_cleanup_pending"] == 0
            assert stored.result["media_cleanup_failed"] == 0
            assert stored.result["media_removed"] is True

            summary = await cleanup_summary_for_action(session, request_id)
            assert summary["total"] == 3
            assert summary["completed"] == 3
            assert summary["all_completed"] is True
            assert summary["merkle_block_seq"] is not None
            assert {item["media_kind"] for item in summary["items"]} == {
                "face_log",
                "clip",
                "merkle_append",
            }
            assert all(item["attempts"] == 1 and item["completed_at"] is not None for item in summary["items"])
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_camera_purge_permission_error_persists_failed_outbox_and_retries_cleanly(tmp_path, monkeypatch):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(engine, "f03-retry", [("o@retry.test", "owner")])
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")
        config.redis.url = "redis://127.0.0.1:1/0"

        ref = f"log:{cam_id}:evt-perm"
        thumb_path = Path(write_media(config.storage.faces_dir, tenant_id, "log", ref, b"\xff\xd8perm-crop"))
        assert thumb_path.is_file()

        async for session in get_session(engine):
            cam = await session.get(Camera, cam_id)
            cam.deleted_at = datetime.now(timezone.utc)
            session.add(
                FaceRecognitionLog(
                    tenant_id=tenant_id,
                    camera_id=cam_id,
                    confidence=0.88,
                    is_recognized=True,
                    thumbnail_path=ref,
                    legal_hold=False,
                )
            )
            await session.commit()

        owner = await load_user(engine, users["o@retry.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, owner, "camera.purge_deleted")
            await session.commit()
            request_id = req.id

        # Inject PermissionError on unlink during purge.
        orig_unlink = Path.unlink
        block_unlink = True

        def flaky_unlink(self: Path, *args, **kwargs):
            if block_unlink and self == thumb_path:
                raise PermissionError("read-only media mount")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)

        assert await run_due_footage_changes(engine, config) == 1
        assert thumb_path.exists()

        async for session in get_session(engine):
            stored = await session.get(FootageChangeRequest, request_id)
            assert stored.status == "executed_pending_finalization"
            assert stored.result["finalization_verified"] is False
            assert stored.result["purged"] == 1
            assert stored.result["media_removed"] is False
            assert stored.result["media_cleanup_total"] == 1
            assert stored.result["media_cleanup_completed"] == 0
            assert stored.result["media_cleanup_failed"] == 1

            summary = await cleanup_summary_for_action(session, request_id)
            assert summary["all_completed"] is False
            assert summary["failed"] == 1
            assert summary["completed"] == 1
            face_item = next(i for i in summary["items"] if i["media_kind"] == "face_log")
            assert face_item["status"] == STATUS_FAILED
            assert face_item["attempts"] == 1
            assert "PermissionError" in (face_item["last_error"] or "")
            assert face_item["next_attempt_at"] is not None

            health = await outbox_health_counts(session)
            assert health == {STATUS_PENDING: 0, STATUS_FAILED: 1, STATUS_DEAD_LETTER: 0}

            # Premature retry before backoff expires does not re-attempt.
            early = await process_cleanup_outbox(
                session,
                config=config,
                action_request_id=request_id,
                now=datetime.now(timezone.utc) + timedelta(seconds=5),
            )
            assert early["processed"] == 0

        # Restore permission and advance clock past exponential backoff.
        block_unlink = False
        async for session in get_session(engine):
            retried = await process_cleanup_outbox(
                session,
                config=config,
                action_request_id=request_id,
                now=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
            await session.commit()
            assert retried == {"processed": 1, "completed": 1, "failed": 0, "dead_letter": 0}

            summary_after = await cleanup_summary_for_action(session, request_id)
            assert summary_after["all_completed"] is True
            assert summary_after["completed"] == 2
            face_item_after = next(i for i in summary_after["items"] if i["media_kind"] == "face_log")
            assert face_item_after["status"] == STATUS_COMPLETED
            assert face_item_after["attempts"] == 2
            assert face_item_after["last_error"] is None
            assert face_item_after["completed_at"] is not None
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 0,
                STATUS_DEAD_LETTER: 0,
            }

        assert not thumb_path.exists()
        assert list((tmp_path / "faces").rglob("*.jpg.enc")) == []
    finally:
        await engine.dispose()


# ── 3. Dead-letter transition & path traversal rejection ─────────────────


@pytest.mark.asyncio
async def test_cleanup_outbox_dead_letter_after_max_attempts_and_scope_guards(tmp_path, monkeypatch):
    engine = await _setup_db()
    try:
        tenant, _, _ = await _seed_base(engine)
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.storage.clips_dir = str(tmp_path / "clips")

        ref = "log:1:stuck"
        stuck_file = Path(write_media(config.storage.faces_dir, tenant.id, "log", ref, b"\xff\xd8stuck"))
        outside_file = tmp_path / "outside_precious.mp4"
        outside_file.write_bytes(b"precious")
        other_tenant_staged = tmp_path / "clips" / f".sentinel-deleting-{tenant.id + 99}-abc"
        other_tenant_staged.mkdir(parents=True, exist_ok=True)
        (other_tenant_staged / "keep.bin").write_bytes(b"other-tenant")

        orig_unlink = Path.unlink

        def always_fail(self: Path, *args, **kwargs):
            if self == stuck_file:
                raise OSError("EIO persistent disk failure")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", always_fail)

        base_now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        async for session in get_session(engine):
            enqueued = await enqueue_cleanup_items(
                session,
                tenant_id=tenant.id,
                items=[
                    {
                        "media_kind": "face_log",
                        "target_ref": ref,
                        "max_attempts": 3,
                        "payload_json": {"faces_dir": config.storage.faces_dir},
                    },
                    {
                        "media_kind": "clip",
                        "target_ref": str(outside_file),
                        "max_attempts": 1,
                        "payload_json": {"clips_dir": config.storage.clips_dir},
                    },
                    {
                        "media_kind": "staged_dir",
                        "target_ref": str(other_tenant_staged),
                        "max_attempts": 1,
                    },
                    {
                        "media_kind": "merkle_append",
                        "target_ref": "audit:test",
                        "payload_json": {
                            "action": "cleanup.verified",
                            "payload": {"ok": True},
                        },
                    },
                ],
            )
            stuck_id, clip_escape_id, staged_escape_id, merkle_id = [r.id for r in enqueued]
            await session.commit()

            # Attempt 1: stuck fails (30s backoff), escape attempts dead-letter immediately (max_attempts=1), merkle succeeds.
            r1 = await process_cleanup_outbox(session, config=config, now=base_now)
            await session.commit()
            assert r1 == {"processed": 4, "completed": 1, "failed": 1, "dead_letter": 2}
            assert outside_file.exists()
            assert (other_tenant_staged / "keep.bin").exists()

            # Verify merkle block was actually appended.
            merkle_row = await session.get(CleanupOutboxItem, merkle_id)
            assert merkle_row.status == STATUS_COMPLETED
            blocks = (
                await session.execute(
                    select(MerkleAuditBlock).where(
                        MerkleAuditBlock.tenant_id == tenant.id,
                        MerkleAuditBlock.action == "cleanup.verified",
                    )
                )
            ).scalars().all()
            assert len(blocks) == 1

            # Verify scope rejections recorded clear CleanupPathError.
            assert "CleanupPathError" in ((await session.get(CleanupOutboxItem, clip_escape_id)).last_error or "")
            assert "CleanupPathError" in ((await session.get(CleanupOutboxItem, staged_escape_id)).last_error or "")

            # Attempt 2 at +31s -> still failed (60s backoff).
            r2 = await process_cleanup_outbox(session, config=config, now=base_now + timedelta(seconds=31))
            await session.commit()
            assert r2 == {"processed": 1, "completed": 0, "failed": 1, "dead_letter": 0}
            stuck_row = await session.get(CleanupOutboxItem, stuck_id)
            assert stuck_row.status == STATUS_FAILED
            assert stuck_row.attempts == 2

            # Attempt 3 at +95s -> reaches max_attempts=3 -> dead_letter!
            r3 = await process_cleanup_outbox(session, config=config, now=base_now + timedelta(seconds=95))
            await session.commit()
            assert r3 == {"processed": 1, "completed": 0, "failed": 0, "dead_letter": 1}
            stuck_row = await session.get(CleanupOutboxItem, stuck_id)
            assert stuck_row.status == STATUS_DEAD_LETTER
            assert stuck_row.attempts == 3
            assert stuck_row.next_attempt_at is None
            assert "EIO persistent disk failure" in (stuck_row.last_error or "")

            # Dead-lettered items are never automatically re-processed.
            r4 = await process_cleanup_outbox(session, config=config, now=base_now + timedelta(hours=5))
            assert r4 == {"processed": 0, "completed": 0, "failed": 0, "dead_letter": 0}
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 0,
                STATUS_DEAD_LETTER: 3,
            }
    finally:
        await engine.dispose()


# ── 4. wipe.py durable staged_dir + redis_tenant outbox & maintenance retry ─


@pytest.mark.asyncio
async def test_wipe_tenant_footage_outbox_persists_and_retries_staged_dir_and_redis(tmp_path, monkeypatch):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await seed_tenant(
            engine, "wipe-outbox", [("o1@w.test", "owner"), ("o2@w.test", "owner")]
        )
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        config.storage.faces_dir = str(tmp_path / "faces")
        config.redis.url = "redis://127.0.0.1:1/0"

        tenant_clip_dir = Path(config.storage.clips_dir) / str(tenant_id)
        tenant_clip_dir.mkdir(parents=True)
        (tenant_clip_dir / "clip.mp4").write_bytes(b"video-data")

        fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        await fake_redis.set(f"sentinel:tenant:{tenant_id}:flag", "1")
        await fake_redis.set(f"sentinel:camera_tenant:{cam_id}", str(tenant_id))

        # Inject failure on shutil.rmtree during initial wipe pass.
        orig_rmtree = shutil.rmtree
        fail_rmtree = True

        def flaky_rmtree(path, *args, **kwargs):
            if fail_rmtree and ".sentinel-deleting-" in str(path):
                raise PermissionError("busy directory handle")
            return orig_rmtree(path, *args, **kwargs)

        monkeypatch.setattr(shutil, "rmtree", flaky_rmtree)

        o1 = await load_user(engine, users["o1@w.test"])
        o2 = await load_user(engine, users["o2@w.test"])
        async for session in get_session(engine):
            req = await create_change_request(session, o1, "tenant.wipe_footage")
            await session.commit()
            req_id = req.id
        async for session in get_session(engine):
            await approve_change_request(session, o2, req_id)
            await session.commit()

        async for session in get_session(engine):
            result = await wipe_tenant_footage(
                session,
                tenant_id,
                config,
                action_request_id=req_id,
                redis_client=fake_redis,
            )

        # Redis purged immediately, staged_dir failed and stayed tracked in outbox!
        assert result["redis_purged"] is True
        assert result["media_removed"] is False
        assert result["media_cleanup_failed"] >= 1
        assert await fake_redis.get(f"sentinel:tenant:{tenant_id}:flag") is None
        assert await fake_redis.get(f"sentinel:camera_tenant:{cam_id}") is None

        staged_dirs = list((tmp_path / "clips").glob(f".sentinel-deleting-{tenant_id}-*"))
        assert len(staged_dirs) == 1

        # Restore permissions and force due timestamp so maintenance reconciliation cleans it up.
        fail_rmtree = False
        async for session in get_session(engine):
            failed_rows = (
                await session.execute(
                    select(CleanupOutboxItem).where(
                        CleanupOutboxItem.action_request_id == req_id,
                        CleanupOutboxItem.status == STATUS_FAILED,
                    )
                )
            ).scalars().all()
            assert len(failed_rows) == 1
            assert failed_rows[0].media_kind == "staged_dir"
            assert "PermissionError" in (failed_rows[0].last_error or "")
            failed_rows[0].next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            await session.commit()

        # Run periodic maintenance loop — cleanup_outbox reconciliation should clear the staged dir!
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
            summary = await cleanup_summary_for_action(session, req_id)
            assert summary["all_completed"] is True
            assert summary["failed"] == 0
        await fake_redis.aclose()
    finally:
        await engine.dispose()


# ── 5. faces/persist.py (erase_identity & apply_face_retention) + s3_archiver ─


@pytest.mark.asyncio
async def test_erase_identity_and_face_retention_outbox_retry(tmp_path, monkeypatch):
    engine = await _setup_db()
    try:
        tenant, _, camera = await _seed_base(engine)
        faces_dir = str(tmp_path / "faces")

        enroll_ref_1 = "enroll:101:thumb"
        log_ref_1 = f"log:{camera.id}:erase-1"
        enroll_ref_2 = "enroll:102:thumb"
        old_log_ref = f"log:{camera.id}:old-sighting"

        p_enroll_1 = Path(write_media(faces_dir, tenant.id, "enroll", enroll_ref_1, b"\xff\xd8e1"))
        p_log_1 = Path(write_media(faces_dir, tenant.id, "log", log_ref_1, b"\xff\xd8l1"))
        p_enroll_2 = Path(write_media(faces_dir, tenant.id, "enroll", enroll_ref_2, b"\xff\xd8e2"))
        p_old_log = Path(write_media(faces_dir, tenant.id, "log", old_log_ref, b"\xff\xd8ol"))

        now = faces_utcnow()
        async for session in get_session(engine):
            f1 = KnownFace(
                tenant_id=tenant.id,
                name="Visitor 1",
                label="visitor",
                provisional=True,
                thumbnail_path=enroll_ref_1,
                created_at=now,
            )
            f2 = KnownFace(
                tenant_id=tenant.id,
                name="Visitor 2",
                label="visitor",
                provisional=True,
                thumbnail_path=enroll_ref_2,
                expires_at=now - timedelta(hours=1),
                created_at=now - timedelta(days=8),
            )
            session.add_all([f1, f2])
            await session.flush()
            session.add_all(
                [
                    FaceRecognitionLog(
                        tenant_id=tenant.id,
                        camera_id=camera.id,
                        known_face_id=f1.id,
                        confidence=0.9,
                        is_recognized=True,
                        thumbnail_path=log_ref_1,
                        legal_hold=False,
                        created_at=now,
                    ),
                    FaceRecognitionLog(
                        tenant_id=tenant.id,
                        camera_id=camera.id,
                        known_face_id=None,
                        confidence=0.8,
                        is_recognized=False,
                        thumbnail_path=old_log_ref,
                        legal_hold=False,
                        created_at=now - timedelta(days=45),
                    ),
                ]
            )
            await session.commit()
            f1_id = f1.id

        orig_unlink = Path.unlink
        fail_unlink = True

        def flaky_unlink(self: Path, *args, **kwargs):
            if fail_unlink and self in {p_enroll_1, p_log_1, p_enroll_2, p_old_log}:
                raise PermissionError("temporary lock on face media")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)

        # 1) erase_identity with transient PermissionError
        async for session in get_session(engine):
            f1 = await session.get(KnownFace, f1_id)
            outbox_ids = await erase_identity(session, faces_dir, f1, reason="erased_by_user", tenant_id=tenant.id)
            await session.commit()
            assert len(outbox_ids) == 2

        # 2) apply_face_retention with transient PermissionError
        async for session in get_session(engine):
            retention_res = await apply_face_retention(session, faces_dir, now=now)
            await session.commit()
            assert retention_res["identities"] == 1
            assert retention_res["sightings"] == 1
            assert retention_res["media_cleanup_failed"] == 2

        # All 4 files remain on disk, and all 4 are durably tracked as failed in cleanup_outbox_items.
        for path in (p_enroll_1, p_log_1, p_enroll_2, p_old_log):
            assert path.exists()

        async for session in get_session(engine):
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 4,
                STATUS_DEAD_LETTER: 0,
            }

        # Restore permission and process outbox past backoff.
        fail_unlink = False
        async for session in get_session(engine):
            retried = await process_cleanup_outbox(
                session,
                now=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
            await session.commit()
            assert retried == {"processed": 4, "completed": 4, "failed": 0, "dead_letter": 0}
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 0,
                STATUS_DEAD_LETTER: 0,
            }

        for path in (p_enroll_1, p_log_1, p_enroll_2, p_old_log):
            assert not path.exists()
        assert list((tmp_path / "faces").rglob("*.jpg.enc")) == []
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_s3_reclaim_local_storage_uses_cleanup_outbox_and_retries(tmp_path, monkeypatch):
    engine = await _setup_db()
    try:
        tenant, _, _ = await _seed_base(engine)
        archiver = S3ArchivalEngine()
        clips_dir = tmp_path / "clips"
        clip_file = clips_dir / str(tenant.id) / "archived_001.mp4"
        clip_file.parent.mkdir(parents=True)
        clip_file.write_bytes(b"ARCHIVED_CLIP_BYTES" * 10)

        async for session in get_session(engine):
            meta = await archiver.record_archived_clip(session, tenant.id, clip_file)
            meta.uploaded_at = datetime.now(timezone.utc) - timedelta(days=12)
            await session.commit()
            meta_id = meta.id

        orig_unlink = Path.unlink
        fail_unlink = True

        def flaky_unlink(self: Path, *args, **kwargs):
            if fail_unlink and self == clip_file:
                raise PermissionError("clip busy")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)

        async for session in get_session(engine):
            reclaimed = await archiver.reclaim_local_storage(
                session,
                tenant.id,
                older_than_days=7,
                clips_dir=str(clips_dir),
                process_outbox=True,
            )
            await session.commit()
            assert reclaimed == []
            assert clip_file.exists()
            assert await outbox_health_counts(session) == {
                STATUS_PENDING: 0,
                STATUS_FAILED: 1,
                STATUS_DEAD_LETTER: 0,
            }

        fail_unlink = False
        async for session in get_session(engine):
            res = await process_cleanup_outbox(
                session,
                now=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
            await session.commit()
            assert res == {"processed": 1, "completed": 1, "failed": 0, "dead_letter": 0}
            assert not clip_file.exists()
            # Metadata row remained valid until confirmed or can be reconciled.
            assert await session.get(type(meta), meta_id) is not None
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_api_faces_merge_routes_thumbnail_delete_through_cleanup_outbox(tmp_path, monkeypatch):
    from sentinel.api import faces as faces_api
    from sentinel.api.deps import get_current_user, get_db_session
    from sentinel.main import app

    engine = await _setup_db()
    try:
        tenant, owner, _ = await _seed_base(engine)
        config = SentinelConfig()
        config.storage.faces_dir = str(tmp_path / "faces")
        config.redis.url = "redis://127.0.0.1:1/0"
        monkeypatch.setattr(faces_api, "load_config", lambda: config)

        now = faces_utcnow()
        async for session in get_session(engine):
            keep = KnownFace(tenant_id=tenant.id, name="Alice", label="staff", provisional=False, created_at=now)
            other = KnownFace(tenant_id=tenant.id, name="Visitor 2", label="visitor", provisional=True, created_at=now)
            session.add_all([keep, other])
            await session.flush()
            ref = f"enroll:{other.id}:thumb"
            thumb_path = Path(write_media(config.storage.faces_dir, tenant.id, "enroll", ref, b"\xff\xd8other"))
            other.thumbnail_path = ref
            await session.commit()
            keep_id, other_id = keep.id, other.id

        async def _override_db():
            async for s in get_session(engine):
                yield s

        app.dependency_overrides[get_db_session] = _override_db
        app.dependency_overrides[get_current_user] = lambda: owner
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                resp = await client.post(
                    "/api/faces/identities/merge",
                    json={"keep_id": keep_id, "merge_id": other_id},
                )
            assert resp.status_code == 200
            assert not thumb_path.exists()

            async for session in get_session(engine):
                completed_count = await session.scalar(
                    select(func.count(CleanupOutboxItem.id)).where(
                        CleanupOutboxItem.tenant_id == tenant.id,
                        CleanupOutboxItem.media_kind == "face_enroll",
                        CleanupOutboxItem.status == STATUS_COMPLETED,
                    )
                )
                assert completed_count == 1
        finally:
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


# ── 6. Production clip path scoping in sentinel/api/provenance.py ────────


def test_resolve_tenant_clip_path_rejects_flat_fallback_in_production(tmp_path, monkeypatch):
    clips_root = tmp_path / "clips"
    tenant1_clip = clips_root / "1" / "clip.mp4"
    tenant2_clip = clips_root / "2" / "other.mp4"
    flat_legacy_clip = clips_root / "legacy_flat.mp4"
    outside_clip = tmp_path / "outside.mp4"

    for p in (tenant1_clip, tenant2_clip, flat_legacy_clip, outside_clip):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"clip")

    symlink_inside = clips_root / "1" / "sym.mp4"
    symlink_inside.symlink_to(outside_clip)

    # Production mode: ONLY clips_root / str(tenant_id) allowed; ZERO flat fallback!
    assert (
        resolve_tenant_clip_path(
            str(tenant1_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="production",
        )
        == tenant1_clip.resolve()
    )
    assert (
        resolve_tenant_clip_path(
            str(flat_legacy_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="production",
        )
        is None
    )
    assert (
        resolve_tenant_clip_path(
            str(tenant2_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="production",
        )
        is None
    )
    assert (
        resolve_tenant_clip_path(
            str(symlink_inside),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="production",
        )
        is None
    )

    # Also verify real env-driven load_config() gate when environment kwarg is omitted.
    monkeypatch.setenv("SENTINEL_ENV", "production")
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)
    assert (
        resolve_tenant_clip_path(
            str(flat_legacy_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
        )
        is None
    )
    assert (
        resolve_tenant_clip_path(
            str(tenant1_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
        )
        == tenant1_clip.resolve()
    )

    # Non-production (test/dev): flat legacy fallback still works, cross-tenant still denied.
    assert (
        resolve_tenant_clip_path(
            str(flat_legacy_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="test",
        )
        == flat_legacy_clip.resolve()
    )
    assert (
        resolve_tenant_clip_path(
            str(tenant2_clip),
            clips_dir=str(clips_root),
            tenant_id=1,
            environment="test",
        )
        is None
    )


# ── 7. Retention & emergency clip cleanup durable outbox + failure visibility ──


@pytest.mark.asyncio
async def test_retention_cleanup_enqueues_outbox_and_surfaces_oserror_failures(
    tmp_path, monkeypatch
):
    import os
    import time

    from sentinel.maintenance import enforce_tenant_retention
    from sentinel.watchdog.recovery import (
        cleanup_old_clips,
        cleanup_old_clips_async,
        emergency_cleanup,
    )

    engine = await _setup_db()
    try:
        tenant, _, camera = await _seed_base(engine)
        config = SentinelConfig()
        clips_root = tmp_path / "clips"
        config.storage.clips_dir = str(clips_root)
        config.storage.faces_dir = str(tmp_path / "faces")

        day = (datetime.now(timezone.utc) - timedelta(days=60)).strftime("%Y-%m-%d")
        day_dir = clips_root / str(tenant.id) / str(camera.id) / day
        day_dir.mkdir(parents=True)
        old_ok = day_dir / "old_ok.mp4"
        old_locked = day_dir / "old_locked.mp4"
        old_ts = time.time() - (60 * 86400)
        for p in (old_ok, old_locked):
            p.write_bytes(b"expired-clip-bytes")
            os.utime(p, (old_ts, old_ts))

        orig_unlink = Path.unlink
        block_locked = True

        def flaky_unlink(self: Path, *args, **kwargs):
            if block_locked and self.resolve() == old_locked.resolve():
                raise PermissionError("EACCES retention lock")
            return orig_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", flaky_unlink)

        # Scheduled maintenance retention routes through cleanup_outbox, deletes old_ok,
        # records old_locked as a retryable failed outbox item, and logs failure in Merkle audit.
        deleted = await enforce_tenant_retention(engine, config)
        assert deleted == 1
        assert not old_ok.exists()
        assert old_locked.exists()

        async for session in get_session(engine):
            rows = (
                await session.execute(
                    select(CleanupOutboxItem)
                    .where(
                        CleanupOutboxItem.tenant_id == tenant.id,
                        CleanupOutboxItem.media_kind == "clip",
                    )
                    .order_by(CleanupOutboxItem.id.asc())
                )
            ).scalars().all()
            assert len(rows) == 2
            by_name = {Path(r.target_ref).name: r for r in rows}
            assert by_name["old_ok.mp4"].status == STATUS_COMPLETED
            assert by_name["old_locked.mp4"].status == STATUS_FAILED
            assert "PermissionError" in (by_name["old_locked.mp4"].last_error or "")
            assert by_name["old_locked.mp4"].next_attempt_at is not None

            merkle_row = (
                await session.execute(
                    select(MerkleAuditBlock).where(
                        MerkleAuditBlock.tenant_id == tenant.id,
                        MerkleAuditBlock.action == "retention.run",
                    )
                )
            ).scalars().first()
            assert merkle_row is not None
            assert merkle_row.payload_json["files_deleted"] == 1
            assert merkle_row.payload_json["files_enqueued"] == 2
            assert merkle_row.payload_json["failed_count"] == 1
            assert any(
                "old_locked.mp4" in entry["path"]
                for entry in merkle_row.payload_json["failed_files"]
            )

        # Once permission error clears, outbox retry deletes old_locked cleanly.
        block_locked = False
        async for session in get_session(engine):
            retried = await process_cleanup_outbox(
                session,
                config=config,
                now=datetime.now(timezone.utc) + timedelta(minutes=2),
            )
            await session.commit()
            assert retried == {"processed": 1, "completed": 1, "failed": 0, "dead_letter": 0}
        assert not old_locked.exists()

        # Direct call to cleanup_old_clips_async with session_factory also surfaces failures.
        old_locked2 = day_dir / "old_locked2.mp4"
        day_dir.mkdir(parents=True, exist_ok=True)
        old_locked2.write_bytes(b"expired-clip-2")
        os.utime(old_locked2, (old_ts, old_ts))
        monkeypatch.setattr(
            Path,
            "unlink",
            lambda self, *a, **kw: (
                (_ for _ in ()).throw(PermissionError("EACCES second"))
                if self.resolve() == old_locked2.resolve()
                else orig_unlink(self, *a, **kw)
            ),
        )
        res = await cleanup_old_clips_async(
            str(clips_root / str(tenant.id)),
            retention_days=30,
            session_factory=lambda: get_session(engine),
            tenant_id=tenant.id,
            clips_root=str(clips_root),
            config=config,
        )
        assert res["used_outbox"] is True
        assert res["enqueued"] == 1
        assert res["deleted"] == 0
        assert res["failed_count"] == 1
        assert res["failed_files"][0]["path"] == str(old_locked2.resolve())
        assert "PermissionError" in res["failed_files"][0]["error"]

        # Direct fallback without DB session still reports failed_files / failed_count (never drops OSError).
        direct_res = cleanup_old_clips(
            str(clips_root / str(tenant.id)),
            retention_days=30,
            return_details=True,
        )
        assert isinstance(direct_res, dict)
        assert direct_res["used_outbox"] is False
        assert direct_res["deleted"] == 0
        assert direct_res["failed_count"] == 1
        assert direct_res["failed_files"][0]["path"] == str(old_locked2)

        # Emergency cleanup without DB fallback also returns failed_files / failed_count.
        from types import SimpleNamespace

        import psutil

        monkeypatch.setattr(psutil, "disk_usage", lambda _p: SimpleNamespace(percent=95.0))
        emerg_res = emergency_cleanup(str(clips_root / str(tenant.id)), target_free_percent=20.0)
        assert emerg_res["used_outbox"] is False
        assert emerg_res["deleted"] == 0
        assert emerg_res["failed_count"] == 1
        assert "PermissionError" in emerg_res["failed_files"][0]["error"]
    finally:
        await engine.dispose()
