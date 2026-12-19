"""Phoenix Drill #2 (250% Depth) — Adversarial API, IDOR Matrix, CSRF, CIDR & SSO Security Suite."""

from __future__ import annotations

import base64
import secrets
from unittest.mock import AsyncMock, MagicMock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from httpx import ASGITransport, AsyncClient
import pytest

from sentinel.api.deps import create_access_token, get_db_session
from sentinel.api.provenance import compute_owner_key_action_digest
from sentinel.auth.sso import SAMLClient
from sentinel.main import app
import sentinel.middleware.rate_limit as rate_limit_mod
from sentinel.models.alert import Alert
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.plate_read import PlateRead
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.utils.security import hash_password


def _dyn_pw() -> str:
    return f"Dx!9{secrets.token_urlsafe(16)}Aa1#"


@pytest.fixture
async def drill2_env(tmp_path, monkeypatch):
    clips_dir = tmp_path / "clips"
    exports_dir = tmp_path / "exports"
    models_dir = tmp_path / "models"
    clips_dir.mkdir(parents=True)
    exports_dir.mkdir(parents=True)
    models_dir.mkdir(parents=True)
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__MODELS_DIR", str(models_dir))
    monkeypatch.setenv("SENTINEL_REDIS__URL", "redis://127.0.0.1:59999/0")
    rate_limit_mod._local_attempts.clear()

    db_file = tmp_path / "drill2_api.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    pw = _dyn_pw()
    pw_hash = hash_password(pw)
    ids: dict[str, int] = {}
    tokens: dict[str, str] = {}

    async for session in get_session(engine):
        t1 = Tenant(name="Tenant One", slug="tenant-one")
        t2 = Tenant(name="Tenant Two", slug="tenant-two")
        session.add_all([t1, t2])
        await session.flush()

        o1 = User(tenant_id=t1.id, email="o1@t1.test", password_hash=pw_hash, role="owner", is_active=True)
        o2 = User(tenant_id=t1.id, email="o2@t1.test", password_hash=pw_hash, role="owner", is_active=True)
        a1 = User(tenant_id=t1.id, email="a1@t1.test", password_hash=pw_hash, role="admin", is_active=True)
        v1 = User(tenant_id=t1.id, email="v1@t1.test", password_hash=pw_hash, role="viewer", is_active=True)
        plat = User(
            tenant_id=t1.id,
            email="plat@t1.test",
            password_hash=pw_hash,
            role="admin",
            is_active=True,
            is_platform_admin=True,
        )
        ob = User(tenant_id=t2.id, email="ob@t2.test", password_hash=pw_hash, role="owner", is_active=True)
        session.add_all([o1, o2, a1, v1, plat, ob])
        await session.flush()

        cam_a = Camera(tenant_id=t1.id, name="CamA", source_type="rtsp", source_uri="rtsp://192.168.10.10:554/1")
        cam_b = Camera(tenant_id=t2.id, name="CamB", source_type="rtsp", source_uri="rtsp://192.168.20.10:554/1")
        session.add_all([cam_a, cam_b])
        await session.flush()

        prof_a = CameraProfile(camera_id=cam_a.id, name="DefaultA", template="general", is_active=True)
        prof_b = CameraProfile(camera_id=cam_b.id, name="DefaultB", template="general", is_active=True)
        session.add_all([prof_a, prof_b])
        await session.flush()

        zone_a = Zone(
            camera_id=cam_a.id,
            profile_id=prof_a.id,
            name="RestrictedA",
            zone_type="restricted",
            polygon=[[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]],
        )
        zone_b = Zone(
            camera_id=cam_b.id,
            profile_id=prof_b.id,
            name="RestrictedB",
            zone_type="restricted",
            polygon=[[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]],
        )
        session.add_all([zone_a, zone_b])
        await session.flush()

        thumb_a = clips_dir / str(t1.id) / "alpr" / "plate_a.jpg"
        thumb_a.parent.mkdir(parents=True, exist_ok=True)
        thumb_a.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG")
        thumb_b = clips_dir / str(t2.id) / "alpr" / "plate_b.jpg"
        thumb_b.parent.mkdir(parents=True, exist_ok=True)
        thumb_b.write_bytes(b"\xff\xd8\xff\xe0MOCKJPEGB")

        plate_a = PlateRead(
            tenant_id=t1.id,
            camera_id=cam_a.id,
            plate_text="ABC123",
            confidence=0.95,
            thumbnail_path=str(thumb_a),
        )
        plate_b = PlateRead(
            tenant_id=t2.id,
            camera_id=cam_b.id,
            plate_text="XYZ789",
            confidence=0.92,
            thumbnail_path=str(thumb_b),
        )
        alert_a = Alert(
            tenant_id=t1.id,
            camera_id=cam_a.id,
            zone_id=zone_a.id,
            alert_type="intrusion",
            severity="high",
            confidence=0.9,
        )
        session.add_all([plate_a, plate_b, alert_a])
        await session.commit()

        ids = {
            "t1": t1.id,
            "t2": t2.id,
            "o1": o1.id,
            "o2": o2.id,
            "a1": a1.id,
            "v1": v1.id,
            "plat": plat.id,
            "ob": ob.id,
            "cam_a": cam_a.id,
            "cam_b": cam_b.id,
            "prof_a": prof_a.id,
            "prof_b": prof_b.id,
            "zone_a": zone_a.id,
            "zone_b": zone_b.id,
            "plate_a": plate_a.id,
            "plate_b": plate_b.id,
            "alert_a": alert_a.id,
        }
        for label, u in [("o1", o1), ("o2", o2), ("a1", a1), ("v1", v1), ("plat", plat), ("ob", ob)]:
            tokens[label] = create_access_token(
                user_id=u.id,
                tenant_id=u.tenant_id,
                role=u.role,
                token_version=u.token_version,
                is_platform_admin=u.is_platform_admin,
            )

    async def _override_db():
        async for sess in get_session(engine):
            yield sess

    app.dependency_overrides[get_db_session] = _override_db

    def make_client(who: str | None = "o1", *, base_url: str = "http://test"):
        headers = {"Authorization": f"Bearer {tokens[who]}"} if who else {}
        return AsyncClient(transport=ASGITransport(app=app), base_url=base_url, headers=headers)

    yield {"engine": engine, "ids": ids, "tokens": tokens, "make_client": make_client, "clips_dir": clips_dir}

    app.dependency_overrides.clear()
    await engine.dispose()
    rate_limit_mod._local_attempts.clear()


@pytest.mark.asyncio
async def test_csrf_missing_origin_fail_closed_and_cidr_trusted_proxies(drill2_env, monkeypatch):
    """P0-1 / CSRF & CIDR SENTINEL_TRUSTED_PROXY_IPS: missing Origin on cookies fails closed; CIDR matches proxy."""
    tokens = drill2_env["tokens"]
    ids = drill2_env["ids"]

    # Cookie-authed mutation on real hostname WITHOUT Origin/Referer must fail closed (403)
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="https://edge.sentinel.local:8443",
        cookies={"sentinel_access": tokens["o1"]},
    ) as ck:
        res_no_origin = await ck.post(
            "/api/hotkeys",
            json={
                "name": "NoOrigin",
                "key_combo": "ctrl+shift+k",
                "camera_id": ids["cam_a"],
                "profile_id": ids["prof_a"],
            },
        )
        assert res_no_origin.status_code == 403

        # Matching Origin succeeds past CSRF check
        res_ok_origin = await ck.post(
            "/api/hotkeys",
            headers={"Origin": "https://edge.sentinel.local:8443"},
            json={
                "name": "WithOrigin",
                "key_combo": "ctrl+shift+k",
                "camera_id": ids["cam_a"],
                "profile_id": ids["prof_a"],
            },
        )
        assert res_ok_origin.status_code == 201

    # CIDR proxy trust check
    monkeypatch.setenv("SENTINEL_TRUSTED_PROXY_IPS", "10.0.0.0/8,172.16.0.0/12")
    from fastapi import Request

    scope_trusted = {
        "type": "http",
        "method": "GET",
        "path": "/api/cameras",
        "headers": [(b"x-forwarded-for", b"203.0.113.45, 10.1.2.3")],
        "client": ("10.20.30.40", 54321),
    }
    assert rate_limit_mod._client_ip(Request(scope_trusted)) == "203.0.113.45"

    scope_untrusted = {
        "type": "http",
        "method": "GET",
        "path": "/api/cameras",
        "headers": [(b"x-forwarded-for", b"203.0.113.99")],
        "client": ("198.51.100.7", 54321),
    }
    assert rate_limit_mod._client_ip(Request(scope_untrusted)) == "198.51.100.7"


@pytest.mark.asyncio
async def test_strict_owner_and_cross_tenant_idor_matrix(drill2_env):
    """Cross-tenant IDORs, strict owner gates, physical simulator block, bowtie polygons & union cap."""
    ids = drill2_env["ids"]

    async with drill2_env["make_client"]("a1") as c_admin:
        # Admin rejected on strict-owner routes (audit seal, s3 config, admin/users CRUD)
        assert (
            await c_admin.post("/api/audit/chain/seal", json={"start_sequence": 1, "end_sequence": 1})
        ).status_code == 403
        assert (
            await c_admin.put(
                "/api/s3-archive/config",
                json={"access_key_id": "K1", "secret_access_key": "S1"},
            )
        ).status_code == 403
        assert (await c_admin.get("/api/admin/users")).status_code == 403

    async with drill2_env["make_client"]("plat") as c_plat:
        # Platform admin cannot bypass footage-owner gates on audit seal or S3 config
        assert (
            await c_plat.post("/api/audit/chain/seal", json={"start_sequence": 1, "end_sequence": 1})
        ).status_code == 403
        assert (
            await c_plat.put(
                "/api/s3-archive/config",
                json={"access_key_id": "K1", "secret_access_key": "S1"},
            )
        ).status_code == 403

    async with (
        drill2_env["make_client"]("o1") as c_o1,
        drill2_env["make_client"]("v1") as c_v1,
        drill2_env["make_client"]("plat") as c_plat_metrics,
        drill2_env["make_client"](None) as anon,
    ):
        # Global /metrics requires platform admin; grafana-dashboard requires owner/admin
        assert (await anon.get("/metrics")).status_code == 401
        assert (await c_v1.get("/metrics")).status_code == 403
        assert (await c_o1.get("/metrics")).status_code == 403
        assert (await c_plat_metrics.get("/metrics")).status_code == 200
        assert (await c_v1.get("/api/metrics/grafana-dashboard")).status_code == 403
        assert (await c_o1.get("/api/metrics/grafana-dashboard")).status_code == 200

        # Physical camera cannot host simulator
        sim_block = await c_o1.post(
            "/api/simulator/start",
            json={"camera_id": ids["cam_a"], "scenario": "perimeter_intrusion"},
        )
        assert sim_block.status_code == 409

        # Bowtie self-intersecting polygon -> 422
        bowtie = await c_o1.post(
            "/api/zones",
            json={
                "profile_id": ids["prof_a"],
                "camera_id": ids["cam_a"],
                "name": "Bowtie",
                "zone_type": "restricted",
                "polygon": [[0.1, 0.1], [0.5, 0.5], [0.5, 0.1], [0.1, 0.5]],
            },
        )
        assert bowtie.status_code == 422

        # Hotkey TOCTOU expected_camera_id mismatch -> 409
        hk_res = await c_o1.post(
            "/api/hotkeys",
            json={
                "name": "NightHotkey",
                "key_combo": "ctrl+shift+n",
                "camera_id": ids["cam_a"],
                "profile_id": ids["prof_a"],
            },
        )
        assert hk_res.status_code == 201
        toctou = await c_o1.post(
            "/api/hotkeys/trigger/ctrl+shift+n",
            params={"expected_camera_id": ids["cam_a"] + 999},
        )
        assert toctou.status_code == 409

        # Cross-tenant ALPR thumbnail & Zone/Profile/Mesh IDOR -> 404
        assert (await c_o1.get(f"/api/alpr/reads/{ids['plate_b']}/thumbnail")).status_code == 404
        assert (await c_o1.get(f"/api/alpr/reads/{ids['plate_a']}/thumbnail")).status_code == 200
        assert (await c_o1.patch(f"/api/zones/{ids['zone_b']}", json={"name": "Hijack"})).status_code == 404
        assert (await c_o1.post("/api/mesh/failover", json={"failed_node_id": "foreign-node-99"})).status_code == 404


@pytest.mark.asyncio
async def test_team_users_crud_and_owner_key_authorization_and_plugin_vram_quota(drill2_env):
    """P1-4 team CRUD for tenant owner, OwnerApprovalKey enroll/revoke auth, & 256MB plugin VRAM cap."""
    ids = drill2_env["ids"]

    async with drill2_env["make_client"]("o1") as c_o1:
        # Tenant owner can list, create viewer/admin, patch viewer<->admin, delete viewer
        lst = await c_o1.get("/api/admin/users")
        assert lst.status_code == 200
        assert all(u["tenant_id"] == ids["t1"] for u in lst.json())
        assert all(not u["is_platform_admin"] for u in lst.json())

        new_v = await c_o1.post(
            "/api/admin/users",
            json={"email": "guard@t1.test", "password": _dyn_pw(), "role": "viewer"},
        )
        assert new_v.status_code == 201
        guard_id = new_v.json()["id"]

        # Cannot add 2nd owner or escalate to owner via /api/admin/users
        assert (
            await c_o1.post(
                "/api/admin/users",
                json={"email": "rogueowner@t1.test", "password": _dyn_pw(), "role": "owner"},
            )
        ).status_code == 403
        assert (
            await c_o1.patch(f"/api/admin/users/{guard_id}", json={"role": "owner"})
        ).status_code == 422

        # Promote guard -> admin succeeds
        upd = await c_o1.patch(f"/api/admin/users/{guard_id}", json={"role": "admin"})
        assert upd.status_code == 200 and upd.json()["role"] == "admin"
        assert (await c_o1.delete(f"/api/admin/users/{guard_id}")).status_code == 204

        # Plugin 256 MB per-tenant VRAM quota check
        r1 = await c_o1.post(
            "/api/plugins/register",
            json={"plugin_id": "vram-heavy-1", "name": "H1", "config": {"vram_mb": 200}},
        )
        assert r1.status_code == 201
        r2 = await c_o1.post(
            "/api/plugins/register",
            json={"plugin_id": "vram-heavy-2", "name": "H2", "config": {"vram_mb": 128}},
        )
        assert r2.status_code == 400
        await c_o1.delete("/api/plugins/vram-heavy-1")

        # OwnerApprovalKey enroll + revoke require existing key signature
        kp1 = Ed25519PrivateKey.generate()
        kp2 = Ed25519PrivateKey.generate()
        pub1 = base64.b64encode(
            kp1.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode("ascii")
        pub2 = base64.b64encode(
            kp2.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        ).decode("ascii")

        k1_res = await c_o1.post(
            "/api/trust/provenance/owner-keys",
            json={"public_key_b64": pub1, "algorithm": "Ed25519", "label": "Primary"},
        )
        assert k1_res.status_code == 200
        k1_id = k1_res.json()["key_id"]

        # Enrolling 2nd key without signature -> 403
        assert (
            await c_o1.post(
                "/api/trust/provenance/owner-keys",
                json={"public_key_b64": pub2, "algorithm": "Ed25519", "label": "Backup"},
            )
        ).status_code == 403

        # Revoking k1 with valid signature -> 200
        dig = compute_owner_key_action_digest("owner_key.revoke", ids["t1"], ids["o1"], {"key_id": k1_id})
        sig = base64.b64encode(kp1.sign(bytes.fromhex(dig))).decode("ascii")
        assert (
            await c_o1.request(
                "DELETE",
                f"/api/trust/provenance/owner-keys/{k1_id}",
                json={"authorizing_signature_b64": sig, "authorizing_key_id": k1_id},
            )
        ).status_code == 200


@pytest.mark.asyncio
async def test_sso_hardening_saml_attrs_oidc_verified_ssrf_and_cookies(drill2_env):
    """H-5 & P1-2: SSO blocks SSRF URLs, unverified OIDC emails, admin auto-link, & sets cookies."""
    async with drill2_env["make_client"]("o1") as c_o1:
        # SSRF private IP in SSO endpoints rejected (400)
        ssrf = await c_o1.post(
            "/api/sso/providers",
            json={
                "provider_type": "oidc",
                "name": "SSRF IdP",
                "issuer_url": "http://169.254.169.254/latest",
                "client_id": "cid",
            },
        )
        assert ssrf.status_code == 400

        # Valid OIDC provider
        oidc = await c_o1.post(
            "/api/sso/providers",
            json={
                "provider_type": "oidc",
                "name": "Strict OIDC",
                "issuer_url": "https://login.corp.test",
                "client_id": "cid",
                "client_secret": secrets.token_hex(16),
                "authorization_endpoint": "https://login.corp.test/auth",
                "token_endpoint": "https://login.corp.test/token",
                "userinfo_endpoint": "https://login.corp.test/userinfo",
                "allowed_domains": ["t1.test"],
                "default_role": "viewer",
            },
        )
        assert oidc.status_code == 201
        prov_id = oidc.json()["id"]

        auth = await c_o1.get(f"/api/sso/authorize/{prov_id}?redirect_uri=/sso/callback")
        assert auth.status_code == 200

        # Unverified email rejected (401)
        tok_resp = MagicMock(status_code=200)
        tok_resp.json.return_value = {"access_token": secrets.token_urlsafe(16)}
        ui_unverified = MagicMock(status_code=200)
        ui_unverified.json.return_value = {"sub": "s1", "email": "new@t1.test", "email_verified": False}
        with patch("sentinel.auth.sso.httpx.AsyncClient") as mhttp:
            cli = AsyncMock()
            cli.post.return_value = tok_resp
            cli.get.return_value = ui_unverified
            cli.__aenter__ = AsyncMock(return_value=cli)
            cli.__aexit__ = AsyncMock(return_value=False)
            mhttp.return_value = cli
            bad_cb = await c_o1.post(
                "/api/sso/callback",
                json={
                    "provider_id": prov_id,
                    "state": auth.json()["state"],
                    "code": "c1",
                    "code_verifier": auth.json()["code_verifier"],
                    "redirect_uri": "/sso/callback",
                },
            )
            assert bad_cb.status_code == 401

        # Verified email targeting unlinked existing admin (a1@t1.test) rejected (401), while viewer JIT sets HttpOnly cookies
        auth2 = await c_o1.get(f"/api/sso/authorize/{prov_id}?redirect_uri=/sso/callback")
        ui_admin = MagicMock(status_code=200)
        ui_admin.json.return_value = {"sub": "s-admin", "email": "a1@t1.test", "email_verified": True}
        with patch("sentinel.auth.sso.httpx.AsyncClient") as mhttp:
            cli = AsyncMock()
            cli.post.return_value = tok_resp
            cli.get.return_value = ui_admin
            cli.__aenter__ = AsyncMock(return_value=cli)
            cli.__aexit__ = AsyncMock(return_value=False)
            mhttp.return_value = cli
            adm_cb = await c_o1.post(
                "/api/sso/callback",
                json={
                    "provider_id": prov_id,
                    "state": auth2.json()["state"],
                    "code": "c2",
                    "code_verifier": auth2.json()["code_verifier"],
                    "redirect_uri": "/sso/callback",
                },
            )
            assert adm_cb.status_code == 401

        auth3 = await c_o1.get(f"/api/sso/authorize/{prov_id}?redirect_uri=/sso/callback")
        ui_ok = MagicMock(status_code=200)
        ui_ok.json.return_value = {"sub": "s-jit", "email": "jitviewer@t1.test", "email_verified": True}
        with patch("sentinel.auth.sso.httpx.AsyncClient") as mhttp:
            cli = AsyncMock()
            cli.post.return_value = tok_resp
            cli.get.return_value = ui_ok
            cli.__aenter__ = AsyncMock(return_value=cli)
            cli.__aexit__ = AsyncMock(return_value=False)
            mhttp.return_value = cli
            ok_cb = await c_o1.post(
                "/api/sso/callback",
                json={
                    "provider_id": prov_id,
                    "state": auth3.json()["state"],
                    "code": "c3",
                    "code_verifier": auth3.json()["code_verifier"],
                    "redirect_uri": "/sso/callback",
                },
            )
            assert ok_cb.status_code == 200
            assert "sentinel_access" in ok_cb.cookies
            assert "sentinel_refresh" in ok_cb.cookies

    # XML-escape check in SAML SP metadata
    meta_xml = SAMLClient.generate_sp_metadata('sp"bad<id>', 'https://a.test/cb?x=1&y="2"')
    assert "&quot;" in meta_xml and "&lt;" in meta_xml
