"""Face recognition API: onboarding, dual control, release roster, identities, sightings, privacy."""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from sentinel.compliance.policy import current_policy_hash
from sentinel.models.base import get_session
from tests.conftest import _make_client, _seed_base, _setup_db

SHA = hashlib.sha256(b"signed release scan").hexdigest()


async def _add_user(engine, tenant_id, email, role):
    from sentinel.models.user import User
    from sentinel.utils.security import hash_password

    async for session in get_session(engine):
        user = User(tenant_id=tenant_id, email=email, password_hash=hash_password("password123"), role=role)
        session.add(user)
        await session.commit()
        return user


@pytest.fixture
async def face_env(tmp_path, monkeypatch):
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config

    config = load_config()
    config.storage.faces_dir = str(tmp_path / "faces")
    monkeypatch.setattr(faces_api, "load_config", lambda: config)
    engine = await _setup_db()
    tenant, owner, camera = await _seed_base(engine)
    await _add_user(engine, tenant.id, "admin@test.com", "admin")
    await _add_user(engine, tenant.id, "viewer@test.com", "viewer")
    clients = {
        "owner": await _make_client(engine, "test@test.com"),
        "admin": await _make_client(engine, "admin@test.com"),
        "viewer": await _make_client(engine, "viewer@test.com"),
    }
    yield {"engine": engine, "tenant": tenant, "camera": camera, "config": config, **clients}
    for c in clients.values():
        await c.aclose()
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


async def _onboard(env, country="US", region="FL"):
    owner = env["owner"]
    r = await owner.put("/api/faces/onboarding/site", json={"name": "Home lab", "country": country,
                                                           "region": region, "site_type": "residential"})
    assert r.status_code == 200, r.text
    r = await owner.post("/api/faces/onboarding/acknowledge", json={"policy_hash": current_policy_hash()})
    assert r.status_code == 200, r.text


async def _make_identity(env, *, provisional=True, name="Visitor 1", with_thumb=True):
    from sentinel.faces.gallery import encrypt_embedding
    from sentinel.faces.media import write_media
    from sentinel.faces.persist import utcnow
    from sentinel.models.face import FaceRecognitionLog, KnownFace, KnownFaceSample

    async for session in get_session(env["engine"]):
        face = KnownFace(tenant_id=env["tenant"].id, name=name, label="visitor", provisional=provisional,
                         enrollment_status="ready", source="auto_consented", first_enrolled_at=utcnow(),
                         last_seen_at=utcnow(), sighting_count=3, expires_at=utcnow() + timedelta(days=7))
        session.add(face)
        await session.flush()
        vec = np.random.default_rng(face.id).normal(size=128).astype(np.float32)
        sample = KnownFaceSample(known_face_id=face.id, tenant_id=env["tenant"].id, status="ready",
                                 embedding_model="sface-2021dec")
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(env["tenant"].id, face.id, sample.id, vec)
        if with_thumb:
            ref = f"enroll:{face.id}:thumb"
            write_media(env["config"].storage.faces_dir, env["tenant"].id, "enroll", ref, b"\xff\xd8face")
            face.thumbnail_path = ref
        session.add(FaceRecognitionLog(tenant_id=env["tenant"].id, camera_id=env["camera"].id,
                                       known_face_id=face.id, confidence=0.7, similarity_band="strong",
                                       is_recognized=True))
        await session.commit()
        return face.id


async def _release(env, **extra):
    now = datetime.now(timezone.utc)
    body = {"signer_name": "Dima K", "signed_at": (now - timedelta(days=1)).isoformat(),
            "term_end": (now + timedelta(days=365)).isoformat(), "release_doc_sha256": SHA, **extra}
    r = await env["owner"].post("/api/faces/releases", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


# ── status / onboarding ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_status_has_no_personal_data_and_is_visible_to_viewers(face_env):
    r = await face_env["viewer"].get("/api/faces/status")
    assert r.status_code == 200
    body = r.json()
    assert body["embedding_dim"] == 128 and body["thresholds"]["source"] == "unmeasured"
    assert body["onboarding_state"] == "not_started" and body["ready"] is False


@pytest.mark.asyncio
async def test_onboarding_roles_and_flow(face_env):
    assert (await face_env["viewer"].get("/api/faces/onboarding")).status_code == 403
    assert (await face_env["admin"].put("/api/faces/onboarding/site", json={"name": "x", "country": "US"})).status_code == 403
    bad = await face_env["owner"].post("/api/faces/onboarding/acknowledge", json={"policy_hash": "0" * 64})
    assert bad.status_code == 409
    await _onboard(face_env)
    body = (await face_env["admin"].get("/api/faces/onboarding")).json()
    assert body["onboarding_state"] == "active" and body["policy"]["acknowledged"]
    cam = body["cameras"][0]
    # Default audience is public_facing; in Florida it is allowed (no BIPA-style block)
    assert cam["face_recognition_enabled"] is True
    assert cam["auto_enroll"]["active"] is False


# ── dual control for widening changes ────────────────────────────────────


@pytest.mark.asyncio
async def test_disable_is_immediate_but_reenable_needs_admin_or_cooling_off(face_env):
    await _onboard(face_env)
    cam = face_env["camera"].id
    r = await face_env["owner"].patch(f"/api/faces/cameras/{cam}", json={"face_recognition_enabled": False})
    assert r.json()["face_recognition_enabled"] is False and r.json()["pending_requests"] == []
    r = await face_env["owner"].patch(f"/api/faces/cameras/{cam}", json={"face_recognition_enabled": True})
    pending = r.json()["pending_requests"]
    assert r.json()["face_recognition_enabled"] is False and len(pending) == 1
    rid = pending[0]["id"]
    again = await face_env["owner"].post(f"/api/footage/changes/{rid}/approve")
    assert again.status_code == 409 and "cooling-off" in again.json()["detail"]
    ok = await face_env["admin"].post(f"/api/footage/changes/{rid}/approve")
    assert ok.status_code in (200, 202), ok.text
    body = (await face_env["owner"].get("/api/faces/onboarding")).json()
    assert body["cameras"][0]["face_recognition_enabled"] is True


@pytest.mark.asyncio
async def test_single_owner_reconfirms_after_24_hours(face_env):
    from sqlalchemy import update

    from sentinel.models.footage_change import FootageChangeApproval

    await _onboard(face_env)
    cam = face_env["camera"].id
    r = await face_env["owner"].patch(f"/api/faces/cameras/{cam}", json={"audience": "consented_population"})
    rid = r.json()["pending_requests"][0]["id"]
    async for session in get_session(face_env["engine"]):
        await session.execute(update(FootageChangeApproval).where(FootageChangeApproval.request_id == rid)
                              .values(created_at=datetime.now(timezone.utc) - timedelta(hours=25)))
        await session.commit()
        break
    ok = await face_env["owner"].post(f"/api/footage/changes/{rid}/approve")
    assert ok.status_code in (200, 202), ok.text
    body = (await face_env["owner"].get("/api/faces/onboarding")).json()
    assert body["cameras"][0]["audience"] == "consented_population"


@pytest.mark.asyncio
async def test_admin_cannot_approve_footage_changes(face_env):
    r = await face_env["owner"].post("/api/footage/changes", json={"action": "detect_all.disable"})
    if r.status_code in (200, 201, 202) and r.json().get("status") == "pending":
        rid = r.json()["id"]
        assert (await face_env["admin"].post(f"/api/footage/changes/{rid}/approve")).status_code == 403


@pytest.mark.asyncio
async def test_auto_enroll_requires_us_site_attestation_and_second_approver(face_env):
    from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION

    await _onboard(face_env, country="GB", region=None)
    body = {"attested": True, "attestation_version": AUTO_ENROLL_ATTESTATION_VERSION}
    assert (await face_env["owner"].post("/api/faces/auto-enroll", json=body)).status_code == 409
    await _onboard(face_env)
    stale = await face_env["owner"].post("/api/faces/auto-enroll", json={**body, "attestation_version": "old"})
    assert stale.status_code == 422
    r = await face_env["owner"].post("/api/faces/auto-enroll", json=body)
    assert r.status_code == 202 and r.json()["status"] == "pending_approval"
    assert "admin" in r.json()["detail"]
    await face_env["admin"].post(f"/api/footage/changes/{r.json()['change_request']['id']}/approve")
    assert (await face_env["owner"].get("/api/faces/status")).json()["auto_enroll"] is True
    off = await face_env["admin"].delete("/api/faces/auto-enroll")
    assert off.status_code == 200 and off.json()["auto_enroll_consented"] is False


# ── releases, identities ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_release_validation(face_env):
    now = datetime.now(timezone.utc)
    base = {"signer_name": "A", "signed_at": now.isoformat(), "term_end": (now + timedelta(days=30)).isoformat(),
            "release_doc_sha256": SHA}
    assert (await face_env["owner"].post("/api/faces/releases", json={**base, "release_doc_sha256": "x"})).status_code == 422
    assert (await face_env["owner"].post("/api/faces/releases", json={**base, "is_minor": True})).status_code == 422
    too_long = {**base, "term_end": (now + timedelta(days=4 * 365)).isoformat()}
    assert (await face_env["owner"].post("/api/faces/releases", json=too_long)).status_code == 422
    assert (await face_env["viewer"].post("/api/faces/releases", json=base)).status_code == 403


@pytest.mark.asyncio
async def test_identity_lifecycle_link_rename_merge_erase(face_env):
    fid = await _make_identity(face_env)
    dup = await _make_identity(face_env, name="Visitor 2")
    assert (await face_env["viewer"].get("/api/faces/identities")).status_code == 403
    owner_list = (await face_env["owner"].get("/api/faces/identities")).json()
    admin_list = (await face_env["admin"].get("/api/faces/identities")).json()
    assert owner_list[0]["sighting_count"] == 3 and admin_list[0]["sighting_count"] is None
    assert owner_list[0]["status"] == "auto-enrolled · unverified"
    thumb = await face_env["admin"].get(f"/api/faces/identities/{fid}/thumbnail")
    assert thumb.content == b"\xff\xd8face" and thumb.headers["cache-control"] == "no-store"
    assert (await face_env["owner"].patch(f"/api/faces/identities/{fid}", json={"name": "Dima"})).status_code == 409
    rel = await _release(face_env)
    linked = await face_env["owner"].post(f"/api/faces/identities/{fid}/link", json={"release_id": rel})
    assert linked.status_code == 200 and linked.json()["provisional"] is False and linked.json()["name"] == "Dima K"
    assert (await face_env["owner"].patch(f"/api/faces/identities/{fid}", json={"name": "Dima"})).json()["name"] == "Dima"
    merged = await face_env["owner"].post("/api/faces/identities/merge", json={"keep_id": fid, "merge_id": dup})
    assert merged.status_code == 200 and merged.json()["samples_moved"] == 1
    no_suppress = await face_env["owner"].delete(f"/api/faces/identities/{fid}", params={"suppress_release_id": rel})
    assert no_suppress.status_code == 409  # release does not cover suppression
    erased = await face_env["owner"].delete(f"/api/faces/identities/{fid}")
    assert erased.json() == {"erased": True, "suppression_template": False}
    assert (await face_env["owner"].get("/api/faces/identities")).json() == []
    from pathlib import Path

    remaining = [p.name for p in Path(face_env["config"].storage.faces_dir).rglob("*.enc")]
    assert all(not name.startswith(f"enroll_{fid}_") for name in remaining)
    assert (await face_env["owner"].get("/api/faces/onboarding")).json()["last_erasure_at"] is not None


@pytest.mark.asyncio
async def test_erase_with_consented_suppression_keeps_nameless_template(face_env):
    from sqlalchemy import select

    from sentinel.models.face import FaceSuppressionTemplate

    fid = await _make_identity(face_env)
    rel = await _release(face_env, covers_suppression=True)
    r = await face_env["admin"].delete(f"/api/faces/identities/{fid}", params={"suppress_release_id": rel})
    assert r.json()["suppression_template"] is True
    async for session in get_session(face_env["engine"]):
        template = (await session.execute(select(FaceSuppressionTemplate))).scalar_one()
        assert template.encrypted_embedding.startswith(b"v1:") and template.release_id == rel
        break


@pytest.mark.asyncio
async def test_revoking_release_erases_linked_identities(face_env):
    fid = await _make_identity(face_env)
    rel = await _release(face_env)
    await face_env["owner"].post(f"/api/faces/identities/{fid}/link", json={"release_id": rel})
    r = await face_env["admin"].post(f"/api/faces/releases/{rel}/revoke")
    assert r.json() == {"revoked": True, "identities_erased": 1}
    assert (await face_env["owner"].get("/api/faces/identities")).json() == []


@pytest.mark.asyncio
async def test_sightings_are_owner_only_and_audited(face_env):
    from sqlalchemy import select

    from sentinel.models.audit import AuditLog

    fid = await _make_identity(face_env)
    assert (await face_env["admin"].get("/api/faces/sightings")).status_code == 403
    rows = (await face_env["owner"].get("/api/faces/sightings", params={"identity_id": fid})).json()
    assert rows and rows[0]["identity_id"] == fid and "name" not in rows[0]
    async for session in get_session(face_env["engine"]):
        actions = {a.action for a in (await session.execute(select(AuditLog))).scalars()}
        assert "faces.sightings_viewed" in actions
        break


@pytest.mark.asyncio
async def test_identities_are_tenant_isolated(face_env):
    from sentinel.models.face import KnownFace
    from sentinel.models.tenant import Tenant

    async for session in get_session(face_env["engine"]):
        other = Tenant(name="Other", slug="other")
        session.add(other)
        await session.flush()
        face = KnownFace(tenant_id=other.id, name="Theirs", label="visitor", enrollment_status="ready")
        session.add(face)
        await session.commit()
        other_id = face.id
        break
    assert (await face_env["owner"].get(f"/api/faces/identities/{other_id}/thumbnail")).status_code == 404
    assert (await face_env["owner"].delete(f"/api/faces/identities/{other_id}")).status_code == 404
    assert all(i["id"] != other_id for i in (await face_env["owner"].get("/api/faces/identities")).json())


@pytest.mark.asyncio
async def test_trace_names_only_for_owner_and_admin(face_env, monkeypatch):
    import fakeredis

    from sentinel.api import inference_trace
    from sentinel.inference.trace import InferenceTrace

    fid = await _make_identity(face_env, provisional=False, name="Dima")
    server = fakeredis.FakeServer()
    monkeypatch.setattr(inference_trace.redis_lib.Redis, "from_url",
                        staticmethod(lambda *_a, **_k: fakeredis.FakeRedis(server=server)))
    InferenceTrace(fakeredis.FakeRedis(server=server), face_env["camera"].id).emit(
        "face", "identity: track #3 → {identity} · strong match", identity_id=fid, st="known")
    cam = face_env["camera"].id
    owner_msg = (await face_env["owner"].get(f"/api/inference/trace/{cam}", params={"mode": "analyst"})).json()["entries"][-1]
    owner_guard = (await face_env["owner"].get(f"/api/inference/trace/{cam}")).json()["entries"][-1]
    assert "Dima" not in owner_guard["message"]  # names only in Analyst mode
    viewer_msg = (await face_env["viewer"].get(f"/api/inference/trace/{cam}")).json()["entries"][-1]
    assert "Dima" in owner_msg["message"]
    assert "Dima" not in viewer_msg["message"] and "Known" in viewer_msg["message"]
    assert "identity_id" not in (viewer_msg["data"] or {})


@pytest.mark.asyncio
async def test_privacy_export_is_owner_only(face_env):
    assert (await face_env["viewer"].get("/api/privacy/export")).status_code == 403
    assert (await face_env["admin"].get("/api/privacy/export")).status_code == 403
    r = await face_env["owner"].get("/api/privacy/export")
    assert r.status_code == 200 and "face_suppression_templates" in r.text
