"""Fail-closed stream ticket revalidation tests for MJPEG and WebSocket live streams (Rank 15 / F-02).

Covers:
1. Direct ``revalidate_stream_ticket`` fail-closed guarantees:
   - ``db_bind_or_session is None`` -> ``ok=False``, ``CLOSE_UNAVAILABLE (4503)``
   - DB ``OperationalError`` / ``RuntimeError`` -> ``ok=False``, ``CLOSE_UNAVAILABLE (4503)``
   - All revocation and tampering conditions: expired ``AuthSession``, revoked
     ``AuthSession``, cross-user forged ``sid``, deactivated user,
     ``password_change_required``, user tenant mismatch, role demotion,
     ``token_version`` bump, soft-deleted camera, cross-tenant camera ID,
     expired ``ticket.exp`` / ``session_exp``, malformed claims.
2. MJPEG streams (``_mjpeg_generator`` AND real ASGI ``GET /api/stream/{id}``
   and ``GET /api/stream/{id}/preview/stream``):
   - ``db_bind=None`` fails closed with zero frames yielded
   - Mid-stream DB ``OperationalError`` & ``RuntimeError`` terminate immediately
     with zero frames yielded after DB failure
   - Every revocation/tampering condition terminates mid-stream
   - Transient Redis drop/disconnect recovers cleanly when authorized and
     terminates cleanly without leaking connections when revoked/unavailable.
3. WebSocket live streams (``/ws/live/{id}``):
   - Connect-time & mid-stream DB ``OperationalError`` & ``RuntimeError`` close
     explicitly with ``CLOSE_UNAVAILABLE (4503)`` (never unhandled 1011)
   - Every revocation/tampering condition closes with the expected close code
     (4401 / 4403 / 4404)
   - Transient Redis drop broadcasts ``relay: down``, still terminates on
     revocation/DB outage while Redis is down with zero leaked hub viewers, and
     recovers cleanly (``relay: up``) when authorized.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest
import redis as redis_lib
from sqlalchemy import update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel.api import live as live_api
from sentinel.api import stream as stream_api
from sentinel.api.stream_auth import (
    CLOSE_FORBIDDEN,
    CLOSE_NOT_FOUND,
    CLOSE_REVOKED,
    CLOSE_UNAVAILABLE,
    StreamRevalidationResult,
    revalidate_stream_ticket,
)
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import Base
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.services import live_relay, session_revocation
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import (
    legacy_frame_key,
    live_meta_channel,
    live_video_channel,
)

ORIGIN = {"origin": "http://testserver"}
PASSWORD = "Password123!"


async def _seed_db(engine) -> dict[str, int]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        t_a = Tenant(name="Tenant A", slug="tenant-a")
        t_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add_all([t_a, t_b])
        await session.flush()

        pw = hash_password(PASSWORD)
        owner_a = User(
            tenant_id=t_a.id,
            email="owner@a.test",
            password_hash=pw,
            role="owner",
            token_version=1,
        )
        admin_a = User(
            tenant_id=t_a.id,
            email="admin@a.test",
            password_hash=pw,
            role="admin",
            token_version=1,
        )
        viewer_a = User(
            tenant_id=t_a.id,
            email="viewer@a.test",
            password_hash=pw,
            role="viewer",
            token_version=1,
        )
        owner_b = User(
            tenant_id=t_b.id,
            email="owner@b.test",
            password_hash=pw,
            role="owner",
            token_version=1,
        )
        cam_a = Camera(
            tenant_id=t_a.id,
            name="Cam A",
            source_type="usb",
            source_uri="/dev/video0",
        )
        cam_b = Camera(
            tenant_id=t_b.id,
            name="Cam B",
            source_type="usb",
            source_uri="/dev/video1",
        )
        session.add_all([owner_a, admin_a, viewer_a, owner_b, cam_a, cam_b])
        await session.flush()

        now_utc = datetime.now(timezone.utc)
        sess_owner_a = AuthSession(
            user_id=owner_a.id,
            refresh_token_hash="a" * 64,
            expires_at=now_utc + timedelta(hours=1),
        )
        sess_viewer_a = AuthSession(
            user_id=viewer_a.id,
            refresh_token_hash="b" * 64,
            expires_at=now_utc + timedelta(hours=1),
        )
        sess_owner_b = AuthSession(
            user_id=owner_b.id,
            refresh_token_hash="c" * 64,
            expires_at=now_utc + timedelta(hours=1),
        )
        session.add_all([sess_owner_a, sess_viewer_a, sess_owner_b])
        await session.commit()
        return {
            "t_a": t_a.id,
            "t_b": t_b.id,
            "owner_a": owner_a.id,
            "admin_a": admin_a.id,
            "viewer_a": viewer_a.id,
            "owner_b": owner_b.id,
            "cam_a": cam_a.id,
            "cam_b": cam_b.id,
            "sess_owner_a": sess_owner_a.id,
            "sess_viewer_a": sess_viewer_a.id,
            "sess_owner_b": sess_owner_b.id,
        }


@pytest.fixture
async def async_env(tmp_path, monkeypatch):
    """Async SQLite + fakeredis + ASGI app fixture for direct & MJPEG tests."""
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'reval_async.db'}"
    monkeypatch.setenv("SENTINEL_DATABASE__URL", db_url)
    engine = create_async_engine(db_url, poolclass=NullPool)
    ids = await _seed_db(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_db

    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream_api,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    monkeypatch.setattr(session_revocation, "_publish_remote", lambda _ids: None)
    stream_api.local_tickets.clear()

    try:
        yield {
            "app": app,
            "engine": engine,
            "factory": factory,
            "main_server": main_server,
            "transient_server": transient_server,
            "ids": ids,
        }
    finally:
        app.dependency_overrides.clear()
        stream_api.local_tickets.clear()
        await engine.dispose()


@dataclass
class WsEnv:
    client: TestClient
    engine: Any
    factory: async_sessionmaker
    main_server: fakeredis.FakeServer
    transient_server: fakeredis.FakeServer
    config: Any
    ids: dict[str, int]

    def run(self, coro):
        return asyncio.run(coro)

    def put_live_ticket(self, payload: dict[str, Any]) -> str:
        token = f"t{int(time.time() * 1e6)}" + ("x" * 30)
        fakeredis.FakeRedis(server=self.main_server).set(
            f"{stream_api.TICKET_PREFIX}{token}",
            json.dumps(payload),
            ex=60,
        )
        return token

    def valid_payload(self, **overrides: Any) -> dict[str, Any]:
        base: dict[str, Any] = {
            "user_id": self.ids["owner_a"],
            "tenant_id": self.ids["t_a"],
            "camera_id": self.ids["cam_a"],
            "purpose": "live",
            "role": "owner",
            "token_version": 1,
            "sid": self.ids["sess_owner_a"],
            "exp": time.time() + 3600,
            "issued_at": time.time(),
        }
        base.update(overrides)
        return base

    def connect(self, ticket: str, camera_id: int | None = None):
        cam = self.ids["cam_a"] if camera_id is None else camera_id
        return self.client.websocket_connect(
            f"/ws/live/{cam}?ticket={ticket}", headers=ORIGIN
        )

    def wait_subscribed(self, camera_id: int, timeout: float = 3.0) -> None:
        sync = fakeredis.FakeRedis(server=self.transient_server)
        channel = live_meta_channel(camera_id)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if sync.pubsub_numsub(channel)[0][1]:
                return
            time.sleep(0.01)
        raise AssertionError(f"relay never subscribed to {channel}")


@pytest.fixture
def ws_env(tmp_path, monkeypatch):
    """Sync TestClient + SQLite + fakeredis fixture for WebSocket /ws/live tests."""
    from sentinel.api.deps import get_db_session
    from sentinel.config import load_config
    from sentinel.main import app
    from sentinel.services.live_identity import reset_identity_engine, set_identity_engine

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'reval_ws.db'}"
    monkeypatch.setenv("SENTINEL_DATABASE__URL", db_url)
    engine = create_async_engine(db_url, poolclass=NullPool)
    ids = asyncio.run(_seed_db(engine))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_db
    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(live_api, "_main_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream_api,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    live_relay.reset_hub(
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
        lambda: fakeredis.aioredis.FakeRedis(server=main_server),
    )
    monkeypatch.setattr(session_revocation, "_publish_remote", lambda _ids: None)
    stream_api.local_tickets.clear()
    set_identity_engine(engine)
    config = load_config()
    config.streaming.live_revalidate_seconds = 0.2  # fast deterministic recheck
    monkeypatch.setattr(live_api, "load_config", lambda: config)

    try:
        with TestClient(app) as client:
            yield WsEnv(
                client=client,
                engine=engine,
                factory=factory,
                main_server=main_server,
                transient_server=transient_server,
                config=config,
                ids=ids,
            )
    finally:
        reset_identity_engine()
        app.dependency_overrides.clear()
        live_relay.reset_hub()
        asyncio.run(engine.dispose())


def _wait_ws_close(ws, limit: int = 80) -> tuple[int, str]:
    """Read messages until the server closes the WebSocket; return ``(code, reason)``."""
    try:
        for _ in range(limit):
            msg = ws.receive()
            if msg.get("type") == "websocket.close":
                return int(msg.get("code", 1000)), str(msg.get("reason") or "")
    except WebSocketDisconnect as exc:
        return int(exc.code), str(getattr(exc, "reason", "") or "")
    raise AssertionError("WebSocket was not closed within message limit")


def _receive_ws_until(ws, predicate, limit: int = 40) -> dict[str, Any]:
    for _ in range(limit):
        msg = ws.receive()
        if msg.get("type") == "websocket.close":
            raise WebSocketDisconnect(int(msg.get("code", 1000)), msg.get("reason") or "")
        text = msg.get("text")
        if text is not None:
            data = json.loads(text)
            if predicate(data):
                return data
    raise AssertionError("Expected WebSocket JSON message not received")


def _valid_ticket(ids: dict[str, int], **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "user_id": ids["owner_a"],
        "tenant_id": ids["t_a"],
        "camera_id": ids["cam_a"],
        "purpose": "stream",
        "role": "owner",
        "token_version": 1,
        "sid": ids["sess_owner_a"],
        "exp": time.time() + 3600,
    }
    payload.update(overrides)
    return payload


# =========================================================================
# 1. Direct revalidate_stream_ticket & db_bind=None fail-closed guarantees
# =========================================================================


@pytest.mark.asyncio
async def test_db_bind_none_always_fails_closed(async_env):
    """F-02: db_bind=None MUST fail closed across shared helper, MJPEG, and WS."""
    ids = async_env["ids"]
    payload = _valid_ticket(ids)

    res = await revalidate_stream_ticket(None, ids["cam_a"], payload)
    assert res == StreamRevalidationResult(
        ok=False,
        close_code=CLOSE_UNAVAILABLE,
        reason="Authorization database unavailable",
    )

    assert await stream_api._stream_still_authorized(None, ids["cam_a"], payload) is False

    # _mjpeg_generator with db_bind=None must yield ZERO frames even when Redis has a frame.
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8should-not-stream", ex=30)
    gen = stream_api._mjpeg_generator(ids["cam_a"], ticket_payload=payload, db_bind=None)
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    await gen.aclose()

    # validate_live_session with session=None must fail closed with CLOSE_UNAVAILABLE.
    identity, code, reason = await live_api.validate_live_session(None, payload, ids["cam_a"])
    assert identity is None
    assert code == CLOSE_UNAVAILABLE
    assert "unavailable" in reason.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("SELECT 1", {}, Exception("database connection lost")),
        RuntimeError("connection pool exhausted"),
    ],
)
async def test_revalidate_stream_ticket_fails_closed_on_db_exceptions(async_env, monkeypatch, exc):
    """Any DB OperationalError or RuntimeError returns ok=False + CLOSE_UNAVAILABLE."""
    ids = async_env["ids"]
    payload = _valid_ticket(ids)

    async def boom(*_a, **_k):
        raise exc

    monkeypatch.setattr(AsyncSession, "execute", boom)

    # Via engine bind (MJPEG path)
    res_engine = await revalidate_stream_ticket(async_env["engine"], ids["cam_a"], payload)
    assert res_engine.ok is False
    assert res_engine.close_code == CLOSE_UNAVAILABLE
    assert "unavailable" in res_engine.reason.lower()

    # Via open AsyncSession (WebSocket path), even if rollback also raises!
    async with async_env["factory"]() as session:
        monkeypatch.setattr(session, "rollback", boom)
        res_sess = await revalidate_stream_ticket(session, ids["cam_a"], payload)
    assert res_sess.ok is False
    assert res_sess.close_code == CLOSE_UNAVAILABLE
    assert "unavailable" in res_sess.reason.lower()


@pytest.mark.asyncio
async def test_revalidate_stream_ticket_enforces_every_security_invariant(async_env):
    """Verify every single revocation, expiry, and tampering invariant directly."""
    engine = async_env["engine"]
    factory = async_env["factory"]
    ids = async_env["ids"]
    now = time.time()

    # Baseline valid ticket passes.
    ok_res = await revalidate_stream_ticket(engine, ids["cam_a"], _valid_ticket(ids), now_ts=now)
    assert ok_res.ok is True
    assert ok_res.close_code is None
    assert ok_res.user_id == ids["owner_a"]
    assert ok_res.tenant_id == ids["t_a"]
    assert ok_res.role == "owner"

    # Malformed / missing claims fail closed.
    for bad_payload in [
        None,
        {},
        _valid_ticket(ids, user_id=None),
        _valid_ticket(ids, user_id=True),
        _valid_ticket(ids, tenant_id=None),
        _valid_ticket(ids, tenant_id=False),
        _valid_ticket(ids, token_version=None),
        _valid_ticket(ids, exp="not-a-number"),
        _valid_ticket(ids, exp=float("nan")),
        _valid_ticket(ids, sid="abc"),
    ]:
        bad_res = await revalidate_stream_ticket(engine, ids["cam_a"], bad_payload, now_ts=now)
        assert bad_res.ok is False
        assert bad_res.close_code == CLOSE_REVOKED

    # Ticket camera_id mismatch -> CLOSE_FORBIDDEN.
    cam_mismatch = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, camera_id=ids["cam_b"]), now_ts=now
    )
    assert cam_mismatch.ok is False and cam_mismatch.close_code == CLOSE_FORBIDDEN

    # Ticket exp expired (strictly > now required).
    exp_eq = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, exp=now), now_ts=now
    )
    assert exp_eq.ok is False and exp_eq.close_code == CLOSE_REVOKED
    sess_exp = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, session_exp=now - 1), now_ts=now
    )
    assert sess_exp.ok is False and sess_exp.close_code == CLOSE_REVOKED

    # Forged sid belonging to another user (viewer_a's session on owner_a's ticket).
    forged_sid = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, sid=ids["sess_viewer_a"]), now_ts=now
    )
    assert forged_sid.ok is False and forged_sid.close_code == CLOSE_REVOKED

    # Cross-tenant user_id vs ticket tenant_id -> CLOSE_FORBIDDEN.
    user_tenant_mismatch = await revalidate_stream_ticket(
        engine,
        ids["cam_a"],
        _valid_ticket(ids, user_id=ids["owner_b"], tenant_id=ids["t_a"], sid=None),
        now_ts=now,
    )
    assert user_tenant_mismatch.ok is False
    assert user_tenant_mismatch.close_code == CLOSE_FORBIDDEN

    # Cross-tenant camera_id (tenant B user requesting tenant A camera) -> CLOSE_NOT_FOUND.
    cam_tenant_mismatch = await revalidate_stream_ticket(
        engine,
        ids["cam_a"],
        _valid_ticket(
            ids,
            user_id=ids["owner_b"],
            tenant_id=ids["t_b"],
            camera_id=ids["cam_a"],
            sid=ids["sess_owner_b"],
        ),
        now_ts=now,
    )
    assert cam_tenant_mismatch.ok is False
    assert cam_tenant_mismatch.close_code == CLOSE_NOT_FOUND

    # AuthSession.expires_at elapsed -> CLOSE_REVOKED.
    future_ts = now + 7200
    expired_sess = await revalidate_stream_ticket(
        engine,
        ids["cam_a"],
        _valid_ticket(ids, exp=future_ts + 600),
        now_ts=future_ts,
    )
    assert expired_sess.ok is False and expired_sess.close_code == CLOSE_REVOKED

    # AuthSession.revoked_at set -> CLOSE_REVOKED.
    async with factory() as db:
        await db.execute(
            update(AuthSession)
            .where(AuthSession.id == ids["sess_owner_a"])
            .values(revoked_at=datetime.now(timezone.utc))
        )
        await db.commit()
    revoked_sess = await revalidate_stream_ticket(engine, ids["cam_a"], _valid_ticket(ids), now_ts=now)
    assert revoked_sess.ok is False and revoked_sess.close_code == CLOSE_REVOKED

    # Role mismatch -> CLOSE_REVOKED (still reports updated role).
    role_res = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, role="viewer", sid=None), now_ts=now
    )
    assert role_res.ok is False and role_res.close_code == CLOSE_REVOKED
    assert role_res.role == "owner"

    # password_change_required=True -> CLOSE_REVOKED.
    async with factory() as db:
        await db.execute(
            update(User)
            .where(User.id == ids["owner_a"])
            .values(password_change_required=True)
        )
        await db.commit()
    pw_res = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, sid=None), now_ts=now
    )
    assert pw_res.ok is False and pw_res.close_code == CLOSE_REVOKED

    # Reset password_change_required, then soft-delete camera -> CLOSE_NOT_FOUND.
    async with factory() as db:
        await db.execute(
            update(User)
            .where(User.id == ids["owner_a"])
            .values(password_change_required=False)
        )
        await db.execute(
            update(Camera)
            .where(Camera.id == ids["cam_a"])
            .values(deleted_at=datetime.now(timezone.utc))
        )
        await db.commit()
    del_cam = await revalidate_stream_ticket(
        engine, ids["cam_a"], _valid_ticket(ids, sid=None), now_ts=now
    )
    assert del_cam.ok is False and del_cam.close_code == CLOSE_NOT_FOUND


# =========================================================================
# 2. MJPEG mid-stream DB outage, ASGI endpoints & revocation matrix
# =========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("SELECT 1", {}, Exception("db outage")),
        RuntimeError("unexpected db driver crash"),
    ],
)
async def test_mjpeg_generator_closes_immediately_on_midstream_db_outage(
    async_env, monkeypatch, exc
):
    """Mid-stream DB OperationalError/RuntimeError yields ZERO frames after DB failure."""
    ids = async_env["ids"]
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8frame-before-outage", ex=30)

    payload = _valid_ticket(ids)
    gen = stream_api._mjpeg_generator(
        ids["cam_a"],
        ticket_payload=payload,
        db_bind=async_env["engine"],
        recheck_interval_s=0.1,
    )
    first = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    assert b"\xff\xd8frame-before-outage" in first

    # Trigger DB outage and publish a new frame that MUST NOT be yielded.
    orig_execute = AsyncSession.execute

    async def failing_execute(self, *args, **kwargs):
        raise exc

    monkeypatch.setattr(AsyncSession, "execute", failing_execute)
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8frame-after-outage", ex=30)
    # Wait past recheck_interval_s so the next generator iteration revalidates first.
    await asyncio.sleep(0.15)

    try:
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    finally:
        monkeypatch.setattr(AsyncSession, "execute", orig_execute)
        await gen.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint_suffix", ["", "/preview/stream"])
async def test_asgi_mjpeg_endpoints_close_immediately_on_midstream_db_outage(
    async_env, monkeypatch, endpoint_suffix
):
    """Real ASGI GET /api/stream/{id} and /preview/stream fail closed on mid-stream DB outage."""
    ids = async_env["ids"]
    purpose = "preview" if endpoint_suffix else "stream"
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8asgi-frame-1", ex=30)

    monkeypatch.setattr(stream_api, "_MJPEG_RECHECK_INTERVAL_S", 0.1)

    ticket = stream_api.issue_ticket(_valid_ticket(ids, purpose=purpose))
    path = f"/api/stream/{ids['cam_a']}{endpoint_suffix}"
    status_future: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    first_chunk_event = asyncio.Event()
    received_chunks: list[bytes] = []
    stream_done = asyncio.Event()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": f"ticket={ticket}".encode(),
        "headers": [(b"host", b"test")],
        "client": ("127.0.0.1", 51000),
        "server": ("test", 80),
    }

    async def _receive():
        await stream_done.wait()
        return {"type": "http.disconnect"}

    async def _send(message: dict[str, Any]):
        if message["type"] == "http.response.start" and not status_future.done():
            status_future.set_result(int(message["status"]))
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                received_chunks.append(body)
                first_chunk_event.set()
            if not message.get("more_body", False):
                stream_done.set()

    orig_execute = AsyncSession.execute

    async def db_outage(self, *args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("db down mid-stream"))

    asgi_task = asyncio.create_task(async_env["app"](scope, _receive, _send))
    try:
        status_code = await asyncio.wait_for(status_future, timeout=2.0)
        assert status_code == 200
        await asyncio.wait_for(first_chunk_event.wait(), timeout=2.0)
        assert any(b"\xff\xd8asgi-frame-1" in c for c in received_chunks)

        # Induce mid-stream DB outage; stream must terminate quickly with no post-outage frames.
        monkeypatch.setattr(AsyncSession, "execute", db_outage)
        await asyncio.sleep(0.15)
        transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8forbidden-post-outage", ex=30)

        await asyncio.wait_for(asgi_task, timeout=2.0)
        assert not any(b"\xff\xd8forbidden-post-outage" in c for c in received_chunks)
    finally:
        monkeypatch.setattr(AsyncSession, "execute", orig_execute)
        if not asgi_task.done():
            stream_done.set()
            asgi_task.cancel()
            try:
                await asgi_task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    [
        "session_expired",
        "session_revoked",
        "user_inactive",
        "password_change_required",
        "user_tenant_changed",
        "role_demoted",
        "token_version_bumped",
        "camera_soft_deleted",
        "camera_tenant_changed",
        "ticket_exp_elapsed",
    ],
)
async def test_mjpeg_stream_terminates_on_every_midstream_revocation_condition(
    async_env, mutation
):
    """Every revocation/expiry/cross-tenant mutation mid-stream terminates MJPEG cleanly."""
    ids = async_env["ids"]
    factory = async_env["factory"]
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8initial-frame", ex=30)

    payload = _valid_ticket(ids)
    if mutation == "ticket_exp_elapsed":
        payload["exp"] = time.time() + 0.15

    gen = stream_api._mjpeg_generator(
        ids["cam_a"],
        ticket_payload=payload,
        db_bind=async_env["engine"],
        recheck_interval_s=0.1,
    )
    first = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    assert b"\xff\xd8initial-frame" in first

    now_utc = datetime.now(timezone.utc)
    if mutation == "session_expired":
        async with factory() as db:
            await db.execute(
                update(AuthSession)
                .where(AuthSession.id == ids["sess_owner_a"])
                .values(expires_at=now_utc - timedelta(seconds=5))
            )
            await db.commit()
    elif mutation == "session_revoked":
        async with factory() as db:
            await db.execute(
                update(AuthSession)
                .where(AuthSession.id == ids["sess_owner_a"])
                .values(revoked_at=now_utc)
            )
            await db.commit()
    elif mutation == "user_inactive":
        async with factory() as db:
            await db.execute(
                update(User).where(User.id == ids["owner_a"]).values(is_active=False)
            )
            await db.commit()
    elif mutation == "password_change_required":
        async with factory() as db:
            await db.execute(
                update(User)
                .where(User.id == ids["owner_a"])
                .values(password_change_required=True)
            )
            await db.commit()
    elif mutation == "user_tenant_changed":
        async with factory() as db:
            await db.execute(
                update(User).where(User.id == ids["owner_a"]).values(tenant_id=ids["t_b"])
            )
            await db.commit()
    elif mutation == "role_demoted":
        async with factory() as db:
            await db.execute(
                update(User).where(User.id == ids["owner_a"]).values(role="viewer")
            )
            await db.commit()
    elif mutation == "token_version_bumped":
        async with factory() as db:
            await db.execute(
                update(User).where(User.id == ids["owner_a"]).values(token_version=2)
            )
            await db.commit()
    elif mutation == "camera_soft_deleted":
        async with factory() as db:
            await db.execute(
                update(Camera).where(Camera.id == ids["cam_a"]).values(deleted_at=now_utc)
            )
            await db.commit()
    elif mutation == "camera_tenant_changed":
        async with factory() as db:
            await db.execute(
                update(Camera).where(Camera.id == ids["cam_a"]).values(tenant_id=ids["t_b"])
            )
            await db.commit()
    elif mutation == "ticket_exp_elapsed":
        await asyncio.sleep(0.2)

    await asyncio.sleep(0.15)
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8must-not-deliver", ex=30)

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    await gen.aclose()


@pytest.mark.asyncio
async def test_mjpeg_rejects_forged_sid_and_cross_tenant_camera_at_start(async_env):
    """Forged sid belonging to another user and cross-tenant camera yield zero MJPEG frames."""
    ids = async_env["ids"]
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8secret-frame", ex=30)

    for payload in [
        _valid_ticket(ids, sid=ids["sess_viewer_a"]),
        _valid_ticket(
            ids,
            user_id=ids["owner_b"],
            tenant_id=ids["t_b"],
            camera_id=ids["cam_a"],
            sid=ids["sess_owner_b"],
        ),
    ]:
        gen = stream_api._mjpeg_generator(
            ids["cam_a"],
            ticket_payload=payload,
            db_bind=async_env["engine"],
        )
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        await gen.aclose()


@pytest.mark.asyncio
async def test_mjpeg_handles_redis_transient_drop_and_revocation_without_leak(
    async_env, monkeypatch
):
    """MJPEG survives brief Redis drop when authorized and terminates cleanly when revoked during drop."""
    ids = async_env["ids"]
    factory = async_env["factory"]
    redis_down = False
    closed_clients = 0

    class _FlakyTransientClient:
        def __init__(self) -> None:
            self._inner = fakeredis.aioredis.FakeRedis(server=async_env["transient_server"])

        async def set(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis dropped")
            return await self._inner.set(*args, **kwargs)

        async def get(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis dropped")
            return await self._inner.get(*args, **kwargs)

        async def aclose(self):
            nonlocal closed_clients
            closed_clients += 1
            await self._inner.aclose()

    monkeypatch.setattr(stream_api, "get_transient_redis_async", lambda **_k: _FlakyTransientClient())
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8before-drop", ex=30)

    hub = session_revocation.SessionRevocationHub(redis_client_factory=lambda: None)
    gen = stream_api._mjpeg_generator(
        ids["cam_a"],
        ticket_payload=_valid_ticket(ids),
        db_bind=async_env["engine"],
        recheck_interval_s=0.1,
        revocation_hub=hub,
    )
    chunk1 = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    assert b"\xff\xd8before-drop" in chunk1
    assert hub.subscriber_count == 1

    # 1. Brief transient Redis outage then recovery while still authorized.
    redis_down = True
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8after-recovery", ex=30)

    async def _recover_redis():
        nonlocal redis_down
        await asyncio.sleep(0.15)
        redis_down = False

    rec_task = asyncio.create_task(_recover_redis())
    chunk2 = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    await rec_task
    assert b"\xff\xd8after-recovery" in chunk2

    # 2. Sustained Redis drop + revocation while Redis is down -> terminates immediately, no leaks!
    redis_down = True
    async with factory() as db:
        await db.execute(
            update(User).where(User.id == ids["owner_a"]).values(is_active=False)
        )
        await db.commit()
    hub.publish_revocations([ids["owner_a"]])

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), timeout=2.0)
    await gen.aclose()
    assert hub.subscriber_count == 0
    assert closed_clients == 1


# =========================================================================
# 3. WebSocket /ws/live mid-stream DB outage, revocation matrix & Redis drop
# =========================================================================


@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("SELECT 1", {}, Exception("postgres unreachable")),
        RuntimeError("unexpected sqlalchemy error"),
    ],
)
def test_ws_live_closes_with_4503_on_midstream_db_outage(ws_env: WsEnv, monkeypatch, exc):
    """Mid-stream DB OperationalError/RuntimeError closes WS with explicit 4503, not 1011."""
    ticket = ws_env.put_live_ticket(ws_env.valid_payload())
    orig_execute = AsyncSession.execute

    with ws_env.connect(ticket) as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello"

        async def boom(self, *args, **kwargs):
            raise exc

        monkeypatch.setattr(AsyncSession, "execute", boom)
        try:
            code, reason = _wait_ws_close(ws)
        finally:
            monkeypatch.setattr(AsyncSession, "execute", orig_execute)

        assert code == CLOSE_UNAVAILABLE
        assert "unavailable" in reason.lower()

    assert len(live_relay.hub.viewers) == 0


def test_ws_live_closes_with_4503_on_connect_time_db_outage(ws_env: WsEnv, monkeypatch):
    """Connect-time DB outage closes WS cleanly with 4503 instead of crashing with 1011."""
    ticket = ws_env.put_live_ticket(ws_env.valid_payload())
    orig_execute = AsyncSession.execute

    async def boom(self, *args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("db unreachable on connect"))

    monkeypatch.setattr(AsyncSession, "execute", boom)
    try:
        with ws_env.connect(ticket) as ws:
            code, reason = _wait_ws_close(ws)
    finally:
        monkeypatch.setattr(AsyncSession, "execute", orig_execute)

    assert code == CLOSE_UNAVAILABLE
    assert "unavailable" in reason.lower()


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("session_expired", CLOSE_REVOKED),
        ("session_revoked", CLOSE_REVOKED),
        ("user_inactive", CLOSE_REVOKED),
        ("password_change_required", CLOSE_REVOKED),
        ("user_tenant_changed", CLOSE_FORBIDDEN),
        ("role_demoted", CLOSE_REVOKED),
        ("token_version_bumped", CLOSE_REVOKED),
        ("camera_soft_deleted", CLOSE_NOT_FOUND),
        ("camera_tenant_changed", CLOSE_NOT_FOUND),
        ("ticket_exp_elapsed", CLOSE_REVOKED),
    ],
)
def test_ws_live_closes_on_every_midstream_revocation_condition(
    ws_env: WsEnv, mutation: str, expected_code: int
):
    """Every revocation/expiry/cross-tenant mutation mid-stream closes WS with exact code."""
    ids = ws_env.ids
    payload = ws_env.valid_payload()
    if mutation == "ticket_exp_elapsed":
        # Keep viewer.deadline well past recheck so revalidate_stream_ticket enforces ticket.exp
        payload["exp"] = time.time() + 0.35
        ws_env.config.streaming.live_revalidate_seconds = 0.15

    ticket = ws_env.put_live_ticket(payload)
    with ws_env.connect(ticket) as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello"

        now_utc = datetime.now(timezone.utc)

        async def mutate():
            async with ws_env.factory() as db:
                if mutation == "session_expired":
                    await db.execute(
                        update(AuthSession)
                        .where(AuthSession.id == ids["sess_owner_a"])
                        .values(expires_at=now_utc - timedelta(seconds=5))
                    )
                elif mutation == "session_revoked":
                    await db.execute(
                        update(AuthSession)
                        .where(AuthSession.id == ids["sess_owner_a"])
                        .values(revoked_at=now_utc)
                    )
                elif mutation == "user_inactive":
                    await db.execute(
                        update(User).where(User.id == ids["owner_a"]).values(is_active=False)
                    )
                elif mutation == "password_change_required":
                    await db.execute(
                        update(User)
                        .where(User.id == ids["owner_a"])
                        .values(password_change_required=True)
                    )
                elif mutation == "user_tenant_changed":
                    await db.execute(
                        update(User).where(User.id == ids["owner_a"]).values(tenant_id=ids["t_b"])
                    )
                elif mutation == "role_demoted":
                    await db.execute(
                        update(User).where(User.id == ids["owner_a"]).values(role="viewer")
                    )
                elif mutation == "token_version_bumped":
                    await db.execute(
                        update(User).where(User.id == ids["owner_a"]).values(token_version=2)
                    )
                elif mutation == "camera_soft_deleted":
                    await db.execute(
                        update(Camera)
                        .where(Camera.id == ids["cam_a"])
                        .values(deleted_at=now_utc)
                    )
                elif mutation == "camera_tenant_changed":
                    await db.execute(
                        update(Camera)
                        .where(Camera.id == ids["cam_a"])
                        .values(tenant_id=ids["t_b"])
                    )
                await db.commit()

        if mutation != "ticket_exp_elapsed":
            ws_env.run(mutate())
        else:
            # Ensure we test periodic revalidation catching ticket.exp, not deadline rollover (4000).
            # Push viewer.deadline forward so revalidation is what terminates the socket.
            for viewer in list(live_relay.hub.viewers):
                viewer.deadline = time.monotonic() + 3600.0

        code, _reason = _wait_ws_close(ws)
        assert code == expected_code

    assert len(live_relay.hub.viewers) == 0


def test_ws_live_rejects_forged_sid_and_cross_tenant_camera_at_connect(ws_env: WsEnv):
    """Forged sid belonging to another user -> 4401; cross-tenant camera -> 4404; cross-tenant user -> 4403."""
    ids = ws_env.ids

    forged_sid_ticket = ws_env.put_live_ticket(
        ws_env.valid_payload(sid=ids["sess_viewer_a"])
    )
    with ws_env.connect(forged_sid_ticket) as ws:
        code, _ = _wait_ws_close(ws)
        assert code == CLOSE_REVOKED

    cross_tenant_cam_ticket = ws_env.put_live_ticket(
        ws_env.valid_payload(
            user_id=ids["owner_b"],
            tenant_id=ids["t_b"],
            camera_id=ids["cam_a"],
            sid=ids["sess_owner_b"],
        )
    )
    with ws_env.connect(cross_tenant_cam_ticket) as ws:
        code, _ = _wait_ws_close(ws)
        assert code == CLOSE_NOT_FOUND

    cross_tenant_user_ticket = ws_env.put_live_ticket(
        ws_env.valid_payload(
            user_id=ids["owner_b"],
            tenant_id=ids["t_a"],
            camera_id=ids["cam_a"],
            sid=None,
        )
    )
    with ws_env.connect(cross_tenant_user_ticket) as ws:
        code, _ = _wait_ws_close(ws)
        assert code == CLOSE_FORBIDDEN


def test_ws_live_redis_transient_drop_terminates_cleanly_on_revocation(ws_env: WsEnv):
    """During a transient Redis outage, WS broadcasts relay=down and still closes cleanly on revocation."""
    ids = ws_env.ids
    redis_down = False

    class _FlakyPubSub:
        def __init__(self, inner) -> None:
            self._inner = inner

        async def subscribe(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.subscribe(*args, **kwargs)

        async def unsubscribe(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.unsubscribe(*args, **kwargs)

        async def get_message(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.get_message(*args, **kwargs)

        async def aclose(self):
            await self._inner.aclose()

    class _FlakyAsyncRedis:
        def __init__(self) -> None:
            self._inner = fakeredis.aioredis.FakeRedis(server=ws_env.transient_server)

        def pubsub(self, **kwargs):
            return _FlakyPubSub(self._inner.pubsub(**kwargs))

        async def set(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.set(*args, **kwargs)

        async def delete(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.delete(*args, **kwargs)

        async def aclose(self):
            await self._inner.aclose()

    live_relay.reset_hub(
        lambda **_k: _FlakyAsyncRedis(),
        lambda: fakeredis.aioredis.FakeRedis(server=ws_env.main_server),
    )

    ticket = ws_env.put_live_ticket(ws_env.valid_payload())
    with ws_env.connect(ticket) as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello"
        ws_env.wait_subscribed(ids["cam_a"])

        # Drop transient Redis -> relay emits {"t": "s", "relay": "down"}
        redis_down = True
        down_status = _receive_ws_until(ws, lambda d: d.get("t") == "s" and d.get("relay") == "down")
        assert down_status["relay"] == "down"

        # While Redis is down, revoke the user in DB -> supervisor MUST still close with 4401!
        async def revoke_user():
            async with ws_env.factory() as db:
                await db.execute(
                    update(User).where(User.id == ids["owner_a"]).values(is_active=False)
                )
                await db.commit()

        ws_env.run(revoke_user())
        code, _ = _wait_ws_close(ws)
        assert code == CLOSE_REVOKED

    # Zero leaked viewers or channels after disconnect during Redis outage.
    assert len(live_relay.hub.viewers) == 0
    assert len(live_relay.hub.channels) == 0


def test_ws_live_redis_transient_drop_recovers_when_authorized(ws_env: WsEnv):
    """When transient Redis drops briefly and recovers for an authorized user, WS resumes cleanly."""
    ids = ws_env.ids
    redis_down = False

    class _FlakyPubSub:
        def __init__(self, inner) -> None:
            self._inner = inner

        async def subscribe(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.subscribe(*args, **kwargs)

        async def unsubscribe(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.unsubscribe(*args, **kwargs)

        async def get_message(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.get_message(*args, **kwargs)

        async def aclose(self):
            await self._inner.aclose()

    class _FlakyAsyncRedis:
        def __init__(self) -> None:
            self._inner = fakeredis.aioredis.FakeRedis(server=ws_env.transient_server)

        def pubsub(self, **kwargs):
            return _FlakyPubSub(self._inner.pubsub(**kwargs))

        async def set(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.set(*args, **kwargs)

        async def delete(self, *args, **kwargs):
            if redis_down:
                raise redis_lib.ConnectionError("transient redis down")
            return await self._inner.delete(*args, **kwargs)

        async def aclose(self):
            await self._inner.aclose()

    live_relay.reset_hub(
        lambda **_k: _FlakyAsyncRedis(),
        lambda: fakeredis.aioredis.FakeRedis(server=ws_env.main_server),
    )

    ticket = ws_env.put_live_ticket(ws_env.valid_payload())
    with ws_env.connect(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        ws_env.wait_subscribed(ids["cam_a"])

        # Drop transient Redis -> relay=down
        redis_down = True
        assert (
            _receive_ws_until(ws, lambda d: d.get("t") == "s" and d.get("relay") == "down")["relay"]
            == "down"
        )

        # Restore transient Redis -> relay=up and packets resume
        redis_down = False
        assert (
            _receive_ws_until(ws, lambda d: d.get("t") == "s" and d.get("relay") == "up")["relay"]
            == "up"
        )
        sync = fakeredis.FakeRedis(server=ws_env.transient_server)
        sync.publish(
            live_meta_channel(ids["cam_a"]),
            json.dumps({"t": "p", "seq": 42, "ts": 2.0, "objs": []}),
        )
        pkt = _receive_ws_until(ws, lambda d: d.get("t") == "p")
        assert pkt["seq"] == 42

        # Confirm video channel also re-subscribed and delivers binary video frames.
        from sentinel.inference.live import pack_frame

        frame = pack_frame(42, 1797240000.5, b"\xff\xd8recovered-jpeg")
        sync.publish(live_video_channel(ids["cam_a"]), frame)
        got_frame = None
        for _ in range(20):
            msg = ws.receive()
            if msg.get("bytes"):
                got_frame = msg["bytes"]
                break
        assert got_frame == frame

    assert len(live_relay.hub.viewers) == 0
    assert len(live_relay.hub.channels) == 0
