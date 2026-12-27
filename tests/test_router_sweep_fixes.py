"""Focused regression tests for Sweep-One + Sweep-Two feature API router fixes."""

from __future__ import annotations

import asyncio
import base64
import builtins
import ipaddress
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from sentinel.api import (
    audit_chain as audit_chain_api,
    camera_bridge as camera_bridge_api,
    cellular as cellular_api,
    digital_twin as digital_twin_api,
    e2ee as e2ee_api,
    federated as federated_api,
    fleet as fleet_api,
    ha_bridge as ha_bridge_api,
    patterns as patterns_api,
    provenance as provenance_api,
    s3_archive as s3_archive_api,
    zones as zones_api,
)
from sentinel.config import load_config
from sentinel.inference.motion_proposal import global_motion_proposal_engine
from sentinel.middleware import rate_limit as rate_limit_mod
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.audit import AuditLog
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.floor_plan import FloorPlan
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.incident import Incident
from sentinel.models.s3_archive import S3ArchiveConfig
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.notifications.preferences import decrypt_preferences
from sentinel.utils.security import hash_password


@pytest.fixture(autouse=True)
def _reset_local_rate_limits():
    rate_limit_mod._local_attempts.clear()
    yield
    rate_limit_mod._local_attempts.clear()


@pytest.fixture
async def two_tenant_env():
    """Two tenants (A and B) with owner, admin (in A), editor (in A), viewer (in A), and cameras."""
    import sentinel.api.deps as deps
    from sentinel.main import app

    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    ids: dict[str, int] = {}
    async for session in get_session(engine):
        ta = Tenant(name="TenantA", slug="tenant-a")
        tb = Tenant(name="TenantB", slug="tenant-b")
        session.add_all([ta, tb])
        await session.flush()

        owner_a = User(
            tenant_id=ta.id,
            email="owner-a@test.com",
            password_hash=hash_password("Password!123"),
            role="owner",
        )
        admin_a = User(
            tenant_id=ta.id,
            email="admin-a@test.com",
            password_hash=hash_password("Password!123"),
            role="admin",
        )
        viewer_a = User(
            tenant_id=ta.id,
            email="viewer-a@test.com",
            password_hash=hash_password("Password!123"),
            role="viewer",
        )
        owner_b = User(
            tenant_id=tb.id,
            email="owner-b@test.com",
            password_hash=hash_password("Password!123"),
            role="owner",
        )
        session.add_all([owner_a, admin_a, viewer_a, owner_b])
        await session.flush()

        cam_a = Camera(
            tenant_id=ta.id,
            name="CamA",
            source_type="rtsp",
            source_uri="rtsp://10.0.0.1/a",
        )
        cam_b = Camera(
            tenant_id=tb.id,
            name="CamB",
            source_type="rtsp",
            source_uri="rtsp://10.0.0.2/b",
        )
        session.add_all([cam_a, cam_b])
        await session.flush()

        prof_a1 = CameraProfile(
            camera_id=cam_a.id, name="P1", template="restricted_area", is_active=True
        )
        prof_a2 = CameraProfile(
            camera_id=cam_a.id, name="P2", template="restricted_area", is_active=False
        )
        fp_b = FloorPlan(
            tenant_id=tb.id, name="PlanB", image_url="/static/b.png"
        )
        session.add_all([prof_a1, prof_a2, fp_b])
        await session.commit()

        ids.update(
            tenant_a=ta.id,
            tenant_b=tb.id,
            owner_a=owner_a.id,
            admin_a=admin_a.id,
            viewer_a=viewer_a.id,
            owner_b=owner_b.id,
            cam_a=cam_a.id,
            cam_b=cam_b.id,
            prof_a1=prof_a1.id,
            prof_a2=prof_a2.id,
            fp_b=fp_b.id,
        )

    async def override():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[deps.get_db_session] = override
    clients: dict[str, AsyncClient] = {}
    for label, email in [
        ("owner_a", "owner-a@test.com"),
        ("admin_a", "admin-a@test.com"),
        ("viewer_a", "viewer-a@test.com"),
        ("owner_b", "owner-b@test.com"),
    ]:
        client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        login = await client.post(
            "/api/auth/login",
            json={"email": email, "password": "Password!123"},
        )
        assert login.status_code == 200, login.text
        client.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
        clients[label] = client

    yield clients, ids, engine

    for c in clients.values():
        await c.aclose()
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_profiles_replace_zones_pattern_validation_dedup_and_cumulative_cap(
    two_tenant_env,
):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    prof1 = ids["prof_a1"]
    prof2 = ids["prof_a2"]

    # Invalid pattern_exclusion config rejected with 422
    bad_cfg = await owner_a.put(
        f"/api/profiles/{prof1}/zones",
        json=[
            {
                "name": "BadEx",
                "zone_type": "pattern_exclusion",
                "polygon": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]],
                "config": {"patterns": ["not_a_real_pattern"]},
            }
        ],
    )
    assert bad_cfg.status_code == 422

    # Repeated PUT with same pattern_exclusion does not accumulate duplicates
    payload = [
        {
            "name": "BaseRestricted",
            "zone_type": "restricted",
            "polygon": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
        },
        {
            "name": "MainEx",
            "zone_type": "pattern_exclusion",
            "polygon": [[0.0, 0.0], [0.5, 0.0], [0.5, 0.8], [0.0, 0.8]],
            "config": {"patterns": []},
        },
    ]
    r1 = await owner_a.put(f"/api/profiles/{prof1}/zones", json=payload)
    assert r1.status_code == 200, r1.text
    r2 = await owner_a.put(f"/api/profiles/{prof1}/zones", json=payload)
    assert r2.status_code == 200, r2.text

    async for session in get_session(engine):
        ex_rows = (
            await session.execute(
                select(Zone).where(
                    Zone.profile_id == prof1,
                    Zone.zone_type == "pattern_exclusion",
                )
            )
        ).scalars().all()
        assert len(ex_rows) == 1

    # Duplicate zone names within one PUT rejected with 422
    dup_payload = [
        {
            "name": "BaseRestricted2",
            "zone_type": "restricted",
            "polygon": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
        },
        {
            "name": "DupEx",
            "zone_type": "pattern_exclusion",
            "polygon": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2]],
        },
        {
            "name": "DupEx",
            "zone_type": "pattern_exclusion",
            "polygon": [[0.5, 0.5], [0.7, 0.5], [0.7, 0.7], [0.5, 0.7]],
        },
    ]
    assert (
        await owner_a.put(f"/api/profiles/{prof2}/zones", json=dup_payload)
    ).status_code == 422

    # Cumulative >= 80% across prof1 (40%) + prof2 (50%) rejected with 422
    cross_prof = await owner_a.put(
        f"/api/profiles/{prof2}/zones",
        json=[
            {
                "name": "BaseRestricted2",
                "zone_type": "restricted",
                "polygon": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
            },
            {
                "name": "OverflowEx",
                "zone_type": "pattern_exclusion",
                "polygon": [[0.5, 0.0], [1.0, 0.0], [1.0, 1.0], [0.5, 1.0]],
            },
        ],
    )
    assert cross_prof.status_code == 422


@pytest.mark.asyncio
async def test_zones_pagination_and_to_thread_union_area(two_tenant_env):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    assert (await owner_a.get("/api/zones?limit=501")).status_code == 422
    r = await owner_a.get("/api/zones?limit=1&offset=0")
    assert r.status_code == 200

    called_in_thread = []
    real_to_thread = asyncio.to_thread

    async def spy(func, *args, **kwargs):
        called_in_thread.append(getattr(func, "__name__", ""))
        return await real_to_thread(func, *args, **kwargs)

    with patch.object(zones_api.asyncio, "to_thread", side_effect=spy):
        async for session in get_session(engine):
            await zones_api._enforce_cumulative_exclusion_area(
                session,
                ids["cam_a"],
                [[0.0, 0.0], [0.5, 0.0], [0.5, 0.5], [0.0, 0.5]],
            )
    assert "_polygon_union_area" in called_in_thread


@pytest.mark.asyncio
async def test_sensors_tenant_checks_before_cv2_and_missing_cv2_503(
    two_tenant_env, monkeypatch
):
    clients, ids, _ = two_tenant_env
    owner_a = clients["owner_a"]

    # Cross-tenant radar camera_id and floor_plan_id -> 404
    assert (
        await owner_a.post(
            "/api/sensors/radar",
            json={
                "name": "CrossCam",
                "endpoint": "serial:///dev/ttyUSB0",
                "camera_id": ids["cam_b"],
            },
        )
    ).status_code == 404
    assert (
        await owner_a.post(
            "/api/sensors/radar",
            json={
                "name": "CrossFP",
                "endpoint": "serial:///dev/ttyUSB0",
                "floor_plan_id": ids["fp_b"],
            },
        )
    ).status_code == 404

    # Cross-tenant coupled_ptz_camera_id -> 404
    assert (
        await owner_a.post(
            "/api/sensors/thermal",
            json={
                "camera_id": ids["cam_a"],
                "coupled_ptz_camera_id": ids["cam_b"],
            },
        )
    ).status_code == 404

    # Oversized raw_frame rejected at validation boundary (>256)
    big_frame = [[0] * 257, [0] * 257]
    assert (
        await owner_a.post(
            f"/api/sensors/thermal/{ids['cam_a']}/evaluate",
            json={"raw_frame": big_frame},
        )
    ).status_code == 422

    # When cv2 is unavailable: cross-tenant camera still returns 404 BEFORE import,
    # and owned camera returns 503 (never 500!)
    real_import = builtins.__import__
    cv2_import_attempts = 0

    def block_cv2(name, *args, **kwargs):
        nonlocal cv2_import_attempts
        if name == "cv2" or name.startswith("cv2."):
            cv2_import_attempts += 1
            raise ModuleNotFoundError("No module named 'cv2'")
        return real_import(name, *args, **kwargs)

    pts = [
        {"thermal_xy": [0.1, 0.1], "optical_xy": [0.1, 0.1]},
        {"thermal_xy": [0.9, 0.1], "optical_xy": [0.9, 0.1]},
        {"thermal_xy": [0.9, 0.9], "optical_xy": [0.9, 0.9]},
        {"thermal_xy": [0.1, 0.9], "optical_xy": [0.1, 0.9]},
    ]
    monkeypatch.setattr(builtins, "__import__", block_cv2)

    cross_cal = await owner_a.post(
        f"/api/sensors/thermal/{ids['cam_b']}/calibrate",
        json={"point_pairs": pts},
    )
    assert cross_cal.status_code == 404
    assert cv2_import_attempts == 0

    owned_cal = await owner_a.post(
        f"/api/sensors/thermal/{ids['cam_a']}/calibrate",
        json={"point_pairs": pts},
    )
    assert owned_cal.status_code == 503
    assert cv2_import_attempts == 1


@pytest.mark.asyncio
async def test_nl_search_rejects_null_camera_id(two_tenant_env, tmp_path, monkeypatch):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    clips_dir = tmp_path / "clips"
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    tenant_clip_dir = clips_dir / str(ids["tenant_a"])
    tenant_clip_dir.mkdir(parents=True, exist_ok=True)
    thumb = tenant_clip_dir / "nl_null_cam_thumb.jpg"
    import cv2

    cv2.imwrite(str(thumb), np.zeros((32, 32, 3), dtype=np.uint8))

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=ids["tenant_a"],
            camera_id=None,
            alert_type="intrusion",
            severity="high",
            confidence=0.9,
        )
        session.add(alert)
        await session.flush()
        session.add(
            AlertClip(
                alert_id=alert.id,
                file_path=str(thumb),
                thumbnail_path=str(thumb),
                duration_s=1.0,
                size_bytes=100,
            )
        )
        await session.commit()
        aid = alert.id

    with patch("sentinel.api.nl_search.embed_frame", return_value=b"\x00" * 16):
        res = await owner_a.post(f"/api/nl-search/index-alert/{aid}")
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_motion_proposal_tenant_scoped_metrics(two_tenant_env):
    clients, ids, _ = two_tenant_env
    owner_a = clients["owner_a"]
    owner_b = clients["owner_b"]
    global_motion_proposal_engine._states.pop(ids["cam_a"], None)
    global_motion_proposal_engine._states.pop(ids["cam_b"], None)

    ev = await owner_a.post(
        "/api/motion-proposal/evaluate",
        json={"camera_id": ids["cam_a"], "timestamp": 10.0},
    )
    assert ev.status_code == 200
    mb = (await owner_b.get("/api/motion-proposal/metrics")).json()
    assert mb["active_cameras_tracked"] == 0
    assert mb["total_frames_processed"] == 0
    ma = (await owner_a.get("/api/motion-proposal/metrics")).json()
    assert ma["total_frames_processed"] == 1


@pytest.mark.asyncio
async def test_fleet_list_auth_pagination_and_staging_root(two_tenant_env, monkeypatch):
    clients, _, _ = two_tenant_env
    viewer_a = clients["viewer_a"]
    owner_a = clients["owner_a"]

    assert (await viewer_a.get("/api/fleet/ota/bundles")).status_code == 403
    assert (await owner_a.get("/api/fleet/ota/bundles?limit=201")).status_code == 422
    assert (await owner_a.get("/api/fleet/ota/bundles?limit=1")).status_code == 200

    # Non-prod fallback must not use shared predictable /tmp/sentinel-ota-staging
    monkeypatch.delenv("SENTINEL_OTA_STAGING_DIR", raising=False)
    monkeypatch.setattr(fleet_api, "_NONPROD_OTA_FALLBACK_ROOT", None)
    real_mkdir = Path.mkdir

    def fail_preferred(self, *args, **kwargs):
        if self.name == "ota":
            raise OSError("read-only")
        return real_mkdir(self, *args, **kwargs)

    with patch.object(Path, "mkdir", fail_preferred):
        root = fleet_api._ota_staging_root()
    assert root.name != "sentinel-ota-staging"
    assert root.name.startswith("sentinel-ota-staging-")


@pytest.mark.asyncio
async def test_acoustic_doa_tightened_cap_and_thread_offload(two_tenant_env):
    clients, ids, _ = two_tenant_env
    owner_a = clients["owner_a"]

    # Tightened cap > 1_048_576 rejected with 422
    too_big = await owner_a.post(
        "/api/acoustic/doa",
        json={
            "camera_id": ids["cam_a"],
            "stereo_pcm_base64": "A" * 1_048_600,
        },
    )
    assert too_big.status_code == 422

    # Valid roundtrip uses asyncio.to_thread
    stereo = np.zeros((2, 256), dtype="<i2")
    stereo[0, 50:150] = 10000
    stereo[1, 52:152] = 10000
    b64 = base64.b64encode(stereo.tobytes()).decode("ascii")
    called = []
    real_to_thread = asyncio.to_thread

    async def spy(func, *args, **kwargs):
        called.append(getattr(func, "__name__", ""))
        return await real_to_thread(func, *args, **kwargs)

    with patch("sentinel.api.acoustic.asyncio.to_thread", side_effect=spy):
        ok = await owner_a.post(
            "/api/acoustic/doa",
            json={"camera_id": ids["cam_a"], "stereo_pcm_base64": b64},
        )
    assert ok.status_code == 200
    assert "_decode_and_analyze_doa" in called


@pytest.mark.asyncio
async def test_digital_twin_bounds_and_asset_quota(two_tenant_env, monkeypatch):
    clients, ids, _ = two_tenant_env
    owner_a = clients["owner_a"]

    assert (await owner_a.get("/api/digital-twin/floor-plans?limit=501")).status_code == 422
    assert (
        await owner_a.post(
            "/api/digital-twin/project",
            json={
                "camera_id": ids["cam_a"],
                "floor_plan_id": 1,
                "points": [[1.0]],
            },
        )
    ).status_code == 422
    assert (
        await owner_a.post(
            "/api/digital-twin/project",
            json={
                "camera_id": ids["cam_a"],
                "floor_plan_id": 1,
                "bboxes": [[1.0, 2.0]],
            },
        )
    ).status_code == 422
    assert (
        await owner_a.post(
            "/api/digital-twin/calibrate-depth",
            json={
                "camera_id": ids["cam_a"],
                "floor_plan_id": 1,
                "fx": 500.0,
                "fy": 500.0,
                "cx": 320.0,
                "cy": 240.0,
                "relative_depths": [1.0] * 513,
                "metric_ground_truths_m": [1.0] * 513,
            },
        )
    ).status_code == 422

    monkeypatch.setattr(digital_twin_api, "_MAX_TWIN_ASSETS_PER_TENANT", 1)
    glb = base64.b64encode(b"glTF\x02\x00\x00\x00" + b"\x00" * 24).decode("ascii")
    assert (
        await owner_a.post(
            "/api/digital-twin/assets",
            json={"filename": "a.glb", "payload_base64": glb},
        )
    ).status_code == 201
    assert (
        await owner_a.post(
            "/api/digital-twin/assets",
            json={"filename": "b.glb", "payload_base64": glb},
        )
    ).status_code == 409


@pytest.mark.asyncio
async def test_webhooks_audit_and_rate_limit(two_tenant_env):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]

    created = await owner_a.post(
        "/api/webhooks",
        json={"url": "https://example.com/hook", "events": ["alert.created"]},
    )
    assert created.status_code == 201
    wid = created.json()["id"]

    with patch(
        "sentinel.api.webhooks.deliver_webhook_attempt",
        new=AsyncMock(return_value=(True, 200, None)),
    ):
        codes = [
            (await owner_a.post(f"/api/webhooks/{wid}/test")).status_code
            for _ in range(11)
        ]
    assert codes[:10] == [200] * 10
    assert codes[10] == 429

    assert (await owner_a.delete(f"/api/webhooks/{wid}")).status_code == 204
    async for session in get_session(engine):
        actions = {
            r.action
            for r in (
                await session.execute(
                    select(AuditLog).where(AuditLog.tenant_id == ids["tenant_a"])
                )
            ).scalars().all()
        }
        assert {"webhook.create", "webhook.delete"} <= actions


@pytest.mark.asyncio
async def test_settings_secret_collision_sanitized_test_audit_and_revocation(
    two_tenant_env,
):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]

    # Initial secret
    r1 = await owner_a.put(
        "/api/settings/notifications",
        json={
            "slack": {
                "enabled": True,
                "webhook_url": "https://hooks.slack.com/services/T1/B1/init",
            }
        },
    )
    assert r1.status_code == 200
    # Updating secret to a real string containing "****" MUST overwrite it!
    new_val = "https://hooks.slack.com/services/T1/B1/new****token"
    r2 = await owner_a.put(
        "/api/settings/notifications",
        json={"slack": {"enabled": True, "webhook_url": new_val}},
    )
    assert r2.status_code == 200
    async for session in get_session(engine):
        user = await session.get(User, ids["owner_a"])
        dec = decrypt_preferences(user.notification_prefs)
        assert dec["slack"]["webhook_url"] == new_val

    # Test results omit last_error and rate limit triggers 429
    with patch(
        "sentinel.notifications.tasks.dispatch_with_tracking",
        new=AsyncMock(
            return_value={
                "channel": "slack",
                "delivery_status": "failed",
                "retry_count": 1,
                "last_error": "secret-internal-detail",
            }
        ),
    ):
        resp = await owner_a.post("/api/settings/notifications/test")
        assert resp.status_code == 200
        item = resp.json()["results"][0]
        assert "last_error" not in item
        assert item["delivery_status"] == "failed"

    # toggle_detect_all(True) logs audit
    with patch("sentinel.api.settings.set_runtime_flag", new=AsyncMock()):
        t = await owner_a.post("/api/settings/toggle/detect-all?enabled=true")
    assert t.status_code == 200
    async for session in get_session(engine):
        actions = {
            r.action
            for r in (
                await session.execute(
                    select(AuditLog).where(AuditLog.tenant_id == ids["tenant_a"])
                )
            ).scalars().all()
        }
        assert "settings.detect_all_enabled" in actions

    # change_password calls publish_revocations_async([user.id])
    with patch(
        "sentinel.api.settings.publish_revocations_async", new=AsyncMock()
    ) as pub_mock:
        pw = await owner_a.post(
            "/api/settings/password/change",
            json={
                "current_password": "Password!123",
                "new_password": "NewPassword!456",
            },
        )
    assert pw.status_code == 200
    pub_mock.assert_awaited_once_with([ids["owner_a"]])


@pytest.mark.asyncio
async def test_federated_ceil_epsilon_auth_and_delta_cap(two_tenant_env):
    clients, _, _ = two_tenant_env
    viewer_a = clients["viewer_a"]
    owner_a = clients["owner_a"]

    assert federated_api._ceil_epsilon(0.1234561) == 0.123457
    assert federated_api._floor_remaining_epsilon(10.0, 0.1234561) == 9.876543
    assert (await viewer_a.get("/api/federated/status")).status_code == 403
    assert (await viewer_a.get("/api/federated/rounds")).status_code == 403

    big_delta = {f"f{i}": 0.1 for i in range(65)}
    res = await owner_a.post(
        "/api/federated/rounds",
        json={
            "pattern": "rapid_approach",
            "updates": [{"site_id": "s1", "delta": big_delta}],
        },
    )
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_provenance_negative_cid_and_c2pa_validation(two_tenant_env):
    clients, ids, _ = two_tenant_env
    owner_a = clients["owner_a"]

    fake_b64 = base64.b64encode(b"bitstream").decode("ascii")
    for bad_cid in (-1, "-1", ids["cam_b"]):
        with patch.object(
            provenance_api.global_sei_watermarker,
            "extract_watermarks",
            return_value=[{"manifest": {"camera_id": bad_cid}}],
        ):
            err, _ = provenance_api._decode_and_verify_clip_sync(
                fake_b64, {ids["cam_a"]}, None, None, None, "h264"
            )
            assert err == "forbidden_camera"

    # Invalid base64 padding fails closed
    bad_c2pa = await owner_a.post(
        "/api/trust/provenance/verify-c2pa",
        json={"mp4_base64": "!!!!invalid!!!!=="},
    )
    assert bad_c2pa.status_code == 422


@pytest.mark.asyncio
async def test_incidents_suspend_gate_and_reopen_clears_closed_at(two_tenant_env):
    from fastapi import HTTPException
    from starlette.requests import Request
    from sentinel.api import incidents as incidents_api

    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    viewer_a = clients["viewer_a"]

    created = await owner_a.post("/api/incidents", json={"title": "Test Inc"})
    assert created.status_code == 201
    inc_id = created.json()["id"]

    # Viewer cannot pass suspend_mode=True
    denied = await viewer_a.post(
        f"/api/incidents/{inc_id}/vlm-triage?suspend_mode=true"
    )
    assert denied.status_code == 403

    # Direct guard check: a non-owner/non-admin writable user cannot trigger suspend_mode=True
    scope = {
        "type": "http",
        "method": "POST",
        "path": f"/api/incidents/{inc_id}/vlm-triage",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    }
    non_admin = User(
        id=999,
        tenant_id=ids["tenant_a"],
        email="op@test.com",
        password_hash="x",
        role="operator",
        is_active=True,
        is_platform_admin=False,
    )
    async for session in get_session(engine):
        with pytest.raises(HTTPException) as exc_info:
            await incidents_api.triage_incident_vlm(
                incident_id=inc_id,
                request=Request(scope),
                suspend_mode=True,
                user=non_admin,
                session=session,
                vlm_service=None,
            )
        assert exc_info.value.status_code == 403

    # Closing sets closed_at; reopening clears closed_at
    closed = await owner_a.patch(f"/api/incidents/{inc_id}", json={"status": "closed"})
    assert closed.status_code == 200
    assert closed.json()["closed_at"] is not None

    reopened = await owner_a.patch(f"/api/incidents/{inc_id}", json={"status": "open"})
    assert reopened.status_code == 200
    assert reopened.json()["closed_at"] is None


@pytest.mark.asyncio
async def test_alerts_escalated_downgrade_blocked_feedback_bounds_and_nosniff(
    two_tenant_env, tmp_path, monkeypatch
):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    admin_a = clients["admin_a"]

    clips_dir = tmp_path / "clips"
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    tdir = clips_dir / str(ids["tenant_a"])
    tdir.mkdir(parents=True, exist_ok=True)
    thumb = tdir / "alert_nosniff.jpg"
    thumb.write_bytes(b"\xff\xd8\xff\xe0test")

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=ids["tenant_a"],
            camera_id=ids["cam_a"],
            alert_type="intrusion",
            severity="high",
            confidence=0.95,
            status="escalated",
        )
        session.add(alert)
        await session.flush()
        session.add(
            AlertClip(
                alert_id=alert.id,
                file_path=str(thumb),
                thumbnail_path=str(thumb),
                duration_s=1.0,
                size_bytes=8,
            )
        )
        await session.commit()
        aid = alert.id

    # Admin (non-owner) cannot downgrade escalated alert via /status or /feedback
    assert (
        await admin_a.patch(f"/api/alerts/{aid}/status?new_status=reviewed")
    ).status_code == 403
    assert (
        await admin_a.post(
            f"/api/alerts/{aid}/feedback",
            json={"is_false_positive": True, "reason": "other"},
        )
    ).status_code == 403

    # Feedback bounds rejected with 422
    assert (
        await owner_a.post(
            f"/api/alerts/{aid}/feedback",
            json={"is_false_positive": False, "notes": "x" * 2001},
        )
    ).status_code == 422
    assert (
        await owner_a.post(
            f"/api/alerts/{aid}/feedback",
            json={
                "is_false_positive": False,
                "corrected_bbox": {"bad_key": 1.0},
            },
        )
    ).status_code == 422

    # Owner can downgrade escalated alert
    assert (
        await owner_a.patch(f"/api/alerts/{aid}/status?new_status=reviewed")
    ).status_code == 200

    # Media endpoint sets X-Content-Type-Options: nosniff
    media = await owner_a.get(f"/api/alerts/media/{aid}/thumbnail")
    assert media.status_code == 200
    assert media.headers.get("x-content-type-options") == "nosniff"


@pytest.mark.asyncio
async def test_audit_chain_batched_verify_and_watermark_validation(
    two_tenant_env, monkeypatch
):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]

    from sentinel.security.merkle_audit import global_merkle_engine

    async for session in get_session(engine):
        for i in range(5):
            await global_merkle_engine.append_block(
                session,
                tenant_id=ids["tenant_a"],
                action=f"test.step.{i}",
                payload={"i": i},
                actor_id=ids["owner_a"],
                commit=False,
            )
        await session.commit()

    monkeypatch.setattr(audit_chain_api, "_VERIFY_BATCH_SIZE", 2)
    vr = await owner_a.get("/api/audit/chain/verify")
    assert vr.status_code == 200
    assert vr.json()["valid"] is True
    assert vr.json()["total_blocks"] == 5

    # Non-integer tenant_id in watermark returns 422 (never 500)
    with patch.object(
        audit_chain_api.global_sei_watermarker,
        "extract_watermarks",
        return_value=[{"manifest": {"tenant_id": "abc"}}],
    ):
        wm = await owner_a.post(
            "/api/audit/chain/watermark/verify",
            json={"video_base64": base64.b64encode(b"data").decode("ascii")},
        )
    assert wm.status_code == 422


@pytest.mark.asyncio
async def test_e2ee_size_cap_user_cap_and_pagination(two_tenant_env, monkeypatch):
    clients, _, _ = two_tenant_env
    owner_a = clients["owner_a"]

    oversized = await owner_a.post(
        "/api/e2ee/envelopes",
        json={
            "key_kind": "shamir_share",
            "public_key_b64": "AAAA",
            "wrapped_envelope": {"ciphertext_b64": "x" * 70_000},
        },
    )
    assert oversized.status_code == 413

    monkeypatch.setattr(e2ee_api, "_MAX_ENVELOPES_PER_USER", 1)
    assert (
        await owner_a.post(
            "/api/e2ee/envelopes",
            json={
                "key_kind": "shamir_share",
                "public_key_b64": "AAAA",
                "wrapped_envelope": {"ciphertext_b64": "ok"},
            },
        )
    ).status_code == 201
    assert (
        await owner_a.post(
            "/api/e2ee/envelopes",
            json={
                "key_kind": "shamir_share",
                "public_key_b64": "BBBB",
                "wrapped_envelope": {"ciphertext_b64": "ok2"},
            },
        )
    ).status_code == 409
    assert (await owner_a.get("/api/e2ee/envelopes?limit=201")).status_code == 422


@pytest.mark.asyncio
async def test_privacy_box_bounds_and_sanitized_failure_reason(two_tenant_env):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]

    async for session in get_session(engine):
        inc = Incident(tenant_id=ids["tenant_a"], title="Privacy Test")
        session.add(inc)
        await session.commit()
        inc_id = inc.id

    assert (
        await owner_a.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "foia",
                "recipient_identifier": "req@example.com",
                "redact_boxes_per_frame": [[] for _ in range(65)],
            },
        )
    ).status_code == 422

    with patch(
        "sentinel.services.incident_frames.load_incident_retained_frames",
        new=AsyncMock(side_effect=RuntimeError("/secret/internal/path/boom")),
    ):
        res = await owner_a.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "foia",
                "recipient_identifier": "req@example.com",
            },
        )
    assert res.status_code == 500
    async for session in get_session(engine):
        pack = (
            await session.execute(
                select(DisclosurePack).where(DisclosurePack.incident_id == inc_id)
            )
        ).scalar_one()
        assert "/secret/internal" not in (pack.failure_reason or "")
        assert pack.failure_reason == "disclosure_export_failed:RuntimeError"


@pytest.mark.asyncio
async def test_camera_bridge_ipv4_mapped_and_streaming_cap():
    assert camera_bridge_api._allowed(ipaddress.ip_address("::ffff:127.0.0.1")) is False
    assert (
        camera_bridge_api._allowed(ipaddress.ip_address("::ffff:169.254.169.254"))
        is False
    )
    assert camera_bridge_api._allowed(ipaddress.ip_address("::ffff:8.8.8.8")) is False
    assert (
        camera_bridge_api._allowed(ipaddress.ip_address("::ffff:192.168.1.10")) is True
    )

    class _FakeStreamResp:
        status_code = 200

        async def aiter_bytes(self):
            for _ in range(10):
                yield b"A" * 64_000

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    fake_client = MagicMock()
    fake_client.stream.return_value = _FakeStreamResp()
    fake_client.__aenter__ = AsyncMock(return_value=fake_client)
    fake_client.__aexit__ = AsyncMock(return_value=False)

    creds = camera_bridge_api.BridgeCredentials(
        host="192.168.1.10", password="password123"
    )
    with (
        patch.object(
            camera_bridge_api,
            "resolve_private_host",
            new=AsyncMock(return_value="192.168.1.10"),
        ),
        patch.object(camera_bridge_api.httpx, "AsyncClient", return_value=fake_client),
    ):
        with pytest.raises(Exception) as exc_info:
            await camera_bridge_api.list_bridge_streams(creds)
        assert getattr(exc_info.value, "status_code", None) == 502


@pytest.mark.asyncio
async def test_s3_and_ha_bridge_validation_and_prod_no_plaintext(two_tenant_env):
    clients, _, _ = two_tenant_env
    owner_a = clients["owner_a"]

    # Invalid bucket_name / region_name -> 422
    assert (
        await owner_a.put(
            "/api/s3-archive/config",
            json={
                "bucket_name": "BAD..BUCKET",
                "region_name": "us-east-1",
                "access_key_id": "AKIA123456",
            },
        )
    ).status_code == 422
    assert (
        await owner_a.put(
            "/api/s3-archive/config",
            json={
                "bucket_name": "valid-bucket",
                "region_name": "bad region!",
                "access_key_id": "AKIA123456",
            },
        )
    ).status_code == 422

    # Production refuses plaintext fallback for both S3 and HA bridge
    prod_cfg = load_config().model_copy(update={"environment": "production"})
    with patch.object(s3_archive_api, "load_config", return_value=prod_cfg):
        cfg_obj = S3ArchiveConfig(
            tenant_id=1, secret_access_key_enc="legacy-plaintext-secret"
        )
        assert s3_archive_api._resolve_s3_secret_optional(cfg_obj) is None
    with patch.object(ha_bridge_api, "load_config", return_value=prod_cfg):
        ha_obj = HABridgeConfig(tenant_id=1, mqtt_password_enc="legacy-plaintext-pw")
        assert ha_bridge_api.resolve_mqtt_password(ha_obj) is None

    # HA bridge rejects invalid schemes and MQTT wildcards
    assert (
        await owner_a.put(
            "/api/ha-bridge/config",
            json={
                "topic_prefix": "sentinel/#",
                "discovery_prefix": "homeassistant",
            },
        )
    ).status_code == 422
    assert (
        await owner_a.put(
            "/api/ha-bridge/config",
            json={
                "topic_prefix": "sentinel",
                "re_stream_base_url": "file:///etc/passwd",
            },
        )
    ).status_code == 422


@pytest.mark.asyncio
async def test_low_severity_router_hardening(two_tenant_env, tmp_path, monkeypatch):
    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]
    clips_dir = tmp_path / "clips"
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))

    # alpr VOI pagination limit cap
    assert (await owner_a.get("/api/alpr/voi?limit=501")).status_code == 422

    # heatmap limit cap
    assert (
        await owner_a.get(f"/api/heatmap/{ids['cam_a']}/history?limit=501")
    ).status_code == 422

    # timelapse non-.mp4 rejected with 400
    assert (
        await owner_a.get(f"/api/timelapse/download/camera{ids['cam_a']}_evil.txt")
    ).status_code == 400

    # patterns._inside_clips rejects symlinks
    pdir = clips_dir / str(ids["tenant_a"])
    pdir.mkdir(parents=True, exist_ok=True)
    target = tmp_path / "outside.mp4"
    target.write_bytes(b"secret")
    link = pdir / "sym_clip.mp4"
    link.unlink(missing_ok=True)
    link.symlink_to(target)
    assert patterns_api._inside_clips(str(link), ids["tenant_a"]) is None

    # sdk nosniff header
    bundle = await owner_a.get("/api/sdk/bundle/python")
    assert bundle.status_code == 200
    assert bundle.headers.get("x-content-type-options") == "nosniff"

    # onboarding rejects deeply nested JSON
    nested: dict = {"x": 1}
    for _ in range(12):
        nested = {"n": nested}
    assert (
        await owner_a.post("/api/onboarding/step/1", json={"data": nested})
    ).status_code == 422

    # hotkeys bounds
    assert (
        await owner_a.post(
            "/api/hotkeys",
            json={
                "name": "a" * 129,
                "key_combo": "ctrl+f6",
                "camera_id": ids["cam_a"],
                "profile_id": ids["prof_a1"],
            },
        )
    ).status_code == 422

    # reid finite checks and transit ordering
    assert (
        await owner_a.post(
            "/api/reid/topology",
            json={
                "from_camera_id": ids["cam_a"],
                "to_camera_id": ids["cam_a"],
                "min_transit_seconds": 10.0,
                "max_transit_seconds": 5.0,
            },
        )
    ).status_code == 422

    # onvif bounds and truthful simulated marker
    assert (
        await owner_a.post(
            "/api/onvif/probe",
            json={"ip_address": "not-an-ip"},
        )
    ).status_code == 422
    probe_ok = await owner_a.post(
        "/api/onvif/probe", json={"ip_address": "192.168.1.50"}
    )
    assert probe_ok.status_code == 200
    assert probe_ok.json()["simulated"] is True

    # cellular pending request cap + real alert count in stats (no hardcoded 150)
    stats_empty = await owner_a.get("/api/cellular/stats")
    assert stats_empty.status_code == 200
    assert stats_empty.json()["efficiency"]["theoretical_raw_bytes"] == 0

    from sentinel.models.cellular import DeferredClipRequest

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=ids["tenant_a"],
            camera_id=ids["cam_a"],
            alert_type="person",
            severity="high",
            confidence=0.9,
        )
        session.add(alert)
        await session.flush()
        session.add(
            DeferredClipRequest(
                tenant_id=ids["tenant_a"],
                alert_id=alert.id,
                camera_id=ids["cam_a"],
                requested_by_user_id=ids["owner_a"],
                status="pending",
                byte_size=1024,
            )
        )
        await session.commit()
        aid = alert.id

    with patch.object(cellular_api, "_MAX_PENDING_CLIP_REQUESTS_PER_TENANT", 1):
        capped = await owner_a.post(
            "/api/cellular/request-clip",
            json={"alert_id": aid, "camera_id": ids["cam_a"]},
        )
    assert capped.status_code == 429


@pytest.mark.asyncio
async def test_fleet_b64_precheck_plugins_ratelimit_and_s3_ratelimit(
    two_tenant_env, monkeypatch
):
    from sentinel.models.fleet import FleetOTABundle

    clients, ids, engine = two_tenant_env
    owner_a = clients["owner_a"]

    # fleet.py checks base64 length BEFORE calling base64.b64decode
    async for session in get_session(engine):
        session.add(
            FleetOTABundle(
                tenant_id=ids["tenant_a"],
                bundle_id="precheck-bundle-1",
                ota_sequence=1,
                target_version="1.0.0",
                manifest_sha256="a" * 64,
                signature_b64="sig",
                artifact_sha256="b" * 64,
                artifact_verified=False,
                status="manifest_staged",
            )
        )
        await session.commit()

    monkeypatch.setenv("SENTINEL_OTA_MAX_ARTIFACT_BYTES", "16")
    real_b64decode = fleet_api.base64.b64decode
    decode_calls = 0

    def spy_b64decode(data, *args, **kwargs):
        nonlocal decode_calls
        if data == "A" * 64:
            decode_calls += 1
            raise AssertionError("b64decode should not be called for oversized input")
        return real_b64decode(data, *args, **kwargs)

    with patch.object(fleet_api.base64, "b64decode", side_effect=spy_b64decode):
        too_big = await owner_a.post(
            "/api/fleet/ota/bundles/precheck-bundle-1/artifact",
            json={"artifact_b64": "A" * 64},
        )
    assert too_big.status_code == 413
    assert decode_calls == 0

    # plugins.py execute_plugin enforces rate limit (429 after 20 calls)
    codes = [
        (
            await owner_a.post(
                "/api/plugins/nonexistent-plugin/execute",
                json={"confidence_threshold": 0.4},
            )
        ).status_code
        for _ in range(21)
    ]
    assert codes[20] == 429

    # s3_archive.py test-connection enforces rate limit (429 after 10 calls)
    s3_codes = [
        (await owner_a.post("/api/s3-archive/test-connection")).status_code
        for _ in range(11)
    ]
    assert s3_codes[10] == 429

