"""Regression test for async MissingGreenlet in persist_clip when Merkle sealing rolls back."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.config import SentinelConfig
from sentinel.migrations.runner import run_migrations
from sentinel.models.alert import Alert
from sentinel.models.base import Base, get_engine
from sentinel.models.camera import Camera
from sentinel.models.pattern import PatternEvent
from sentinel.models.tenant import Tenant
from sentinel.patterns import messages
from sentinel.patterns.persist import PatternEventPersister


@pytest.mark.asyncio
async def test_persist_clip_survives_merkle_rollback_without_missing_greenlet(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_MASTER_KEY", "22" * 32)
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(tmp_path / "clips"))
    db_path = tmp_path / "seal_rollback.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await run_migrations(engine)

    clip_file = tmp_path / "clips" / "1" / "1" / "clip.mp4"
    clip_file.parent.mkdir(parents=True, exist_ok=True)
    clip_file.write_bytes(b"mp4-demo-bytes")
    clip_sha = hashlib.sha256(clip_file.read_bytes()).hexdigest()

    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        t = Tenant(name="Acme", slug="acme-clip")
        s.add(t)
        await s.flush()
        cam = Camera(tenant_id=t.id, name="Front", source_type="rtsp", source_uri="rtsp://127.0.0.1/1")
        s.add(cam)
        await s.flush()
        al = Alert(
            source_event_id="ev-src-1",
            tenant_id=t.id,
            camera_id=cam.id,
            alert_type="weapon",
            severity="critical",
            confidence=0.9,
        )
        s.add(al)
        await s.flush()
        ev = PatternEvent(
            tenant_id=t.id,
            camera_id=cam.id,
            alert_id=al.id,
            source_msg_id="a" * 32,
            pattern="weapon_near_hand",
            stage="critical",
            severity="critical",
            score=0.95,
            threshold=0.7,
            calibrated=True,
            shadow=False,
            delayed=False,
            signals_json="[]",
            features_json="{}",
            group_size=1,
            effective_fps=10.0,
            model="test",
            scorer_version="1",
            sop_version="1",
            capture_ts=1700000000.0,
        )
        s.add(ev)
        await s.commit()
        cam_id, ev_id, al_id = cam.id, ev.id, al.id

    # Force a Merkle append_block rollback (simulating concurrent worker sequence collision)
    from sentinel.security import merkle_audit

    calls = [0]
    orig = merkle_audit.global_merkle_engine.append_block

    async def collide_once(db, *args, **kwargs):
        calls[0] += 1
        if calls[0] == 1:
            await db.rollback()
            raise IntegrityError("stmt", {}, Exception("UNIQUE constraint"))
        return await orig(db, *args, **kwargs)

    monkeypatch.setattr(merkle_audit.global_merkle_engine, "append_block", collide_once)

    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    persister = PatternEventPersister(cfg)
    payload = messages.PatternClipPayload(
        msg_id="b" * 32,
        event_msg_id="a" * 32,
        camera_id=cam_id,
        path=str(clip_file),
        sha256=clip_sha,
        duration_s=3.0,
    )
    env = SimpleNamespace(
        type=messages.TYPE_CLIP,
        msg_id="b" * 32,
        camera_id=cam_id,
        ts=1700000001.0,
        payload=payload.model_dump(),
    )
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        res = await persister.persist_clip(s, env)

    await engine.dispose()
    assert res.status == "persisted"
    assert res.event_id == ev_id
    assert res.alert_id == al_id
