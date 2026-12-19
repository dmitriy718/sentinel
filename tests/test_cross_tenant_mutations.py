"""Rank 2 — Comprehensive Cross-Tenant Mutation, Service Boundary & Telemetry Isolation Suite.

Seeds two completely separate tenants:
- Tenant A: Owner A + Admin A + Platform Admin + cameras, profiles, zones,
  schedules, rules, alerts/clips, incidents, faces/samples/releases/templates/logs,
  webhooks, S3 archive config/clips, footage change requests, audit chain blocks,
  and provenance keys/receipts/tickets.
- Tenant B: Owner B + own baseline resources.

Exercises cross-tenant POST/PUT/PATCH/DELETE mutations (plus stream tickets,
WHEP/MJPEG auth, service-boundary helpers, and global metrics/NVML reads) from
Tenant B against every Tenant A resource, verifying strict 403/404 isolation
and zero mutation of Tenant A's database rows.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import fakeredis
from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from sqlalchemy import func, select

from sentinel.api import stream as stream_api
from sentinel.api.deps import create_access_token, get_db_session
from sentinel.config import load_config
from sentinel.faces.gallery import EMBEDDING_DIM, EMBEDDING_MODEL, encrypt_embedding, encrypt_suppression
from sentinel.faces.gates import load_camera_context, load_camera_contexts, load_camera_gates
from sentinel.faces.persist import erase_identity
from sentinel.footage.actions import _delete_incident
from sentinel.gpu_runtime.nvml_governor import NVMLGovernor, reset_default_nvml_governor
from sentinel.gpu_runtime.voi_scheduler import (
    CameraVoIInput,
    VOI_SCHEDULE_REDIS_KEY,
    VoIScheduler,
    reset_default_voi_scheduler,
)
from sentinel.gpu_runtime.vram_ledger import LEDGER_REDIS_KEY, VRAMLedger, reset_default_vram_ledger
from sentinel.main import app
import sentinel.middleware.rate_limit as rate_limit_mod
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.zone import Zone
from sentinel.provenance.models import OwnerApprovalKey, ProvenanceReceipt, ensure_provenance_tables
from sentinel.provenance.quorum_sig import register_owner_approval_key
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.security.sei_watermark import global_sei_watermarker
from sentinel.utils.security import encrypt_value, get_device_key, hash_password
from sentinel.utils.tenant_scope import (
    TenantContext,
    assert_tenant_match,
    get_tenant_entity,
    tenant_select,
)


def _rand_password() -> str:
    return f"Ct!9{secrets.token_urlsafe(14)}Aa1#"


def _unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=(EMBEDDING_DIM,)).astype(np.float32)
    return vec / float(np.linalg.norm(vec))


@pytest.fixture
async def two_tenant_env(tmp_path, monkeypatch):
    """Seed Tenant A (full resource graph) and Tenant B (isolated attacker tenant)."""
    clips_dir = tmp_path / "clips"
    faces_dir = tmp_path / "faces"
    exports_dir = tmp_path / "exports"
    models_dir = tmp_path / "models"
    for d in (clips_dir, faces_dir, exports_dir, models_dir):
        d.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__FACES_DIR", str(faces_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__MODELS_DIR", str(models_dir))
    monkeypatch.setenv("SENTINEL_REDIS__URL", "redis://127.0.0.1:59999/0")
    rate_limit_mod._local_attempts.clear()

    db_file = tmp_path / "cross_tenant_mutations.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    pw_hash = hash_password(_rand_password())
    now = datetime.now(timezone.utc)
    now_naive = now.replace(tzinfo=None)
    ids: dict[str, Any] = {}
    tokens: dict[str, str] = {}

    async for session in get_session(engine):
        await ensure_provenance_tables(session)

        t_a = Tenant(name="Tenant Alpha", slug="tenant-alpha")
        t_b = Tenant(name="Tenant Bravo", slug="tenant-bravo")
        session.add_all([t_a, t_b])
        await session.flush()

        owner_a = User(
            tenant_id=t_a.id,
            email="owner@alpha.test",
            password_hash=pw_hash,
            role="owner",
            is_active=True,
        )
        admin_a = User(
            tenant_id=t_a.id,
            email="admin@alpha.test",
            password_hash=pw_hash,
            role="admin",
            is_active=True,
        )
        plat_admin = User(
            tenant_id=t_a.id,
            email="plat@alpha.test",
            password_hash=pw_hash,
            role="admin",
            is_active=True,
            is_platform_admin=True,
        )
        owner_b = User(
            tenant_id=t_b.id,
            email="owner@bravo.test",
            password_hash=pw_hash,
            role="owner",
            is_active=True,
        )
        session.add_all([owner_a, admin_a, plat_admin, owner_b])
        await session.flush()

        site_a = Site(tenant_id=t_a.id, name="Alpha HQ", country="US", region="TX", site_type="office")
        site_b = Site(tenant_id=t_b.id, name="Bravo HQ", country="US", region="TX", site_type="office")
        session.add_all([site_a, site_b])
        await session.flush()

        fs_a = FaceSettings(tenant_id=t_a.id, onboarding_state="active", auto_enroll_consented=True)
        fs_b = FaceSettings(tenant_id=t_b.id, onboarding_state="active", auto_enroll_consented=False)
        session.add_all([fs_a, fs_b])
        await session.flush()

        cam_a = Camera(
            tenant_id=t_a.id,
            site_id=site_a.id,
            name="Alpha Lobby",
            source_type="usb",
            source_uri="/dev/video0",
            face_recognition_enabled=True,
            audience="consented_population",
        )
        cam_a_deleted = Camera(
            tenant_id=t_a.id,
            site_id=site_a.id,
            name="Alpha Archived",
            source_type="usb",
            source_uri="/dev/video1",
            deleted_at=now,
        )
        cam_b = Camera(
            tenant_id=t_b.id,
            site_id=site_b.id,
            name="Bravo Gate",
            source_type="usb",
            source_uri="/dev/video2",
        )
        session.add_all([cam_a, cam_a_deleted, cam_b])
        await session.flush()

        prof_a = CameraProfile(camera_id=cam_a.id, name="Alpha Default", template="general", is_active=True)
        prof_b = CameraProfile(camera_id=cam_b.id, name="Bravo Default", template="general", is_active=True)
        session.add_all([prof_a, prof_b])
        await session.flush()

        zone_a = Zone(
            camera_id=cam_a.id,
            profile_id=prof_a.id,
            name="Alpha Vault",
            zone_type="restricted",
            polygon=[[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]],
            is_enabled=True,
        )
        session.add(zone_a)
        await session.flush()

        sched_a = ProfileSchedule(
            tenant_id=t_a.id,
            camera_id=cam_a.id,
            profile_id=prof_a.id,
            start_time="08:00",
            end_time="18:00",
            days_of_week="0,1,2,3,4",
            is_enabled=True,
        )
        session.add(sched_a)
        await session.flush()

        rule_a = VisualRuleGraph(
            tenant_id=t_a.id,
            camera_id=cam_a.id,
            name="Alpha Perimeter Rule",
            description="Original rule",
            graph_ast={"op": "AND", "conditions": [{"type": "zone", "zone_id": zone_a.id}]},
            is_enabled=True,
            cooldown_seconds=30,
            severity="warning",
            actions=["create_alert"],
        )
        session.add(rule_a)
        await session.flush()

        # Alert + Clip + Incident
        clip_file_a = clips_dir / str(t_a.id) / "alpha_clip.mp4"
        clip_file_a.parent.mkdir(parents=True, exist_ok=True)
        clip_bytes_a = b"ALPHA-EVIDENCE-CLIP-PAYLOAD"
        clip_file_a.write_bytes(clip_bytes_a)
        clip_sha_a = hashlib.sha256(clip_bytes_a).hexdigest()

        alert_a = Alert(
            tenant_id=t_a.id,
            camera_id=cam_a.id,
            zone_id=zone_a.id,
            alert_type="intrusion",
            severity="high",
            confidence=0.92,
            status="new",
            created_at=now,
        )
        alert_b = Alert(
            tenant_id=t_b.id,
            camera_id=cam_b.id,
            alert_type="person",
            severity="medium",
            confidence=0.88,
            status="new",
            created_at=now,
        )
        session.add_all([alert_a, alert_b])
        await session.flush()

        alert_clip_a = AlertClip(
            alert_id=alert_a.id,
            file_path=str(clip_file_a),
            thumbnail_path=str(clip_file_a),
            duration_s=5.0,
            size_bytes=len(clip_bytes_a),
            sha256=clip_sha_a,
            recording_status="ready",
            finalized_at=now,
        )
        session.add(alert_clip_a)

        inc_a = Incident(
            tenant_id=t_a.id,
            title="Alpha Security Incident",
            description="Do not touch",
            status="open",
            severity="high",
            alert_ids=[alert_a.id],
            camera_ids=[cam_a.id],
        )
        inc_b = Incident(
            tenant_id=t_b.id,
            title="Bravo Incident",
            status="open",
            severity="medium",
            alert_ids=[alert_b.id],
            camera_ids=[cam_b.id],
        )
        session.add_all([inc_a, inc_b])
        await session.flush()
        session.add_all([
            IncidentAlert(incident_id=inc_a.id, alert_id=alert_a.id),
            IncidentAlert(incident_id=inc_b.id, alert_id=alert_b.id),
        ])

        # Faces, Releases, Samples, Suppression Template, Sighting Log
        release_a = FaceRelease(
            tenant_id=t_a.id,
            signer_name="Alice Alpha",
            signed_at=now_naive - timedelta(days=1),
            term_end=now_naive + timedelta(days=180),
            release_doc_sha256="a" * 64,
            covers_auto_enrollment=True,
            covers_suppression=True,
            created_by=owner_a.id,
        )
        release_b = FaceRelease(
            tenant_id=t_b.id,
            signer_name="Bob Bravo",
            signed_at=now_naive - timedelta(days=1),
            term_end=now_naive + timedelta(days=180),
            release_doc_sha256="b" * 64,
            covers_auto_enrollment=True,
            covers_suppression=True,
            created_by=owner_b.id,
        )
        session.add_all([release_a, release_b])
        await session.flush()

        face_a1 = KnownFace(
            tenant_id=t_a.id,
            name="Alice Alpha",
            label="employee",
            provisional=False,
            release_id=release_a.id,
            is_active=True,
            enrollment_status="ready",
        )
        face_a2 = KnownFace(
            tenant_id=t_a.id,
            name="Visitor 2",
            label="visitor",
            provisional=True,
            is_active=True,
            enrollment_status="ready",
        )
        face_b1 = KnownFace(
            tenant_id=t_b.id,
            name="Visitor 1",
            label="visitor",
            provisional=True,
            is_active=True,
            enrollment_status="ready",
        )
        session.add_all([face_a1, face_a2, face_b1])
        await session.flush()

        sample_a1 = KnownFaceSample(
            known_face_id=face_a1.id,
            tenant_id=t_a.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        sample_a2 = KnownFaceSample(
            known_face_id=face_a2.id,
            tenant_id=t_a.id,
            status="ready",
            embedding_model=EMBEDDING_MODEL,
        )
        session.add_all([sample_a1, sample_a2])
        await session.flush()
        sample_a1.encrypted_embedding = encrypt_embedding(t_a.id, face_a1.id, sample_a1.id, _unit_vec(11))
        sample_a2.encrypted_embedding = encrypt_embedding(t_a.id, face_a2.id, sample_a2.id, _unit_vec(22))

        supp_a = FaceSuppressionTemplate(
            tenant_id=t_a.id,
            release_id=release_a.id,
            encrypted_embedding=b"",
            embedding_model=EMBEDDING_MODEL,
            retain_until=now_naive + timedelta(days=90),
        )
        session.add(supp_a)
        await session.flush()
        supp_a.encrypted_embedding = encrypt_suppression(t_a.id, supp_a.id, _unit_vec(33))

        face_log_a = FaceRecognitionLog(
            tenant_id=t_a.id,
            camera_id=cam_a.id,
            known_face_id=face_a1.id,
            confidence=0.91,
            is_recognized=True,
            thumbnail_path="log:1:alpha",
            created_at=now_naive,
        )
        session.add(face_log_a)

        # Webhook
        wh_a = Webhook(
            tenant_id=t_a.id,
            url="https://hooks.alpha.example/events",
            events=["alert.created"],
            secret=encrypt_value(secrets.token_hex(16), get_device_key()),
            active=True,
        )
        session.add(wh_a)

        # S3 Archive Config & Archived Clip
        s3_a = S3ArchiveConfig(
            tenant_id=t_a.id,
            endpoint_url="https://s3.alpha.test",
            bucket_name="alpha-bucket",
            region_name="us-east-1",
            access_key_id="ALPHAKEY123",
            secret_access_key_enc=encrypt_value("AlphaSecretKey123456", get_device_key()),
            retention_local_days=14,
            retention_cloud_days=120,
        )
        archived_clip_a = ArchivedClipMetadata(
            tenant_id=t_a.id,
            clip_filename="alpha_archived.mp4",
            s3_bucket="alpha-bucket",
            s3_key="tenant-a/alpha_archived.mp4",
            file_size_bytes=2048,
            sha256_hash=clip_sha_a,
            is_local_available=True,
            local_path=str(clip_file_a),
        )
        session.add_all([s3_a, archived_clip_a])

        # Pending Footage Change Request for Tenant A
        fcr_a = FootageChangeRequest(
            tenant_id=t_a.id,
            action="retention.decrease",
            status="pending",
            requested_by=owner_a.id,
            params={"retention_days": 10},
            required_approvals=2,
            expires_at=now + timedelta(days=7),
            execute_after=now + timedelta(hours=24),
        )
        session.add(fcr_a)

        # Merkle Audit Block for Tenant A
        block_a = await global_merkle_engine.append_block(
            session,
            tenant_id=t_a.id,
            action="audit.alpha_seed",
            payload={"camera_id": cam_a.id},
            actor_id=owner_a.id,
            commit=False,
        )

        # Provenance OwnerApprovalKey & Receipt for Tenant A
        kp_a = Ed25519PrivateKey.generate()
        pub_pem_a = (
            kp_a.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )
        owner_key_a = await register_owner_approval_key(
            session,
            tenant_id=t_a.id,
            user_id=owner_a.id,
            public_key_b64=pub_pem_a,
            algorithm="Ed25519",
            label="Alpha Key",
        )
        receipt_a = ProvenanceReceipt(
            tenant_id=t_a.id,
            alert_id=alert_a.id,
            camera_id=cam_a.id,
            clip_path=str(clip_file_a),
            clip_sha256=clip_sha_a,
            gop_count=1,
            gop_merkle_root="0" * 64,
            sei_chain_head="0" * 64,
            sei_chain_valid=True,
            remux_mode="copy",
            gop_forensic_score=1.0,
            calibration_version="v1",
            epoch_id=1,
            public_key_fingerprint="fp-alpha",
            signature_b64=base64.b64encode(b"sig").decode(),
        )
        session.add(receipt_a)

        await session.commit()

        ids = {
            "t_a": t_a.id,
            "t_b": t_b.id,
            "owner_a": owner_a.id,
            "admin_a": admin_a.id,
            "plat_admin": plat_admin.id,
            "owner_b": owner_b.id,
            "site_a": site_a.id,
            "site_b": site_b.id,
            "cam_a": cam_a.id,
            "cam_a_deleted": cam_a_deleted.id,
            "cam_b": cam_b.id,
            "prof_a": prof_a.id,
            "prof_b": prof_b.id,
            "zone_a": zone_a.id,
            "sched_a": sched_a.id,
            "rule_a": rule_a.id,
            "alert_a": alert_a.id,
            "alert_b": alert_b.id,
            "inc_a": inc_a.id,
            "inc_b": inc_b.id,
            "release_a": release_a.id,
            "release_b": release_b.id,
            "face_a1": face_a1.id,
            "face_a2": face_a2.id,
            "face_b1": face_b1.id,
            "sample_a1": sample_a1.id,
            "sample_a2": sample_a2.id,
            "supp_a": supp_a.id,
            "face_log_a": face_log_a.id,
            "wh_a": wh_a.id,
            "s3_a": s3_a.id,
            "archived_clip_a": archived_clip_a.id,
            "fcr_a": fcr_a.id,
            "block_a_seq": block_a.sequence_number,
            "owner_key_a_id": owner_key_a.key_id,
            "receipt_a": receipt_a.id,
        }

        for label, u in (
            ("owner_a", owner_a),
            ("admin_a", admin_a),
            ("plat_admin", plat_admin),
            ("owner_b", owner_b),
        ):
            tokens[label] = create_access_token(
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

    def make_client(who: str | None) -> AsyncClient:
        headers = {"Authorization": f"Bearer {tokens[who]}"} if who else {}
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=headers)

    yield {
        "engine": engine,
        "ids": ids,
        "tokens": tokens,
        "make_client": make_client,
        "faces_dir": str(faces_dir),
    }

    app.dependency_overrides.clear()
    rate_limit_mod._local_attempts.clear()
    await engine.dispose()


# ── 1. Unit & Service-Boundary Tests for sentinel.utils.tenant_scope ────────


@pytest.mark.asyncio
async def test_tenant_scope_helpers_and_service_boundaries(two_tenant_env):
    engine = two_tenant_env["engine"]
    ids = two_tenant_env["ids"]

    async for session in get_session(engine):
        owner_a = await session.get(User, ids["owner_a"])
        owner_b = await session.get(User, ids["owner_b"])
        ctx_a = TenantContext.from_user(owner_a)
        ctx_b = TenantContext.from_user(owner_b)

        assert ctx_a.tenant_id == ids["t_a"]
        assert ctx_b.tenant_id == ids["t_b"]

        # get_tenant_entity enforces tenant_id and not_deleted
        cam_a = await get_tenant_entity(session, Camera, ids["cam_a"], ids["t_a"], not_deleted=True)
        assert cam_a is not None and cam_a.id == ids["cam_a"]
        assert await get_tenant_entity(session, Camera, ids["cam_a"], ids["t_b"], not_deleted=True) is None
        assert await get_tenant_entity(session, Camera, ids["cam_a_deleted"], ids["t_a"], not_deleted=True) is None
        assert await get_tenant_entity(session, Camera, ids["cam_a_deleted"], ids["t_a"], not_deleted=False) is not None

        # Tenant-keyed singleton model (FaceSettings)
        fs_a = await get_tenant_entity(session, FaceSettings, ids["t_a"], ids["t_a"])
        assert fs_a is not None and fs_a.tenant_id == ids["t_a"]
        assert await get_tenant_entity(session, FaceSettings, ids["t_a"], ids["t_b"]) is None

        # tenant_select isolates rows
        a_cams = (await session.execute(tenant_select(Camera, ids["t_a"]))).scalars().all()
        assert all(c.tenant_id == ids["t_a"] for c in a_cams)
        assert ids["cam_b"] not in {c.id for c in a_cams}

        # assert_tenant_match raises PermissionError on mismatch and ValueError on missing/invalid
        assert assert_tenant_match(cam_a, ids["t_a"], resource="camera") is cam_a
        with pytest.raises(PermissionError):
            assert_tenant_match(cam_a, ids["t_b"], resource="camera")
        with pytest.raises(ValueError):
            assert_tenant_match(None, ids["t_a"], resource="camera")
        with pytest.raises(ValueError):
            tenant_select(Camera, 0)
        with pytest.raises(ValueError):
            tenant_select(Camera, True)  # type: ignore[arg-type]

        # Service boundary: sentinel.faces.gates respects tenant_id scoping
        assert await load_camera_context(session, ids["cam_a"], faces_enabled=True, tenant_id=ids["t_a"]) is not None
        assert await load_camera_context(session, ids["cam_a"], faces_enabled=True, tenant_id=ids["t_b"]) is None
        assert ids["cam_a"] not in await load_camera_contexts(session, faces_enabled=True, tenant_id=ids["t_b"])
        assert ids["cam_a"] not in await load_camera_gates(session, faces_enabled=True, tenant_id=ids["t_b"])

        # Service boundary: sentinel.faces.persist.erase_identity rejects cross-tenant erase
        face_a1 = await session.get(KnownFace, ids["face_a1"])
        assert face_a1 is not None
        with pytest.raises(PermissionError):
            await erase_identity(
                session,
                two_tenant_env["faces_dir"],
                face_a1,
                reason="cross_tenant_attempt",
                tenant_id=ids["t_b"],
            )
        assert await session.get(KnownFace, ids["face_a1"]) is not None
        assert await session.get(KnownFaceSample, ids["sample_a1"]) is not None

        # Service boundary: sentinel.footage.actions._delete_incident cannot delete foreign tenant incident
        forged_req = FootageChangeRequest(
            tenant_id=ids["t_b"],
            action="incident.delete",
            status="approved",
            requested_by=ids["owner_b"],
            params={"incident_id": ids["inc_a"]},
        )
        res = await _delete_incident(session, forged_req, load_config())
        assert res["deleted"] is False
        assert await session.get(Incident, ids["inc_a"]) is not None


# ── 2. Cross-Tenant Mutations: Cameras, Alerts, Incidents, Profiles, Zones, Schedules, Rules ──


@pytest.mark.asyncio
async def test_cross_tenant_mutations_core_resources_isolated(two_tenant_env):
    ids = two_tenant_env["ids"]
    engine = two_tenant_env["engine"]

    async with two_tenant_env["make_client"]("owner_b") as c_b:
        # Cameras
        assert (await c_b.get(f"/api/cameras/{ids['cam_a']}")).status_code == 404
        assert (await c_b.get(f"/api/cameras/{ids['cam_a']}/commissioning")).status_code == 404
        assert (await c_b.delete(f"/api/cameras/{ids['cam_a']}")).status_code == 404

        # Alerts
        assert (await c_b.get(f"/api/alerts/{ids['alert_a']}")).status_code == 404
        assert (await c_b.get(f"/api/alerts/media/{ids['alert_a']}/clip")).status_code == 404
        assert (await c_b.get(f"/api/alerts/{ids['alert_a']}/receipt")).status_code == 404
        assert (
            await c_b.patch(f"/api/alerts/{ids['alert_a']}/status", params={"new_status": "false_positive"})
        ).status_code == 404
        assert (
            await c_b.post(
                f"/api/alerts/{ids['alert_a']}/feedback",
                json={"is_false_positive": True, "reason": "cross_tenant_attack"},
            )
        ).status_code == 404

        # Incidents
        assert (
            await c_b.post(
                "/api/incidents",
                json={"title": "Hijack Alpha Alert", "alert_ids": [ids["alert_a"]]},
            )
        ).status_code == 400
        assert (await c_b.get(f"/api/incidents/{ids['inc_a']}")).status_code == 404
        assert (
            await c_b.patch(
                f"/api/incidents/{ids['inc_a']}",
                json={"title": "Pwned", "status": "closed"},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                f"/api/incidents/{ids['inc_a']}/alerts",
                json={"alert_ids": [ids["alert_b"]]},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                f"/api/incidents/{ids['inc_b']}/alerts",
                json={"alert_ids": [ids["alert_a"]]},
            )
        ).status_code == 400
        assert (await c_b.post(f"/api/incidents/{ids['inc_a']}/vlm-triage")).status_code == 404
        assert (await c_b.delete(f"/api/incidents/{ids['inc_a']}")).status_code == 404

        # Profiles
        assert (
            await c_b.post(
                f"/api/cameras/{ids['cam_a']}/profiles",
                json={"template": "general", "name": "Injected Profile"},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                f"/api/cameras/{ids['cam_a']}/profiles/apply",
                json={
                    "template": "general",
                    "name": "Hijacked",
                    "zones": [
                        {
                            "name": "BadZone",
                            "zone_type": "restricted",
                            "polygon": [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3], [0.1, 0.3]],
                        }
                    ],
                },
            )
        ).status_code == 404
        assert (
            await c_b.patch(f"/api/profiles/{ids['prof_a']}", json={"name": "Pwned Profile"})
        ).status_code == 404
        assert (await c_b.post(f"/api/profiles/{ids['prof_a']}/activate")).status_code == 404
        assert (
            await c_b.put(f"/api/profiles/{ids['prof_a']}/zones", json=[])
        ).status_code == 404
        assert (await c_b.delete(f"/api/profiles/{ids['prof_a']}")).status_code == 404

        # Zones
        assert (
            await c_b.post(
                "/api/zones",
                json={
                    "profile_id": ids["prof_a"],
                    "camera_id": ids["cam_a"],
                    "name": "Injected Zone",
                    "zone_type": "restricted",
                    "polygon": [[0.2, 0.2], [0.5, 0.2], [0.5, 0.5], [0.2, 0.5]],
                },
            )
        ).status_code == 404
        assert (
            await c_b.patch(
                f"/api/zones/{ids['zone_a']}",
                json={"name": "Tampered Zone", "is_enabled": False},
            )
        ).status_code == 404
        assert (await c_b.delete(f"/api/zones/{ids['zone_a']}")).status_code == 404

        # Schedules
        assert (
            await c_b.post(
                "/api/schedules",
                json={
                    "profile_id": ids["prof_a"],
                    "camera_id": ids["cam_a"],
                    "start_time": "09:00",
                    "end_time": "17:00",
                    "days_of_week": "0,1,2",
                },
            )
        ).status_code == 404
        assert (
            await c_b.patch(
                f"/api/schedules/{ids['sched_a']}",
                json={"start_time": "01:00", "is_enabled": False},
            )
        ).status_code == 404
        assert (await c_b.delete(f"/api/schedules/{ids['sched_a']}")).status_code == 404

        # Visual Rule Graphs
        assert (
            await c_b.post(
                "/api/rules/graphs",
                json={
                    "camera_id": ids["cam_a"],
                    "name": "Injected Rule",
                    "graph_ast": {"op": "AND", "conditions": []},
                },
            )
        ).status_code == 404
        assert (await c_b.get(f"/api/rules/graphs/{ids['rule_a']}")).status_code == 404
        assert (
            await c_b.put(
                f"/api/rules/graphs/{ids['rule_a']}",
                json={"name": "Pwned Rule", "is_enabled": False},
            )
        ).status_code == 404
        assert (await c_b.delete(f"/api/rules/graphs/{ids['rule_a']}")).status_code == 404

    # Verify ZERO mutations on Tenant A database rows
    async for session in get_session(engine):
        cam_a = await session.get(Camera, ids["cam_a"])
        assert cam_a is not None and cam_a.deleted_at is None
        alert_a = await session.get(Alert, ids["alert_a"])
        assert alert_a is not None and alert_a.status == "new"
        inc_a = await session.get(Incident, ids["inc_a"])
        assert inc_a is not None and inc_a.title == "Alpha Security Incident" and inc_a.status == "open"
        assert inc_a.vlm_summary_json is None
        prof_a = await session.get(CameraProfile, ids["prof_a"])
        assert prof_a is not None and prof_a.name == "Alpha Default" and prof_a.is_active is True
        zone_a = await session.get(Zone, ids["zone_a"])
        assert zone_a is not None and zone_a.name == "Alpha Vault" and zone_a.is_enabled is True
        zone_count = await session.scalar(select(func.count(Zone.id)).where(Zone.camera_id == ids["cam_a"]))
        assert zone_count == 1
        sched_a = await session.get(ProfileSchedule, ids["sched_a"])
        assert sched_a is not None and sched_a.start_time == "08:00" and sched_a.is_enabled is True
        rule_a = await session.get(VisualRuleGraph, ids["rule_a"])
        assert rule_a is not None and rule_a.name == "Alpha Perimeter Rule" and rule_a.is_enabled is True


# ── 3. Cross-Tenant Mutations: Faces, Releases, Webhooks, S3, Footage Changes, Audit & Provenance ──


@pytest.mark.asyncio
async def test_cross_tenant_mutations_faces_webhooks_s3_footage_audit_provenance(two_tenant_env):
    ids = two_tenant_env["ids"]
    engine = two_tenant_env["engine"]

    # First issue a provenance WS ticket as Owner A to test cross-tenant consumption
    async with two_tenant_env["make_client"]("owner_a") as c_a:
        ws_t_res = await c_a.post(
            "/api/trust/provenance/ws-ticket",
            json={"scope": "provenance_stream", "alert_id": ids["alert_a"]},
        )
        assert ws_t_res.status_code == 200
        alpha_ws_ticket = ws_t_res.json()["ticket"]

    h264_sample = b"\x00\x00\x00\x01\x67\x42\x00\x1e" + b"\x00\x00\x00\x01\x65\x88\x84\x21"
    watermarked_a = global_sei_watermarker.watermark_frame(h264_sample, camera_id=ids["cam_a"])
    watermarked_a_b64 = base64.b64encode(watermarked_a).decode()

    async with two_tenant_env["make_client"]("owner_b") as c_b:
        # Faces & Releases (including child-table queries for KnownFaceSample & FaceSuppressionTemplate)
        assert (
            await c_b.patch(
                f"/api/faces/cameras/{ids['cam_a']}",
                json={"face_recognition_enabled": False, "audience": "public_facing"},
            )
        ).status_code == 404
        assert (await c_b.post(f"/api/faces/releases/{ids['release_a']}/revoke")).status_code == 404
        assert (
            await c_b.post(
                f"/api/faces/identities/{ids['face_a2']}/link",
                json={"release_id": ids["release_b"], "name": "Hijacked"},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                f"/api/faces/identities/{ids['face_b1']}/link",
                json={"release_id": ids["release_a"], "name": "CrossTenantRelease"},
            )
        ).status_code == 409
        assert (
            await c_b.patch(
                f"/api/faces/identities/{ids['face_a1']}",
                json={"name": "Tampered Alice"},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                "/api/faces/identities/merge",
                json={"keep_id": ids["face_b1"], "merge_id": ids["face_a1"]},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                "/api/faces/identities/merge",
                json={"keep_id": ids["face_a1"], "merge_id": ids["face_a2"]},
            )
        ).status_code == 404
        assert (await c_b.delete(f"/api/faces/identities/{ids['face_a1']}")).status_code == 404
        assert (
            await c_b.delete(
                f"/api/faces/identities/{ids['face_a1']}",
                params={"suppress_release_id": ids["release_b"]},
            )
        ).status_code == 404
        assert (await c_b.get(f"/api/faces/identities/{ids['face_a1']}/thumbnail")).status_code == 404
        assert (await c_b.get(f"/api/faces/sightings/{ids['face_log_a']}/thumbnail")).status_code == 404

        # Webhooks
        assert (await c_b.post(f"/api/webhooks/{ids['wh_a']}/test")).status_code == 404
        assert (await c_b.delete(f"/api/webhooks/{ids['wh_a']}")).status_code == 404

        # S3 Archive
        assert (
            await c_b.get(f"/api/s3-archive/clips/{ids['archived_clip_a']}/presigned-url")
        ).status_code == 404
        s3_put_b = await c_b.put(
            "/api/s3-archive/config",
            json={
                "endpoint_url": "https://s3.bravo.test",
                "bucket_name": "bravo-bucket",
                "region_name": "us-west-2",
                "access_key_id": "BRAVOKEY999",
                "secret_access_key": "BravoSecretKey999999",
                "retention_local_days": 7,
                "retention_cloud_days": 90,
            },
        )
        assert s3_put_b.status_code == 200

        # Footage Changes & Owners
        assert (await c_b.post(f"/api/footage/changes/{ids['fcr_a']}/approve")).status_code == 404
        assert (await c_b.post(f"/api/footage/changes/{ids['fcr_a']}/reject")).status_code == 404
        assert (await c_b.post(f"/api/footage/owners/{ids['admin_a']}/promote")).status_code == 404
        assert (await c_b.post(f"/api/footage/owners/{ids['owner_a']}/remove")).status_code == 404

        # Audit Chain
        assert (await c_b.get(f"/api/audit/chain/proof/{ids['block_a_seq']}")).status_code == 404
        assert (
            await c_b.post(
                "/api/audit/chain/seal",
                json={"start_sequence": ids["block_a_seq"], "end_sequence": ids["block_a_seq"]},
            )
        ).status_code == 400
        assert (
            await c_b.post(
                "/api/audit/chain/watermark/verify",
                json={"video_base64": watermarked_a_b64},
            )
        ).status_code == 403

        # Provenance
        assert (await c_b.get(f"/api/trust/provenance/receipts/{ids['alert_a']}")).status_code == 404
        assert (
            await c_b.post(
                "/api/trust/provenance/verify-clip",
                json={"clip_base64": watermarked_a_b64, "expected_camera_id": ids["cam_a"]},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                "/api/trust/provenance/verify-clip",
                json={"clip_base64": watermarked_a_b64},
            )
        ).status_code == 403
        assert (
            await c_b.post(
                "/api/trust/provenance/ws-ticket",
                json={"scope": "provenance_stream", "alert_id": ids["alert_a"]},
            )
        ).status_code == 404
        assert (
            await c_b.post(
                "/api/trust/provenance/ws-ticket/consume",
                json={"ticket": alpha_ws_ticket, "expected_scope": "provenance_stream"},
            )
        ).status_code == 401
        assert (
            await c_b.delete(f"/api/trust/provenance/owner-keys/{ids['owner_key_a_id']}")
        ).status_code == 404
        # Multi-tenant appliance blocks non-platform-admin epoch rotation
        assert (await c_b.post("/api/trust/provenance/epochs/rotate")).status_code == 403

    # Verify ZERO mutations on Tenant A database rows
    async for session in get_session(engine):
        cam_a = await session.get(Camera, ids["cam_a"])
        assert cam_a is not None and cam_a.face_recognition_enabled is True
        assert cam_a.audience == "consented_population"

        rel_a = await session.get(FaceRelease, ids["release_a"])
        assert rel_a is not None and rel_a.revoked_at is None
        face_a1 = await session.get(KnownFace, ids["face_a1"])
        assert face_a1 is not None and face_a1.name == "Alice Alpha"
        face_a2 = await session.get(KnownFace, ids["face_a2"])
        assert face_a2 is not None and face_a2.provisional is True
        assert await session.get(KnownFaceSample, ids["sample_a1"]) is not None
        assert await session.get(KnownFaceSample, ids["sample_a2"]) is not None
        assert await session.get(FaceSuppressionTemplate, ids["supp_a"]) is not None
        assert await session.get(FaceRecognitionLog, ids["face_log_a"]) is not None

        face_b1 = await session.get(KnownFace, ids["face_b1"])
        assert face_b1 is not None and face_b1.release_id is None

        wh_a = await session.get(Webhook, ids["wh_a"])
        assert wh_a is not None and wh_a.active is True

        s3_a = await session.get(S3ArchiveConfig, ids["s3_a"])
        assert s3_a is not None and s3_a.bucket_name == "alpha-bucket" and s3_a.endpoint_url == "https://s3.alpha.test"

        fcr_a = await session.get(FootageChangeRequest, ids["fcr_a"])
        assert fcr_a is not None and fcr_a.status == "pending"
        admin_a = await session.get(User, ids["admin_a"])
        assert admin_a is not None and admin_a.role == "admin"
        owner_a = await session.get(User, ids["owner_a"])
        assert owner_a is not None and owner_a.role == "owner"

        key_a = await session.scalar(
            select(OwnerApprovalKey).where(OwnerApprovalKey.key_id == ids["owner_key_a_id"])
        )
        assert key_a is not None and key_a.is_active is True


# ── 4. Stream Tickets, Stream Revalidation & Operational Telemetry Isolation ──


@pytest.mark.asyncio
async def test_cross_tenant_stream_tickets_and_operational_telemetry_gates(
    two_tenant_env, monkeypatch
):
    ids = two_tenant_env["ids"]
    engine = two_tenant_env["engine"]

    fake_server = fakeredis.FakeServer()
    monkeypatch.setattr(stream_api, "ticket_redis", lambda: fakeredis.FakeRedis(server=fake_server))
    stream_api.local_tickets.clear()

    async with two_tenant_env["make_client"]("owner_b") as c_b:
        # Owner B cannot mint any stream ticket for Tenant A's camera
        for purpose in ("stream", "preview", "live", "whep"):
            res = await c_b.post(
                "/api/stream/ticket",
                json={"camera_id": ids["cam_a"], "purpose": purpose},
            )
            assert res.status_code == 404

        # Owner B mints valid tickets for Tenant B's own camera and tries them against Tenant A's camera
        t_stream = (
            await c_b.post("/api/stream/ticket", json={"camera_id": ids["cam_b"], "purpose": "stream"})
        ).json()["ticket"]
        t_preview = (
            await c_b.post("/api/stream/ticket", json={"camera_id": ids["cam_b"], "purpose": "preview"})
        ).json()["ticket"]
        t_whep = (
            await c_b.post("/api/stream/ticket", json={"camera_id": ids["cam_b"], "purpose": "whep"})
        ).json()["ticket"]

        assert (await c_b.get(f"/api/stream/{ids['cam_a']}", params={"ticket": t_stream})).status_code == 403
        assert (
            await c_b.get(f"/api/stream/{ids['cam_a']}/preview", params={"ticket": t_preview})
        ).status_code == 403
        assert (
            await c_b.post(
                "/api/internal/mediamtx/auth",
                json={
                    "path": f"cam_{ids['cam_a']}",
                    "action": "read",
                    "protocol": "whep",
                    "query": f"ticket={t_whep}",
                    "ip": "172.28.0.10",
                },
            )
        ).status_code == 403

    # Direct stream revalidation enforces Camera.tenant_id == ticket_tenant_id (fail-closed)
    assert (
        await stream_api._stream_still_authorized(
            engine,
            ids["cam_a"],
            {"tenant_id": ids["t_b"], "user_id": ids["owner_b"], "role": "owner", "token_version": 1},
        )
        is False
    )
    assert (
        await stream_api._stream_still_authorized(
            engine,
            ids["cam_a"],
            {"user_id": ids["owner_a"], "role": "owner", "token_version": 1},  # missing tenant_id
        )
        is False
    )
    assert (
        await stream_api._stream_still_authorized(
            engine,
            ids["cam_a"],
            {"tenant_id": ids["t_a"], "user_id": ids["owner_a"], "role": "owner", "token_version": 1},
        )
        is True
    )

    # Global operational telemetry (/metrics, /api/metrics/summary, /api/system/gpu/nvml)
    # must reject ALL non-platform-admin users (owners & admins of both tenants) with 403
    # and succeed ONLY for platform admin (200).
    ledger = VRAMLedger(total_memory_mb=8192)
    reset_default_vram_ledger(ledger)
    sched = VoIScheduler(prefer_cuda=False)
    sched.schedule(
        [
            CameraVoIInput(camera_id=ids["cam_a"], kinematic_entropy=0.8, active_alert=True),
            CameraVoIInput(camera_id=ids["cam_b"], kinematic_entropy=0.2, active_alert=False),
        ],
        budget_ms=20.0,
    )
    reset_default_voi_scheduler(sched)
    gov = NVMLGovernor()
    gov.step(71.0, power_w=55.0)
    reset_default_nvml_governor(gov)

    fake_ledger = {
        "total_memory_mb": 8192,
        "p2_open_cameras": [ids["cam_a"], ids["cam_b"]],
        "p2_face_kernels_by_camera": {str(ids["cam_a"]): 3, str(ids["cam_b"]): 1},
        "recent_zeroization_receipts": [
            {"camera_id": ids["cam_a"], "zeroed": True},
            {"camera_id": ids["cam_b"], "zeroed": True},
        ],
    }
    fake_voi = {
        "actions": {str(ids["cam_a"]): 2, str(ids["cam_b"]): 1},
        "pinned_cameras": [ids["cam_a"]],
    }

    async def _fake_gpu_redis(key: str) -> Any:
        if key == LEDGER_REDIS_KEY:
            return fake_ledger
        if key == VOI_SCHEDULE_REDIS_KEY:
            return fake_voi
        return None

    try:
        with patch("sentinel.api.gpu_runtime._read_redis_json", new=_fake_gpu_redis):
            for non_plat in ("owner_a", "admin_a", "owner_b"):
                async with two_tenant_env["make_client"](non_plat) as c_np:
                    assert (await c_np.get("/metrics")).status_code == 403
                    assert (await c_np.get("/api/metrics/summary")).status_code == 403
                    assert (await c_np.get("/api/system/gpu/nvml")).status_code == 403

            # Owner B's ledger and VoI schedule must NEVER leak Tenant A's camera IDs
            async with two_tenant_env["make_client"]("owner_b") as c_b:
                led_b = (await c_b.get("/api/system/gpu/ledger")).json()
                assert led_b["p2_open_cameras"] == [ids["cam_b"]]
                assert str(ids["cam_a"]) not in led_b["p2_face_kernels_by_camera"]
                assert led_b["p2_face_kernels_total"] == 1
                assert all(r["camera_id"] == ids["cam_b"] for r in led_b["recent_zeroization_receipts"])

                voi_b = (await c_b.get("/api/system/gpu/voi-schedule")).json()
                assert list(voi_b["actions"].keys()) == [str(ids["cam_b"])]
                assert ids["cam_a"] not in voi_b["pinned_cameras"]

            # Platform admin CAN access global Prometheus metrics, summary, and host NVML
            async with two_tenant_env["make_client"]("plat_admin") as c_plat:
                assert (await c_plat.get("/metrics")).status_code == 200
                assert (await c_plat.get("/api/metrics/summary")).status_code == 200
                nvml_res = await c_plat.get("/api/system/gpu/nvml")
                assert nvml_res.status_code == 200
                assert nvml_res.json()["temp_c"] == pytest.approx(71.0)
    finally:
        reset_default_vram_ledger(None)
        reset_default_voi_scheduler(None)
        reset_default_nvml_governor(None)
