"""Rank 10 tests: ordered policy decision traces, match-time expiry cutoff,
concurrent withdrawal vs. in-flight persistence races, and legal-policy matrix parity.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest
from sqlalchemy import func, select

from sentinel.compliance import jurisdictions as J
from sentinel.compliance.gate import (
    AUDIENCE_CONSENTED_POPULATION,
    R_AWAITING_CONFIRMATION,
    R_CAMERA_DISABLED,
    R_CONSENTED_TIER_AUDIENCE,
    R_INVALID_AUDIENCE,
    R_JURISDICTION_DISABLED,
    R_JURISDICTION_INCOMPLETE,
    R_JURISDICTION_UNSUPPORTED,
    R_KILL_SWITCH,
    R_MISSING_ATTESTATIONS,
    R_ONBOARDING_NOT_STARTED,
    R_OPEN,
    R_POLICY_CHANGED,
    R_POLICY_NOT_ACKNOWLEDGED,
    R_PUBLIC_FACING_BLOCKED,
    R_RESIDENTIAL_PRIVATE,
    CameraGateInput,
    PolicyDecisionStep,
    evaluate_camera_gate,
)
from sentinel.compliance.policy import current_policy_hash
from sentinel.faces import messages
from sentinel.faces.gallery import (
    EMBEDDING_MODEL,
    encrypt_embedding,
    encrypt_suppression,
    load_gallery,
)
from sentinel.faces.gates import AUTO_ENROLL_ATTESTATION_VERSION
from sentinel.faces.matching import Gallery, Identity, l2n, worker_enroll_decision
from sentinel.faces.persist import FaceEventPersister, erase_identity, utcnow
from sentinel.models.audit import AuditLog
from sentinel.models.base import get_session
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from tests.conftest import _make_client, _seed_base, _setup_db

SHA = hashlib.sha256(b"rank10-signed-release").hexdigest()
REPO_ROOT = Path(__file__).resolve().parents[1]


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    return l2n(rng.normal(size=128).astype(np.float32))


def _near_vec(base: np.ndarray, sim: float, seed: int = 99) -> np.ndarray:
    rng = np.random.default_rng(seed)
    noise = l2n(rng.normal(size=128).astype(np.float32))
    noise = l2n(noise - np.dot(noise, base) * base)
    return l2n(sim * base + np.sqrt(max(0.0, 1.0 - sim * sim)) * noise)


def _gate_input(**overrides) -> CameraGateInput:
    base = {
        "face_recognition_enabled": True,
        "faces_enabled": True,
        "onboarding_state": "active",
        "acknowledged_policy_hash": "h1",
        "current_policy_hash": "h1",
        "country": "US",
        "region": "GA",
        "city": "Atlanta",
        "site_type": "retail",
        "audience": "public_facing",
        "attestations": frozenset(),
    }
    base.update(overrides)
    return CameraGateInput(**base)


# ---------------------------------------------------------------------------
# 1. Ordered Policy Decision Traces across ALL 15 reason codes
# ---------------------------------------------------------------------------


REASON_CODE_CASES = [
    (
        "kill_switch",
        {"faces_enabled": False},
        R_KILL_SWITCH,
        ["master_enabled"],
        (),
    ),
    (
        "camera_disabled",
        {"face_recognition_enabled": False},
        R_CAMERA_DISABLED,
        ["master_enabled", "camera_enabled"],
        (),
    ),
    (
        "awaiting_confirmation",
        {"onboarding_state": "awaiting_confirmation"},
        R_AWAITING_CONFIRMATION,
        ["master_enabled", "camera_enabled", "onboarding_state"],
        (),
    ),
    (
        "onboarding_not_started",
        {"onboarding_state": "not_started"},
        R_ONBOARDING_NOT_STARTED,
        ["master_enabled", "camera_enabled", "onboarding_state"],
        (),
    ),
    (
        "policy_not_acknowledged",
        {"acknowledged_policy_hash": None},
        R_POLICY_NOT_ACKNOWLEDGED,
        ["master_enabled", "camera_enabled", "onboarding_state", "policy_acknowledged"],
        (),
    ),
    (
        "policy_changed",
        {"acknowledged_policy_hash": "stale-hash"},
        R_POLICY_CHANGED,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
        ],
        (),
    ),
    (
        "jurisdiction_incomplete_country",
        {"country": None, "region": None},
        R_JURISDICTION_INCOMPLETE,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
        ],
        (),
    ),
    (
        "jurisdiction_incomplete_us_state",
        {"country": "US", "region": None},
        R_JURISDICTION_INCOMPLETE,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
        ],
        ("US",),
    ),
    (
        "jurisdiction_unsupported",
        {"country": "JP", "region": None, "city": "Tokyo"},
        R_JURISDICTION_UNSUPPORTED,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
        ],
        (),
    ),
    (
        "invalid_audience",
        {"audience": "unclassified"},
        R_INVALID_AUDIENCE,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
        ],
        ("US",),
    ),
    (
        "jurisdiction_disabled",
        {"country": "DE", "region": None, "city": "Berlin"},
        R_JURISDICTION_DISABLED,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
        ],
        ("EU",),
    ),
    (
        "public_facing_blocked",
        {"country": "US", "region": "IL", "city": "Chicago", "audience": "public_facing"},
        R_PUBLIC_FACING_BLOCKED,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
            "public_facing_allowed",
        ],
        ("US", "US-IL"),
    ),
    (
        "residential_private",
        {"audience": "residential_private"},
        R_RESIDENTIAL_PRIVATE,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
            "public_facing_allowed",
            "residential_private_allowed",
        ],
        ("US",),
    ),
    (
        "consented_tier_audience",
        {"country": "US", "region": "TX", "city": "Austin", "audience": "public_facing"},
        R_CONSENTED_TIER_AUDIENCE,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
            "public_facing_allowed",
            "residential_private_allowed",
            "consented_tier_audience",
        ],
        ("US", "US-TX"),
    ),
    (
        "missing_attestations",
        {
            "country": "US",
            "region": "WA",
            "city": "Seattle",
            "audience": "consented_population",
            "attestations": frozenset(),
        },
        R_MISSING_ATTESTATIONS,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
            "public_facing_allowed",
            "residential_private_allowed",
            "consented_tier_audience",
            "required_attestations",
        ],
        ("US", "US-WA"),
    ),
    (
        "open",
        {
            "country": "US",
            "region": "GA",
            "city": "Atlanta",
            "audience": "public_facing",
        },
        R_OPEN,
        [
            "master_enabled",
            "camera_enabled",
            "onboarding_state",
            "policy_acknowledged",
            "policy_hash_match",
            "site_country_set",
            "site_region_set",
            "jurisdiction_supported",
            "camera_audience_valid",
            "jurisdiction_enabled",
            "public_facing_allowed",
            "residential_private_allowed",
            "consented_tier_audience",
            "required_attestations",
            "notice_and_basis_posture",
            "gate_open",
        ],
        ("US",),
    ),
]


def test_all_15_reason_codes_covered():
    all_codes = {
        R_KILL_SWITCH,
        R_CAMERA_DISABLED,
        R_ONBOARDING_NOT_STARTED,
        R_AWAITING_CONFIRMATION,
        R_POLICY_NOT_ACKNOWLEDGED,
        R_POLICY_CHANGED,
        R_JURISDICTION_INCOMPLETE,
        R_JURISDICTION_UNSUPPORTED,
        R_INVALID_AUDIENCE,
        R_JURISDICTION_DISABLED,
        R_PUBLIC_FACING_BLOCKED,
        R_RESIDENTIAL_PRIVATE,
        R_CONSENTED_TIER_AUDIENCE,
        R_MISSING_ATTESTATIONS,
        R_OPEN,
    }
    covered = {case[2] for case in REASON_CODE_CASES}
    assert covered == all_codes


@pytest.mark.parametrize(
    "case_id,overrides,expected_code,expected_checks,expected_keys",
    REASON_CODE_CASES,
    ids=[c[0] for c in REASON_CODE_CASES],
)
def test_gate_decision_trace_exact_ordered_path(
    case_id, overrides, expected_code, expected_checks, expected_keys
):
    decision = evaluate_camera_gate(_gate_input(**overrides))
    assert decision.reason_code == expected_code
    assert decision.rules_version == J.RULES_VERSION
    assert decision.matched_rule_keys == expected_keys
    assert decision.jurisdiction_keys == expected_keys
    assert decision.evaluated_at
    parsed_ts = datetime.fromisoformat(decision.evaluated_at)
    assert parsed_ts.tzinfo is not None

    assert isinstance(decision.decision_trace, tuple)
    assert all(isinstance(step, PolicyDecisionStep) for step in decision.decision_trace)
    assert [step.check for step in decision.decision_trace] == expected_checks

    if expected_code == R_OPEN:
        assert decision.open is True
        assert all(step.passed is True for step in decision.decision_trace)
        assert all(step.reason_code is None for step in decision.decision_trace[:-1])
        assert decision.decision_trace[-1].reason_code == R_OPEN
    else:
        assert decision.open is False
        assert all(step.passed is True and step.reason_code is None for step in decision.decision_trace[:-1])
        failing = decision.decision_trace[-1]
        assert failing.passed is False
        assert failing.reason_code == expected_code
        assert failing.detail == decision.reason_text

    # Round-trip JSON serializability
    serialized = json.loads(json.dumps(decision.to_dict()))
    assert serialized["reason_code"] == expected_code
    assert serialized["rules_version"] == J.RULES_VERSION
    assert [s["check"] for s in serialized["decision_trace"]] == expected_checks


# ---------------------------------------------------------------------------
# 2. API Exposure (/status, /onboarding, /jurisdictions) & Structured Audit
# ---------------------------------------------------------------------------


@pytest.fixture
async def api_env(tmp_path, monkeypatch):
    import sentinel.api.faces as faces_api
    from sentinel.config import load_config
    from sentinel.models.user import User
    from sentinel.utils.security import hash_password

    config = load_config()
    config.storage.faces_dir = str(tmp_path / "faces")
    config.faces.enabled = True
    monkeypatch.setattr(faces_api, "load_config", lambda: config)
    engine = await _setup_db()
    tenant, _owner, camera = await _seed_base(engine)
    async for session in get_session(engine):
        session.add(
            User(
                tenant_id=tenant.id,
                email="admin@test.com",
                password_hash=hash_password("password123"),
                role="admin",
            )
        )
        session.add(
            User(
                tenant_id=tenant.id,
                email="viewer@test.com",
                password_hash=hash_password("password123"),
                role="viewer",
            )
        )
        await session.commit()
        break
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


@pytest.mark.asyncio
async def test_api_status_onboarding_jurisdictions_and_audit_traces(api_env):
    # Viewer can read /status with decision_trace & rules_version (no PII)
    status_r = await api_env["viewer"].get("/api/faces/status")
    assert status_r.status_code == 200
    status_body = status_r.json()
    assert status_body["rules_version"] == J.RULES_VERSION
    assert len(status_body["cameras"]) == 1
    cam_gate = status_body["cameras"][0]["gate"]
    assert cam_gate["open"] is False
    assert cam_gate["reason_code"] == R_ONBOARDING_NOT_STARTED
    assert cam_gate["rules_version"] == J.RULES_VERSION
    assert cam_gate["decision_trace"][-1]["check"] == "onboarding_state"
    assert cam_gate["decision_trace"][-1]["passed"] is False

    # /jurisdictions exposes counsel review metadata for all 15 rules
    jur_r = await api_env["viewer"].get("/api/faces/jurisdictions")
    assert jur_r.status_code == 200
    jur_body = jur_r.json()
    assert jur_body["rules_version"] == J.RULES_VERSION
    by_key = {row["key"]: row for row in jur_body["jurisdictions"]}
    assert len(by_key) == len(J.RULES)
    assert by_key["US-WA"]["needs_counsel_review"] is True
    assert by_key["US-WA"]["counsel_review_status"] == J.COUNSEL_STATUS_PENDING
    assert by_key["US-IL"]["needs_counsel_review"] is False
    assert by_key["US-IL"]["counsel_review_status"] == J.COUNSEL_STATUS_REVIEWED

    # Set site to Washington (pending_external_counsel) & acknowledge policy
    r_site = await api_env["owner"].put(
        "/api/faces/onboarding/site",
        json={"name": "Seattle Office", "country": "US", "region": "WA", "city": "Seattle", "site_type": "office"},
    )
    assert r_site.status_code == 200
    r_ack = await api_env["owner"].post(
        "/api/faces/onboarding/acknowledge",
        json={"policy_hash": current_policy_hash()},
    )
    assert r_ack.status_code == 200

    onboard_r = await api_env["admin"].get("/api/faces/onboarding")
    assert onboard_r.status_code == 200
    onboard_body = onboard_r.json()
    assert onboard_body["rules_version"] == J.RULES_VERSION
    assert onboard_body["needs_counsel_review"] is True
    assert onboard_body["counsel_review_status"] == J.COUNSEL_STATUS_PENDING
    assert onboard_body["jurisdiction"]["pending_counsel_rule_keys"] == ["US-WA"]
    onboard_gate = onboard_body["cameras"][0]["gate"]
    assert onboard_gate["reason_code"] == R_CONSENTED_TIER_AUDIENCE
    assert onboard_gate["decision_trace"][-1]["check"] == "consented_tier_audience"
    assert onboard_gate["decision_trace"][-1]["passed"] is False

    # Mutate camera gate (disable) and verify structured audit entries contain trace summaries
    cam_id = api_env["camera"].id
    r_dis = await api_env["owner"].patch(
        f"/api/faces/cameras/{cam_id}",
        json={"face_recognition_enabled": False},
    )
    assert r_dis.status_code == 200

    async for session in get_session(api_env["engine"]):
        audits = (await session.execute(select(AuditLog))).scalars().all()
        by_action = {a.action: a.details for a in audits}
        assert "faces.site_set" in by_action
        assert by_action["faces.site_set"]["rules_version"] == J.RULES_VERSION
        assert by_action["faces.site_set"]["counsel_review_status"] == J.COUNSEL_STATUS_PENDING
        assert str(cam_id) in by_action["faces.site_set"]["gate_traces"]

        assert "faces.policy_acknowledged" in by_action
        assert by_action["faces.policy_acknowledged"]["rules_version"] == J.RULES_VERSION
        assert str(cam_id) in by_action["faces.policy_acknowledged"]["gate_traces"]

        assert "faces.camera_disabled" in by_action
        summary = by_action["faces.camera_disabled"]["gate_trace_summary"]
        assert summary["reason_code"] == R_CAMERA_DISABLED
        assert summary["steps"][-1] == {
            "check": "camera_enabled",
            "passed": False,
            "reason_code": R_CAMERA_DISABLED,
        }
        break


# ---------------------------------------------------------------------------
# 3. Match-Time Expiry Enforcement WITHOUT Gallery Reload
# ---------------------------------------------------------------------------


def test_gallery_match_expiry_cutoff_without_reload():
    vec_a = _unit_vec(101)
    probe = _near_vec(vec_a, 0.85, seed=102)
    gallery = Gallery([Identity(1, [vec_a], expires_at=1000.0)], [], version=1)

    before = gallery.match(probe, now_ts=999.0)
    assert before.kind == "candidate"
    assert before.identity_id == 1

    # Exact expiry instant and immediately after must fail closed with zero reload
    at_boundary = gallery.match(probe, now_ts=1000.0)
    assert at_boundary.kind == "novel"
    assert at_boundary.identity_id is None

    after = gallery.match(probe, now_ts=1000.1)
    assert after.kind == "novel"
    assert after.identity_id is None

    # Gallery was never reloaded and identity still sits in memory
    assert gallery.version == 1
    assert 1 in gallery.identities
    assert gallery.growth_allowed(1, 0.9, 0.2, 15.0, now_ts=999.0) is True
    assert gallery.growth_allowed(1, 0.9, 0.2, 15.0, now_ts=1000.1) is False
    assert worker_enroll_decision(gallery, [probe] * 3, now_ts=999.0)[:2] == ("attach", 1)
    assert worker_enroll_decision(gallery, [probe] * 3, now_ts=1000.1)[0] == "create"


def test_gallery_match_expired_twin_does_not_block_active_identity():
    vec_a = _unit_vec(201)
    vec_b = _near_vec(vec_a, 0.98, seed=202)
    gallery = Gallery(
        [
            Identity(1, [vec_a], expires_at=1000.0),
            Identity(2, [vec_b], expires_at=2000.0),
        ],
        [],
        version=1,
    )
    # Before expiry: margin between 1 and 2 is < 0.05 -> uncertain
    assert gallery.match(vec_b, now_ts=999.0).kind == "uncertain"
    # After 1 expires: only 2 remains eligible -> clean candidate match
    res = gallery.match(vec_b, now_ts=1000.1)
    assert res.kind == "candidate"
    assert res.identity_id == 2


def test_gallery_match_expiry_cutoff_fallback_non_indexed_path():
    vec_a = _unit_vec(301)
    gallery = Gallery([Identity(1, [vec_a], expires_at=1000.0)], [], version=1)
    gallery._match_indices.clear()  # force fallback scan path
    assert gallery.match(vec_a, now_ts=999.0).identity_id == 1
    assert gallery.match(vec_a, now_ts=1000.1).kind == "novel"


@pytest.mark.asyncio
async def test_load_gallery_populates_expires_at_and_enforces_cutoff(db_engine):
    engine, tenant, _camera = db_engine
    base_now = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
    expires_dt = base_now + timedelta(seconds=30)
    expires_epoch = expires_dt.timestamp()
    vec = _unit_vec(401)

    async for session in get_session(engine):
        face = KnownFace(
            tenant_id=tenant.id,
            name="Short Lived",
            label="visitor",
            enrollment_status="ready",
            is_active=True,
            expires_at=expires_dt.replace(tzinfo=None),
        )
        session.add(face)
        await session.flush()
        sample = KnownFaceSample(
            known_face_id=face.id,
            tenant_id=tenant.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(tenant.id, face.id, sample.id, vec)
        await session.commit()

        gallery = await load_gallery(session, tenant.id, now=base_now)
        assert face.id in gallery.identities
        assert gallery.identities[face.id].expires_at == pytest.approx(expires_epoch, abs=1e-3)

        assert gallery.match(vec, now_ts=expires_epoch - 1.0).identity_id == face.id
        assert gallery.match(vec, now_ts=expires_epoch + 0.1).kind == "novel"
        break


# ---------------------------------------------------------------------------
# 4. Concurrent Withdrawal vs. In-Flight Crop/Event Persistence Races
# ---------------------------------------------------------------------------


async def _setup_consented_env(session, tenant, camera):
    site = Site(
        tenant_id=tenant.id,
        name="Lab",
        country="US",
        region="FL",
        site_type="residential",
    )
    session.add(site)
    await session.flush()
    session.add(
        FaceSettings(
            tenant_id=tenant.id,
            onboarding_state="active",
            acknowledged_policy_hash=current_policy_hash(),
            auto_enroll_consented=True,
            auto_enroll_attestation_version=AUTO_ENROLL_ATTESTATION_VERSION,
        )
    )
    cam = await session.get(type(camera), camera.id)
    cam.site_id = site.id
    cam.audience = AUDIENCE_CONSENTED_POPULATION
    cam.face_recognition_enabled = True
    await session.commit()


def _recognized_envelope(camera_id: int, face_id: int) -> dict:
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "identity_id": face_id,
        "similarity": 0.82,
        "band": "strong",
        "thumb": messages.seal_blob(camera_id, msg_id, ts, "recognized", b"\xff\xd8thumb"),
    }
    return messages.build_envelope(
        messages.EVENT_PURPOSE, "recognized", camera_id, payload, msg_id=msg_id, ts=ts
    )


def _grow_envelope(camera_id: int, face_id: int, vec: np.ndarray) -> dict:
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "identity_id": face_id,
        "quality": {"yaw": 12.0},
        "embedding": messages.seal_blob(
            camera_id, msg_id, ts, "grow_sample", vec.astype("<f4").tobytes()
        ),
    }
    return messages.build_envelope(
        messages.EVENT_PURPOSE, "grow_sample", camera_id, payload, msg_id=msg_id, ts=ts
    )


def _enroll_envelope(camera_id: int, vecs: list[np.ndarray], key: str) -> dict:
    msg_id, ts = messages.new_msg_id(), time.time()
    payload = {
        "enroll_key": key,
        "track": 9,
        "first_ts": ts,
        "samples": [
            {
                "quality": {"yaw": 2.0, "score": 0.95, "iod_px": 50.0, "sharpness": 100.0},
                "embedding": messages.seal_blob(
                    camera_id, msg_id, ts, f"enroll_new:{i}", v.astype("<f4").tobytes()
                ),
            }
            for i, v in enumerate(vecs)
        ],
        "thumb": messages.seal_blob(camera_id, msg_id, ts, "enroll_new:thumb", b"\xff\xd8enroll"),
    }
    return messages.build_envelope(
        messages.EVENT_PURPOSE, "enroll_new", camera_id, payload, msg_id=msg_id, ts=ts
    )


@pytest.mark.asyncio
async def test_concurrent_release_revocation_vs_inflight_recognized_and_grow(api_env):
    engine = api_env["engine"]
    tenant = api_env["tenant"]
    camera = api_env["camera"]
    faces_dir = api_env["config"].storage.faces_dir
    vec = _unit_vec(501)

    async for session in get_session(engine):
        await _setup_consented_env(session, tenant, camera)
        now = utcnow()
        release = FaceRelease(
            tenant_id=tenant.id,
            signer_name="Alice Revoke",
            signed_at=now - timedelta(days=1),
            term_end=now + timedelta(days=180),
            release_doc_sha256=SHA,
            covers_auto_enrollment=True,
        )
        session.add(release)
        await session.flush()
        face = KnownFace(
            tenant_id=tenant.id,
            name="Alice Revoke",
            label="visitor",
            provisional=False,
            release_id=release.id,
            enrollment_status="ready",
            is_active=True,
            first_enrolled_at=now - timedelta(hours=2),
            last_seen_at=now - timedelta(hours=1),
            expires_at=now + timedelta(days=90),
        )
        session.add(face)
        await session.flush()
        sample = KnownFaceSample(
            known_face_id=face.id,
            tenant_id=tenant.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(tenant.id, face.id, sample.id, vec)
        await session.commit()
        face_id = face.id
        release_id = release.id
        break

    # Pre-build already-queued in-flight events before revocation happens
    rec_fields_1 = _recognized_envelope(camera.id, face_id)
    rec_fields_2 = _recognized_envelope(camera.id, face_id)
    grow_fields = _grow_envelope(camera.id, face_id, _near_vec(vec, 0.9, seed=502))

    persister = FaceEventPersister(faces_dir=faces_dir, faces_enabled=True)

    async def _run_revoke():
        resp = await api_env["admin"].post(f"/api/faces/releases/{release_id}/revoke")
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def _run_inflight(fields):
        async for sess in get_session(engine):
            env = await persister.open(fields)
            outcome = await persister.persist(sess, env)
            await sess.commit()
            return outcome

    # Fire revocation and in-flight persistence concurrently
    revoke_res, _out1, _out_grow = await asyncio.gather(
        _run_revoke(),
        _run_inflight(rec_fields_1),
        _run_inflight(grow_fields),
    )
    assert revoke_res["revoked"] is True

    # Any in-flight event arriving right after revocation MUST be rejected
    post_outcome = await _run_inflight(rec_fields_2)
    assert post_outcome.status == "rejected"
    assert "not active" in post_outcome.detail

    # Zero post-withdrawal sightings, samples, or KnownFace rows remain
    async for session in get_session(engine):
        remaining_faces = (
            await session.execute(select(func.count(KnownFace.id)).where(KnownFace.id == face_id))
        ).scalar_one()
        remaining_samples = (
            await session.execute(
                select(func.count(KnownFaceSample.id)).where(KnownFaceSample.known_face_id == face_id)
            )
        ).scalar_one()
        remaining_logs = (
            await session.execute(
                select(func.count(FaceRecognitionLog.id)).where(
                    FaceRecognitionLog.known_face_id == face_id
                )
            )
        ).scalar_one()
        assert remaining_faces == 0
        assert remaining_samples == 0
        assert remaining_logs == 0
        break


@pytest.mark.asyncio
async def test_persist_rejects_sighting_when_release_revoked_before_face_deleted(db_engine, tmp_path):
    """Defense-in-depth: even if release.revoked_at is set prior to row erasure, persist refuses."""
    engine, tenant, camera = db_engine
    vec = _unit_vec(550)

    async for session in get_session(engine):
        await _setup_consented_env(session, tenant, camera)
        now = utcnow()
        release = FaceRelease(
            tenant_id=tenant.id,
            signer_name="Mid Revoke",
            signed_at=now - timedelta(days=1),
            term_end=now + timedelta(days=90),
            release_doc_sha256=SHA,
            revoked_at=now - timedelta(seconds=1),  # already revoked!
        )
        session.add(release)
        await session.flush()
        face = KnownFace(
            tenant_id=tenant.id,
            name="Mid Revoke",
            label="visitor",
            provisional=False,
            release_id=release.id,
            enrollment_status="ready",
            is_active=True,
            expires_at=now + timedelta(days=30),
        )
        session.add(face)
        await session.flush()
        sample = KnownFaceSample(
            known_face_id=face.id,
            tenant_id=tenant.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(tenant.id, face.id, sample.id, vec)
        await session.commit()

        persister = FaceEventPersister(faces_dir=str(tmp_path), faces_enabled=True)
        out_rec = await persister.persist(
            session, await persister.open(_recognized_envelope(camera.id, face.id))
        )
        out_grow = await persister.persist(
            session, await persister.open(_grow_envelope(camera.id, face.id, vec))
        )
        await session.commit()
        assert out_rec.status == "rejected"
        assert out_grow.status == "rejected"
        log_count = (
            await session.execute(
                select(func.count(FaceRecognitionLog.id)).where(
                    FaceRecognitionLog.known_face_id == face.id
                )
            )
        ).scalar_one()
        assert log_count == 0
        break


@pytest.mark.asyncio
async def test_concurrent_erase_identity_with_suppression_blocks_inflight_enroll_and_sighting(
    db_engine, tmp_path
):
    engine, tenant, camera = db_engine
    faces_dir = str(tmp_path / "faces")
    vec = _unit_vec(601)

    async for session in get_session(engine):
        await _setup_consented_env(session, tenant, camera)
        now = utcnow()
        release = FaceRelease(
            tenant_id=tenant.id,
            signer_name="Bob Erased",
            signed_at=now - timedelta(days=1),
            term_end=now + timedelta(days=180),
            release_doc_sha256=SHA,
            covers_auto_enrollment=True,
            covers_suppression=True,
        )
        session.add(release)
        await session.flush()
        face = KnownFace(
            tenant_id=tenant.id,
            name="Bob Erased",
            label="visitor",
            provisional=False,
            release_id=release.id,
            enrollment_status="ready",
            is_active=True,
            expires_at=now + timedelta(days=90),
        )
        session.add(face)
        await session.flush()
        sample = KnownFaceSample(
            known_face_id=face.id,
            tenant_id=tenant.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(tenant.id, face.id, sample.id, vec)
        await session.commit()
        face_id = face.id
        release_id = release.id
        break

    # Pre-queue both a recognized event and a fresh enroll_new event for the same face
    rec_fields = _recognized_envelope(camera.id, face_id)
    enroll_fields = _enroll_envelope(
        camera.id,
        [_near_vec(vec, 0.96, seed=602), _near_vec(vec, 0.95, seed=603), _near_vec(vec, 0.97, seed=604)],
        key="race-erase-enroll-key",
    )
    persister = FaceEventPersister(faces_dir=faces_dir, faces_enabled=True)

    # Erase identity while storing consented suppression template
    async for session in get_session(engine):
        target = await session.get(KnownFace, face_id)
        template = FaceSuppressionTemplate(
            tenant_id=tenant.id,
            release_id=release_id,
            encrypted_embedding=b"",
            embedding_model=EMBEDDING_MODEL,
            retain_until=utcnow() + timedelta(days=90),
        )
        session.add(template)
        await session.flush()
        template.encrypted_embedding = encrypt_suppression(tenant.id, template.id, vec)
        await erase_identity(session, faces_dir, target, reason="erased_by_user", tenant_id=tenant.id)
        await session.commit()
        break

    # In-flight events hit persist concurrently after erasure
    async def _persist(fields):
        async for sess in get_session(engine):
            out = await persister.persist(sess, await persister.open(fields))
            await sess.commit()
            return out

    out_rec, out_enroll = await asyncio.gather(_persist(rec_fields), _persist(enroll_fields))
    assert out_rec.status == "rejected"
    assert out_enroll.status == "skipped"
    assert "do-not-re-enroll" in out_enroll.detail

    async for session in get_session(engine):
        assert (await session.execute(select(func.count(KnownFace.id)))).scalar_one() == 0
        assert (await session.execute(select(func.count(FaceRecognitionLog.id)))).scalar_one() == 0
        break


# ---------------------------------------------------------------------------
# 5. Legal-Policy Matrix Parity & Honest Counsel Review Metadata
# ---------------------------------------------------------------------------


def test_legal_policy_matrix_matches_export_and_flags_pending_counsel_honestly():
    matrix_path = REPO_ROOT / "docs" / "legal" / "JURISDICTION_POLICY_MATRIX.md"
    assert matrix_path.exists(), "docs/legal/JURISDICTION_POLICY_MATRIX.md must exist"
    rendered = J.export_jurisdiction_policy_matrix_markdown()
    assert matrix_path.read_text(encoding="utf-8") == rendered

    assert f"`{J.RULES_VERSION}`" in rendered
    expected_pending = {
        "US-WA",
        "US-MD",
        "US-MD-BALTIMORE",
        "US-NY-K12",
        "US-COMPREHENSIVE",
        "GB",
    }
    actual_pending = {r.key for r in J.RULES if r.needs_counsel_review}
    assert actual_pending == expected_pending
    assert len(actual_pending) == 6

    for rule in J.RULES:
        assert f"`{rule.key}`" in rendered
        if rule.key in expected_pending:
            assert rule.counsel_review_status == J.COUNSEL_STATUS_PENDING
            assert J.VERIFY_WITH_COUNSEL in rule.notes.lower()
            assert rule.review_notes
        else:
            assert rule.counsel_review_status == J.COUNSEL_STATUS_REVIEWED
            assert J.VERIFY_WITH_COUNSEL not in rule.notes.lower()

    # Guardrail: a VERIFY_WITH_COUNSEL rule cannot be coerced to "reviewed"
    coerced = replace(
        J.RULES_BY_KEY["US-WA"],
        counsel_review_status=J.COUNSEL_STATUS_REVIEWED,
    )
    assert coerced.counsel_review_status == J.COUNSEL_STATUS_PENDING
    assert coerced.needs_counsel_review is True

    with pytest.raises(ValueError, match="counsel_review_status"):
        replace(J.RULES_BY_KEY["US"], counsel_review_status="signed_off_by_magic")  # type: ignore[arg-type]
