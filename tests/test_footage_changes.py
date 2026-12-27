"""Owner dual control for footage changes: who may request, approve, reject."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from sentinel.footage.changes import approve_change_request, create_change_request
from sentinel.footage.policy import utcnow
from sentinel.models.base import get_session
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.incident import Incident
from sentinel.models.tenant import Tenant
from tests.conftest import _make_client, _setup_db
from tests.footage_helpers import load_user, seed_tenant


@pytest.fixture
async def org():
    """Tenant A: two owners, an admin, a viewer, a platform admin. Tenant B: one owner."""
    engine = await _setup_db()
    tenant_a, users_a, cam_a = await seed_tenant(
        engine,
        "alpha",
        [
            ("owner1@a.test", "owner"),
            ("owner2@a.test", "owner"),
            ("admin@a.test", "admin"),
            ("viewer@a.test", "viewer"),
            ("platform@a.test", "admin"),
        ],
        platform_admin_email="platform@a.test",
    )
    tenant_b, users_b, cam_b = await seed_tenant(engine, "bravo", [("owner@b.test", "owner")])
    clients = {}
    for email in [*users_a, *users_b]:
        clients[email] = await _make_client(engine, email=email)
    yield {
        "engine": engine,
        "tenant_a": tenant_a,
        "tenant_b": tenant_b,
        "users": {**users_a, **users_b},
        "c": clients,
    }
    for client in clients.values():
        await client.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


async def _tenant(engine, tenant_id) -> Tenant:
    async for session in get_session(engine):
        return await session.get(Tenant, tenant_id)


@pytest.mark.asyncio
async def test_single_owner_change_is_approved_but_retention_delayed(org):
    res = await org["c"]["owner@b.test"].put("/api/settings/system", json={"retention_days": 10})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "scheduled"
    change = body["pending_change"]
    assert change["action"] == "retention.decrease"
    assert change["status"] == "approved"
    assert change["required_approvals"] == 1
    assert change["execute_after"] > change["approved_at"]
    # Not applied yet: the decrease waits 7 days.
    assert (await _tenant(org["engine"], org["tenant_b"])).retention_days == 30


@pytest.mark.asyncio
async def test_two_owners_must_both_sign_off(org):
    c = org["c"]
    res = await c["owner1@a.test"].delete("/api/privacy/delete-all")
    assert res.status_code == 202
    assert res.json()["status"] == "pending_approval"
    change_id = res.json()["change_request"]["id"]
    assert res.json()["change_request"]["required_approvals"] == 2

    # The requester cannot approve twice.
    again = await c["owner1@a.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert again.status_code == 409

    # Admin, viewer, and platform admin cannot approve footage changes.
    for email in ("admin@a.test", "viewer@a.test", "platform@a.test"):
        denied = await c[email].post(f"/api/footage/changes/{change_id}/approve")
        assert denied.status_code == 403, email

    ok = await c["owner2@a.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert ok.status_code == 200
    assert ok.json()["status"] == "approved"
    assert sorted(ok.json()["approved_by"]) == sorted(
        [org["users"]["owner1@a.test"], org["users"]["owner2@a.test"]]
    )


@pytest.mark.asyncio
async def test_second_owner_requesting_same_change_counts_as_approval(org):
    c = org["c"]
    first = await c["owner1@a.test"].delete("/api/cameras/purge/deleted")
    assert first.status_code == 202
    assert first.json()["status"] == "pending_approval"
    second = await c["owner2@a.test"].delete("/api/cameras/purge/deleted")
    assert second.status_code == 202
    assert second.json()["change_request"]["id"] == first.json()["change_request"]["id"]
    assert second.json()["status"] == "approved"


@pytest.mark.asyncio
@pytest.mark.parametrize("email", ["admin@a.test", "viewer@a.test", "platform@a.test"])
async def test_non_owners_cannot_request_footage_changes(org, email):
    c = org["c"][email]
    assert (await c.delete("/api/privacy/delete-all")).status_code == 403
    assert (await c.post("/api/settings/toggle/clip-saving?enabled=false")).status_code == 403
    assert (await c.delete("/api/cameras/purge/deleted")).status_code == 403
    assert (
        await c.post("/api/s3-archive/reclaim", json={"older_than_days": 30})
    ).status_code == 403


@pytest.mark.asyncio
async def test_admin_cannot_shorten_retention_but_can_lengthen_it(org):
    admin = org["c"]["admin@a.test"]
    assert (await admin.put("/api/settings/system", json={"retention_days": 10})).status_code == 403
    res = await admin.put("/api/settings/system", json={"retention_days": 60})
    assert res.status_code == 200
    assert res.json()["status"] == "applied"
    assert (await _tenant(org["engine"], org["tenant_a"])).retention_days == 60


@pytest.mark.asyncio
async def test_retention_below_floor_rejected(org):
    res = await org["c"]["owner@b.test"].put("/api/settings/system", json={"retention_days": 3})
    assert res.status_code == 422


@pytest.mark.asyncio
async def test_cross_tenant_requests_are_invisible(org):
    c = org["c"]
    res = await c["owner1@a.test"].delete("/api/privacy/delete-all")
    change_id = res.json()["change_request"]["id"]
    assert (await c["owner@b.test"].post(f"/api/footage/changes/{change_id}/approve")).status_code == 404
    assert (await c["owner@b.test"].post(f"/api/footage/changes/{change_id}/reject")).status_code == 404
    listing = (await c["owner@b.test"].get("/api/footage/changes")).json()
    assert listing["requests"] == []
    viewer_listing = (await c["viewer@a.test"].get("/api/footage/changes")).json()
    assert viewer_listing["can_approve"] is False
    assert [r["id"] for r in viewer_listing["requests"]] == [change_id]


@pytest.mark.asyncio
async def test_any_owner_can_stop_an_approved_but_unexecuted_change(org):
    c = org["c"]
    res = await c["owner@b.test"].put("/api/settings/system", json={"retention_days": 10})
    change_id = res.json()["pending_change"]["id"]
    stop = await c["owner@b.test"].post(f"/api/footage/changes/{change_id}/reject")
    assert stop.status_code == 200
    assert stop.json()["status"] == "rejected"
    again = await c["owner@b.test"].post(f"/api/footage/changes/{change_id}/approve")
    assert again.status_code == 409


@pytest.mark.asyncio
async def test_pending_request_expires_after_72_hours(org):
    engine = org["engine"]
    owner1 = await load_user(engine, org["users"]["owner1@a.test"])
    owner2 = await load_user(engine, org["users"]["owner2@a.test"])
    past = utcnow() - timedelta(hours=73)
    async for session in get_session(engine):
        request = await create_change_request(session, owner1, "tenant.wipe_footage", now=past)
        await session.commit()
        request_id = request.id
    async for session in get_session(engine):
        with pytest.raises(Exception) as exc:
            await approve_change_request(session, owner2, request_id)
        assert getattr(exc.value, "status_code", None) == 409
    async for session in get_session(engine):
        stored = await session.get(FootageChangeRequest, request_id)
        assert stored.status == "expired"


@pytest.mark.asyncio
async def test_incident_delete_requires_approval_and_keeps_incident(org):
    c = org["c"]
    created = await c["owner1@a.test"].post("/api/incidents", json={"title": "Break-in"})
    assert created.status_code == 201
    incident_id = created.json()["id"]
    res = await c["admin@a.test"].delete(f"/api/incidents/{incident_id}")
    assert res.status_code == 403
    res = await c["owner1@a.test"].delete(f"/api/incidents/{incident_id}")
    assert res.status_code == 202
    assert res.json()["change_request"]["params"] == {"incident_id": incident_id}
    async for session in get_session(org["engine"]):
        assert await session.get(Incident, incident_id) is not None


@pytest.mark.asyncio
async def test_reclaim_requires_seven_day_floor(org):
    res = await org["c"]["owner@b.test"].post("/api/s3-archive/reclaim", json={"older_than_days": 0})
    assert res.status_code == 422
    res = await org["c"]["owner@b.test"].post("/api/s3-archive/reclaim", json={"older_than_days": 7})
    assert res.status_code == 202


@pytest.mark.asyncio
async def test_disable_clip_saving_goes_through_approval(org, monkeypatch):
    calls = []

    async def fake_set(config, tenant_id, name, value):
        calls.append((tenant_id, name, value))

    monkeypatch.setattr("sentinel.api.settings.set_runtime_flag", fake_set)
    c = org["c"]
    res = await c["owner1@a.test"].post("/api/settings/toggle/clip-saving?enabled=false")
    assert res.status_code == 202
    assert calls == []  # nothing applied by the API
    enable = await c["admin@a.test"].post("/api/settings/toggle/clip-saving?enabled=true")
    assert enable.status_code == 200
    assert calls == [(org["tenant_a"], "save_clips", True)]


@pytest.mark.asyncio
async def test_platform_admin_cannot_disable_tenant_recording(org):
    res = await org["c"]["platform@a.test"].post(
        f"/api/admin/toggle/save-clips?enabled=false&tenant_id={org['tenant_b']}"
    )
    assert res.status_code == 403


@pytest.mark.asyncio
async def test_requests_are_recorded_in_audit_chain(org):
    c = org["c"]
    await c["owner1@a.test"].delete("/api/privacy/delete-all")
    assert (await c["viewer@a.test"].get("/api/audit/chain/blocks?limit=50")).status_code == 403
    blocks = (await c["admin@a.test"].get("/api/audit/chain/blocks?limit=50")).json()["blocks"]
    actions = {b["action"] for b in blocks}
    assert {"footage.change_requested", "footage.change_approved"} <= actions
    verify = (await c["viewer@a.test"].get("/api/audit/chain/verify")).json()
    assert verify["valid"] is True
    async for session in get_session(org["engine"]):
        rows = (await session.execute(select(FootageChangeRequest))).scalars().all()
        assert len(rows) == 1


@pytest.mark.asyncio
async def test_only_one_retention_change_at_a_time_and_resave_is_idempotent(org):
    owner = org["c"]["owner@b.test"]
    first = await owner.put("/api/settings/system", json={"retention_days": 10})
    again = await owner.put("/api/settings/system", json={"retention_days": 10})
    assert again.status_code == 200
    assert again.json()["pending_change"]["id"] == first.json()["pending_change"]["id"]
    other = await owner.put("/api/settings/system", json={"retention_days": 8})
    assert other.status_code == 409


@pytest.mark.asyncio
async def test_escalation_protection_is_sticky(org):
    from sentinel.footage.protection import protected_evidence_paths
    from sentinel.models.alert import Alert, AlertClip

    engine = org["engine"]
    async for session in get_session(engine):
        from sentinel.models.camera import Camera
        cam = (await session.execute(select(Camera).where(Camera.tenant_id == org["tenant_a"]))).scalars().first()
        alert = Alert(tenant_id=org["tenant_a"], camera_id=cam.id, alert_type="person", severity="high", confidence=0.9)
        session.add(alert)
        await session.flush()
        session.add(AlertClip(alert_id=alert.id, file_path="/x/clip.mp4", duration_s=1.0, size_bytes=1))
        await session.commit()
        alert_id = alert.id
    c = org["c"]
    assert (await c["admin@a.test"].patch(f"/api/alerts/{alert_id}/status?new_status=escalated")).status_code == 200
    assert (await c["admin@a.test"].patch(f"/api/alerts/{alert_id}/status?new_status=reviewed")).status_code == 403
    assert (await c["owner1@a.test"].patch(f"/api/alerts/{alert_id}/status?new_status=reviewed")).status_code == 200
    async for session in get_session(engine):
        assert "/x/clip.mp4" in await protected_evidence_paths(session, org["tenant_a"])
