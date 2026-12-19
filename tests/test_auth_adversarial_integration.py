"""Adversarial integration tests for Rank 1 — Authentication and session controls.

Exercises real FastAPI endpoints, SQLAlchemy async sessions, CSRF origin
middleware, JWT/AuthSession validation, WebSocket live relay, MJPEG streams,
bulk SQL tenant wipe, and cross-worker Redis pub/sub propagation with zero
mocked-away security checks.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel.config import SentinelConfig
from sentinel.footage.wipe import wipe_tenant_footage
from sentinel.models.audit import AuditLog
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import Base
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.services import session_revocation
from sentinel.services.session_revocation import (
    REVOCATION_CHANNEL,
    SessionRevocationHub,
)
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import legacy_frame_key

WS_ORIGIN = {"origin": "http://testserver"}
INITIAL_PASSWORD = "Initial-Password9!"
NEW_PASSWORD = "Rotated-Password8!"


@dataclass
class AdversarialEnv:
    client: TestClient
    engine: AsyncEngine
    factory: async_sessionmaker
    main_server: fakeredis.FakeServer
    transient_server: fakeredis.FakeServer
    tenant_a: int
    tenant_b: int
    cam_a: int
    cam_b: int
    owner_a: int
    admin_a: int
    viewer_a: int
    owner_b: int
    config: SentinelConfig

    def run(self, coro):
        return asyncio.run(coro)

    def login(self, email: str, password: str = INITIAL_PASSWORD) -> dict[str, Any]:
        res = self.client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
        )
        assert res.status_code == 200, res.text
        return res.json()

    def live_ticket_for_token(self, access_token: str, camera_id: int | None = None) -> str:
        res = self.client.post(
            "/api/stream/ticket",
            json={"camera_id": camera_id or self.cam_a, "purpose": "live"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert res.status_code == 200, res.text
        return res.json()["ticket"]

    def connect_ws(self, ticket: str, camera_id: int | None = None):
        return self.client.websocket_connect(
            f"/ws/live/{camera_id or self.cam_a}?ticket={ticket}",
            headers=WS_ORIGIN,
        )


async def _seed_db(engine: AsyncEngine) -> dict[str, int]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        tenant_a = Tenant(name="Tenant A", slug="tenant-a")
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add_all([tenant_a, tenant_b])
        await session.flush()

        pw = hash_password(INITIAL_PASSWORD)
        owner_a = User(
            tenant_id=tenant_a.id,
            email="owner@a.test",
            password_hash=pw,
            role="owner",
        )
        admin_a = User(
            tenant_id=tenant_a.id,
            email="admin@a.test",
            password_hash=pw,
            role="admin",
        )
        viewer_a = User(
            tenant_id=tenant_a.id,
            email="viewer@a.test",
            password_hash=pw,
            role="viewer",
        )
        owner_b = User(
            tenant_id=tenant_b.id,
            email="owner@b.test",
            password_hash=pw,
            role="owner",
        )
        cam_a = Camera(
            tenant_id=tenant_a.id,
            name="Cam A1",
            source_type="usb",
            source_uri="/dev/video0",
        )
        cam_b = Camera(
            tenant_id=tenant_b.id,
            name="Cam B1",
            source_type="usb",
            source_uri="/dev/video1",
        )
        session.add_all([owner_a, admin_a, viewer_a, owner_b, cam_a, cam_b])
        await session.commit()
        return {
            "tenant_a": tenant_a.id,
            "tenant_b": tenant_b.id,
            "cam_a": cam_a.id,
            "cam_b": cam_b.id,
            "owner_a": owner_a.id,
            "admin_a": admin_a.id,
            "viewer_a": viewer_a.id,
            "owner_b": owner_b.id,
        }


def _drain_until_close(ws, limit: int = 80) -> int:
    with pytest.raises(WebSocketDisconnect) as excinfo:
        for _ in range(limit):
            msg = ws.receive()
            if msg.get("type") == "websocket.close":
                raise WebSocketDisconnect(msg.get("code", 1000))
    return excinfo.value.code


@pytest.fixture
def ws_env(tmp_path, monkeypatch):
    from sentinel.api import live as live_api
    from sentinel.api import stream
    from sentinel.api.deps import get_db_session
    from sentinel.config import load_config
    from sentinel.main import app
    from sentinel.services import live_relay
    from sentinel.services.live_identity import reset_identity_engine, set_identity_engine

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'adv_ws.db'}"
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

    monkeypatch.setattr(stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(live_api, "_main_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )

    def _publish_to_fake_main(user_ids: set[int]) -> None:
        client = fakeredis.FakeRedis(server=main_server)
        try:
            client.publish(REVOCATION_CHANNEL, json.dumps(sorted(user_ids)))
        finally:
            client.close()

    monkeypatch.setattr(session_revocation, "_publish_remote", _publish_to_fake_main)
    session_revocation.install()
    live_relay.reset_hub(
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
        lambda: fakeredis.aioredis.FakeRedis(server=main_server),
    )
    stream.local_tickets.clear()
    set_identity_engine(engine)
    config = load_config()
    config.streaming.live_revalidate_seconds = 60
    monkeypatch.setattr(live_api, "load_config", lambda: config)

    try:
        with TestClient(app) as client:
            yield AdversarialEnv(
                client=client,
                engine=engine,
                factory=factory,
                main_server=main_server,
                transient_server=transient_server,
                config=config,
                **ids,
            )
    finally:
        reset_identity_engine()
        app.dependency_overrides.clear()
        live_relay.reset_hub()
        asyncio.run(engine.dispose())


@pytest.fixture
async def async_env(tmp_path, monkeypatch):
    from sentinel.api import stream
    from sentinel.api.deps import get_db_session
    from sentinel.config import load_config
    from sentinel.main import app

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'adv_async.db'}"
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

    monkeypatch.setattr(stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream,
        "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )

    def _publish_to_fake_main(user_ids: set[int]) -> None:
        client = fakeredis.FakeRedis(server=main_server)
        try:
            client.publish(REVOCATION_CHANNEL, json.dumps(sorted(user_ids)))
        finally:
            client.close()

    monkeypatch.setattr(session_revocation, "_publish_remote", _publish_to_fake_main)
    session_revocation.install()
    stream.local_tickets.clear()
    config = load_config()
    config.storage.clips_dir = str(tmp_path / "clips")
    config.storage.faces_dir = str(tmp_path / "faces")

    try:
        yield {
            "app": app,
            "engine": engine,
            "factory": factory,
            "main_server": main_server,
            "transient_server": transient_server,
            "config": config,
            **ids,
        }
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


# =========================================================================
# (a) Active WebSocket live stream immediate termination
# =========================================================================


def test_ws_terminates_immediately_on_logout_with_refresh_token(ws_env: AdversarialEnv):
    tokens = ws_env.login("viewer@a.test")
    ticket = ws_env.live_ticket_for_token(tokens["access_token"])
    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        started = time.monotonic()
        res = ws_env.client.post(
            "/api/auth/logout",
            json={"refresh_token": tokens["refresh_token"]},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert res.status_code == 204
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


def test_ws_terminates_immediately_on_logout_access_token_only(ws_env: AdversarialEnv):
    """POST /api/auth/logout with only Bearer access token (no body/refresh cookie) revokes sid & kills WS."""
    tokens = ws_env.login("viewer@a.test")
    ticket = ws_env.live_ticket_for_token(tokens["access_token"])
    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        started = time.monotonic()
        res = ws_env.client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert res.status_code == 204
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0

    # Refresh token from the same session must also be rejected now.
    refresh_res = ws_env.client.post(
        "/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]}
    )
    assert refresh_res.status_code == 401


def test_ws_terminates_immediately_on_password_change(ws_env: AdversarialEnv):
    tokens = ws_env.login("viewer@a.test")
    ticket = ws_env.live_ticket_for_token(tokens["access_token"])
    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        started = time.monotonic()
        res = ws_env.client.post(
            "/api/auth/change-password",
            json={"current_password": INITIAL_PASSWORD, "new_password": NEW_PASSWORD},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert res.status_code == 200, res.text
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


def test_ws_terminates_immediately_on_admin_role_demotion(ws_env: AdversarialEnv):
    admin_tokens = ws_env.login("admin@a.test")
    owner_tokens = ws_env.login("owner@a.test")
    ticket = ws_env.live_ticket_for_token(admin_tokens["access_token"])
    with ws_env.connect_ws(ticket) as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello"
        started = time.monotonic()
        res = ws_env.client.patch(
            f"/api/admin/users/{ws_env.admin_a}",
            json={"role": "viewer"},
            headers={"Authorization": f"Bearer {owner_tokens['access_token']}"},
        )
        assert res.status_code == 200, res.text
        assert res.json()["role"] == "viewer"
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


def test_ws_terminates_immediately_on_admin_user_deactivation(ws_env: AdversarialEnv):
    viewer_tokens = ws_env.login("viewer@a.test")
    owner_tokens = ws_env.login("owner@a.test")
    ticket = ws_env.live_ticket_for_token(viewer_tokens["access_token"])
    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        started = time.monotonic()
        res = ws_env.client.delete(
            f"/api/admin/users/{ws_env.viewer_a}",
            headers={"Authorization": f"Bearer {owner_tokens['access_token']}"},
        )
        assert res.status_code == 204, res.text
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


# =========================================================================
# (b) Active MJPEG stream immediate termination via session_revocation
# =========================================================================


@pytest.mark.asyncio
async def test_mjpeg_terminates_immediately_on_logout_and_unsubscribes(async_env):
    from sentinel.api import stream

    hub = session_revocation.get_hub()
    baseline_subscribers = hub.subscriber_count
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(async_env["cam_a"]), b"\xff\xd8frame-1", ex=30)

    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": "viewer@a.test", "password": INITIAL_PASSWORD},
        )
        assert login.status_code == 200
        access_token = login.json()["access_token"]
        ticket_res = await client.post(
            "/api/stream/ticket",
            json={"camera_id": async_env["cam_a"], "purpose": "stream"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert ticket_res.status_code == 200
        payload = stream.redeem_ticket(
            ticket_res.json()["ticket"], async_env["cam_a"], "stream"
        )

        gen = stream._mjpeg_generator(
            async_env["cam_a"],
            ticket_payload=payload,
            db_bind=async_env["engine"],
        )
        first_chunk = await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert b"\xff\xd8frame-1" in first_chunk
        assert hub.subscriber_count == baseline_subscribers + 1

        # Trigger access-token-only logout while stream is active; must terminate
        # far faster than the 15 s periodic revalidation timer.
        started = time.monotonic()
        logout_res = await client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        assert logout_res.status_code == 204

        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        elapsed = time.monotonic() - started
        assert elapsed < 2.0

        await gen.aclose()
        assert hub.subscriber_count == baseline_subscribers


@pytest.mark.asyncio
async def test_mjpeg_terminates_immediately_on_deactivation_and_role_demotion(async_env):
    from sentinel.api import stream

    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(async_env["cam_a"]), b"\xff\xd8frame-live", ex=30)

    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        owner_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        admin_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "admin@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        viewer_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "viewer@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]

        # 1. Role demotion terminates admin's active MJPEG preview stream immediately.
        admin_ticket = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": async_env["cam_a"], "purpose": "preview"},
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
        ).json()["ticket"]
        admin_payload = stream.redeem_ticket(admin_ticket, async_env["cam_a"], "preview")
        admin_gen = stream._mjpeg_generator(
            async_env["cam_a"],
            ticket_payload=admin_payload,
            db_bind=async_env["engine"],
        )
        assert b"\xff\xd8frame-live" in await asyncio.wait_for(admin_gen.__anext__(), timeout=2.0)

        started = time.monotonic()
        demote_res = await client.patch(
            f"/api/admin/users/{async_env['admin_a']}",
            json={"role": "viewer"},
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert demote_res.status_code == 200
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(admin_gen.__anext__(), timeout=2.0)
        assert time.monotonic() - started < 2.0
        await admin_gen.aclose()

        # 2. User deactivation terminates viewer's active MJPEG stream immediately.
        viewer_ticket = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": async_env["cam_a"], "purpose": "stream"},
                headers={"Authorization": f"Bearer {viewer_tok}"},
            )
        ).json()["ticket"]
        viewer_payload = stream.redeem_ticket(viewer_ticket, async_env["cam_a"], "stream")
        viewer_gen = stream._mjpeg_generator(
            async_env["cam_a"],
            ticket_payload=viewer_payload,
            db_bind=async_env["engine"],
        )
        assert b"\xff\xd8frame-live" in await asyncio.wait_for(viewer_gen.__anext__(), timeout=2.0)

        started = time.monotonic()
        deact_res = await client.patch(
            f"/api/admin/users/{async_env['viewer_a']}",
            json={"is_active": False},
            headers={"Authorization": f"Bearer {owner_tok}"},
        )
        assert deact_res.status_code == 200
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(viewer_gen.__anext__(), timeout=2.0)
        assert time.monotonic() - started < 2.0
        await viewer_gen.aclose()


@pytest.mark.asyncio
async def test_mjpeg_terminates_immediately_on_bulk_sql_tenant_wipe(async_env):
    """Tenant wipe uses Core SQL bulk updates/deletes and MUST wake & terminate active MJPEG streams."""
    from sentinel.api import stream

    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(async_env["cam_a"]), b"\xff\xd8frame-wipe", ex=30)

    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        owner_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        ticket = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": async_env["cam_a"], "purpose": "stream"},
                headers={"Authorization": f"Bearer {owner_tok}"},
            )
        ).json()["ticket"]
        payload = stream.redeem_ticket(ticket, async_env["cam_a"], "stream")

        gen = stream._mjpeg_generator(
            async_env["cam_a"],
            ticket_payload=payload,
            db_bind=async_env["engine"],
        )
        assert b"\xff\xd8frame-wipe" in await asyncio.wait_for(gen.__anext__(), timeout=2.0)

        started = time.monotonic()
        async with async_env["factory"]() as wipe_session:
            summary = await wipe_tenant_footage(
                wipe_session, async_env["tenant_a"], async_env["config"]
            )
        assert summary["cameras_deleted"] == 1

        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert time.monotonic() - started < 2.0
        await gen.aclose()


@pytest.mark.asyncio
async def test_preview_stream_http_endpoint_terminates_immediately_on_logout(async_env):
    """End-to-end ASGI GET /api/stream/{camera_id}/preview/stream closes immediately on logout."""
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(async_env["cam_a"]), b"\xff\xd8http-preview", ex=30)

    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
        )
        token = login.json()["access_token"]
        ticket = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": async_env["cam_a"], "purpose": "preview"},
                headers={"Authorization": f"Bearer {token}"},
            )
        ).json()["ticket"]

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
            "path": f"/api/stream/{async_env['cam_a']}/preview/stream",
            "raw_path": f"/api/stream/{async_env['cam_a']}/preview/stream".encode(),
            "query_string": f"ticket={ticket}".encode(),
            "headers": [(b"host", b"test")],
            "client": ("127.0.0.1", 50000),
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

        asgi_task = asyncio.create_task(async_env["app"](scope, _receive, _send))
        try:
            status_code = await asyncio.wait_for(status_future, timeout=2.0)
            assert status_code == 200
            await asyncio.wait_for(first_chunk_event.wait(), timeout=2.0)
            assert any(b"\xff\xd8http-preview" in chunk for chunk in received_chunks)

            started = time.monotonic()
            logout_res = await client.post(
                "/api/auth/logout",
                headers={"Authorization": f"Bearer {token}"},
            )
            assert logout_res.status_code == 204

            await asyncio.wait_for(asgi_task, timeout=2.0)
            assert time.monotonic() - started < 2.0
        finally:
            if not asgi_task.done():
                stream_done.set()
                asgi_task.cancel()
                try:
                    await asgi_task
                except asyncio.CancelledError:
                    pass


# =========================================================================
# (c) Multi-worker Redis pub/sub propagation
# =========================================================================


@pytest.mark.asyncio
async def test_multi_worker_redis_pubsub_revocation_propagates_across_hubs():
    """Two independent SessionRevocationHub instances propagate revocations via Redis pub/sub."""
    shared_server = fakeredis.FakeServer()
    worker_a = SessionRevocationHub(
        redis_client_factory=lambda: fakeredis.FakeRedis(server=shared_server),
        async_redis_client_factory=lambda: fakeredis.aioredis.FakeRedis(server=shared_server),
    )
    worker_b = SessionRevocationHub(
        redis_client_factory=lambda: fakeredis.FakeRedis(server=shared_server),
        async_redis_client_factory=lambda: fakeredis.aioredis.FakeRedis(server=shared_server),
    )

    received_on_b: list[set[int]] = []
    woke_b = asyncio.Event()

    def _on_b(ids: set[int]) -> None:
        received_on_b.append(ids)
        woke_b.set()

    unsub_b = worker_b.subscribe(_on_b)
    await worker_b.start_remote_listener()
    try:
        # Malformed payload on REVOCATION_CHANNEL must not crash Worker B's listener.
        raw_pub = fakeredis.FakeRedis(server=shared_server)
        raw_pub.publish(REVOCATION_CHANNEL, b"not-valid-json")
        raw_pub.close()

        # Worker A publishes revocation -> Worker B wakes up via Redis.
        started = time.monotonic()
        worker_a.publish_revocations([42, 99], notify_local=False)
        await asyncio.wait_for(woke_b.wait(), timeout=2.0)
        assert time.monotonic() - started < 2.0
        assert received_on_b == [{42, 99}]
    finally:
        unsub_b()
        await worker_b.stop_remote_listener()


@pytest.mark.asyncio
async def test_multi_worker_redis_pubsub_terminates_worker_b_mjpeg_stream(async_env):
    """Revoking a user on Worker A wakes and terminates an active MJPEG stream on Worker B."""
    from sentinel.api import stream

    shared_server = fakeredis.FakeServer()
    worker_a = SessionRevocationHub(
        redis_client_factory=lambda: fakeredis.FakeRedis(server=shared_server),
        async_redis_client_factory=lambda: fakeredis.aioredis.FakeRedis(server=shared_server),
    )
    worker_b = SessionRevocationHub(
        redis_client_factory=lambda: fakeredis.FakeRedis(server=shared_server),
        async_redis_client_factory=lambda: fakeredis.aioredis.FakeRedis(server=shared_server),
    )
    transient_sync = fakeredis.FakeRedis(server=async_env["transient_server"])
    transient_sync.set(legacy_frame_key(async_env["cam_a"]), b"\xff\xd8worker-b", ex=30)

    await worker_b.start_remote_listener()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=async_env["app"]), base_url="http://test"
        ) as client:
            token = (
                await client.post(
                    "/api/auth/login",
                    json={"email": "viewer@a.test", "password": INITIAL_PASSWORD},
                )
            ).json()["access_token"]
            ticket = (
                await client.post(
                    "/api/stream/ticket",
                    json={"camera_id": async_env["cam_a"], "purpose": "stream"},
                    headers={"Authorization": f"Bearer {token}"},
                )
            ).json()["ticket"]
            payload = stream.redeem_ticket(ticket, async_env["cam_a"], "stream")

        gen = stream._mjpeg_generator(
            async_env["cam_a"],
            ticket_payload=payload,
            db_bind=async_env["engine"],
            revocation_hub=worker_b,
        )
        assert b"\xff\xd8worker-b" in await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert worker_b.subscriber_count == 1
        assert worker_a.subscriber_count == 0

        # Worker A performs a bulk SQL deactivation and publishes over Redis only.
        started = time.monotonic()
        async with async_env["factory"]() as db:
            await db.execute(
                update(User)
                .where(User.id == async_env["viewer_a"])
                .values(is_active=False, token_version=User.token_version + 1)
            )
            await db.commit()
        await worker_a.publish_revocations_async([async_env["viewer_a"]], notify_local=False)

        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(gen.__anext__(), timeout=2.0)
        assert time.monotonic() - started < 2.0
        await gen.aclose()
        assert worker_b.subscriber_count == 0
    finally:
        await worker_b.stop_remote_listener()


def test_multi_worker_redis_pubsub_terminates_worker_b_websocket(ws_env: AdversarialEnv):
    """A remote worker publishing to REVOCATION_CHANNEL wakes Worker B's LiveHub and closes WS."""
    worker_a = SessionRevocationHub(
        redis_client_factory=lambda: fakeredis.FakeRedis(server=ws_env.main_server),
    )
    tokens = ws_env.login("viewer@a.test")
    ticket = ws_env.live_ticket_for_token(tokens["access_token"])

    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"

        # Wait until Worker B's LiveHub has subscribed to REVOCATION_CHANNEL.
        sync_main = fakeredis.FakeRedis(server=ws_env.main_server)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if sync_main.pubsub_numsub(REVOCATION_CHANNEL)[0][1] > 0:
                break
            time.sleep(0.01)
        assert sync_main.pubsub_numsub(REVOCATION_CHANNEL)[0][1] > 0

        async def _bulk_revoke():
            async with ws_env.factory() as db:
                await db.execute(
                    update(User)
                    .where(User.id == ws_env.viewer_a)
                    .values(token_version=User.token_version + 1)
                )
                await db.commit()

        started = time.monotonic()
        ws_env.run(_bulk_revoke())
        # Broadcast ONLY from independent Worker A hub (zero local subscribers on worker_a).
        worker_a.publish_revocations([ws_env.viewer_a], notify_local=False)
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


# =========================================================================
# (d) Refresh token rotation replay detection & session invalidation
# =========================================================================


@pytest.mark.asyncio
async def test_refresh_token_rotation_replay_revokes_entire_session_and_audits(async_env):
    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
        )
        assert login.status_code == 200
        refresh_1 = login.json()["refresh_token"]

        rotated = await client.post(
            "/api/auth/refresh",
            json={"refresh_token": refresh_1},
        )
        assert rotated.status_code == 200
        access_2 = rotated.json()["access_token"]
        refresh_2 = rotated.json()["refresh_token"]
        assert refresh_2 != refresh_1

        # Sanity: rotated access_2 works before replay.
        me_ok = await client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {access_2}"}
        )
        assert me_ok.status_code == 200

        # Replay already-rotated refresh_1 -> 401 AND revokes the entire AuthSession.
        replay = await client.post(
            "/api/auth/refresh",
            json={"refresh_token": refresh_1},
        )
        assert replay.status_code == 401

        # The newer rotated refresh_2 AND access_2 must now both be rejected with 401!
        after_refresh = await client.post(
            "/api/auth/refresh",
            json={"refresh_token": refresh_2},
        )
        assert after_refresh.status_code == 401

        after_me = await client.get(
            "/api/auth/me", headers={"Authorization": f"Bearer {access_2}"}
        )
        assert after_me.status_code == 401

    async with async_env["factory"]() as db:
        sessions = (
            await db.execute(
                select(AuthSession).where(AuthSession.user_id == async_env["owner_a"])
            )
        ).scalars().all()
        assert len(sessions) == 1
        assert sessions[0].revoked_at is not None

        audit = (
            await db.execute(
                select(AuditLog).where(AuditLog.action == "auth.refresh_replay_detected")
            )
        ).scalar_one_or_none()
        assert audit is not None
        assert audit.user_id == async_env["owner_a"]


def test_refresh_token_replay_terminates_active_websocket_immediately(ws_env: AdversarialEnv):
    login = ws_env.login("viewer@a.test")
    refresh_1 = login["refresh_token"]

    rotated = ws_env.client.post("/api/auth/refresh", json={"refresh_token": refresh_1})
    assert rotated.status_code == 200
    access_2 = rotated.json()["access_token"]

    ticket = ws_env.live_ticket_for_token(access_2)
    with ws_env.connect_ws(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
        started = time.monotonic()
        replay = ws_env.client.post(
            "/api/auth/refresh", json={"refresh_token": refresh_1}
        )
        assert replay.status_code == 401
        assert _drain_until_close(ws) == 4401
        assert time.monotonic() - started < 3.0


# =========================================================================
# (e) Cookie CSRF / Origin adversarial checks
# =========================================================================


@pytest.mark.asyncio
async def test_cookie_csrf_rejects_missing_and_mismatched_origin_or_referer(async_env):
    """Cookie-authenticated mutating requests require a matching same-origin Origin or Referer."""
    host_base = "http://sentinel.local"
    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]),
        base_url=host_base,
    ) as client:
        login = await client.post(
            "/api/auth/login",
            json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
            headers={"Origin": host_base},
        )
        assert login.status_code == 200
        assert "sentinel_access" in client.cookies

        cam_payload = {
            "name": "CSRF Test Cam",
            "source_type": "usb",
            "source_uri": "/dev/video9",
        }

        # 1. Missing both Origin and Referer -> 403
        missing_origin = await client.post("/api/cameras", json=cam_payload)
        assert missing_origin.status_code == 403
        assert "missing origin" in missing_origin.json()["detail"].lower()

        # 2. Cross-origin Origin header -> 403
        evil_origin = await client.post(
            "/api/cameras",
            json=cam_payload,
            headers={"Origin": "https://evil.example"},
        )
        assert evil_origin.status_code == 403
        assert "origin mismatch" in evil_origin.json()["detail"].lower()

        # 3. Sandboxed iframe Origin: null -> 403
        null_origin = await client.post(
            "/api/cameras",
            json=cam_payload,
            headers={"Origin": "null"},
        )
        assert null_origin.status_code == 403

        # 4. Suffix/subdomain spoofed Origin -> 403
        spoof_origin = await client.post(
            "/api/cameras",
            json=cam_payload,
            headers={"Origin": "http://sentinel.local.evil.example"},
        )
        assert spoof_origin.status_code == 403

        # 5. Cross-origin Referer (no Origin) -> 403
        evil_referer = await client.post(
            "/api/cameras",
            json=cam_payload,
            headers={"Referer": "https://evil.example/csrf-form.html"},
        )
        assert evil_referer.status_code == 403

        # 6. Valid same-origin Origin -> 201 Created
        valid_origin = await client.post(
            "/api/incidents",
            json={"title": "CSRF Incident", "description": "Created with valid Origin"},
            headers={"Origin": host_base},
        )
        assert valid_origin.status_code == 201, valid_origin.text
        incident_id = valid_origin.json()["id"]

        # 7. Valid same-origin Referer (no Origin) on PATCH -> 200 OK
        valid_referer = await client.patch(
            f"/api/incidents/{incident_id}",
            json={"title": "CSRF Updated Incident"},
            headers={"Referer": f"{host_base}/incidents/{incident_id}"},
        )
        assert valid_referer.status_code == 200, valid_referer.text
        assert valid_referer.json()["title"] == "CSRF Updated Incident"

        # 8. Cross-origin DELETE with cookie auth -> 403
        evil_delete = await client.delete(
            f"/api/incidents/{incident_id}",
            headers={"Origin": "https://attacker.test"},
        )
        assert evil_delete.status_code == 403


# =========================================================================
# (f) Tenant-bound mutations immediately after revocation
# =========================================================================


@pytest.mark.asyncio
async def test_tenant_bound_mutations_rejected_immediately_after_revocation(async_env):
    """Revoked users immediately receive 401 on tenant-bound POST/PATCH/DELETE mutations."""
    async with AsyncClient(
        transport=ASGITransport(app=async_env["app"]), base_url="http://test"
    ) as client:
        # 1. Logout (access-token-only) immediately blocks POST/PATCH/DELETE.
        admin_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "admin@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        admin_headers = {"Authorization": f"Bearer {admin_tok}"}

        create_ok = await client.post(
            "/api/cameras",
            json={
                "name": "Tenant Mutation Cam",
                "source_type": "usb",
                "source_uri": "/dev/video2",
            },
            headers=admin_headers,
        )
        assert create_ok.status_code == 201
        cam_id = create_ok.json()["id"]

        inc_ok = await client.post(
            "/api/incidents",
            json={"title": "Active Session Incident"},
            headers=admin_headers,
        )
        assert inc_ok.status_code == 201
        inc_id = inc_ok.json()["id"]

        logout_res = await client.post("/api/auth/logout", headers=admin_headers)
        assert logout_res.status_code == 204

        for method, path, body in (
            (
                "POST",
                "/api/cameras",
                {"name": "Post Logout Cam", "source_type": "usb", "source_uri": "/dev/video3"},
            ),
            ("PATCH", f"/api/incidents/{inc_id}", {"title": "Renamed After Logout"}),
            ("DELETE", f"/api/cameras/{cam_id}", None),
            ("DELETE", f"/api/incidents/{inc_id}", None),
            ("POST", "/api/stream/ticket", {"camera_id": cam_id, "purpose": "stream"}),
        ):
            res = await client.request(method, path, json=body, headers=admin_headers)
            assert res.status_code == 401, f"{method} {path} returned {res.status_code}: {res.text}"

        # 2. Admin deactivation immediately blocks another user's active token on mutations.
        owner_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "owner@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        owner_headers = {"Authorization": f"Bearer {owner_tok}"}

        admin_tok_2 = (
            await client.post(
                "/api/auth/login",
                json={"email": "admin@a.test", "password": INITIAL_PASSWORD},
            )
        ).json()["access_token"]
        admin_headers_2 = {"Authorization": f"Bearer {admin_tok_2}"}

        deact = await client.delete(
            f"/api/admin/users/{async_env['admin_a']}",
            headers=owner_headers,
        )
        assert deact.status_code == 204

        assert (
            await client.patch(
                f"/api/incidents/{inc_id}",
                json={"title": "After Deactivation"},
                headers=admin_headers_2,
            )
        ).status_code == 401
        assert (
            await client.delete(f"/api/cameras/{cam_id}", headers=admin_headers_2)
        ).status_code == 401

        # 3. Password change immediately blocks old owner token on tenant-bound mutations.
        pw_res = await client.post(
            "/api/auth/change-password",
            json={"current_password": INITIAL_PASSWORD, "new_password": NEW_PASSWORD},
            headers=owner_headers,
        )
        assert pw_res.status_code == 200

        assert (
            await client.post(
                "/api/cameras",
                json={"name": "After Pw Change", "source_type": "usb", "source_uri": "/dev/video4"},
                headers=owner_headers,
            )
        ).status_code == 401
        assert (
            await client.patch(
                f"/api/incidents/{inc_id}",
                json={"title": "After Pw Change"},
                headers=owner_headers,
            )
        ).status_code == 401

        # 4. Tenant wipe immediately invalidates fresh owner session on tenant-bound mutations.
        fresh_owner_tok = (
            await client.post(
                "/api/auth/login",
                json={"email": "owner@a.test", "password": NEW_PASSWORD},
            )
        ).json()["access_token"]
        fresh_owner_headers = {"Authorization": f"Bearer {fresh_owner_tok}"}

        async with async_env["factory"]() as wipe_session:
            await wipe_tenant_footage(
                wipe_session, async_env["tenant_a"], async_env["config"]
            )

        assert (
            await client.post(
                "/api/cameras",
                json={"name": "After Wipe", "source_type": "usb", "source_uri": "/dev/video5"},
                headers=fresh_owner_headers,
            )
        ).status_code == 401
