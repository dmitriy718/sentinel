"""Owner add/remove and recording-coverage changes under owner dual control."""

from __future__ import annotations

from datetime import timedelta

import pytest

from sentinel.config import SentinelConfig
from sentinel.footage.executor import run_due_footage_changes
from sentinel.footage.policy import utcnow
from sentinel.models.base import get_session
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.user import User
from sentinel.models.zone import Zone
from tests.conftest import _make_client, _setup_db
from tests.footage_helpers import seed_tenant


async def _seed_profile_with_zone(engine, camera_id: int) -> tuple[int, int]:
    async for session in get_session(engine):
        profile = CameraProfile(camera_id=camera_id, name="Default", template="general", is_active=True)
        session.add(profile)
        await session.flush()
        zone = Zone(
            camera_id=camera_id, profile_id=profile.id, name="Door", zone_type="intrusion",
            polygon=[[0, 0], [100, 0], [100, 100]], config={}, is_enabled=True,
        )
        session.add(zone)
        await session.commit()
        return profile.id, zone.id
    raise RuntimeError("unreachable")


@pytest.fixture
async def two_owner_env():
    engine = await _setup_db()
    tenant_id, users, camera_id = await seed_tenant(
        engine, "dual", [("o1@d.test", "owner"), ("o2@d.test", "owner"), ("admin@d.test", "admin"),
                         ("viewer@d.test", "viewer")]
    )
    _, zone_id = await _seed_profile_with_zone(engine, camera_id)
    clients = {email: await _make_client(engine, email=email) for email in users}
    yield {"engine": engine, "tenant": tenant_id, "users": users, "camera": camera_id,
           "zone": zone_id, "c": clients}
    for client in clients.values():
        await client.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


async def _zone(engine, zone_id):
    async for session in get_session(engine):
        return await session.get(Zone, zone_id)


async def _role(engine, user_id):
    async for session in get_session(engine):
        return (await session.get(User, user_id)).role


@pytest.mark.asyncio
async def test_zone_delete_needs_second_owner_then_applies_on_approval(two_owner_env):
    env = two_owner_env
    c = env["c"]
    assert (await c["admin@d.test"].delete(f"/api/zones/{env['zone']}")).status_code == 403
    res = await c["o1@d.test"].delete(f"/api/zones/{env['zone']}")
    assert res.status_code == 202
    assert await _zone(env["engine"], env["zone"]) is not None
    change_id = res.json()["change_request"]["id"]
    ok = await c["o2@d.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert ok.status_code == 200
    assert ok.json()["status"] == "executed"
    assert await _zone(env["engine"], env["zone"]) is None


@pytest.mark.asyncio
async def test_renaming_or_enabling_a_zone_is_not_gated(two_owner_env):
    env = two_owner_env
    res = await env["c"]["admin@d.test"].patch(f"/api/zones/{env['zone']}", json={"name": "Front door"})
    assert res.status_code == 200
    assert res.json()["name"] == "Front door"
    narrowing = await env["c"]["admin@d.test"].patch(
        f"/api/zones/{env['zone']}", json={"is_enabled": False}
    )
    assert narrowing.status_code == 403


@pytest.mark.asyncio
async def test_camera_delete_and_detect_all_off_are_gated(two_owner_env, monkeypatch):
    env = two_owner_env
    c = env["c"]
    res = await c["o1@d.test"].delete(f"/api/cameras/{env['camera']}")
    assert res.status_code == 202
    assert res.json()["change_request"]["action"] == "camera.delete"
    detect = await c["o1@d.test"].post("/api/settings/toggle/detect-all?enabled=false")
    assert detect.status_code == 202
    assert detect.json()["change_request"]["action"] == "detect_all.disable"


@pytest.mark.asyncio
async def test_single_owner_coverage_change_applies_immediately(authed_client):
    # A sole owner's request is approved on creation and applied inline, so
    # the endpoint keeps its original response.
    res = await authed_client.delete("/api/cameras/1")
    assert res.status_code == 204
    assert (await authed_client.get("/api/cameras/1")).status_code == 404


@pytest.mark.asyncio
async def test_promote_owner_requires_existing_owners(two_owner_env):
    env = two_owner_env
    c = env["c"]
    admin_id = env["users"]["admin@d.test"]
    assert (await c["admin@d.test"].post(f"/api/footage/owners/{admin_id}/promote")).status_code == 403
    res = await c["o1@d.test"].post(f"/api/footage/owners/{admin_id}/promote")
    assert res.status_code == 202
    assert await _role(env["engine"], admin_id) == "admin"
    change_id = res.json()["change_request"]["id"]
    await c["o2@d.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert await _role(env["engine"], admin_id) == "owner"


@pytest.mark.asyncio
async def test_owner_leaving_with_consent_applies_after_other_owner_approves(two_owner_env):
    env = two_owner_env
    c = env["c"]
    o2 = env["users"]["o2@d.test"]
    res = await c["o2@d.test"].post(f"/api/footage/owners/{o2}/remove")
    assert res.status_code == 202
    change_id = res.json()["change_request"]["id"]
    ok = await c["o1@d.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert ok.json()["status"] == "executed"
    assert await _role(env["engine"], o2) == "viewer"


@pytest.mark.asyncio
async def test_removing_unresponsive_owner_waits_seven_days_and_can_be_stopped(two_owner_env):
    env = two_owner_env
    c = env["c"]
    o2 = env["users"]["o2@d.test"]
    res = await c["o1@d.test"].post(f"/api/footage/owners/{o2}/remove")
    assert res.status_code == 202
    change = res.json()["change_request"]
    assert change["status"] == "approved"
    assert await _role(env["engine"], o2) == "owner"

    config = SentinelConfig()
    assert await run_due_footage_changes(env["engine"], config) == 0
    later = utcnow() + timedelta(days=7, seconds=5)
    assert await run_due_footage_changes(env["engine"], config, now=later) == 1
    assert await _role(env["engine"], o2) == "viewer"


@pytest.mark.asyncio
async def test_owner_being_removed_can_stop_it(two_owner_env):
    env = two_owner_env
    c = env["c"]
    o2 = env["users"]["o2@d.test"]
    res = await c["o1@d.test"].post(f"/api/footage/owners/{o2}/remove")
    change_id = res.json()["change_request"]["id"]
    stop = await c["o2@d.test"].post(f"/api/footage/changes/{change_id}/reject")
    assert stop.json()["status"] == "rejected"


@pytest.mark.asyncio
async def test_last_owner_cannot_be_removed(authed_client):
    users = (await authed_client.get("/api/footage/owners")).json()["users"]
    me = next(u for u in users if u["is_owner"])
    res = await authed_client.post(f"/api/footage/owners/{me['id']}/remove")
    assert res.status_code == 409


@pytest.mark.asyncio
async def test_demo_mode_refuses_real_cameras(two_owner_env):
    engine = two_owner_env["engine"]
    async for session in get_session(engine):
        session.add(User(tenant_id=two_owner_env["tenant"], email="pa@d.test",
                         password_hash=__import__("sentinel.utils.security", fromlist=["hash_password"]).hash_password("password123"),
                         role="admin", is_platform_admin=True))
        await session.commit()
    pa = await _make_client(engine, email="pa@d.test")
    try:
        res = await pa.post(f"/api/admin/demo/start/{two_owner_env['camera']}")
        assert res.status_code == 404
        assert "virtual" in res.json()["detail"]
    finally:
        await pa.aclose()


@pytest.mark.asyncio
async def test_hotkey_profile_switch_is_gated(two_owner_env):
    env = two_owner_env
    engine = env["engine"]
    from sentinel.models.hotkey import HotkeyBinding

    async for session in get_session(engine):
        narrow = CameraProfile(camera_id=env["camera"], name="Night", template="general", is_active=False)
        session.add(narrow)
        await session.flush()
        session.add(HotkeyBinding(tenant_id=env["tenant"], key_combo="ctrl+1", name="Night mode",
                                  camera_id=env["camera"], profile_id=narrow.id, is_enabled=True))
        await session.commit()
        narrow_id = narrow.id
    admin = env["c"]["admin@d.test"]
    assert (await admin.post("/api/hotkeys/trigger/ctrl+1")).status_code == 403
    res = await env["c"]["o1@d.test"].post("/api/hotkeys/trigger/ctrl+1")
    assert res.status_code == 202
    async for session in get_session(engine):
        assert (await session.get(CameraProfile, narrow_id)).is_active is False


@pytest.mark.asyncio
async def test_removed_owner_can_consent_to_skip_the_wait(two_owner_env):
    env = two_owner_env
    c = env["c"]
    o2 = env["users"]["o2@d.test"]
    res = await c["o1@d.test"].post(f"/api/footage/owners/{o2}/remove")
    change_id = res.json()["change_request"]["id"]
    consent = await c["o2@d.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert consent.status_code == 200
    assert consent.json()["status"] == "executed"
    assert await _role(env["engine"], o2) == "viewer"


@pytest.mark.asyncio
async def test_stopped_owner_removal_cannot_be_refiled_immediately(two_owner_env):
    env = two_owner_env
    c = env["c"]
    o2 = env["users"]["o2@d.test"]
    res = await c["o1@d.test"].post(f"/api/footage/owners/{o2}/remove")
    await c["o2@d.test"].post(f"/api/footage/changes/{res.json()['change_request']['id']}/reject")
    again = await c["o1@d.test"].post(f"/api/footage/owners/{o2}/remove")
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_approved_request_executes_only_once(two_owner_env):
    from sentinel.footage.executor import execute_approved_request
    from sentinel.models.footage_change import FootageChangeRequest

    env = two_owner_env
    res = await env["c"]["o1@d.test"].post(f"/api/footage/owners/{env['users']['o2@d.test']}/remove")
    change_id = res.json()["change_request"]["id"]
    config = SentinelConfig()
    later = utcnow() + timedelta(days=8)
    async for session in get_session(env["engine"]):
        request = await session.get(FootageChangeRequest, change_id)
        request.execute_after = utcnow()
        await session.commit()
        first = await execute_approved_request(session, request, config, later)
    async for session in get_session(env["engine"]):
        request = await session.get(FootageChangeRequest, change_id)
        second = await execute_approved_request(session, request, config, later)
        assert (first, second) == (True, False)
        assert request.status == "executed"
