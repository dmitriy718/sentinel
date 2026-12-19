"""Rank 18 — Authentication-linked stream ticket hardening & revocation race tests.

Verifies:
1. Full security claim binding for all 4 purposes (``live``, ``stream``,
   ``preview``, ``whep``): ``user_id``, ``tenant_id``, ``camera_id``,
   ``purpose``, ``audience``, ``role``, ``token_version``, ``sid``, ``exp``,
   ``session_exp`` (from ``AuthSession.expires_at``), and ``issued_at``.
2. Redeem-time enforcement of ``audience``, ``purpose``, ``camera_id``,
   ``exp``, ``session_exp``, and single-use atomic replay rejection.
3. Aligned Redis outage policy across ``issue_ticket`` and ``redeem_ticket``:
   HTTP 503 for ``live`` and ``whep`` in all environments, and HTTP 503 for
   ALL 4 purposes in ``production`` (no process-local memory fallback).
4. Fail-closed DB revalidation in ``mediamtx_http_auth`` (WHEP) and
   ``GET /api/stream/{id}/preview`` on logout, deactivation, session expiry,
   role change, token_version bump, camera soft-delete/reassignment, and DB
   ``OperationalError``.
5. ``live._deadline`` respects ``min(exp, session_exp, max_hours cap)``.
6. Revocation races between ticket issuance and connect across MJPEG,
   preview, WHEP, and WebSocket ``/ws/live``.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import fakeredis
import fakeredis.aioredis
import pytest
import redis as redis_lib
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from sentinel.api import live as live_api
from sentinel.api import stream as stream_api
from sentinel.api.deps import create_access_token, get_db_session
from sentinel.config import load_config
from sentinel.main import app
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import Base
from sentinel.models.camera import Camera
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.services import live_relay, session_revocation
from sentinel.services.live_identity import reset_identity_engine, set_identity_engine
from sentinel.utils.security import hash_password
from sentinel.utils.transient_redis import legacy_frame_key

PASSWORD = "Password123!"
ORIGIN = {"origin": "http://testserver"}


class _RedisDown:
    def __getattr__(self, _name: str):
        def _fail(*_args: Any, **_kwargs: Any):
            raise redis_lib.ConnectionError("redis down")

        return _fail


async def _seed_db(engine) -> dict[str, int]:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        t_a = Tenant(name="Tenant A", slug="rank18-a")
        t_b = Tenant(name="Tenant B", slug="rank18-b")
        session.add_all([t_a, t_b])
        await session.flush()

        pw = hash_password(PASSWORD)
        owner_a = User(
            tenant_id=t_a.id,
            email="owner@rank18.test",
            password_hash=pw,
            role="owner",
            token_version=1,
        )
        owner_b = User(
            tenant_id=t_b.id,
            email="owner_b@rank18.test",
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
        session.add_all([owner_a, owner_b, cam_a, cam_b])
        await session.commit()
        return {
            "t_a": t_a.id,
            "t_b": t_b.id,
            "owner_a": owner_a.id,
            "owner_b": owner_b.id,
            "cam_a": cam_a.id,
            "cam_b": cam_b.id,
        }


@pytest.fixture
async def ticket_env(tmp_path, monkeypatch):
    """Async SQLite + fakeredis + ASGI app fixture for Rank 18 tests."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rank18.db'}"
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
    monkeypatch.setattr(
        stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server)
    )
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


async def _login(client: AsyncClient, email: str = "owner@rank18.test") -> str:
    res = await client.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


# =========================================================================
# 1. Standardized claim binding across ALL 4 purposes
# =========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize("purpose", ["live", "stream", "preview", "whep"])
async def test_all_four_purposes_bind_complete_security_claims(ticket_env, purpose):
    """All 4 ticket purposes bind user, tenant, camera, audience, session_exp, and issued_at."""
    ids = ticket_env["ids"]
    main_redis = fakeredis.FakeRedis(server=ticket_env["main_server"])

    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        token = await _login(client)
        before = time.time()
        res = await client.post(
            "/api/stream/ticket",
            json={"camera_id": ids["cam_a"], "purpose": purpose},
            headers={"Authorization": f"Bearer {token}"},
        )
        after = time.time()
        assert res.status_code == 200, res.text
        ticket = res.json()["ticket"]

    raw = main_redis.get(f"{stream_api.TICKET_PREFIX}{ticket}")
    assert raw is not None
    payload = json.loads(raw)

    async with ticket_env["factory"]() as db:
        auth_sess = (
            await db.execute(
                select(AuthSession).where(AuthSession.user_id == ids["owner_a"])
            )
        ).scalar_one()
        expected_sess_exp = auth_sess.expires_at
        if expected_sess_exp.tzinfo is None:
            expected_sess_exp = expected_sess_exp.replace(tzinfo=timezone.utc)
        expected_sess_ts = expected_sess_exp.timestamp()

    assert payload["user_id"] == ids["owner_a"]
    assert payload["tenant_id"] == ids["t_a"]
    assert payload["camera_id"] == ids["cam_a"]
    assert payload["purpose"] == purpose
    assert payload["audience"] == f"stream:{purpose}"
    assert payload["role"] == "owner"
    assert payload["token_version"] == 1
    assert payload["sid"] == auth_sess.id
    assert isinstance(payload["exp"], (int, float)) and payload["exp"] > after
    assert isinstance(payload["session_exp"], (int, float))
    assert abs(payload["session_exp"] - expected_sess_ts) < 1.0
    assert isinstance(payload["issued_at"], (int, float))
    assert before - 1.0 <= payload["issued_at"] <= after + 1.0


@pytest.mark.asyncio
async def test_stateless_token_without_sid_still_emits_standardized_schema(ticket_env):
    """Tokens without sid still bind audience, exp, issued_at, and explicit null sid/session_exp."""
    ids = ticket_env["ids"]
    main_redis = fakeredis.FakeRedis(server=ticket_env["main_server"])
    token = create_access_token(
        user_id=ids["owner_a"],
        tenant_id=ids["t_a"],
        role="owner",
        token_version=1,
    )

    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        res = await client.post(
            "/api/stream/ticket",
            json={"camera_id": ids["cam_a"], "purpose": "whep"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 200
        ticket = res.json()["ticket"]

    payload = json.loads(main_redis.get(f"{stream_api.TICKET_PREFIX}{ticket}"))
    assert payload["audience"] == "stream:whep"
    assert payload["sid"] is None
    assert payload["session_exp"] is None
    assert isinstance(payload["exp"], (int, float))
    assert isinstance(payload["issued_at"], (int, float))


# =========================================================================
# 2. Redeem-time rejections: audience, purpose, camera, exp, session_exp, replay
# =========================================================================


def _base_payload(purpose: str = "live", **overrides: Any) -> dict[str, Any]:
    now = time.time()
    payload: dict[str, Any] = {
        "user_id": 1,
        "tenant_id": 1,
        "camera_id": 7,
        "purpose": purpose,
        "audience": f"stream:{purpose}",
        "role": "owner",
        "token_version": 1,
        "sid": 10,
        "exp": now + 600,
        "session_exp": now + 3600,
        "issued_at": now,
    }
    payload.update(overrides)
    return payload


def test_redeem_rejects_wrong_audience_purpose_camera_and_expiries(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=server))
    stream_api.local_tickets.clear()

    # Wrong audience -> 403
    for bad_aud in ("stream:preview", "stream:whep", "", None, "other"):
        t = stream_api.issue_ticket(_base_payload("live", audience=bad_aud))
        with pytest.raises(stream_api.TicketError) as exc:
            stream_api.redeem_ticket(t, 7, "live")
        assert exc.value.status_code == 403
        # Single-use ticket was burned on mismatch
        with pytest.raises(stream_api.TicketError) as exc2:
            stream_api.redeem_ticket(t, 7, "live")
        assert exc2.value.status_code == 401

    # Wrong purpose -> 403
    t_purpose = stream_api.issue_ticket(_base_payload("stream"))
    with pytest.raises(stream_api.TicketError) as exc:
        stream_api.redeem_ticket(t_purpose, 7, "live")
    assert exc.value.status_code == 403

    # Wrong camera_id -> 403
    t_cam = stream_api.issue_ticket(_base_payload("whep"))
    with pytest.raises(stream_api.TicketError) as exc:
        stream_api.redeem_ticket(t_cam, 8, "whep")
    assert exc.value.status_code == 403

    # Expired exp (now >= exp) -> 401
    now = time.time()
    for bad_exp in (now - 1.0, now, float("nan"), float("inf"), True, "soon"):
        t_exp = stream_api.issue_ticket(_base_payload("live", exp=bad_exp))
        with pytest.raises(stream_api.TicketError) as exc:
            stream_api.redeem_ticket(t_exp, 7, "live")
        assert exc.value.status_code == 401

    # Expired session_exp (now >= session_exp) -> 401
    for bad_sess_exp in (now - 1.0, now, float("nan"), float("inf"), False, "later"):
        t_sexp = stream_api.issue_ticket(_base_payload("whep", session_exp=bad_sess_exp))
        with pytest.raises(stream_api.TicketError) as exc:
            stream_api.redeem_ticket(t_sexp, 7, "whep")
        assert exc.value.status_code == 401


@pytest.mark.parametrize("purpose", ["live", "stream", "whep"])
def test_single_use_tickets_reject_replay(monkeypatch, purpose):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=server))
    stream_api.local_tickets.clear()

    ticket = stream_api.issue_ticket(_base_payload(purpose))
    redeemed = stream_api.redeem_ticket(ticket, 7, purpose)
    assert redeemed["audience"] == f"stream:{purpose}"
    with pytest.raises(stream_api.TicketError) as exc:
        stream_api.redeem_ticket(ticket, 7, purpose)
    assert exc.value.status_code == 401


# =========================================================================
# 3. Aligned Redis outage policy (live/whep always 503; production ALL 503)
# =========================================================================


@pytest.mark.parametrize("purpose", ["live", "whep"])
def test_redis_down_refuses_live_and_whep_on_issue_and_redeem(monkeypatch, purpose):
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: _RedisDown())
    stream_api.local_tickets.clear()

    with pytest.raises(stream_api.TicketError) as exc_issue:
        stream_api.issue_ticket(_base_payload(purpose))
    assert exc_issue.value.status_code == 503
    assert len(stream_api.local_tickets) == 0

    with pytest.raises(stream_api.TicketError) as exc_redeem:
        stream_api.redeem_ticket("a" * 43, 7, purpose)
    assert exc_redeem.value.status_code == 503


@pytest.mark.parametrize("purpose", ["live", "stream", "preview", "whep"])
def test_production_refuses_local_memory_fallback_for_all_purposes(monkeypatch, purpose):
    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: _RedisDown())
    stream_api.local_tickets.clear()

    # Pre-seed local store to prove production redeem never reads process memory.
    fake_ticket = "p" * 43
    stream_api.local_tickets.put(
        f"{stream_api.TICKET_PREFIX}{fake_ticket}",
        json.dumps(_base_payload(purpose)),
        60,
    )

    with pytest.raises(stream_api.TicketError) as exc_issue:
        stream_api.issue_ticket(_base_payload(purpose))
    assert exc_issue.value.status_code == 503

    with pytest.raises(stream_api.TicketError) as exc_redeem:
        stream_api.redeem_ticket(fake_ticket, 7, purpose)
    assert exc_redeem.value.status_code == 503

    stream_api.local_tickets.clear()


@pytest.mark.asyncio
async def test_ticket_api_returns_503_when_redis_down_for_whep_and_all_in_production(
    ticket_env, monkeypatch
):
    ids = ticket_env["ids"]
    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        token = await _login(client)
        monkeypatch.setattr(stream_api, "ticket_redis", lambda: _RedisDown())

        # Non-production: live & whep -> 503; stream & preview -> 200 (memory fallback)
        for p in ("live", "whep"):
            r = await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": p},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r.status_code == 503, f"expected 503 for {p}, got {r.status_code}"
        for p in ("stream", "preview"):
            r = await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": p},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r.status_code == 200

        # Production: ALL 4 purposes -> 503
        monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
        for p in ("live", "stream", "preview", "whep"):
            r = await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": p},
                headers={"Authorization": f"Bearer {token}"},
            )
            assert r.status_code == 503, f"expected production 503 for {p}, got {r.status_code}"


# =========================================================================
# 4. mediamtx_http_auth (WHEP) fail-closed DB revalidation & revocation races
# =========================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation,expected_status",
    [
        ("logout", 401),
        ("deactivated", 401),
        ("session_expired", 401),
        ("role_changed", 401),
        ("token_version_bumped", 401),
        ("camera_soft_deleted", 404),
        ("camera_cross_tenant", 404),
        ("db_operational_error", 503),
    ],
)
async def test_mediamtx_whep_auth_fails_closed_on_post_issuance_revocation_or_db_error(
    ticket_env, monkeypatch, mutation, expected_status
):
    """Revocation race: valid WHEP ticket rejected at MediaMTX auth if state changed or DB fails."""
    ids = ticket_env["ids"]
    factory = ticket_env["factory"]

    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        token = await _login(client)
        t_res = await client.post(
            "/api/stream/ticket",
            json={"camera_id": ids["cam_a"], "purpose": "whep"},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert t_res.status_code == 200
        whep_ticket = t_res.json()["ticket"]

        now_utc = datetime.now(timezone.utc)
        if mutation == "logout":
            lo = await client.post(
                "/api/auth/logout", headers={"Authorization": f"Bearer {token}"}
            )
            assert lo.status_code == 204
        elif mutation == "deactivated":
            async with factory() as db:
                await db.execute(
                    update(User).where(User.id == ids["owner_a"]).values(is_active=False)
                )
                await db.commit()
        elif mutation == "session_expired":
            async with factory() as db:
                await db.execute(
                    update(AuthSession)
                    .where(AuthSession.user_id == ids["owner_a"])
                    .values(expires_at=now_utc - timedelta(seconds=5))
                )
                await db.commit()
        elif mutation == "role_changed":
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
        elif mutation == "camera_cross_tenant":
            async with factory() as db:
                await db.execute(
                    update(Camera).where(Camera.id == ids["cam_a"]).values(tenant_id=ids["t_b"])
                )
                await db.commit()
        elif mutation == "db_operational_error":
            async def _boom(*_args: Any, **_kwargs: Any):
                raise OperationalError("SELECT 1", {}, Exception("db down"))

            monkeypatch.setattr(AsyncSession, "execute", _boom)

        auth_res = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{ids['cam_a']}",
                "action": "read",
                "protocol": "whep",
                "query": f"ticket={whep_ticket}",
                "ip": "172.28.0.10",
            },
        )
        assert auth_res.status_code == expected_status, auth_res.text


# =========================================================================
# 5. Revocation races across MJPEG, preview still, preview stream, WHEP, WS
# =========================================================================


@pytest.mark.asyncio
async def test_revocation_race_rejects_mjpeg_preview_and_whep_immediately(ticket_env):
    """Issue valid tickets -> logout -> all HTTP stream endpoints reject immediately."""
    ids = ticket_env["ids"]
    transient_sync = fakeredis.FakeRedis(server=ticket_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8valid-jpeg", ex=60)

    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        token = await _login(client)
        headers = {"Authorization": f"Bearer {token}"}

        t_stream = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "stream"},
                headers=headers,
            )
        ).json()["ticket"]
        t_preview = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "preview"},
                headers=headers,
            )
        ).json()["ticket"]
        t_whep = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "whep"},
                headers=headers,
            )
        ).json()["ticket"]

        # Confirm preview still works BEFORE logout.
        ok_still = await client.get(
            f"/api/stream/{ids['cam_a']}/preview", params={"ticket": t_preview}
        )
        assert ok_still.status_code == 200

        # Now user logs out (revoking AuthSession).
        lo = await client.post("/api/auth/logout", headers=headers)
        assert lo.status_code == 204

        # Every pre-issued ticket MUST fail closed immediately on connect!
        r_mjpeg = await client.get(f"/api/stream/{ids['cam_a']}", params={"ticket": t_stream})
        assert r_mjpeg.status_code == 401

        r_preview = await client.get(
            f"/api/stream/{ids['cam_a']}/preview", params={"ticket": t_preview}
        )
        assert r_preview.status_code == 401

        r_preview_stream = await client.get(
            f"/api/stream/{ids['cam_a']}/preview/stream", params={"ticket": t_preview}
        )
        assert r_preview_stream.status_code == 401

        r_whep = await client.post(
            "/api/internal/mediamtx/auth",
            json={
                "path": f"cam_{ids['cam_a']}",
                "action": "read",
                "protocol": "whep",
                "query": f"ticket={t_whep}",
                "ip": "172.28.0.10",
            },
        )
        assert r_whep.status_code == 401


@pytest.mark.asyncio
async def test_preview_still_fails_closed_on_db_error(ticket_env, monkeypatch):
    """GET /api/stream/{id}/preview fails closed with 503 on DB OperationalError."""
    ids = ticket_env["ids"]
    transient_sync = fakeredis.FakeRedis(server=ticket_env["transient_server"])
    transient_sync.set(legacy_frame_key(ids["cam_a"]), b"\xff\xd8valid-jpeg", ex=60)

    async with AsyncClient(
        transport=ASGITransport(app=ticket_env["app"]), base_url="http://test"
    ) as client:
        token = await _login(client)
        t_preview = (
            await client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "preview"},
                headers={"Authorization": f"Bearer {token}"},
            )
        ).json()["ticket"]

        async def _boom(*_args: Any, **_kwargs: Any):
            raise OperationalError("SELECT 1", {}, Exception("db outage"))

        monkeypatch.setattr(AsyncSession, "execute", _boom)
        res = await client.get(
            f"/api/stream/{ids['cam_a']}/preview", params={"ticket": t_preview}
        )
        assert res.status_code == 503


# =========================================================================
# 6. live._deadline respects min(exp, session_exp) + WS revocation race
# =========================================================================


def test_live_deadline_respects_min_of_exp_and_session_exp():
    now_wall = time.time()
    mono_before = time.monotonic()

    # session_exp earlier than exp -> deadline follows session_exp
    d_sess = live_api._deadline(
        {"issued_at": now_wall, "exp": now_wall + 900, "session_exp": now_wall + 12},
        max_hours=12.0,
    )
    remaining_sess = d_sess - mono_before
    assert 10.0 <= remaining_sess <= 13.0

    # exp earlier than session_exp -> deadline follows exp
    d_exp = live_api._deadline(
        {"issued_at": now_wall, "exp": now_wall + 15, "session_exp": now_wall + 3600},
        max_hours=12.0,
    )
    remaining_exp = d_exp - mono_before
    assert 13.0 <= remaining_exp <= 16.0

    # max_hours cap earlier than both -> deadline follows cap
    d_cap = live_api._deadline(
        {"issued_at": now_wall, "exp": now_wall + 900, "session_exp": now_wall + 3600},
        max_hours=5.0 / 3600.0,
    )
    remaining_cap = d_cap - mono_before
    assert 3.0 <= remaining_cap <= 6.0

    # Non-finite / bool session_exp ignored safely without crashing
    d_safe = live_api._deadline(
        {"issued_at": now_wall, "exp": now_wall + 20, "session_exp": float("nan")},
        max_hours=12.0,
    )
    assert 18.0 <= (d_safe - mono_before) <= 21.0


def test_ws_revocation_race_and_session_exp_deadline(tmp_path, monkeypatch):
    """WS /ws/live rejects ticket when revoked before connect and honors session_exp deadline."""
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'rank18_ws.db'}"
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
    monkeypatch.setattr(
        stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=main_server)
    )
    monkeypatch.setattr(
        live_api, "_main_redis", lambda: fakeredis.FakeRedis(server=main_server)
    )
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
    monkeypatch.setattr(live_api, "load_config", lambda: config)

    try:
        with TestClient(app) as client:
            # 1. Revocation race: issue live ticket -> logout -> connect -> closed 4401 immediately
            login = client.post(
                "/api/auth/login",
                json={"email": "owner@rank18.test", "password": PASSWORD},
            )
            assert login.status_code == 200
            token = login.json()["access_token"]
            headers = {"Authorization": f"Bearer {token}"}

            t_res = client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "live"},
                headers=headers,
            )
            assert t_res.status_code == 200
            live_ticket = t_res.json()["ticket"]

            lo = client.post("/api/auth/logout", headers=headers)
            assert lo.status_code == 204

            with pytest.raises(WebSocketDisconnect) as exc:
                with client.websocket_connect(
                    f"/ws/live/{ids['cam_a']}?ticket={live_ticket}", headers=ORIGIN
                ) as ws:
                    ws.receive_json()
            assert exc.value.code == 4401

            # 2. session_exp earlier than exp caps WS lifetime and closes cleanly with 4000
            login2 = client.post(
                "/api/auth/login",
                json={"email": "owner@rank18.test", "password": PASSWORD},
            )
            token2 = login2.json()["access_token"]
            headers2 = {"Authorization": f"Bearer {token2}"}

            # Shorten the active AuthSession expires_at to 1.5s from now before minting ticket.
            async def _shorten_session():
                async with factory() as db:
                    await db.execute(
                        update(AuthSession)
                        .where(
                            AuthSession.user_id == ids["owner_a"],
                            AuthSession.revoked_at.is_(None),
                        )
                        .values(
                            expires_at=datetime.now(timezone.utc) + timedelta(seconds=1.5)
                        )
                    )
                    await db.commit()

            asyncio.run(_shorten_session())
            t2_res = client.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": "live"},
                headers=headers2,
            )
            assert t2_res.status_code == 200
            ticket2 = t2_res.json()["ticket"]

            with client.websocket_connect(
                f"/ws/live/{ids['cam_a']}?ticket={ticket2}", headers=ORIGIN
            ) as ws:
                hello = ws.receive_json()
                assert hello["t"] == "hello"
                assert hello["expires_in"] <= 1.6
                closed_code = None
                for _ in range(30):
                    msg = ws.receive()
                    if msg.get("type") == "websocket.close":
                        closed_code = int(msg.get("code", 1000))
                        break
                assert closed_code == 4000
    finally:
        reset_identity_engine()
        app.dependency_overrides.clear()
        live_relay.reset_hub()
        asyncio.run(engine.dispose())
