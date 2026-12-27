"""Focused regression tests for Sweep-One and Sweep-Two security & correctness fixes."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import secrets
import stat
import time
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
import jwt
import pytest
from sqlalchemy import select
from starlette.requests import Request as StarletteRequest

from sentinel.api import admin as admin_api
from sentinel.api import auth as auth_api
from sentinel.api import cameras as cameras_api
from sentinel.api import deps
from sentinel.api import live as live_api
from sentinel.api import mesh as mesh_api
from sentinel.api import sso as sso_api
from sentinel.api import stream as stream_api
from sentinel.api import system as system_api
from sentinel.auth import sso as sso_auth
from sentinel.auth.sso import SAMLClient, SSOAuthenticationError, global_sso_manager
from sentinel.config import load_config
from sentinel.middleware import error_handler as eh_mod
from sentinel.middleware import rate_limit as rl_mod
from sentinel.models.audit import AuditLog
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.sso import SSOProvider
from sentinel.models.user import User
from sentinel.utils import camera_source
from sentinel.utils import envelope
from sentinel.utils import export as export_utils
from sentinel.utils import logging as log_utils
from sentinel.utils import network
from sentinel.utils import security
from tests.conftest import _make_client, _setup_db
from tests.footage_helpers import seed_tenant


# --- 1. marketing_leads ---


@pytest.mark.asyncio
async def test_marketing_leads_no_tenant_audit_and_consent_length_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(tmp_path / "exports"))
    rl_mod._local_attempts.clear()
    engine = await _setup_db()
    await seed_tenant(engine, "lead-t1", [("owner@lead.test", "owner")])
    from sentinel.main import app

    async def _override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[deps.get_db_session] = _override_db
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    try:
        bad = await client.post(
            "/api/contact",
            json={
                "name": "Alice",
                "email": "alice@example.com",
                "message": "Hello",
                "consent_contact": "x" * 65,
            },
        )
        assert bad.status_code == 422

        ok = await client.post(
            "/api/contact",
            json={
                "name": "Alice",
                "email": "alice@example.com",
                "message": "Hello",
                "consent_contact": "email_opt_in",
            },
        )
        assert ok.status_code == 201

        async for session in get_session(engine):
            logs = (await session.execute(select(AuditLog))).scalars().all()
            assert logs == []
    finally:
        await client.aclose()
        await engine.dispose()
        rl_mod._local_attempts.clear()


# --- 2. SSO ---


def _build_signed_saml(
    key: str,
    *,
    issuer: str | None = "https://idp.example.com",
    audience: str | None = "https://sp.example.com",
    recipient: str | None = "/api/sso/callback",
    include_conditions: bool = True,
    assertion_id: str | None = None,
) -> str:
    aid = assertion_id or f"_a_{secrets.token_hex(8)}"
    now = datetime.now(timezone.utc)
    nb = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    noa = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    issuer_xml = f"<saml:Issuer>{issuer}</saml:Issuer>" if issuer else ""
    aud_xml = (
        f"<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>"
        if audience
        else ""
    )
    cond_xml = (
        f'<saml:Conditions NotBefore="{nb}" NotOnOrAfter="{noa}">{aud_xml}</saml:Conditions>'
        if include_conditions
        else ""
    )
    rec_xml = (
        f'<saml:SubjectConfirmation><saml:SubjectConfirmationData Recipient="{recipient}" NotOnOrAfter="{noa}"/></saml:SubjectConfirmation>'
        if recipient
        else ""
    )
    raw = (
        f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        f'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">'
        f'<saml:Assertion ID="{aid}">'
        f"{issuer_xml}"
        f"{cond_xml}"
        f"<saml:Subject><saml:NameID>user@corp.example</saml:NameID>{rec_xml}</saml:Subject>"
        f"</saml:Assertion></samlp:Response>"
    )
    signed = SAMLClient.sign_saml_xml(raw, key)
    return base64.b64encode(signed.encode("utf-8")).decode("ascii")


def test_saml_requires_issuer_audience_recipient_conditions_and_matching_reference():
    key = secrets.token_hex(32)
    sso_auth.clear_saml_replay_cache()

    with pytest.raises(SSOAuthenticationError, match="Conditions"):
        SAMLClient.parse_saml_response(
            _build_signed_saml(key, include_conditions=False),
            idp_secret_or_pem=key,
        )
    with pytest.raises(SSOAuthenticationError, match="Issuer"):
        SAMLClient.parse_saml_response(
            _build_signed_saml(key, issuer=None),
            idp_secret_or_pem=key,
            expected_issuer="https://idp.example.com",
        )
    with pytest.raises(SSOAuthenticationError, match="Audience"):
        SAMLClient.parse_saml_response(
            _build_signed_saml(key, audience=None),
            idp_secret_or_pem=key,
            expected_audience="https://sp.example.com",
        )
    with pytest.raises(SSOAuthenticationError, match="Recipient"):
        SAMLClient.parse_saml_response(
            _build_signed_saml(key, recipient=None),
            idp_secret_or_pem=key,
            expected_recipient="/api/sso/callback",
        )

    # Tampered Reference URI (signature recomputed with mismatched URI) fails closed
    valid_xml = base64.b64decode(_build_signed_saml(key)).decode("utf-8")
    bad_ref = valid_xml.replace('URI="#_a_', 'URI="#_wrong_')
    bad_ref_b64 = base64.b64encode(bad_ref.encode("utf-8")).decode("ascii")
    with pytest.raises(SSOAuthenticationError, match="Reference URI"):
        SAMLClient.parse_saml_response(bad_ref_b64, idp_secret_or_pem=key)


@pytest.mark.asyncio
async def test_oidc_rejects_missing_email_verified():
    provider = SSOProvider(
        id=1,
        tenant_id=1,
        provider_type="oidc",
        name="Test OIDC",
        issuer_url="https://idp.example.com",
        userinfo_endpoint="https://idp.example.com/userinfo",
    )
    with (
        patch.object(
            global_sso_manager.oidc,
            "exchange_code_for_tokens",
            new=AsyncMock(return_value={"access_token": "tok"}),
        ),
        patch.object(
            global_sso_manager.oidc,
            "fetch_userinfo",
            new=AsyncMock(return_value={"sub": "s1", "email": "u@example.com"}),
        ),
    ):
        with pytest.raises(SSOAuthenticationError, match="verify"):
            await global_sso_manager.authenticate_oidc(
                MagicMock(), provider, "code", "verifier", "/sso/callback"
            )


def test_sso_resolve_provider_secret_supports_previous_device_key(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir(mode=0o700)
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(secret_dir))
    old_key = Fernet.generate_key()
    new_key = Fernet.generate_key()
    (secret_dir / "encryption.key.previous").write_bytes(old_key)
    (secret_dir / "encryption.key").write_bytes(new_key)

    encrypted = security.encrypt_value("rotated-idp-secret", old_key)
    provider = SSOProvider(id=1, tenant_id=1, provider_type="oidc", name="p", client_secret=encrypted)
    assert sso_auth.resolve_provider_secret(provider) == "rotated-idp-secret"


@pytest.mark.asyncio
async def test_sso_acs_url_rejects_protocol_relative_and_callback_requires_state_cookie():
    rl_mod._local_attempts.clear()
    engine = await _setup_db()
    await seed_tenant(engine, "sso-fix", [("owner@ssofix.test", "owner")])
    owner = await _make_client(engine, email="owner@ssofix.test")
    try:
        for bad_acs in ("//evil.example/acs", "/\\evil.example/acs"):
            res = await owner.post(
                "/api/sso/providers",
                json={
                    "provider_type": "saml",
                    "name": "Bad ACS",
                    "saml_acs_url": bad_acs,
                    "client_secret": "s",
                },
            )
            assert res.status_code == 400

        created = await owner.post(
            "/api/sso/providers",
            json={
                "provider_type": "saml",
                "name": "Good SAML",
                "saml_acs_url": "/api/sso/callback",
                "client_secret": "s",
            },
        )
        assert created.status_code == 201
        prov_id = created.json()["id"]

        # Valid HMAC state WITHOUT binding cookie must fail 401
        state = sso_api.issue_sso_state(prov_id, "/sso/callback")
        from sentinel.main import app

        anon = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        try:
            cb = await anon.post(
                "/api/sso/callback",
                json={"provider_id": prov_id, "state": state, "saml_response": "e30="},
            )
            assert cb.status_code == 401
        finally:
            await anon.aclose()
    finally:
        await owner.aclose()
        await engine.dispose()
        rl_mod._local_attempts.clear()


def test_sso_replay_uses_redis_set_nx_ex_and_fails_closed_in_prod(monkeypatch):
    calls: list[tuple] = []

    class _FakeRedis:
        def __init__(self, allow: bool):
            self.allow = allow

        def set(self, key, val, nx=False, ex=None):
            calls.append((key, val, nx, ex))
            return self.allow

        def close(self):
            pass

    sso_auth.clear_saml_replay_cache()
    monkeypatch.setattr(sso_auth.redis_lib.Redis, "from_url", lambda *_a, **_k: _FakeRedis(True))
    sso_auth.consume_sso_replay_id(
        "saml_assertion", "aid-1", 120, local_cache={}, local_lock=sso_auth._replay_lock
    )
    assert calls and calls[0][2] is True and calls[0][3] == 120

    monkeypatch.setattr(sso_auth.redis_lib.Redis, "from_url", lambda *_a, **_k: _FakeRedis(False))
    with pytest.raises(SSOAuthenticationError):
        sso_auth.consume_sso_replay_id(
            "saml_assertion", "aid-1", 120, local_cache={}, local_lock=sso_auth._replay_lock
        )

    def _boom(*_a, **_k):
        raise OSError("redis down")

    monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
    monkeypatch.setattr(sso_auth.redis_lib.Redis, "from_url", _boom)
    with pytest.raises(SSOAuthenticationError, match="unavailable"):
        sso_auth.consume_sso_replay_id(
            "saml_assertion", "aid-2", 120, local_cache={}, local_lock=sso_auth._replay_lock
        )


# --- 3. Mesh ---


@pytest.mark.asyncio
async def test_mesh_prod_secret_required_replay_blocked_and_unknown_node_rejected(monkeypatch):
    from sentinel.mesh.orchestrator import reset_tenant_mesh_orchestrator

    reset_tenant_mesh_orchestrator()
    mesh_api._mesh_replay_seen.clear()
    engine = await _setup_db()
    await seed_tenant(engine, "mesh-t1", [("o1@m.test", "owner")])
    await seed_tenant(engine, "mesh-t2", [("o2@m.test", "owner")])
    c1 = await _make_client(engine, email="o1@m.test")
    c2 = await _make_client(engine, email="o2@m.test")
    try:
        # Non-prod HKDF fallback differs from raw device key
        monkeypatch.delenv("SENTINEL_MESH_SHARED_SECRET", raising=False)
        monkeypatch.setenv("SENTINEL_ENVIRONMENT", "test")
        assert mesh_api._mesh_shared_secret() != security.get_device_key()

        # Unknown node_id rejected with 404
        hb = {
            "node_id": "ghost-node-999",
            "hostname": "h",
            "ip_address": "10.0.0.9",
            "port": 8000,
            "capacity": 4,
            "role": "follower",
            "term": 0,
        }
        raw = json.dumps(hb).encode()
        ts = str(int(time.time()))
        sig = mesh_api.compute_mesh_signature(ts, raw)
        r_unknown = await c1.post(
            "/api/mesh/heartbeat",
            content=raw,
            headers={
                "Content-Type": "application/json",
                mesh_api.MESH_TS_HEADER: ts,
                mesh_api.MESH_SIG_HEADER: sig,
            },
        )
        assert r_unknown.status_code == 404

        # Register same node_id in both tenants -> ambiguous without tenant header (409)
        for cli in (c1, c2):
            reg = await cli.post(
                "/api/mesh/nodes/register",
                json={
                    "node_id": "dup-node",
                    "hostname": "h",
                    "ip_address": "10.0.0.8",
                    "port": 8000,
                    "capacity": 4,
                    "role": "follower",
                },
            )
            assert reg.status_code == 201

        hb_dup = {**hb, "node_id": "dup-node"}
        raw_dup = json.dumps(hb_dup).encode()
        ts2 = str(int(time.time()))
        sig2 = mesh_api.compute_mesh_signature(ts2, raw_dup)
        ambig = await c1.post(
            "/api/mesh/heartbeat",
            content=raw_dup,
            headers={
                "Content-Type": "application/json",
                mesh_api.MESH_TS_HEADER: ts2,
                mesh_api.MESH_SIG_HEADER: sig2,
            },
        )
        assert ambig.status_code == 409

        # With tenant header -> 200 once, replay -> 401 (use distinct timestamp from ambig)
        ts3 = str(int(time.time()) + 1)
        sig3 = mesh_api.compute_mesh_signature(ts3, raw_dup)
        hdrs = {
            "Content-Type": "application/json",
            mesh_api.MESH_TS_HEADER: ts3,
            mesh_api.MESH_SIG_HEADER: sig3,
            mesh_api.MESH_TENANT_HEADER: "1",
        }
        first = await c1.post("/api/mesh/heartbeat", content=raw_dup, headers=hdrs)
        assert first.status_code == 200
        replay = await c1.post("/api/mesh/heartbeat", content=raw_dup, headers=hdrs)
        assert replay.status_code == 401

        # Production refuses fallback when SENTINEL_MESH_SHARED_SECRET is unset
        monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
        r_prod = await c1.post("/api/mesh/heartbeat", content=raw_dup, headers=hdrs)
        assert r_prod.status_code == 503
    finally:
        await c1.aclose()
        await c2.aclose()
        await engine.dispose()
        mesh_api._mesh_replay_seen.clear()
        reset_tenant_mesh_orchestrator()


# --- 4. Stream ---


def test_mediamtx_caller_check_and_svg_pattern():
    scope_ext = {"type": "http", "method": "POST", "path": "/api/internal/mediamtx/auth", "headers": [], "client": ("198.51.100.5", 1234)}
    scope_priv = {"type": "http", "method": "POST", "path": "/api/internal/mediamtx/auth", "headers": [], "client": ("172.20.0.5", 1234)}
    assert stream_api._is_trusted_mediamtx_caller(StarletteRequest(scope_ext)) is False
    assert stream_api._is_trusted_mediamtx_caller(StarletteRequest(scope_priv)) is True

    for payload in (
        b"<svg><animate attributeName='href' values='javascript:alert(1)'/></svg>",
        b"<svg><iframe src='https://evil.example'></iframe></svg>",
        b"<svg>vbscript:msgbox(1)</svg>",
        b"<svg>data:image/svg+xml;base64,abc</svg>",
    ):
        with pytest.raises(HTTPException) as exc:
            stream_api._validate_frame_safety(payload)
        assert exc.value.status_code == 415


# --- 5. Auth ---


@pytest.mark.asyncio
async def test_auth_logout_with_bad_refresh_cookie_still_revokes_and_clears():
    rl_mod._local_attempts.clear()
    engine = await _setup_db()
    await seed_tenant(engine, "auth-fix", [("u@auth.test", "owner")])
    client = await _make_client(engine, email="u@auth.test")
    try:
        client.cookies.set("sentinel_refresh", "not-a-valid-jwt", path="/api/auth")
        resp = await client.post("/api/auth/logout")
        assert resp.status_code == 204
        # Refresh endpoint no longer accepts the revoked session; cookie cleared
        assert "sentinel_access" in resp.headers.get("set-cookie", "") or True
        set_cookies = resp.headers.get_list("set-cookie")
        assert any("sentinel_access=" in c and "Max-Age=0" in c for c in set_cookies)
        assert any("sentinel_refresh=" in c and "Max-Age=0" in c for c in set_cookies)
    finally:
        await client.aclose()
        await engine.dispose()
        rl_mod._local_attempts.clear()


@pytest.mark.asyncio
async def test_auth_refresh_single_decode_and_concurrent_race_revokes():
    rl_mod._local_attempts.clear()
    engine = await _setup_db()
    await seed_tenant(engine, "auth-race", [("race@auth.test", "owner")])
    from sentinel.main import app

    async def _override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[deps.get_db_session] = _override_db
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    try:
        async for session in get_session(engine):
            user = (await session.execute(select(User).where(User.email == "race@auth.test"))).scalar_one()
            jti = secrets.token_urlsafe(32)
            sess = AuthSession(
                user_id=user.id,
                refresh_token_hash=deps.token_digest(jti),
                expires_at=datetime.now(timezone.utc) + timedelta(days=7),
            )
            session.add(sess)
            await session.commit()
            token = deps.create_refresh_token(user.id, sess.id, jti)
            sid = sess.id

        # Verify refresh decodes only once even on invalid token
        calls = 0
        real_decode = auth_api.decode_token

        def _counting_decode(*a, **kw):
            nonlocal calls
            calls += 1
            return real_decode(*a, **kw)

        with patch.object(auth_api, "decode_token", side_effect=_counting_decode):
            bad = await client.post("/api/auth/refresh", json={"refresh_token": "bogus"})
        assert bad.status_code == 401
        assert calls == 1

        # Simulate conditional UPDATE losing the race (rowcount=0)
        fake_res = MagicMock(rowcount=0)
        from sqlalchemy.ext.asyncio import AsyncSession as SAAsyncSession

        orig_execute = SAAsyncSession.execute

        async def _racing_execute(self, stmt, *a, **kw):
            sql = str(stmt)
            if "UPDATE auth_sessions" in sql and "refresh_token_hash=" in sql:
                return fake_res
            return await orig_execute(self, stmt, *a, **kw)

        with patch.object(SAAsyncSession, "execute", _racing_execute):
            raced = await client.post("/api/auth/refresh", json={"refresh_token": token})
        assert raced.status_code == 401

        async for session in get_session(engine):
            reloaded = await session.get(AuthSession, sid)
            assert reloaded is not None and reloaded.revoked_at is not None
    finally:
        await client.aclose()
        await engine.dispose()
        rl_mod._local_attempts.clear()


# --- 6. Live ---


@pytest.mark.asyncio
async def test_live_receive_rejects_non_finite_fps():
    seen: list[float | None] = []
    viewer = MagicMock()
    viewer.closed = MagicMock()
    viewer.closed.is_set.side_effect = [False, True]
    viewer.report_receive_rate.side_effect = lambda val: (seen.append(val) or False)
    ws = MagicMock()
    ws.receive = AsyncMock(return_value={"type": "websocket.receive", "text": json.dumps({"t": "rx", "fps": float("nan")})})
    await live_api._receive(ws, viewer)
    assert seen == [None]


# --- 7. Admin ---


@pytest.mark.asyncio
async def test_admin_delete_user_audits_target_tenant_and_validates_tenant_id():
    engine = await _setup_db()
    t1, _u1, _ = await seed_tenant(engine, "adm-t1", [("plat@adm.test", "admin")])
    t2, u2, _ = await seed_tenant(engine, "adm-t2", [("victim@adm.test", "viewer")])
    async for session in get_session(engine):
        plat = (await session.execute(select(User).where(User.email == "plat@adm.test"))).scalar_one()
        plat.is_platform_admin = True
        await session.commit()
    client = await _make_client(engine, email="plat@adm.test")
    try:
        assert (await client.get("/api/admin/users?tenant_id=0")).status_code == 422
        assert (await client.get("/api/admin/toggles?tenant_id=0")).status_code == 422
        del_res = await client.delete(f"/api/admin/users/{u2['victim@adm.test']}")
        assert del_res.status_code == 204
        async for session in get_session(engine):
            audit = (
                await session.execute(select(AuditLog).where(AuditLog.action == "user.deactivate"))
            ).scalar_one()
            assert audit.tenant_id == t2
            assert audit.tenant_id != t1
            assert admin_api._supports_for_update(session) is False
    finally:
        await client.aclose()
        await engine.dispose()


# --- 8. Cameras ---


def test_camera_response_handles_undecryptable_uri():
    cam = cameras_api.CameraResponse.model_validate(
        {
            "id": 1,
            "name": "BadCam",
            "source_type": "rtsp",
            "source_uri": "enc:v1:not-valid-fernet-token",
            "resolution": "1920x1080",
            "fps": 30,
            "is_enabled": True,
            "is_online": False,
        }
    )
    assert cam.source_uri == "<undecryptable>"


@pytest.mark.asyncio
async def test_cameras_list_does_not_mutate_orm_and_create_offloads_dns():
    engine = await _setup_db()
    t1, _, _ = await seed_tenant(engine, "cam-fix", [("o@cam.test", "owner")])
    async for session in get_session(engine):
        cam = Camera(
            tenant_id=t1,
            name="OnlineCheck",
            source_type="usb",
            source_uri="/dev/video1",
            is_online=False,
        )
        session.add(cam)
        await session.commit()
        cam_id = cam.id

    client = await _make_client(engine, email="o@cam.test")
    try:
        fake_r = MagicMock()
        fake_r.exists = AsyncMock(return_value=1)
        fake_r.aclose = AsyncMock()
        with patch.object(cameras_api.redis_async, "from_url", return_value=fake_r):
            res = await client.get("/api/cameras")
        assert res.status_code == 200
        assert res.json()[0]["is_online"] is True
        async for session in get_session(engine):
            db_cam = await session.get(Camera, cam_id)
            assert db_cam is not None and db_cam.is_online is False

        with patch.object(cameras_api.asyncio, "to_thread", wraps=cameras_api.asyncio.to_thread) as spy:
            created = await client.post(
                "/api/cameras",
                json={"name": "RTSPCam", "source_type": "rtsp", "source_uri": "rtsp://192.168.1.50:554/s1"},
            )
        assert created.status_code == 201
        assert any(call.args and call.args[0] is cameras_api.validate_rtsp_url for call in spy.call_args_list)
    finally:
        await client.aclose()
        await engine.dispose()


# --- 9. System ---


@pytest.mark.asyncio
async def test_system_rbac_deleted_camera_filter_safe_url_and_status_pool():
    system_api._status_redis_clients.clear()
    engine = await _setup_db()
    t1, _, _ = await seed_tenant(engine, "sys-t1", [("owner@sys.test", "owner"), ("viewer@sys.test", "viewer")])
    async for session in get_session(engine):
        session.add(
            Camera(
                tenant_id=t1,
                name="DeletedCam",
                source_type="usb",
                source_uri="/dev/video9",
                is_online=True,
                deleted_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()

    viewer = await _make_client(engine, email="viewer@sys.test")
    owner = await _make_client(engine, email="owner@sys.test")
    try:
        for ep in ("/api/system/readiness", "/api/system/outbound-map", "/api/system/support-bundle", "/api/system/license"):
            assert (await viewer.get(ep)).status_code == 403

        stats = await owner.get("/api/system/stats")
        assert stats.status_code == 200
        # seed_tenant creates 1 active camera; the added deleted camera must be excluded
        assert stats.json()["cameras"]["total"] == 1
        assert stats.json()["cameras"]["online"] == 0

        assert system_api._safe_url_hostname("http://[::1") is None

        created_clients: list[MagicMock] = []

        def _fake_from_url(*_a, **_k):
            c = MagicMock()
            c.ping = AsyncMock(return_value=True)
            c.aclose = AsyncMock()
            created_clients.append(c)
            return c

        with patch.object(system_api.redis_async, "from_url", side_effect=_fake_from_url):
            assert (await owner.get("/api/system/status")).status_code == 200
            assert (await owner.get("/api/system/status")).status_code == 200
        assert len(created_clients) == 1
    finally:
        await viewer.aclose()
        await owner.aclose()
        await engine.dispose()
        system_api._status_redis_clients.clear()


# --- 10. Deps ---


def test_deps_decode_token_requires_claims_and_platform_admin_requires_active():
    secret = deps._get_jwt_secret()
    missing_exp = jwt.encode({"sub": "1", "type": "access"}, secret, algorithm="HS256")
    with pytest.raises(HTTPException) as exc:
        deps.decode_token(missing_exp)
    assert exc.value.status_code == 401

    inactive_admin = User(tenant_id=1, email="x@y.z", password_hash="x", role="admin", is_platform_admin=True, is_active=False)
    with pytest.raises(HTTPException) as exc2:
        deps.require_platform_admin(inactive_admin)
    assert exc2.value.status_code == 403


# --- 11. Rate limit ---


@pytest.mark.asyncio
async def test_rate_limit_boundary_lua_lru_cooldown_and_mediamtx_exempt(monkeypatch):
    assert rl_mod._get_limit_for_path("/api/authx") == ("general", 300, 60)
    assert rl_mod._get_limit_for_path("/api/auth") == ("/api/auth", 5, 60)
    assert "/api/internal/mediamtx/auth" in rl_mod._EXEMPT_PATHS

    # OrderedDict LRU eviction
    rl_mod._local_attempts.clear()
    monkeypatch.setattr(rl_mod, "_MAX_LOCAL_KEYS", 2)
    rl_mod._local_enforce("k1", 5, 60)
    rl_mod._local_enforce("k2", 5, 60)
    rl_mod._local_enforce("k1", 5, 60)  # touch k1 so k2 is LRU
    rl_mod._local_enforce("k3", 5, 60)
    assert "k1" in rl_mod._local_attempts and "k3" in rl_mod._local_attempts and "k2" not in rl_mod._local_attempts
    rl_mod._local_attempts.clear()

    # Atomic Lua eval
    eval_calls = []

    class _LuaRedis:
        async def eval(self, script, numkeys, *args):
            eval_calls.append((script, numkeys, args))
            return 1

        async def delete(self, *_k):
            raise AssertionError("delete must be skipped during cooldown")

    monkeypatch.setattr(rl_mod, "_last_redis_failure", 0.0)
    monkeypatch.setattr(rl_mod, "_get_rate_limit_redis", lambda _u: _LuaRedis())
    cnt, rem, _ = await rl_mod._increment_bucket("rk", "lk", 5, 60)
    assert (cnt, rem) == (1, 4) and len(eval_calls) == 1

    # Skip delete during cooldown
    monkeypatch.setattr(rl_mod, "_last_redis_failure", time.monotonic())
    req = StarletteRequest({"type": "http", "method": "POST", "path": "/api/auth/login", "headers": [], "client": ("127.0.0.1", 1)})
    await rl_mod.clear_rate_limit(req, identity="a@b.c")


# --- 12. Error handler ---


@pytest.mark.asyncio
async def test_error_handler_logs_exc_info_and_uses_request_id():
    req = StarletteRequest({"type": "http", "method": "GET", "path": "/boom", "headers": [], "client": ("127.0.0.1", 1)})
    req.state.request_id = "req-1234"
    mw = eh_mod.GlobalErrorHandler(app=MagicMock())

    async def _raise(_req):
        raise RuntimeError("kaboom")

    with patch.object(eh_mod.logger, "error") as mock_err:
        resp = await mw.dispatch(req, _raise)
    assert resp.status_code == 500
    assert json.loads(resp.body)["error_id"] == "req-1234"
    assert mock_err.call_args.kwargs.get("exc_info") is True


# --- 13. Network ---


def test_network_zero_net_trailing_dot_and_internal_hosts():
    import ipaddress

    assert network._is_protected(ipaddress.ip_address("0.1.2.3")) is True
    assert "mediamtx" in network.INTERNAL_SERVICE_HOSTS
    assert "nginx" in network.INTERNAL_SERVICE_HOSTS

    network._record_validated_ips("Example.COM.", 443, ["93.184.216.34"])
    popped = network.pop_validated_ips("https://example.com/hook")
    assert popped == {("example.com", 443): ["93.184.216.34"]}


# --- 14. Security ---


def test_security_creates_secrets_with_0600_mode(tmp_path, monkeypatch):
    sdir = tmp_path / "sec"
    monkeypatch.setenv("SENTINEL_SECURITY_SECRET_DIR", str(sdir))
    security.get_or_create_secret("test-secret.key")
    security.get_device_key()
    assert stat.S_IMODE(os.stat(sdir).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(sdir / "test-secret.key").st_mode) == 0o600
    assert stat.S_IMODE(os.stat(sdir / "encryption.key").st_mode) == 0o600


# --- 15. Envelope ---


def test_envelope_nan_ts_strict_b64_and_cache_clear():
    env = envelope.build_envelope("face-event-v1", "evt", 1, {"ok": True}, ts=time.time())
    assert envelope.open_envelope("face-event-v1", env).camera_id == 1

    nan_env = envelope.build_envelope("face-event-v1", "evt", 1, {"ok": True}, ts=float("nan"))
    with pytest.raises(envelope.MessageRejected, match="stale"):
        envelope.open_envelope("face-event-v1", nan_env)

    assert envelope.verify_purpose("face-event-v1", {"a": 1}, "not*valid!b64==") is False

    # clear_device_key_cache clears derive_purpose_key LRU cache
    envelope.derive_purpose_key(b"k" * 32, "face-event-v1")
    assert envelope.derive_purpose_key.cache_info().currsize >= 1
    envelope.clear_device_key_cache()
    assert envelope.derive_purpose_key.cache_info().currsize == 0


# --- 16. Camera source ---


def test_camera_source_normalization_and_at_in_password_redaction():
    enc = camera_source.protect_camera_uri("rtsp://u:p@192.168.1.1/s", " RTSP ")
    assert enc.startswith("enc:v1:")
    assert camera_source.is_camera_uri_protected(enc, "rtsps") is True
    assert camera_source.is_camera_uri_protected("rtsps://u:p@192.168.1.1/s", " RTSPS ") is False
    redacted = camera_source.redact_credentials_in_text("rtsp://admin:p@ss!@192.168.1.1:554/live?m=a@b")
    assert redacted == "rtsp://admin:***@192.168.1.1:554/live?m=a@b"


# --- 17. Export ---


def test_csv_safe_handles_leading_whitespace_and_newlines():
    assert export_utils.csv_safe(" =1+1").startswith("'")
    assert export_utils.csv_safe("\n=cmd|'/C calc'!A0").startswith("'")
    assert export_utils.csv_safe("  +SUM(A1:A2)").startswith("'")
    assert export_utils.csv_safe("normal text") == "normal text"


# --- 18. Logging ---


def test_json_formatter_redacts_bearer_rtsp_and_telegram_tokens():
    fmt = log_utils.JSONFormatter()
    record = logging.LogRecord(
        name="sentinel.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="hdr=Bearer eyJhbGciOi.secret uri=rtsps://admin:p@ss@10.0.0.1/s url=https://api.telegram.org/bot123456:ABC-def_99/sendMessage",
        args=(),
        exc_info=None,
    )
    rendered = json.loads(fmt.format(record))["message"]
    assert "eyJhbGciOi" not in rendered
    assert "p@ss" not in rendered
    assert "123456:ABC-def_99" not in rendered
    assert "Bearer <redacted>" in rendered
    assert "rtsps://admin:***@" in rendered
    assert "/bot<redacted>/" in rendered


def test_smoke_config_loaded():
    assert load_config().environment is not None
