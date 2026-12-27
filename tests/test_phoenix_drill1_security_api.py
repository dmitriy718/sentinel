"""Phoenix Drill #1 — Adversarial API, AuthN/SSO, AuthZ/IDOR & Middleware Security Regression Suite."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
import time
from typing import Any
from unittest.mock import AsyncMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from sentinel.api.deps import create_access_token, get_db_session
from sentinel.auth.sso import OIDCClient, SAMLClient, SSOAuthenticationError
from sentinel.gpu_runtime.nvml_governor import get_default_nvml_governor
from sentinel.gpu_runtime.voi_scheduler import VOI_SCHEDULE_REDIS_KEY, VOI_TRAJECTORIES_REDIS_KEY
from sentinel.gpu_runtime.vram_ledger import LEDGER_REDIS_KEY
from sentinel.main import app
import sentinel.middleware.rate_limit as rate_limit_mod
from sentinel.models.alert import Alert
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.pattern import PatternCameraSettings
from sentinel.models.s3_archive import S3ArchiveConfig
from sentinel.models.sso import SSOProvider
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.plugins.registry import global_plugin_registry
from sentinel.security.hardware_rot import global_evidence_signer
from sentinel.security.sei_watermark import global_sei_watermarker
from sentinel.services.nl_search import embed_text
from sentinel.services.stream_simulator import global_virtual_stream_simulator
from sentinel.utils.security import decrypt_value, get_device_key, hash_password


def _dyn_password() -> str:
    """Generate a dynamic policy-compliant password with zero static literals."""
    return f"Px!9{secrets.token_urlsafe(16)}Aa1#"


@pytest.fixture
async def multi_tenant_env(tmp_path, monkeypatch):
    """Provision two isolated tenants, two owners in Tenant A, viewer, admin, platform admin, and cameras."""
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(tmp_path / "clips"))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(tmp_path / "exports"))
    monkeypatch.setenv("SENTINEL_STORAGE__MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("SENTINEL_REDIS__URL", "redis://127.0.0.1:59999/0")
    (tmp_path / "models").mkdir(parents=True, exist_ok=True)
    (tmp_path / "clips").mkdir(parents=True, exist_ok=True)
    (tmp_path / "exports").mkdir(parents=True, exist_ok=True)

    rate_limit_mod._local_attempts.clear()

    db_file = tmp_path / "phoenix_drill1.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    pw = _dyn_password()
    pw_hash = hash_password(pw)

    ids: dict[str, int] = {}
    tokens: dict[str, str] = {}

    async for session in get_session(engine):
        t1 = Tenant(name="Alpha Corp", slug="alpha-corp")
        t2 = Tenant(name="Bravo Corp", slug="bravo-corp")
        session.add_all([t1, t2])
        await session.flush()

        owner1 = User(tenant_id=t1.id, email="owner1@alpha.test", password_hash=pw_hash, role="owner", is_active=True)
        owner2 = User(tenant_id=t1.id, email="owner2@alpha.test", password_hash=pw_hash, role="owner", is_active=True)
        admin1 = User(tenant_id=t1.id, email="admin1@alpha.test", password_hash=pw_hash, role="admin", is_active=True)
        viewer1 = User(tenant_id=t1.id, email="viewer1@alpha.test", password_hash=pw_hash, role="viewer", is_active=True)
        plat_admin = User(
            tenant_id=t1.id,
            email="plat@alpha.test",
            password_hash=pw_hash,
            role="admin",
            is_active=True,
            is_platform_admin=True,
        )
        owner_b = User(tenant_id=t2.id, email="owner@bravo.test", password_hash=pw_hash, role="owner", is_active=True)
        session.add_all([owner1, owner2, admin1, viewer1, plat_admin, owner_b])
        await session.flush()

        cam_a1 = Camera(
            tenant_id=t1.id,
            name="Alpha Entry",
            source_type="rtsp",
            source_uri="rtsp://192.168.10.11:554/live",
        )
        cam_a_shadow = Camera(
            tenant_id=t1.id,
            name="Alpha Shadow Cam",
            source_type="rtsp",
            source_uri="rtsp://192.168.10.12:554/live",
        )
        cam_b1 = Camera(
            tenant_id=t2.id,
            name="Bravo Vault",
            source_type="rtsp",
            source_uri="rtsp://192.168.20.11:554/live",
        )
        session.add_all([cam_a1, cam_a_shadow, cam_b1])
        await session.flush()

        session.add(
            PatternCameraSettings(
                camera_id=cam_a_shadow.id,
                tenant_id=t1.id,
                enabled=True,
                shadow=True,
                sensitivity="standard",
                patterns_json={},
            )
        )

        prof_a1 = CameraProfile(camera_id=cam_a1.id, name="Restricted", template="restricted_area", is_active=True)
        prof_b1 = CameraProfile(camera_id=cam_b1.id, name="Restricted", template="restricted_area", is_active=True)
        session.add_all([prof_a1, prof_b1])
        await session.flush()

        alert_a = Alert(
            tenant_id=t1.id,
            camera_id=cam_a1.id,
            alert_type="intrusion",
            severity="high",
            confidence=0.93,
            created_at=datetime.now(timezone.utc),
        )
        alert_b = Alert(
            tenant_id=t2.id,
            camera_id=cam_b1.id,
            alert_type="intrusion",
            severity="critical",
            confidence=0.96,
            created_at=datetime.now(timezone.utc),
        )
        session.add_all([alert_a, alert_b])
        await session.commit()

        ids = {
            "t1": t1.id,
            "t2": t2.id,
            "owner1": owner1.id,
            "owner2": owner2.id,
            "admin1": admin1.id,
            "viewer1": viewer1.id,
            "plat_admin": plat_admin.id,
            "owner_b": owner_b.id,
            "cam_a1": cam_a1.id,
            "cam_a_shadow": cam_a_shadow.id,
            "cam_b1": cam_b1.id,
            "prof_a1": prof_a1.id,
            "prof_b1": prof_b1.id,
            "alert_a": alert_a.id,
            "alert_b": alert_b.id,
        }
        for key, u in (
            ("owner1", owner1),
            ("owner2", owner2),
            ("admin1", admin1),
            ("viewer1", viewer1),
            ("plat_admin", plat_admin),
            ("owner_b", owner_b),
        ):
            tokens[key] = create_access_token(
                user_id=u.id,
                tenant_id=u.tenant_id,
                role=u.role,
                token_version=u.token_version,
                is_platform_admin=u.is_platform_admin,
            )

    async def _override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = _override_db

    def make_client(role_key: str | None = None, *, base_url: str = "http://test") -> AsyncClient:
        headers = {}
        if role_key is not None:
            headers["Authorization"] = f"Bearer {tokens[role_key]}"
        return AsyncClient(transport=ASGITransport(app=app), base_url=base_url, headers=headers)

    yield {
        "engine": engine,
        "ids": ids,
        "tokens": tokens,
        "password": pw,
        "make_client": make_client,
        "tmp_path": tmp_path,
    }

    app.dependency_overrides.clear()
    rate_limit_mod._local_attempts.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_sso_oidc_mock_fallback_eliminated_state_bound_and_secret_encrypted(multi_tenant_env):
    """CRITICAL S2-1 & S2-12: OIDC rejects IdP 400 (zero mock token fallback), validates HMAC state, encrypts secret."""
    dyn_secret = secrets.token_hex(24)

    class _FakeResp400:
        status_code = 400
        text = '{"error":"invalid_grant"}'

        def json(self):
            return {"error": "invalid_grant"}

    stub_provider = SSOProvider(
        id=999,
        tenant_id=multi_tenant_env["ids"]["t1"],
        name="Stub IdP",
        provider_type="oidc",
        issuer_url="https://idp.alpha.test",
        token_endpoint="https://idp.alpha.test/oauth/token",
        userinfo_endpoint="https://idp.alpha.test/oauth/userinfo",
        client_id="client-alpha",
        client_secret=dyn_secret,
    )

    with patch("httpx.AsyncClient.post", new=AsyncMock(return_value=_FakeResp400())):
        with pytest.raises(SSOAuthenticationError):
            await OIDCClient.exchange_code_for_tokens(
                stub_provider,
                code="bad-code",
                redirect_uri="http://test/sso/callback",
                code_verifier=secrets.token_urlsafe(48),
            )

    with patch("httpx.AsyncClient.get", new=AsyncMock(return_value=_FakeResp400())):
        with pytest.raises(SSOAuthenticationError):
            await OIDCClient.fetch_userinfo(
                stub_provider,
                access_token=secrets.token_urlsafe(24),
            )

    async with multi_tenant_env["make_client"]("owner1") as client:
        create_res = await client.post(
            "/api/sso/providers",
            json={
                "name": "Alpha Okta",
                "provider_type": "oidc",
                "issuer_url": "https://idp.alpha.test",
                "token_endpoint": "https://idp.alpha.test/oauth/token",
                "userinfo_endpoint": "https://idp.alpha.test/oauth/userinfo",
                "client_id": "alpha-oidc-id",
                "client_secret": dyn_secret,
                "allowed_domains": ["alpha.test"],
            },
        )
        assert create_res.status_code == 201
        provider_id = create_res.json()["id"]

    # Verify client_secret is Fernet-encrypted at rest in DB (never stored in plaintext)
    async for session in get_session(multi_tenant_env["engine"]):
        provider_row = await session.get(SSOProvider, provider_id)
        assert provider_row is not None
        assert provider_row.client_secret != dyn_secret
        assert provider_row.client_secret.startswith("gAAAA")
        assert decrypt_value(provider_row.client_secret, get_device_key()) == dyn_secret

    async with multi_tenant_env["make_client"](None) as anon:
        # Open redirect on authorize must be rejected
        bad_redir = await anon.get(
            f"/api/sso/authorize/{provider_id}",
            params={"redirect_uri": "https://evil.attacker.tld/callback"},
        )
        assert bad_redir.status_code == 400

        authz = await anon.get(
            f"/api/sso/authorize/{provider_id}",
            params={"redirect_uri": "/sso/callback"},
        )
        assert authz.status_code == 200
        issued_state = authz.json()["state"]

        # Forged state on callback must fail with 401
        forged_cb = await anon.post(
            "/api/sso/callback",
            json={
                "provider_id": provider_id,
                "code": "valid-looking-code",
                "redirect_uri": "/sso/callback",
                "state": "forged-state-token",
            },
        )
        assert forged_cb.status_code == 401

        # IdP 400 on callback must fail with generic 401 (never leaking raw exception details)
        class _MockIdPClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, *args, **kwargs):
                return _FakeResp400()

        with patch("sentinel.auth.sso.httpx.AsyncClient", new=_MockIdPClient):
            failed_cb = await anon.post(
                "/api/sso/callback",
                json={
                    "provider_id": provider_id,
                    "code": "attacker-invalid-code",
                    "code_verifier": secrets.token_urlsafe(48),
                    "redirect_uri": "/sso/callback",
                    "state": issued_state,
                },
            )
        assert failed_cb.status_code == 401
        assert failed_cb.json()["detail"] == "SSO authentication failed"


@pytest.mark.asyncio
async def test_saml_xxe_oversize_unsigned_expired_and_replay_rejected(multi_tenant_env):
    """CRITICAL S2-1: SAML parser defeats XXE/DOCTYPE, >131KB DoS, unsigned XML, expiry, and assertion replay."""
    saml_key = secrets.token_hex(32)

    # 1. XXE / DOCTYPE rejected before XML parse
    xxe_xml = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<Response ID="_xxe"><Assertion ID="_a1"><NameID>&xxe;</NameID></Assertion></Response>'
    )
    with pytest.raises(SSOAuthenticationError, match="DTD"):
        SAMLClient.parse_saml_response(base64.b64encode(xxe_xml.encode()).decode(), idp_secret_or_pem=saml_key)

    # 2. Oversized > 131072 payload rejected
    huge_payload = "A" * 135_000
    with pytest.raises(SSOAuthenticationError, match="maximum"):
        SAMLClient.parse_saml_response(huge_payload, idp_secret_or_pem=saml_key)

    # 3. Unsigned SAML assertion rejected with SSOAuthenticationError
    now = datetime.now(timezone.utc)
    nb = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    noa = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    assertion_id = f"_assert_{secrets.token_hex(8)}"
    unsigned_xml = (
        f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        f'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{assertion_id}">'
        f'<saml:Assertion ID="{assertion_id}">'
        f'<saml:Conditions NotBefore="{nb}" NotOnOrAfter="{noa}" />'
        f'<saml:Subject><saml:NameID>sso.user@alpha.test</saml:NameID></saml:Subject>'
        f"</saml:Assertion></samlp:Response>"
    )
    with pytest.raises(SSOAuthenticationError):
        SAMLClient.parse_saml_response(base64.b64encode(unsigned_xml.encode()).decode(), idp_secret_or_pem=saml_key)

    # 4. Expired NotOnOrAfter rejected even when validly signed
    past_nb = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    past_noa = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    exp_id = f"_exp_{secrets.token_hex(8)}"
    expired_xml = SAMLClient.sign_saml_xml(
        f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        f'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{exp_id}">'
        f'<saml:Assertion ID="{exp_id}">'
        f'<saml:Conditions NotBefore="{past_nb}" NotOnOrAfter="{past_noa}" />'
        f'<saml:Subject><saml:NameID>sso.user@alpha.test</saml:NameID></saml:Subject>'
        f"</saml:Assertion></samlp:Response>",
        saml_key,
    )
    with pytest.raises(SSOAuthenticationError, match="expired"):
        SAMLClient.parse_saml_response(base64.b64encode(expired_xml.encode()).decode(), idp_secret_or_pem=saml_key)

    # 5. Valid signed SAML succeeds once, and replay of same Assertion ID is rejected!
    signed_xml = SAMLClient.sign_saml_xml(unsigned_xml, saml_key)
    signed_b64 = base64.b64encode(signed_xml.encode()).decode()
    claims = SAMLClient.parse_saml_response(signed_b64, idp_secret_or_pem=saml_key)
    assert claims["email"] == "sso.user@alpha.test"
    with pytest.raises(SSOAuthenticationError, match="replay"):
        SAMLClient.parse_saml_response(signed_b64, idp_secret_or_pem=saml_key)


@pytest.mark.asyncio
async def test_trust_byok_forgery_and_cross_tenant_provenance_blocked(multi_tenant_env, monkeypatch):
    """CRITICAL S2-2 & S1-13: /api/trust/verify blocks BYOK public-key injection & cross-tenant manifests."""
    ids = multi_tenant_env["ids"]
    payload_bytes = b"authentic-video-frame-bytes"
    legit_manifest = global_evidence_signer.create_evidence_manifest(
        tenant_id=ids["t1"],
        evidence_type="video_clip",
        payload_bytes=payload_bytes,
    )

    # Attacker generates their own Ed25519 keypair and signs a forged manifest injecting their public_key_pem (BYOK)
    attacker_priv = Ed25519PrivateKey.generate()
    attacker_pub_pem = (
        attacker_priv.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    forged_evidence = dict(legit_manifest["evidence"])
    forged_evidence["payload_sha256"] = hashlib.sha256(b"tampered-footage").hexdigest()
    canonical = json.dumps(forged_evidence, sort_keys=True, separators=(",", ":")).encode()
    forged_sig = base64.b64encode(attacker_priv.sign(canonical)).decode()
    byok_manifest = {
        "manifest_version": "1.0",
        "evidence": forged_evidence,
        "signature": {
            "algorithm": "Ed25519",
            "value_base64": forged_sig,
            "public_key_pem": attacker_pub_pem,
        },
    }

    async with multi_tenant_env["make_client"]("owner1") as c_a:
        res_byok = await c_a.post("/api/trust/verify", json={"manifest": byok_manifest})
        assert res_byok.status_code == 200
        assert res_byok.json()["valid"] is False
        assert "Untrusted public key" in res_byok.json()["message"]

        res_ok = await c_a.post(
            "/api/trust/verify",
            json={
                "manifest": legit_manifest,
                "payload_base64": base64.b64encode(payload_bytes).decode(),
            },
        )
        assert res_ok.status_code == 200 and res_ok.json()["valid"] is True

        # SEI clip verification rejects clip watermarked for Tenant B's camera
        h264_sample = b"\x00\x00\x00\x01\x67\x42\x00\x1e" + b"\x00\x00\x00\x01\x65\x88\x84\x21"
        watermarked_b = global_sei_watermarker.watermark_frame(
            h264_sample, camera_id=ids["cam_b1"]
        )
        sei_cross = await c_a.post(
            "/api/trust/provenance/verify-clip",
            json={"clip_base64": base64.b64encode(watermarked_b).decode()},
        )
        assert sei_cross.status_code in (403, 404)

        # OwnerApprovalKey cap <= 5 + DELETE revocation
        from sentinel.api.provenance import compute_owner_key_action_digest

        created_key_ids: list[str] = []
        created_priv_keys: list[Ed25519PrivateKey] = []
        for idx in range(5):
            kp = Ed25519PrivateKey.generate()
            pem = (
                kp.public_key()
                .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
                .decode()
            )
            payload: dict = {"algorithm": "Ed25519", "public_key_b64": pem, "label": f"YubiKey-{idx}"}
            if created_priv_keys:
                unauthed_kr = await c_a.post("/api/trust/provenance/owner-keys", json=payload)
                assert unauthed_kr.status_code == 403
                digest_hex = compute_owner_key_action_digest(
                    "owner_key.enroll",
                    ids["t1"],
                    ids["owner1"],
                    {"algorithm": "Ed25519", "public_key_b64": pem},
                )
                payload["authorizing_signature_b64"] = base64.b64encode(
                    created_priv_keys[0].sign(bytes.fromhex(digest_hex))
                ).decode()
                payload["authorizing_key_id"] = created_key_ids[0]
            kr = await c_a.post(
                "/api/trust/provenance/owner-keys",
                json=payload,
            )
            assert kr.status_code == 200
            created_key_ids.append(kr.json()["key_id"])
            created_priv_keys.append(kp)

        kp6 = Ed25519PrivateKey.generate()
        pem6 = (
            kp6.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )
        kr6 = await c_a.post(
            "/api/trust/provenance/owner-keys",
            json={"algorithm": "Ed25519", "public_key_b64": pem6, "label": "Overflow"},
        )
        assert kr6.status_code == 409

        unauth_del_kr = await c_a.delete(f"/api/trust/provenance/owner-keys/{created_key_ids[0]}")
        assert unauth_del_kr.status_code == 403
        rev_digest_hex = compute_owner_key_action_digest(
            "owner_key.revoke",
            ids["t1"],
            ids["owner1"],
            {"key_id": created_key_ids[0]},
        )
        rev_sig = base64.b64encode(
            created_priv_keys[0].sign(bytes.fromhex(rev_digest_hex))
        ).decode()
        del_kr = await c_a.request(
            "DELETE",
            f"/api/trust/provenance/owner-keys/{created_key_ids[0]}",
            json={"authorizing_signature_b64": rev_sig, "authorizing_key_id": created_key_ids[0]},
        )
        assert del_kr.status_code == 200 and del_kr.json()["revoked"] is True

        # Issue ws-ticket as owner1, verify owner2 cannot consume owner1's ticket
        t_res = await c_a.post(
            "/api/trust/provenance/ws-ticket",
            json={"scope": "provenance_stream", "alert_id": ids["alert_a"]},
        )
        assert t_res.status_code == 200
        ws_ticket = t_res.json()["ticket"]

        # Production fail-closed 503 when Redis is unreachable
        monkeypatch.setenv("SENTINEL_ENVIRONMENT", "production")
        try:
            prod_ticket_res = await c_a.post(
                "/api/trust/provenance/ws-ticket",
                json={"scope": "provenance_stream", "alert_id": ids["alert_a"]},
            )
            assert prod_ticket_res.status_code == 503
        finally:
            monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    async with multi_tenant_env["make_client"]("owner2") as c_a2:
        wrong_user = await c_a2.post(
            "/api/trust/provenance/ws-ticket/consume",
            json={"ticket": ws_ticket, "expected_scope": "provenance_stream"},
        )
        assert wrong_user.status_code in (401, 403)

    # Tenant B cannot verify Tenant A's manifest -> 403
    async with multi_tenant_env["make_client"]("owner_b") as c_b:
        cross_verify = await c_b.post("/api/trust/verify", json={"manifest": legit_manifest})
        assert cross_verify.status_code == 403


@pytest.mark.asyncio
async def test_mesh_heartbeat_requires_platform_admin_or_hmac(multi_tenant_env, monkeypatch):
    """CRITICAL S2-3: /api/mesh/heartbeat rejects unauthenticated, tenant-owner, and stale-HMAC requests."""
    cluster_secret = secrets.token_hex(32)
    monkeypatch.setenv("SENTINEL_MESH_SHARED_SECRET", cluster_secret)

    node_id = f"edge-{secrets.token_hex(4)}"
    hb_payload = {
        "node_id": node_id,
        "hostname": "sentinel-edge-west",
        "ip_address": "10.20.30.40",
        "role": "worker",
        "cpu_percent": 21.0,
        "ram_percent": 38.0,
        "active_cameras_count": 2,
    }
    raw_body = json.dumps(hb_payload).encode("utf-8")

    # Register the peer node so tenant lookup succeeds (unknown node_ids are rejected with 404).
    async with multi_tenant_env["make_client"]("owner1") as c_owner_reg:
        reg = await c_owner_reg.post(
            "/api/mesh/nodes/register",
            json={
                "node_id": node_id,
                "hostname": "sentinel-edge-west",
                "ip_address": "10.20.30.40",
                "port": 8000,
                "capacity": 8,
                "role": "follower",
            },
        )
        assert reg.status_code == 201

    # 1. Unauthenticated -> 401
    async with multi_tenant_env["make_client"](None) as anon:
        r_unauth = await anon.post("/api/mesh/heartbeat", content=raw_body, headers={"Content-Type": "application/json"})
        assert r_unauth.status_code == 401

        # 2. Expired timestamp HMAC -> 401
        stale_ts = str(int(time.time()) - 300)
        stale_sig = hmac.new(
            cluster_secret.encode(), f"{stale_ts}.".encode() + raw_body, hashlib.sha256
        ).hexdigest()
        r_stale = await anon.post(
            "/api/mesh/heartbeat",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Sentinel-Mesh-Timestamp": stale_ts,
                "X-Sentinel-Mesh-Signature": stale_sig,
            },
        )
        assert r_stale.status_code == 401

        # 3. Valid HMAC within +-60s -> 200
        fresh_ts = str(int(time.time()))
        fresh_sig = hmac.new(
            cluster_secret.encode(), f"{fresh_ts}.".encode() + raw_body, hashlib.sha256
        ).hexdigest()
        r_ok = await anon.post(
            "/api/mesh/heartbeat",
            content=raw_body,
            headers={
                "Content-Type": "application/json",
                "X-Sentinel-Mesh-Timestamp": fresh_ts,
                "X-Sentinel-Mesh-Signature": fresh_sig,
            },
        )
        assert r_ok.status_code == 200 and r_ok.json()["status"] == "acknowledged"

    # 4. Non-platform-admin JWT without HMAC -> 401
    async with multi_tenant_env["make_client"]("owner1") as c_owner:
        r_non_plat = await c_owner.post("/api/mesh/heartbeat", json=hb_payload)
        assert r_non_plat.status_code == 401


@pytest.mark.asyncio
async def test_rate_limit_host_test_bypass_closed_csp_csrf_and_query_token_blocked(
    multi_tenant_env, monkeypatch
):
    """HIGH S2-6, S2-11, S2-14: Host: test cannot bypass RateLimitMiddleware; CSP/CSRF/?token= hardened."""
    tokens = multi_tenant_env["tokens"]

    # 1. Query param ?token= is ignored -> 401
    async with multi_tenant_env["make_client"](None) as anon:
        q_res = await anon.get(f"/api/cameras?token={tokens['owner1']}")
        assert q_res.status_code == 401

        # Check hardened CSP header (no fonts.googleapis.com / fonts.gstatic.com; connect-src 'self')
        csp = q_res.headers.get("content-security-policy", "")
        assert "fonts.googleapis.com" not in csp
        assert "fonts.gstatic.com" not in csp
        assert "connect-src 'self'" in csp
        assert "wss:" not in csp

    # 2. Cookie-authenticated mutating request with cross-site Origin header is blocked by CSRFOriginMiddleware (403)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://sentinel.appliance.local",
        cookies={"sentinel_access": tokens["owner1"]},
    ) as cookie_client:
        csrf_res = await cookie_client.post(
            "/api/cameras",
            headers={"Origin": "https://evil-attacker.example"},
            json={"name": "CSRF Cam", "source_type": "usb", "source_uri": "/dev/video0"},
        )
        assert csrf_res.status_code == 403
        assert "Cross-origin" in csrf_res.json()["detail"]

    # 3. When SENTINEL_ENV != 'test', sending Host: test MUST still enforce general rate limiting (429)!
    monkeypatch.setenv("SENTINEL_ENV", "production")
    monkeypatch.setattr(rate_limit_mod, "_DEFAULT_LIMIT", (3, 60))
    rate_limit_mod._local_attempts.clear()
    try:
        async with multi_tenant_env["make_client"]("owner1", base_url="http://test") as c_host_test:
            statuses = [
                (await c_host_test.get("/api/cameras", headers={"Host": "test"})).status_code
                for _ in range(5)
            ]
        assert 429 in statuses
    finally:
        rate_limit_mod._local_attempts.clear()
        monkeypatch.setenv("SENTINEL_ENV", "test")

    # 4. auth_limiter throttles /api/auth/refresh at 5 req / 60s -> 429
    rate_limit_mod._local_attempts.clear()
    async with multi_tenant_env["make_client"](None) as anon:
        refresh_codes = [
            (await anon.post("/api/auth/refresh", json={"refresh_token": secrets.token_urlsafe(24)})).status_code
            for _ in range(7)
        ]
    assert 429 in refresh_codes
    rate_limit_mod._local_attempts.clear()


@pytest.mark.asyncio
async def test_gpu_runtime_cross_tenant_and_viewer_shadow_filtering_and_non_mutating_nvml(
    multi_tenant_env,
):
    """S1-12 & S2-7: gpu_runtime filters foreign & shadow cameras, keeps GET /nvml non-mutating, gates export."""
    ids = multi_tenant_env["ids"]
    fake_ledger = {
        "total_budget_mb": 8192,
        "p2_open_cameras": [ids["cam_a1"], ids["cam_a_shadow"], ids["cam_b1"]],
        "p2_face_kernels_by_camera": {
            str(ids["cam_a1"]): 1,
            str(ids["cam_a_shadow"]): 2,
            str(ids["cam_b1"]): 4,
        },
        "recent_zeroization_receipts": [
            {"camera_id": ids["cam_a1"], "zeroed": True},
            {"camera_id": ids["cam_a_shadow"], "zeroed": True},
            {"camera_id": ids["cam_b1"], "zeroed": True},
        ],
    }
    fake_voi = {
        "lambda_price": 0.42,
        "actions": {
            str(ids["cam_a1"]): 2,
            str(ids["cam_a_shadow"]): 3,
            str(ids["cam_b1"]): 1,
        },
        "pinned_cameras": [ids["cam_a1"], ids["cam_a_shadow"], ids["cam_b1"]],
    }
    fake_traj = [
        {
            "tenant_id": ids["t1"],
            "camera_id": ids["cam_a1"],
            "kinematic_entropy": 0.5,
            "epistemic_sd": 0.2,
            "zone_risk": 0.8,
            "nvml_headroom": 0.7,
            "action_a": 2,
            "gpu_ms": 4.1,
            "alert_info_gain": 0.9,
        },
        {
            "tenant_id": ids["t2"],
            "camera_id": ids["cam_b1"],
            "kinematic_entropy": 0.9,
            "epistemic_sd": 0.9,
            "zone_risk": 0.9,
            "nvml_headroom": 0.1,
            "action_a": 3,
            "gpu_ms": 9.9,
            "alert_info_gain": 0.1,
        },
    ]

    async def _fake_redis_json(key: str) -> Any:
        if key == LEDGER_REDIS_KEY:
            return fake_ledger
        if key == VOI_SCHEDULE_REDIS_KEY:
            return fake_voi
        if key == VOI_TRAJECTORIES_REDIS_KEY:
            return fake_traj
        return None

    with patch("sentinel.api.gpu_runtime._read_redis_json", new=_fake_redis_json):
        # Owner in Tenant A sees cam_a1 + cam_a_shadow, NEVER cam_b1
        async with multi_tenant_env["make_client"]("owner1") as c_owner:
            led = (await c_owner.get("/api/system/gpu/ledger")).json()
            assert set(led["p2_open_cameras"]) == {ids["cam_a1"], ids["cam_a_shadow"]}
            assert str(ids["cam_b1"]) not in led["p2_face_kernels_by_camera"]
            assert led["p2_face_kernels_total"] == 3

            exp = await c_owner.get("/api/system/gpu/export-voi-trajectories")
            assert exp.status_code == 200
            assert exp.json()["count"] == 1
            assert exp.json()["trajectories"][0]["gpu_ms"] == 4.1

        # Viewer in Tenant A sees ONLY cam_a1 (shadow camera cam_a_shadow and Tenant B cam_b1 excluded!)
        async with multi_tenant_env["make_client"]("viewer1") as c_viewer:
            led_v = (await c_viewer.get("/api/system/gpu/ledger")).json()
            assert led_v["p2_open_cameras"] == [ids["cam_a1"]]
            assert list(led_v["p2_face_kernels_by_camera"].keys()) == [str(ids["cam_a1"])]
            voi_v = (await c_viewer.get("/api/system/gpu/voi-schedule")).json()
            assert list(voi_v["actions"].keys()) == [str(ids["cam_a1"])]
            assert voi_v["pinned_cameras"] == [ids["cam_a1"]]

            # Host-level GET /nvml is platform-admin only (non-platform-admin rejected with 403)
            assert (await c_viewer.get("/api/system/gpu/nvml")).status_code == 403

            # Viewer and Admin cannot export VoI trajectories (strict owner only!)
            assert (await c_viewer.get("/api/system/gpu/export-voi-trajectories")).status_code == 403

        async with multi_tenant_env["make_client"]("owner1") as c_owner_nvml:
            assert (await c_owner_nvml.get("/api/system/gpu/nvml")).status_code == 403

        # Platform admin reads /nvml and it must NOT mutate PID governor integral/prev_error state
        async with multi_tenant_env["make_client"]("plat_admin") as c_plat:
            gov = get_default_nvml_governor()
            before_integral = gov._integral
            nvml_res = await c_plat.get("/api/system/gpu/nvml")
            assert nvml_res.status_code == 200
            assert gov._integral == before_integral

        async with multi_tenant_env["make_client"]("admin1") as c_admin:
            assert (await c_admin.get("/api/system/gpu/export-voi-trajectories")).status_code == 403


@pytest.mark.asyncio
async def test_multi_tenant_idor_and_rbac_across_onvif_simulator_rules_reid_acoustic_cellular(
    multi_tenant_env,
):
    """HIGH S2-9: Cross-tenant camera/alert IDORs and viewer write attempts fail closed BEFORE side effects."""
    ids = multi_tenant_env["ids"]
    cam_b1 = ids["cam_b1"]
    cam_a1 = ids["cam_a1"]

    # Start simulator on a virtual Tenant B camera (and confirm physical RTSP cam_b1 is blocked with 409)
    async with multi_tenant_env["make_client"]("owner_b") as c_b:
        phys_block = await c_b.post(
            "/api/simulator/start",
            json={"camera_id": cam_b1, "scenario": "perimeter_intrusion", "fps": 15, "width": 640, "height": 360},
        )
        assert phys_block.status_code == 409
        sim_cam_b = await c_b.post(
            "/api/cameras",
            json={"name": "Bravo Sim Cam", "source_type": "simulator", "source_uri": "virtual://bravo.local/sim"},
        )
        assert sim_cam_b.status_code == 201
        sim_cam_b_id = sim_cam_b.json()["id"]
        start_b = await c_b.post(
            "/api/simulator/start",
            json={"camera_id": sim_cam_b_id, "scenario": "perimeter_intrusion", "fps": 15, "width": 640, "height": 360},
        )
        assert start_b.status_code == 200

    try:
        # Tenant A owner attempts cross-tenant stop/PTZ/rules/reid/acoustic/cellular against Tenant B's camera & alert
        async with multi_tenant_env["make_client"]("owner1") as c_a:
            # 1. Simulator stop MUST return 404 BEFORE stopping Tenant B's active simulation!
            stop_cross = await c_a.post("/api/simulator/stop", json={"camera_id": sim_cam_b_id})
            assert stop_cross.status_code == 404
            assert global_virtual_stream_simulator.is_active(sim_cam_b_id) is True

            # 2. ONVIF PTZ move/presets against Tenant B camera -> 404; /probe redacts password
            assert (
                await c_a.post(f"/api/onvif/cameras/{cam_b1}/ptz/move", json={"pan_speed": 0.5})
            ).status_code == 404
            assert (await c_a.get(f"/api/onvif/cameras/{cam_b1}/ptz/presets")).status_code == 404
            probe_secret = secrets.token_urlsafe(12)
            probe_res = await c_a.post(
                "/api/onvif/probe",
                json={"ip_address": "192.168.10.50", "port": 80, "username": "admin", "password": probe_secret},
            )
            assert probe_res.status_code == 200
            assert probe_secret not in json.dumps(probe_res.json())
            assert "admin:***@" in probe_res.json()["streams"]["main"]["rtsp_uri"]

            # 3. Rules cross-tenant camera -> 404; deep AST > 8 levels -> 422
            assert (
                await c_a.post(
                    "/api/rules/graphs",
                    json={"camera_id": cam_b1, "name": "Cross", "graph_ast": {"type": "AND", "children": []}},
                )
            ).status_code == 404
            deep_ast: dict[str, Any] = {"type": "zone_presence", "zone": "Z1"}
            for _ in range(10):
                deep_ast = {"type": "AND", "child": deep_ast}
            assert (
                await c_a.post(
                    "/api/rules/graphs",
                    json={"camera_id": cam_a1, "name": "TooDeep", "graph_ast": deep_ast},
                )
            ).status_code == 422

            # 4. ReID cross-tenant camera & alert -> 404; oversized >1024 feature_vector -> 422; topology partitioned
            assert (
                await c_a.post(
                    "/api/reid/ingest",
                    json={"camera_id": cam_b1, "feature_vector": [0.1] * 128},
                )
            ).status_code == 404
            assert (
                await c_a.post(
                    "/api/reid/ingest",
                    json={
                        "camera_id": cam_a1,
                        "feature_vector": [0.1] * 128,
                        "metadata": {"alert_id": ids["alert_b"]},
                    },
                )
            ).status_code == 404
            assert (
                await c_a.post("/api/reid/match", json={"feature_vector": [0.1] * 1025})
            ).status_code == 422
            assert (
                await c_a.post(
                    "/api/reid/topology",
                    json={"from_camera_id": cam_a1, "to_camera_id": cam_b1},
                )
            ).status_code == 404
            assert (
                await c_a.post(
                    "/api/reid/topology",
                    json={"from_camera_id": cam_a1, "to_camera_id": ids["cam_a_shadow"]},
                )
            ).status_code == 200

            # 5. Acoustic cross-tenant camera & correlated_alert_id -> 404
            pcm_b64 = base64.b64encode(b"\x00\x01" * 200).decode()
            assert (
                await c_a.post(
                    "/api/acoustic/analyze",
                    json={"camera_id": cam_b1, "audio_pcm_base64": pcm_b64},
                )
            ).status_code == 404
            assert (
                await c_a.post(
                    "/api/acoustic/analyze",
                    json={
                        "camera_id": cam_a1,
                        "audio_pcm_base64": pcm_b64,
                        "correlated_alert_id": ids["alert_b"],
                    },
                )
            ).status_code == 404

            # 6. Cellular request-clip cross-tenant camera or cross-tenant alert -> 404
            assert (
                await c_a.post(
                    "/api/cellular/request-clip",
                    json={"camera_id": cam_b1, "alert_id": ids["alert_a"]},
                )
            ).status_code == 404
            assert (
                await c_a.post(
                    "/api/cellular/request-clip",
                    json={"camera_id": cam_a1, "alert_id": ids["alert_b"]},
                )
            ).status_code == 404

        # Tenant B sees 0 topology edges from Tenant A!
        async with multi_tenant_env["make_client"]("owner_b") as c_b:
            assert (await c_b.get("/api/reid/topology")).json()["total"] == 0

        # Viewer RBAC: mutating routes return 403
        async with multi_tenant_env["make_client"]("viewer1") as c_v:
            assert (await c_v.post("/api/onvif/discover")).status_code == 403
            assert (
                await c_v.post("/api/rules/evaluate", json={"camera_id": cam_a1, "graph_ast": {"type": "AND"}, "tracks": []})
            ).status_code == 403
            assert (
                await c_v.post("/api/reid/ingest", json={"camera_id": cam_a1, "feature_vector": [0.2] * 32})
            ).status_code == 403
            assert (
                await c_v.post("/api/cellular/request-clip", json={"camera_id": cam_a1, "alert_id": ids["alert_a"]})
            ).status_code == 403
    finally:
        global_virtual_stream_simulator.stop_simulation(sim_cam_b_id)


@pytest.mark.asyncio
async def test_zones_pattern_exclusion_dual_owner_gating_and_cumulative_area_cap(multi_tenant_env):
    """HIGH S2-10: POST /api/zones gates pattern_exclusion via dual-owner approval & enforces cumulative < 0.80."""
    ids = multi_tenant_env["ids"]

    # Tenant A has 2 active owners (owner1 & owner2): creating a 45% pattern_exclusion zone returns 202 Pending!
    zone1_body = {
        "profile_id": ids["prof_a1"],
        "camera_id": ids["cam_a1"],
        "name": "Loading Dock Exclusion 1",
        "zone_type": "pattern_exclusion",
        "polygon": [[0.0, 0.0], [0.9, 0.0], [0.9, 0.5], [0.0, 0.5]],  # Area = 0.45
        "config": {"patterns": ["contact_impulse"]},
    }
    with patch("sentinel.api.zones.profile_is_supported", return_value=True):
        async with multi_tenant_env["make_client"]("owner1") as c_o1:
            r1 = await c_o1.post("/api/zones", json=zone1_body)
            assert r1.status_code == 202
            req_id = r1.json()["change_request"]["id"]

        # Second owner approves -> inline execution creates the zone!
        async with multi_tenant_env["make_client"]("owner2") as c_o2:
            appr = await c_o2.post(f"/api/footage/changes/{req_id}/approve")
            assert appr.status_code == 200
            assert appr.json()["status"] == "executed"

        # Now active exclusion area is 0.45. Adding a second 0.40 zone (cumulative 0.85 >= 0.80) MUST fail with 422!
        zone2_body = {
            "profile_id": ids["prof_a1"],
            "camera_id": ids["cam_a1"],
            "name": "Loading Dock Exclusion 2",
            "zone_type": "pattern_exclusion",
            "polygon": [[0.0, 0.5], [0.8, 0.5], [0.8, 1.0], [0.0, 1.0]],  # Area = 0.40 (total 0.85)
            "config": {"patterns": ["contact_impulse"]},
        }
        async with multi_tenant_env["make_client"]("owner1") as c_o1:
            r2 = await c_o1.post("/api/zones", json=zone2_body)
            assert r2.status_code == 422
            assert "80%" in r2.json()["detail"]


@pytest.mark.asyncio
async def test_s3_and_ha_bridge_encryption_at_rest_ssrf_and_dual_owner_delete_local(multi_tenant_env):
    """HIGH S2-8 & S2-12: S3 & MQTT secrets encrypted at rest, SSRF rejected, delete_local_after_upload gated."""
    s3_key_id = f"AKIA{secrets.token_hex(8).upper()}"
    s3_secret = secrets.token_urlsafe(24)
    mqtt_pw = secrets.token_urlsafe(20)

    # Viewer blocked from S3 config (403)
    async with multi_tenant_env["make_client"]("viewer1") as c_v:
        assert (await c_v.get("/api/s3-archive/config")).status_code == 403
        assert (await c_v.get("/api/ha-bridge/config")).status_code == 403

    async with multi_tenant_env["make_client"]("owner1") as c_o1:
        # 1. Cloud metadata SSRF & loopback endpoint_url rejected (400)
        for unsafe_ep in ("http://169.254.169.254/latest/meta-data", "http://127.0.0.1:9000"):
            ssrf_res = await c_o1.put(
                "/api/s3-archive/config",
                json={
                    "endpoint_url": unsafe_ep,
                    "bucket_name": "alpha-archive",
                    "region_name": "us-east-1",
                    "access_key_id": s3_key_id,
                    "secret_access_key": s3_secret,
                    "delete_local_after_upload": False,
                },
            )
            assert ssrf_res.status_code == 400

        # 2. Valid offline test endpoint stores Fernet-encrypted secret_access_key_enc
        ok_s3 = await c_o1.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": "https://s3.alpha.internal:9000",
                "bucket_name": "alpha-archive",
                "region_name": "us-east-1",
                "access_key_id": s3_key_id,
                "secret_access_key": s3_secret,
                "delete_local_after_upload": False,
            },
        )
        assert ok_s3.status_code == 200

        # 3. Enabling delete_local_after_upload=True with 2 owners returns 202 Pending dual-owner approval!
        del_local_res = await c_o1.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": "https://s3.alpha.internal:9000",
                "bucket_name": "alpha-archive",
                "region_name": "us-east-1",
                "access_key_id": s3_key_id,
                "secret_access_key": s3_secret,
                "delete_local_after_upload": True,
            },
        )
        assert del_local_res.status_code == 202
        s3_change_id = del_local_res.json()["change_request"]["id"]

        # 4. HA Bridge encrypts mqtt_password_enc at rest
        ok_ha = await c_o1.put(
            "/api/ha-bridge/config",
            json={
                "mqtt_broker_host": "mqtt.alpha.local",
                "mqtt_broker_port": 1883,
                "mqtt_username": "sentinel_mqtt",
                "mqtt_password": mqtt_pw,
            },
        )
        assert ok_ha.status_code == 200 and ok_ha.json()["has_mqtt_password"] is True

    # Verify DB ciphertexts for S3 & HA Bridge + FootageChangeRequest params never hold plaintext secret
    async for session in get_session(multi_tenant_env["engine"]):
        s3_row = (
            await session.execute(
                select(S3ArchiveConfig).where(S3ArchiveConfig.tenant_id == multi_tenant_env["ids"]["t1"])
            )
        ).scalar_one()
        assert s3_row.secret_access_key_enc != s3_secret
        assert s3_row.secret_access_key_enc.startswith("gAAAA")
        assert decrypt_value(s3_row.secret_access_key_enc, get_device_key()) == s3_secret
        assert s3_row.delete_local_after_upload is False

        ha_row = (
            await session.execute(
                select(HABridgeConfig).where(HABridgeConfig.tenant_id == multi_tenant_env["ids"]["t1"])
            )
        ).scalar_one()
        assert ha_row.mqtt_password_enc != mqtt_pw
        assert ha_row.mqtt_password_enc.startswith("gAAAA")
        assert decrypt_value(ha_row.mqtt_password_enc, get_device_key()) == mqtt_pw

    # Second owner approves delete_local_after_upload -> applied!
    async with multi_tenant_env["make_client"]("owner2") as c_o2:
        appr_s3 = await c_o2.post(f"/api/footage/changes/{s3_change_id}/approve")
        assert appr_s3.status_code == 200 and appr_s3.json()["status"] == "executed"

    async for session in get_session(multi_tenant_env["engine"]):
        s3_row2 = (
            await session.execute(
                select(S3ArchiveConfig).where(S3ArchiveConfig.tenant_id == multi_tenant_env["ids"]["t1"])
            )
        ).scalar_one()
        assert s3_row2.delete_local_after_upload is True


@pytest.mark.asyncio
async def test_stream_svg_xss_rejected_and_clean_svg_sandboxed(multi_tenant_env):
    """HIGH S2-14: /api/stream/{id}/preview rejects <script>/onload= SVG with 415 and sandboxes clean SVG."""
    cam_id = multi_tenant_env["ids"]["cam_a1"]
    t_id = multi_tenant_env["ids"]["t1"]

    malicious_svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'
    clean_svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><rect width="100" height="100"/></svg>'

    async with multi_tenant_env["make_client"](None) as anon:
        with (
            patch("sentinel.api.stream._consume_ticket", return_value=t_id),
            patch("sentinel.api.stream._latest_still", new=AsyncMock(return_value=malicious_svg)),
        ):
            bad_res = await anon.get(f"/api/stream/{cam_id}/preview", params={"ticket": "t" * 40})
            assert bad_res.status_code == 415

        with (
            patch("sentinel.api.stream._consume_ticket", return_value=t_id),
            patch("sentinel.api.stream._latest_still", new=AsyncMock(return_value=clean_svg)),
        ):
            good_res = await anon.get(f"/api/stream/{cam_id}/preview", params={"ticket": "t" * 40})
            assert good_res.status_code == 200
            assert good_res.headers["content-security-policy"] == "default-src 'none'; sandbox"
            assert good_res.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_patterns_viewer_redaction_plugins_unregister_system_bounds_settings_privacy_and_sdk_metrics(
    multi_tenant_env,
):
    """S2-12, S2-15, S2-17: Viewer redaction, plugin VRAM release, settings JSON persistence, privacy/NL/DT/SDK/metrics."""
    ids = multi_tenant_env["ids"]

    # 1. Viewer GET /api/patterns/status redacts shadow, dpia_on_file, shadow in_burst, and calibrations
    fake_pattern_redis = {
        "running": True,
        "updated_at": time.time(),
        "cameras": {str(ids["cam_a_shadow"]): {"in_burst": True}},
    }
    with patch("sentinel.api.patterns.read_inference_status", new=AsyncMock(return_value=fake_pattern_redis)):
        async with multi_tenant_env["make_client"]("viewer1") as c_v:
            p_status = (await c_v.get("/api/patterns/status")).json()
            assert p_status["calibrations"] == []
            shadow_entry = next(c for c in p_status["cameras"] if c["camera_id"] == ids["cam_a_shadow"])
            assert "shadow" not in shadow_entry
            assert "dpia_on_file" not in shadow_entry
            assert shadow_entry["in_burst"] is False

            # Viewer blocked from /api/metrics/summary, /api/system/models/engines, /api/cameras?include_deleted=true
            assert (await c_v.get("/api/metrics/summary")).status_code == 403
            assert (await c_v.get("/api/system/models/engines")).status_code == 403
            assert (await c_v.get("/api/cameras?include_deleted=true")).status_code == 403
            assert (await c_v.get("/api/cameras/detect")).status_code == 403

    # 2. Unauthenticated /api/sdk/* blocked with 401
    async with multi_tenant_env["make_client"](None) as anon:
        assert (await anon.get("/api/sdk/stats")).status_code == 401
        assert (await anon.get("/api/sdk/bundle/python")).status_code == 401

    # 3. Plugins: viewer 403 on /execute, bounded frame_shape, and DELETE calls unregister_plugin
    slug = f"phoenix-det-{secrets.token_hex(4)}"
    async with multi_tenant_env["make_client"]("owner1") as c_o1:
        reg = await c_o1.post(
            "/api/plugins/register",
            json={"plugin_id": slug, "name": "Phoenix Detector", "version": "1.0.0"},
        )
        assert reg.status_code == 201
        assert any(p["plugin_id"] == slug for p in global_plugin_registry.list_loaded_plugins())

        # Out-of-bounds frame_shape rejected (422)
        assert (
            await c_o1.post(f"/api/plugins/{slug}/execute", json={"frame_shape": [9999, 9999, 3]})
        ).status_code == 422

    async with multi_tenant_env["make_client"]("viewer1") as c_v:
        assert (await c_v.post(f"/api/plugins/{slug}/execute", json={})).status_code == 403

    async with multi_tenant_env["make_client"]("owner1") as c_o1:
        uninst = await c_o1.delete(f"/api/plugins/{slug}")
        assert uninst.status_code == 200
        assert not any(p["plugin_id"] == slug for p in global_plugin_registry.list_loaded_plugins())

        # 4. Settings notification_prefs persistence across DB sessions!
        put_np = await c_o1.put(
            "/api/settings/notification-types",
            json={"alert_critical": False, "alert_low": True, "system_warning": True},
        )
        assert put_np.status_code == 200
        get_np = (await c_o1.get("/api/settings/notification-types")).json()
        assert get_np["alert_critical"] is False
        assert get_np["alert_low"] is True
        assert get_np["system_warning"] is True

        # 5. Digital Twin rejects javascript: and http:// image_url
        for bad_img in ("javascript:alert(1)", "http://insecure.example/fp.png", "//evil.tld/fp.png"):
            dt_res = await c_o1.post(
                "/api/digital-twin/floor-plans",
                json={"name": "Floor 1", "image_url": bad_img, "width_meters": 20.0, "height_meters": 20.0},
            )
            assert dt_res.status_code == 422

        # 6. NL Search redacts raw host filesystem thumbnail_path; Privacy Export redacts source_uri & paths
        emb = embed_text("forklift in loading bay")
        if emb is not None:
            async for session in get_session(multi_tenant_env["engine"]):
                session.add(
                    FrameEmbedding(
                        tenant_id=ids["t1"],
                        camera_id=ids["cam_a1"],
                        embedding=emb.tobytes(),
                        thumbnail_path="/var/lib/sentinel/secret_host_dir/thumb.jpg",
                        detected_objects=["forklift"],
                    )
                )
                await session.commit()
            nl_res = (await c_o1.get("/api/nl-search?q=forklift+in+loading+bay")).json()
            assert all(r["thumbnail_path"] is None for r in nl_res["results"])

        priv_res = await c_o1.get("/api/privacy/export")
        assert priv_res.status_code == 200
        priv_json = priv_res.json()
        assert all(c["source_uri"] == "[redacted]" for c in priv_json["data"]["cameras"])
        for fe in priv_json["data"]["frame_embeddings"]:
            assert fe["thumbnail_path"] in (None, "[redacted_path]")

    # 7. Platform Admin: BuildEngineRequest bounds & calibration_data confinement + user deactivation notification
    async with multi_tenant_env["make_client"]("plat_admin") as c_plat:
        assert (
            await c_plat.post("/api/system/models/build-engine", json={"input_size": 4096})
        ).status_code == 422
        assert (
            await c_plat.post("/api/system/models/build-engine", json={"workspace_mb": 16384})
        ).status_code == 422
        trav = await c_plat.post(
            "/api/system/models/build-engine",
            json={"model_name": "yolo11s", "precision": "int8", "calibration_data": "../../etc/passwd"},
        )
        assert trav.status_code == 400

        with patch("sentinel.api.admin.notify_user_sessions_changed", new=AsyncMock()) as mock_notify:
            deact = await c_plat.delete(f"/api/admin/users/{ids['viewer1']}")
            assert deact.status_code == 204
            mock_notify.assert_awaited_once_with(ids["viewer1"])


@pytest.mark.asyncio
async def test_marketing_leads_contact_and_demo_requests_validation_and_rate_limit(multi_tenant_env):
    """WEB-01: POST /api/contact and POST /api/demo-requests validate schema, persist JSONL, and enforce auth_limiter."""
    rate_limit_mod._local_attempts.clear()
    exports_dir = multi_tenant_env["tmp_path"] / "exports"

    async with multi_tenant_env["make_client"](None) as anon:
        # 1. Valid contact inquiry -> 201 Created
        c_ok = await anon.post(
            "/api/contact",
            json={
                "name": "Jordan Security",
                "email": "jordan@enterprise.example",
                "organization": "Enterprise Logistics",
                "inquiry_type": "Enterprise Pilot",
                "message": "Interested in 24-camera on-prem deployment.",
                "consent_contact": True,
            },
        )
        assert c_ok.status_code == 201
        assert c_ok.json()["status"] == "received"
        assert c_ok.json()["id"].startswith("lead_")

        # 2. Valid demo request -> 201 Created
        d_ok = await anon.post(
            "/api/demo-requests",
            json={
                "name": "Alex Ops",
                "email": "alex@warehouse.example",
                "business": "Apex Warehousing",
                "cameras": "9–16 cameras",
                "source": "exit_intent",
            },
        )
        assert d_ok.status_code == 201
        assert d_ok.json()["status"] == "received"

        # 3. Invalid email & unknown extra fields -> 422
        assert (
            await anon.post(
                "/api/contact",
                json={"name": "Bad", "email": "not-an-email", "message": "Hi"},
            )
        ).status_code == 422
        assert (
            await anon.post(
                "/api/demo-requests",
                json={"name": "Extra", "email": "ok@example.com", "unexpected_field": "x"},
            )
        ).status_code == 422

        # Verify leads.jsonl written on disk
        leads_file = exports_dir / "leads.jsonl"
        assert leads_file.is_file()
        lines = [json.loads(line) for line in leads_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(lines) == 2

        # 4. Rate limit kicks in after 5 requests / 60s -> 429
        codes = [
            (
                await anon.post(
                    "/api/demo-requests",
                    json={"name": "Burst", "email": "burst@example.com"},
                )
            ).status_code
            for _ in range(6)
        ]
        assert 429 in codes

    rate_limit_mod._local_attempts.clear()
