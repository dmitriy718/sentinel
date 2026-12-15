"""AI Vision WebSocket: tickets, tenant isolation, revocation, caps, relay."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import dataclass

import fakeredis
import fakeredis.aioredis
import pytest
import redis as redis_lib
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel.inference.live import pack_frame
from sentinel.models.audit import AuditLog
from sentinel.models.base import Base
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import live_demand_key, live_meta_channel, live_video_channel

ORIGIN = {"origin": "http://testserver"}


@dataclass
class Env:
    client: TestClient
    factory: async_sessionmaker
    main: fakeredis.FakeServer
    transient: fakeredis.FakeServer
    cam_a: int
    cam_b: int
    owner_a: int
    viewer_a: int
    owner_b: int
    config: object

    def run(self, coro):
        return asyncio.run(coro)

    def token(self, email: str) -> str:
        res = self.client.post("/api/auth/login", json={"email": email, "password": "password123"})
        assert res.status_code == 200, res.text
        return res.json()["access_token"]

    def ticket(self, token: str, camera_id: int, purpose: str = "live"):
        return self.client.post(
            "/api/stream/ticket",
            json={"camera_id": camera_id, "purpose": purpose},
            headers={"Authorization": f"Bearer {token}"},
        )

    def live_ticket(self, email: str = "owner@a.test", camera_id: int | None = None) -> str:
        res = self.ticket(self.token(email), camera_id or self.cam_a)
        assert res.status_code == 200, res.text
        return res.json()["ticket"]

    def connect(self, ticket: str, camera_id: int | None = None, headers=None):
        return self.client.websocket_connect(
            f"/ws/live/{camera_id or self.cam_a}?ticket={ticket}", headers=headers or ORIGIN
        )

    def transient_sync(self) -> fakeredis.FakeRedis:
        return fakeredis.FakeRedis(server=self.transient)

    def wait_subscribed(self, camera_id: int, channel: str | None = None, timeout: float = 3.0) -> None:
        sync = self.transient_sync()
        channel = channel or live_meta_channel(camera_id)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if sync.pubsub_numsub(channel)[0][1]:
                return
            time.sleep(0.01)
        raise AssertionError(f"relay never subscribed to {channel}")


async def _seed(engine) -> dict[str, int]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        tenant_a = Tenant(name="A", slug="a")
        tenant_b = Tenant(name="B", slug="b")
        session.add_all([tenant_a, tenant_b])
        await session.flush()
        password = hash_password("password123")
        owner_a = User(tenant_id=tenant_a.id, email="owner@a.test", password_hash=password, role="owner")
        viewer_a = User(tenant_id=tenant_a.id, email="viewer@a.test", password_hash=password, role="viewer")
        owner_b = User(tenant_id=tenant_b.id, email="owner@b.test", password_hash=password, role="owner")
        cam_a = Camera(tenant_id=tenant_a.id, name="A1", source_type="usb", source_uri="/dev/video0")
        cam_b = Camera(tenant_id=tenant_b.id, name="B1", source_type="usb", source_uri="/dev/video1")
        session.add_all([owner_a, viewer_a, owner_b, cam_a, cam_b])
        await session.commit()
        return {
            "cam_a": cam_a.id, "cam_b": cam_b.id, "owner_a": owner_a.id,
            "viewer_a": viewer_a.id, "owner_b": owner_b.id,
        }


@pytest.fixture
def env(tmp_path, monkeypatch):
    from sentinel.api import live as live_api
    from sentinel.api import stream
    from sentinel.api.deps import get_db_session
    from sentinel.config import load_config
    from sentinel.main import app
    from sentinel.services import live_relay, session_revocation

    db_url = f"sqlite+aiosqlite:///{tmp_path / 'live.db'}"
    monkeypatch.setenv("SENTINEL_DATABASE__URL", db_url)
    engine = create_async_engine(db_url, poolclass=NullPool)
    ids = asyncio.run(_seed(engine))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override
    main_server = fakeredis.FakeServer()
    transient_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(live_api, "_main_redis", lambda: fakeredis.FakeRedis(server=main_server))
    monkeypatch.setattr(
        stream, "get_transient_redis_async",
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
    )
    live_relay.reset_hub(
        lambda **_k: fakeredis.aioredis.FakeRedis(server=transient_server),
        lambda: fakeredis.aioredis.FakeRedis(server=main_server),
    )
    monkeypatch.setattr(session_revocation, "_publish_remote", lambda _ids: None)
    stream.local_tickets.clear()
    from sentinel.services.live_identity import reset_identity_engine, set_identity_engine

    set_identity_engine(engine)
    config = load_config()
    monkeypatch.setattr(live_api, "load_config", lambda: config)
    try:
        with TestClient(app) as client:
            yield Env(client, factory, main_server, transient_server, config=config, **ids)
    finally:
        reset_identity_engine()
        app.dependency_overrides.clear()
        live_relay.reset_hub()
        asyncio.run(engine.dispose())


def _receive_until(ws, predicate, limit: int = 20):
    for _ in range(limit):
        message = ws.receive()
        if message.get("type") == "websocket.close":
            raise WebSocketDisconnect(message.get("code", 1000))
        if "text" in message and message["text"] is not None:
            data = json.loads(message["text"])
            if predicate(data):
                return data
    raise AssertionError("expected message not received")


def _expect_close(env: Env, ticket: str, code: int, *, camera_id=None, headers=None):
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with env.connect(ticket, camera_id, headers) as ws:
            ws.receive_json()
    assert excinfo.value.code == code
    return excinfo.value


# ── connect, relay, demand ────────────────────────────────────────────────


def test_owner_connects_and_receives_video_and_meta(env):
    with env.connect(env.live_ticket()) as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello" and hello["cam"] == env.cam_a
        assert hello["mode"] == "guard"  # Guard is the default for every role
        assert hello["modes"] == ["guard", "analyst", "cinematic"]
        assert hello["names"] is False
        env.wait_subscribed(env.cam_a)
        env.wait_subscribed(env.cam_a, live_video_channel(env.cam_a))
        sync = env.transient_sync()
        assert sync.exists(live_demand_key(env.cam_a))  # reader is told to encode
        frame = pack_frame(7, 1797240000.5, b"\xff\xd8jpeg")
        sync.publish(live_video_channel(env.cam_a), frame)
        sync.publish(live_meta_channel(env.cam_a), json.dumps({"t": "p", "seq": 7, "ts": 1.0, "objs": []}))
        received_bytes = None
        packet = None
        for _ in range(10):
            message = ws.receive()
            if message.get("bytes"):
                received_bytes = message["bytes"]
            elif message.get("text"):
                data = json.loads(message["text"])
                if data["t"] == "p":
                    packet = data
            if received_bytes and packet:
                break
        assert received_bytes == frame
        assert packet["seq"] == 7
    rows = env.run(_audit_rows(env))
    assert ("live.connect", str(env.cam_a)) in rows


async def _audit_rows(env):
    async with env.factory() as session:
        return (await session.execute(select(AuditLog.action, AuditLog.resource_id))).all()


def test_viewer_never_receives_names_in_any_packet_type(env, monkeypatch):
    from sentinel.services import live_relay

    async def resolver(_tenant, ids):
        return {i: "Visitor 9" for i in ids}

    monkeypatch.setattr(live_relay, "resolve_identity_names", resolver)
    packets = [
        {"t": "p", "seq": 1, "ts": 1.0, "objs": [{"id": 3, "c": "person", "p": 0.9, "b": [1, 2, 3, 4], "name": "Leak"}]},
        {"t": "f", "seq": 1, "id": 3, "st": "known", "identity_id": 17, "name": "Leak", "band": "strong"},
        {"t": "f", "seq": 2, "id": 4, "st": "enrolled", "identity_id": 18, "provisional": True},
        {"t": "e", "kind": "enroll", "id": 4, "identity_id": 18, "text": "Leak"},
        {"t": "e", "kind": "alert", "id": 3, "sev": "critical", "type": "intrusion", "text": "ALERT · Intrusion"},
        {"t": "s", "faces": "ok", "faces_known": 2},
        {"t": "zz", "name": "Leak"},
    ]
    with env.connect(env.live_ticket("viewer@a.test")) as ws:
        hello = ws.receive_json()
        assert hello["modes"] == ["guard", "cinematic"]
        ws.send_text(json.dumps({"t": "mode", "mode": "analyst"}))  # not allowed for viewers
        ack = _receive_until(ws, lambda d: d["t"] == "mode")
        assert ack == {"t": "mode", "mode": "guard", "names": False}
        env.wait_subscribed(env.cam_a)
        sync = env.transient_sync()
        for packet in packets:
            sync.publish(live_meta_channel(env.cam_a), json.dumps(packet))
        seen = []
        while len(seen) < 6:
            data = _receive_until(ws, lambda d: d["t"] in {"p", "f", "e", "s"} and "relay" not in d)
            seen.append(data)
        text = json.dumps(seen)
        assert "Leak" not in text and "Visitor" not in text and "identity_id" not in text
        labels = [d.get("label") for d in seen if d["t"] == "f"]
        assert labels == ["Known", "New"]


def test_owner_in_analyst_mode_gets_resolved_names(env, monkeypatch):
    from sentinel.services import live_relay

    async def resolver(_tenant, ids):
        return {i: "Visitor 9" for i in ids}

    monkeypatch.setattr(live_relay, "resolve_identity_names", resolver)
    with env.connect(env.live_ticket()) as ws:
        ws.receive_json()
        ws.send_text(json.dumps({"t": "mode", "mode": "analyst"}))
        assert _receive_until(ws, lambda d: d["t"] == "mode") == {"t": "mode", "mode": "analyst", "names": True}
        env.wait_subscribed(env.cam_a)
        env.transient_sync().publish(
            live_meta_channel(env.cam_a),
            json.dumps({"t": "f", "seq": 1, "id": 3, "st": "known", "identity_id": 17}),
        )
        face = _receive_until(ws, lambda d: d["t"] == "f")
        assert face["label"] == "Visitor 9" and face["identity_id"] == 17


# ── tickets ───────────────────────────────────────────────────────────────


def test_live_ticket_is_single_use(env):
    ticket = env.live_ticket()
    with env.connect(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"
    _expect_close(env, ticket, 4401)


def test_purpose_mismatch_is_rejected(env):
    stream_ticket = env.ticket(env.token("owner@a.test"), env.cam_a, "stream").json()["ticket"]
    _expect_close(env, stream_ticket, 4403)
    # A live ticket cannot open the MJPEG preview either.
    live = env.live_ticket()
    res = env.client.get(f"/api/stream/{env.cam_a}/preview?ticket={live}")
    assert res.status_code == 403


def test_ticket_for_another_camera_is_rejected(env):
    _expect_close(env, env.live_ticket(), 4403, camera_id=env.cam_b)


def test_cross_tenant_access_is_refused(env):
    token_b = env.token("owner@b.test")
    assert env.ticket(token_b, env.cam_a).status_code == 404
    # A forged ticket naming tenant B's user for tenant A's camera.
    forged = "f" * 43
    fakeredis.FakeRedis(server=env.main).set(
        f"sentinel:stream_ticket:{forged}",
        json.dumps({"user_id": env.owner_b, "tenant_id": 2, "camera_id": env.cam_a, "purpose": "live",
                    "role": "owner", "token_version": 1}),
        ex=60,
    )
    _expect_close(env, forged, 4404)
    forged2 = "g" * 43
    fakeredis.FakeRedis(server=env.main).set(
        f"sentinel:stream_ticket:{forged2}",
        json.dumps({"user_id": env.owner_b, "tenant_id": 1, "camera_id": env.cam_a, "purpose": "live",
                    "role": "owner", "token_version": 1}),
        ex=60,
    )
    _expect_close(env, forged2, 4403)


def test_live_tickets_are_refused_while_redis_is_down(env, monkeypatch):
    from sentinel.api import stream

    ticket = env.live_ticket()
    token = env.token("owner@a.test")

    class _Down:
        def __getattr__(self, _name):
            def fail(*_a, **_k):
                raise redis_lib.ConnectionError("down")
            return fail

    monkeypatch.setattr(stream, "ticket_redis", lambda: _Down())
    res = env.ticket(token, env.cam_a, "live")
    assert res.status_code == 503
    assert len(stream.local_tickets) == 0  # never stored in memory
    assert env.ticket(token, env.cam_a, "preview").status_code == 200  # setup still works
    _expect_close(env, ticket, 4503)


def test_disallowed_origin_is_rejected_before_accept(env):
    ticket = env.live_ticket()
    with pytest.raises(WebSocketDisconnect) as excinfo:
        with env.connect(ticket, headers={"origin": "https://evil.example"}) as ws:
            ws.receive_json()
    assert excinfo.value.code == 4403
    # The ticket was not consumed by the rejected attempt.
    with env.connect(ticket) as ws:
        assert ws.receive_json()["t"] == "hello"


def test_missing_origin_is_rejected(env):
    with pytest.raises(WebSocketDisconnect):
        with env.client.websocket_connect(f"/ws/live/{env.cam_a}?ticket={env.live_ticket()}") as ws:
            ws.receive_json()


# ── revocation and session lifetime ───────────────────────────────────────


def test_revoked_user_is_disconnected_immediately(env):
    with env.connect(env.live_ticket("viewer@a.test")) as ws:
        assert ws.receive_json()["t"] == "hello"

        async def revoke():
            async with env.factory() as session:
                user = (await session.execute(select(User).where(User.id == env.viewer_a))).scalar_one()
                user.token_version += 1  # what logout-everywhere / password change does
                await session.commit()

        started = time.monotonic()
        env.run(revoke())
        with pytest.raises(WebSocketDisconnect) as excinfo:
            _receive_until(ws, lambda _d: False, limit=50)
        assert excinfo.value.code == 4401
        assert time.monotonic() - started < 3  # did not wait for the 60 s re-check


def test_deactivated_user_is_closed_by_the_periodic_recheck(env):
    env.config.streaming.live_revalidate_seconds = 5
    with env.connect(env.live_ticket("viewer@a.test")) as ws:
        assert ws.receive_json()["t"] == "hello"

        async def deactivate():
            # A bulk UPDATE bypasses ORM events; only the periodic check sees it.
            async with env.factory() as session:
                await session.execute(update(User).where(User.id == env.viewer_a).values(is_active=False))
                await session.commit()

        env.run(deactivate())
        with pytest.raises(WebSocketDisconnect) as excinfo:
            _receive_until(ws, lambda _d: False, limit=50)
        assert excinfo.value.code == 4401


def test_deleted_camera_closes_the_socket(env):
    env.config.streaming.live_revalidate_seconds = 5
    with env.connect(env.live_ticket()) as ws:
        assert ws.receive_json()["t"] == "hello"

        async def delete_camera():
            async with env.factory() as session:
                camera = (await session.execute(select(Camera).where(Camera.id == env.cam_a))).scalar_one()
                from datetime import datetime, timezone

                camera.deleted_at = datetime.now(timezone.utc)
                await session.commit()

        env.run(delete_camera())
        with pytest.raises(WebSocketDisconnect) as excinfo:
            _receive_until(ws, lambda _d: False, limit=50)
        assert excinfo.value.code == 4404


def test_session_warns_then_ends_for_rollover(env, monkeypatch):
    env.config.streaming.live_session_max_hours = 1.5 / 3600  # 1.5 s
    with env.connect(env.live_ticket()) as ws:
        hello = ws.receive_json()
        assert hello["expires_in"] <= 1.5
        warning = _receive_until(ws, lambda d: d["t"] == "s" and "expires_in" in d)
        assert warning["expires_in"] <= 1.5
        with pytest.raises(WebSocketDisconnect) as excinfo:
            _receive_until(ws, lambda _d: False, limit=50)
        assert excinfo.value.code == 4000
    # Connect and disconnect are both audited.
    rows = env.run(_audit_rows(env))
    assert ("live.connect", str(env.cam_a)) in rows
    assert ("live.disconnect", str(env.cam_a)) in rows


# ── caps ──────────────────────────────────────────────────────────────────


def test_viewer_cap_per_camera_returns_4429(env):
    env.config.streaming.live_max_viewers_per_camera = 1
    with env.connect(env.live_ticket()) as ws:
        assert ws.receive_json()["t"] == "hello"
        _expect_close(env, env.live_ticket("viewer@a.test"), 4429)


def test_socket_cap_per_user_returns_4429(env):
    env.config.streaming.live_max_sockets_per_user = 1
    env.config.streaming.live_max_viewers_per_camera = 4
    with env.connect(env.live_ticket()) as ws:
        assert ws.receive_json()["t"] == "hello"
        _expect_close(env, env.live_ticket(), 4429)
        # Other users are unaffected.
        with env.connect(env.live_ticket("viewer@a.test")) as other:
            assert other.receive_json()["t"] == "hello"


def test_process_cap_returns_4429(env):
    env.config.streaming.live_max_viewers_per_process = 1
    with env.connect(env.live_ticket()) as ws:
        assert ws.receive_json()["t"] == "hello"
        _expect_close(env, env.live_ticket("owner@b.test", env.cam_b), 4429, camera_id=env.cam_b)


def test_control_message_flood_closes_the_socket(env):
    with env.connect(env.live_ticket()) as ws:
        ws.receive_json()
        for _ in range(40):
            ws.send_text("{}")
        with pytest.raises(WebSocketDisconnect) as excinfo:
            _receive_until(ws, lambda _d: False, limit=50)
        assert excinfo.value.code == 1008


# ── preferences ───────────────────────────────────────────────────────────


def test_mode_preferences_default_guard_and_role_gating(env):
    owner = {"Authorization": f"Bearer {env.token('owner@a.test')}"}
    viewer = {"Authorization": f"Bearer {env.token('viewer@a.test')}"}
    res = env.client.get("/api/live/preferences", headers=viewer)
    assert res.json() == {"mode": "guard", "allowed_modes": ["guard", "cinematic"], "role": "viewer", "names_visible": False}
    assert env.client.put("/api/live/preferences", json={"mode": "analyst"}, headers=viewer).status_code == 403
    assert env.client.put("/api/live/preferences", json={"mode": "cinematic"}, headers=viewer).json()["mode"] == "cinematic"
    assert env.client.put("/api/live/preferences", json={"mode": "analyst"}, headers=owner).json()["mode"] == "analyst"
    assert env.client.get("/api/live/preferences", headers=owner).json()["mode"] == "analyst"
    # The stored mode applies to the next live socket.
    with env.connect(env.live_ticket()) as ws:
        hello = ws.receive_json()
        assert hello["mode"] == "analyst" and hello["names"] is True


def test_concurrent_viewers_share_one_subscription(env):
    tickets = [env.live_ticket(), env.live_ticket("viewer@a.test")]
    with env.connect(tickets[0]) as a, env.connect(tickets[1]) as b:
        a.receive_json()
        b.receive_json()
        env.wait_subscribed(env.cam_a)
        assert env.transient_sync().pubsub_numsub(live_meta_channel(env.cam_a))[0][1] == 1
        done = threading.Event()
        env.transient_sync().publish(live_meta_channel(env.cam_a), json.dumps({"t": "p", "seq": 3, "objs": []}))
        assert _receive_until(a, lambda d: d["t"] == "p")["seq"] == 3
        assert _receive_until(b, lambda d: d["t"] == "p")["seq"] == 3
        done.set()
