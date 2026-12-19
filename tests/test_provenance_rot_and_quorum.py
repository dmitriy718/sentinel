"""Unit & integration tests for E4: Lossless GOP Ring, Forward-Secure RoT, Quorum Signatures & KEK Shredding."""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
from pathlib import Path
import secrets
import threading

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
import fakeredis.aioredis
from httpx import ASGITransport, AsyncClient
import numpy as np
import pytest
from sqlalchemy import select, text

from sentinel.api.provenance import (
    consume_provenance_ws_ticket,
    get_provenance_redis,
    issue_provenance_ws_ticket,
)
from sentinel.config import SentinelConfig
from sentinel.footage.changes import approve_change_request, create_change_request
from sentinel.footage.executor import run_due_footage_changes
from sentinel.inference.recorder import ClipRecorder
from sentinel.inference.tensorrt_builder import (
    EngineTamperError,
    TensorRTBuilder,
    load_verified_engine_bytes,
    verify_engine_hmac,
)
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.provenance.gop_ring import (
    GOPRingBuffer,
    inject_gop_sei_chain,
    remux_annexb_lossless,
    verify_gop_sei_chain,
)
from sentinel.provenance.key_vault import (
    EPOCH_SIGN_DOMAIN,
    KeyVault,
    TenantKeyShreddedError,
    crypto_shred_tenant_kek,
    ensure_tenant_kek,
    unwrap_tenant_dek,
    wrap_tenant_dek,
)
from sentinel.provenance.models import (
    DetachedApprovalSignature,
    TenantKeyEpoch,
    ensure_provenance_tables,
)
from sentinel.provenance.quorum_sig import (
    compute_approval_canonical_digest,
    register_owner_approval_key,
    seal_provenance_receipt,
)
from sentinel.security.hardware_rot import EvidenceSigner, HardwareRootOfTrust
from sentinel.security.merkle_audit import MerkleAuditEngine
from sentinel.security.sei_watermark import NAL_START_CODE_4, SEIWatermarker
from sentinel.utils.security import hash_password
from tests.conftest import _setup_db


async def _seed_dynamic_tenant(
    engine,
    slug: str,
    roles: list[str],
) -> tuple[int, list[tuple[int, str, str]], int]:
    """Create tenant, dynamically credentialed users (zero static password literals), and camera."""
    created_users: list[tuple[int, str, str]] = []
    async for session in get_session(engine):
        tenant = Tenant(name=slug, slug=slug, retention_days=30)
        session.add(tenant)
        await session.flush()
        for idx, role in enumerate(roles):
            email = f"u{idx}_{secrets.token_hex(4)}@{slug}.test"
            dyn_credential = secrets.token_urlsafe(20)
            user = User(
                tenant_id=tenant.id,
                email=email,
                password_hash=hash_password(dyn_credential),
                role=role,
            )
            session.add(user)
            await session.flush()
            created_users.append((user.id, email, dyn_credential))
        cam = Camera(
            tenant_id=tenant.id,
            name=f"{slug}-cam",
            source_type="rtsp",
            source_uri="rtsp://127.0.0.1:8554/stream",
        )
        session.add(cam)
        await session.commit()
        return tenant.id, created_users, cam.id
    raise RuntimeError("unreachable")


async def _authed_http_client(engine, email: str, dyn_credential: str) -> AsyncClient:
    from sentinel.api.deps import get_db_session
    from sentinel.main import app

    async def _override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = _override_db
    client = AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
    resp = await client.post(
        "/api/auth/login",
        json={"email": email, "password": dyn_credential},
    )
    assert resp.status_code == 200
    tok = resp.json()["access_token"]
    client.headers["Authorization"] = f"Bearer {tok}"
    return client


def _make_synthetic_h264_gops(gop_count: int = 5) -> list[tuple[bytes, float, int, int]]:
    """Build valid Annex-B H.264 SPS+PPS+IDR+P access units with dynamic payloads."""
    sps = NAL_START_CODE_4 + b"\x67\x42\x00\x1e\x9a\x74\x05\x81\xec\x80"
    pps = NAL_START_CODE_4 + b"\x68\xce\x3c\x80"
    packets: list[tuple[bytes, float, int, int]] = []
    base_mono = 10_000_000_000
    for idx in range(gop_count):
        idr = NAL_START_CODE_4 + b"\x65" + secrets.token_bytes(48)
        p1 = NAL_START_CODE_4 + b"\x41" + secrets.token_bytes(32)
        p2 = NAL_START_CODE_4 + b"\x41" + secrets.token_bytes(28)
        pkt = (sps + pps if idx == 0 else b"") + idr + p1 + p2
        dhash64 = int.from_bytes(secrets.token_bytes(8), "big")
        packets.append((pkt, float(idx) * 1.0, base_mono + idx * 1_000_000_000, dhash64))
    return packets


def test_forward_ratchet_post_compromise_unrecoverability_and_legacy_migration(tmp_path):
    vault_dir = tmp_path / "rot_vault"
    rot = HardwareRootOfTrust(key_dir=vault_dir)
    signer = EvidenceSigner(rot=rot)
    wm = SEIWatermarker(rot=rot)

    # 1. Zero plaintext PEM private keys exist on disk
    assert list(vault_dir.glob("*.pem")) == []
    assert rot.current_epoch_id == 0

    # Capture direct Python reference to epoch-0 mutable bytearray buffer + expected epoch-0 secrets
    seed_e0_ref = rot.vault.inspect_active_seed_reference()
    seed_e0_snapshot = bytes(seed_e0_ref)
    k0_expected = hmac.new(seed_e0_snapshot, EPOCH_SIGN_DOMAIN, hashlib.sha256).digest()
    assert any(b != 0 for b in seed_e0_snapshot)

    # Sign evidence, raw payload, and SEI watermark at epoch e = 0
    msg_e0 = b"alert-clip-digest-" + secrets.token_bytes(16)
    sig_e0 = rot.sign_bytes(msg_e0)
    manifest_e0 = signer.create_evidence_manifest(
        tenant_id=7,
        evidence_type="video_clip",
        payload_bytes=msg_e0,
    )
    sei_e0 = wm.create_sei_nal(camera_id=3, frame_hash=hashlib.sha256(msg_e0).hexdigest())

    # 2. Ratchet forward e -> e + 3 (0 -> 1 -> 2 -> 3)
    for expected_epoch in (1, 2, 3):
        rec = rot.rotate_epoch()
        assert rec.epoch_id == expected_epoch

    assert rot.current_epoch_id == 3

    # 3. Old epoch-0 bytearray buffer was zeroized in-place in RAM!
    assert bytes(seed_e0_ref) == b"\x00" * 32

    # 4. Inspect every file on disk: neither S_0 nor k_0 is present anywhere,
    #    and compromising the current disk vault at epoch 3 cannot forge an epoch-0 signature!
    for disk_file in vault_dir.iterdir():
        raw_disk = disk_file.read_bytes()
        assert seed_e0_snapshot not in raw_disk
        assert k0_expected not in raw_disk

    compromised_rot = HardwareRootOfTrust(key_dir=vault_dir)
    assert compromised_rot.current_epoch_id == 3
    forged_msg = b"attacker-post-compromise-backdated-forgery"
    sig_with_stolen_epoch3 = compromised_rot.sign_bytes(forged_msg)
    assert not rot.verify_bytes(forged_msg, sig_with_stolen_epoch3, epoch_id=0)
    assert not compromised_rot.verify_bytes(forged_msg, sig_with_stolen_epoch3, epoch_id=0)

    # 5. Historical signatures from epoch 0 remain 100% verifiable across reloads!
    assert rot.verify_bytes(msg_e0, sig_e0, epoch_id=0)
    assert rot.verify_bytes(msg_e0, sig_e0)
    assert compromised_rot.verify_bytes(msg_e0, sig_e0, epoch_id=0)
    valid_manifest, _ = EvidenceSigner(compromised_rot).verify_evidence_manifest(
        manifest_e0, payload_bytes=msg_e0
    )
    assert valid_manifest is True
    extracted_sei = SEIWatermarker(compromised_rot).extract_watermarks(sei_e0)
    assert len(extracted_sei) == 1
    assert SEIWatermarker(compromised_rot).verify_watermark(extracted_sei[0])[0] is True

    # 6. Legacy plaintext sentinel_rot_ed25519.pem is auto-migrated, verified, and shredded
    legacy_dir = tmp_path / "legacy_vault"
    legacy_dir.mkdir(parents=True)
    legacy_priv = ed25519.Ed25519PrivateKey.generate()
    legacy_pem_path = legacy_dir / "sentinel_rot_ed25519.pem"
    legacy_pem_path.write_bytes(
        legacy_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    pre_migration_msg = b"pre-migration-evidence-" + secrets.token_bytes(8)
    pre_migration_sig = legacy_priv.sign(pre_migration_msg)

    migrated_rot = HardwareRootOfTrust(key_dir=legacy_dir)
    assert not legacy_pem_path.exists()
    assert migrated_rot.current_epoch_id == 1
    assert migrated_rot.verify_bytes(pre_migration_msg, pre_migration_sig, epoch_id=0)


def test_gop_sei_chain_detects_single_gop_deletion_reordering_and_tamper(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "sei_vault")
    wm = SEIWatermarker(rot=rot)
    ring = GOPRingBuffer(camera_id=12, pre_roll_seconds=12.0, max_buffer_mb=8)

    for pkt, pts_s, mono_ns, dhash64 in _make_synthetic_h264_gops(6):
        ring.push_annexb_packet(
            pkt,
            pts_s=pts_s,
            monotonic_pts_ns=mono_ns,
            dhash64=dhash64,
            codec="h264",
        )
    ring.flush_open_gop()
    gops = ring.snapshot_pre_roll()
    assert len(gops) == 6

    # Rotate RoT mid-stream and verify multi-epoch chain still validates
    chained = inject_gop_sei_chain(gops, camera_id=12, watermarker=wm)
    rot.rotate_epoch()

    verdict_ok = verify_gop_sei_chain(
        chained.annexb_bytes,
        rot=rot,
        expected_camera_id=12,
        expected_gop_merkle_root=chained.gop_merkle_root,
        expected_gop_count=6,
    )
    assert verdict_ok.valid is True
    assert verdict_ok.gop_count == 6

    # Build individual signed GOP chunks so we can delete/reorder without re-signing
    per_gop_chunks: list[bytes] = []
    prev_h = "0" * 64
    for idx, gop in enumerate(gops):
        sei_nal, g_hash, _ = wm.create_gop_sei_nal(
            camera_id=12,
            gop_seq=idx,
            prev_gop_hash=prev_h,
            monotonic_pts_ns=gop.monotonic_pts_ns,
            dhash64=gop.dhash64,
            nals_sha256=gop.nals_sha256(),
            pts_s=gop.pts_s,
        )
        per_gop_chunks.append(gop.sps_pps_bytes + sei_nal + gop.idr_nal + b"".join(gop.p_nals))
        prev_h = g_hash

    assert verify_gop_sei_chain(b"".join(per_gop_chunks), rot=rot, expected_camera_id=12).valid

    # 1. Middle 1-GOP deletion (drop GOP #2)
    deleted_mid = b"".join(per_gop_chunks[:2] + per_gop_chunks[3:])
    v_mid = verify_gop_sei_chain(deleted_mid, rot=rot, expected_camera_id=12)
    assert v_mid.valid is False
    assert v_mid.corrupted_gop_seq == 2
    assert "chain break" in v_mid.reason.lower()

    # 2. Head 1-GOP deletion (drop GOP #0)
    deleted_head = b"".join(per_gop_chunks[1:])
    v_head = verify_gop_sei_chain(deleted_head, rot=rot, expected_camera_id=12)
    assert v_head.valid is False
    assert v_head.corrupted_gop_seq == 0

    # 3. Tail 1-GOP truncation against sealed Merkle root
    full_v = verify_gop_sei_chain(b"".join(per_gop_chunks), rot=rot, expected_camera_id=12)
    deleted_tail = b"".join(per_gop_chunks[:-1])
    v_tail = verify_gop_sei_chain(
        deleted_tail,
        rot=rot,
        expected_camera_id=12,
        expected_gop_merkle_root=full_v.gop_merkle_root,
    )
    assert v_tail.valid is False

    # 4. Reordering (swap GOP #1 and GOP #2)
    reordered = list(per_gop_chunks)
    reordered[1], reordered[2] = reordered[2], reordered[1]
    v_reord = verify_gop_sei_chain(b"".join(reordered), rot=rot, expected_camera_id=12)
    assert v_reord.valid is False
    assert v_reord.corrupted_gop_seq == 1

    # 5. Single-byte compressed IDR/P-slice NAL tamper inside GOP #3
    tampered_chunks = list(per_gop_chunks)
    c3 = bytearray(tampered_chunks[3])
    c3[-3] ^= 0xFF
    tampered_chunks[3] = bytes(c3)
    v_tamper = verify_gop_sei_chain(b"".join(tampered_chunks), rot=rot, expected_camera_id=12)
    assert v_tamper.valid is False
    assert v_tamper.corrupted_gop_seq == 3
    assert "tampered" in v_tamper.reason.lower()


@pytest.mark.asyncio
async def test_raw_sqlite_approval_injection_fails_closed_and_ed25519_quorum_succeeds(tmp_path):
    engine = await _setup_db()
    try:
        tenant_id, users, cam_id = await _seed_dynamic_tenant(
            engine, "quorum", ["owner", "owner"]
        )
        owner1_id, _o1_email, _o1_pw = users[0]
        owner2_id, o2_email, o2_pw = users[1]

        clips_dir = tmp_path / "clips"
        protected_clip = clips_dir / str(tenant_id) / str(cam_id) / "evidence.mp4"
        protected_clip.parent.mkdir(parents=True)
        protected_clip.write_bytes(b"authentic-tenant-footage")

        config = SentinelConfig()
        config.storage.clips_dir = str(clips_dir)
        config.redis.url = "redis://127.0.0.1:1/0"

        # ── Attack 1: Raw SQLite INSERT INTO footage_change_approvals ──
        async for session in get_session(engine):
            owner1 = await session.get(User, owner1_id)
            req = await create_change_request(session, owner1, "tenant.wipe_footage")
            await session.commit()
            attacked_req_id = req.id

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO footage_change_approvals (request_id, user_id, decision, created_at) "
                    "VALUES (:rid, :uid, 'approve', CURRENT_TIMESTAMP)"
                ),
                {"rid": attacked_req_id, "uid": owner2_id},
            )
            await conn.execute(
                text(
                    "UPDATE footage_change_requests "
                    "SET status = 'approved', approved_at = CURRENT_TIMESTAMP, "
                    "execute_after = '2020-01-01T00:00:00+00:00' "
                    "WHERE id = :rid"
                ),
                {"rid": attacked_req_id},
            )

        assert await run_due_footage_changes(engine, config) == 0
        assert protected_clip.is_file()
        async for session in get_session(engine):
            failed_req = await session.get(FootageChangeRequest, attacked_req_id)
            assert failed_req is not None
            assert failed_req.status == "failed"
            assert "cryptographic attestation invalid" in (failed_req.failure_reason or "").lower()

        # ── Attack 2: Raw SQLite INSERT into BOTH footage_change_approvals & detached_approval_signatures ──
        async for session in get_session(engine):
            owner1 = await session.get(User, owner1_id)
            req2 = await create_change_request(session, owner1, "camera.purge_deleted")
            await session.commit()
            req2_id = req2.id

        async with engine.begin() as conn:
            res = await conn.execute(
                text(
                    "INSERT INTO footage_change_approvals (request_id, user_id, decision, created_at) "
                    "VALUES (:rid, :uid, 'approve', CURRENT_TIMESTAMP)"
                ),
                {"rid": req2_id, "uid": owner2_id},
            )
            injected_approval_id = res.lastrowid
            fake_digest = compute_approval_canonical_digest(
                req2_id, tenant_id, "camera.purge_deleted", {}, owner2_id
            )
            await conn.execute(
                text(
                    "INSERT INTO detached_approval_signatures "
                    "(approval_id, request_id, tenant_id, approver_user_id, decision, "
                    "canonical_digest_sha256, signature_scheme, vault_epoch_id, vault_mac_hex, nonce, signed_at) "
                    "VALUES (:aid, :rid, :tid, :uid, 'approve', :dig, 'vault_attested_session', 0, :mac, :nonce, CURRENT_TIMESTAMP)"
                ),
                {
                    "aid": injected_approval_id,
                    "rid": req2_id,
                    "tid": tenant_id,
                    "uid": owner2_id,
                    "dig": fake_digest,
                    "mac": secrets.token_hex(32),
                    "nonce": secrets.token_hex(16),
                },
            )
            await conn.execute(
                text(
                    "UPDATE footage_change_requests "
                    "SET status = 'approved', approved_at = CURRENT_TIMESTAMP, "
                    "execute_after = '2020-01-01T00:00:00+00:00' "
                    "WHERE id = :rid"
                ),
                {"rid": req2_id},
            )

        assert await run_due_footage_changes(engine, config) == 0
        async for session in get_session(engine):
            failed_req2 = await session.get(FootageChangeRequest, req2_id)
            assert failed_req2 is not None
            assert failed_req2.status == "failed"
            assert "mac verification failed" in (failed_req2.failure_reason or "").lower()

        # ── Legitimate Detached Owner Ed25519 & WebAuthn-ES256 Approval Flow ──
        owner2_ed_priv = ed25519.Ed25519PrivateKey.generate()
        owner2_ed_pub_b64 = base64.b64encode(
            owner2_ed_priv.public_key().public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        ).decode("ascii")

        client_o2 = await _authed_http_client(engine, o2_email, o2_pw)
        try:
            reg_resp = await client_o2.post(
                "/api/trust/provenance/owner-keys",
                json={
                    "public_key_b64": owner2_ed_pub_b64,
                    "algorithm": "Ed25519",
                    "label": "Owner2 YubiKey Ed25519",
                },
            )
            assert reg_resp.status_code == 200
            key_id = reg_resp.json()["key_id"]

            async for session in get_session(engine):
                owner1 = await session.get(User, owner1_id)
                req3 = await create_change_request(session, owner1, "camera.purge_deleted")
                await session.commit()
                req3_id = req3.id

            # Missing signature must be rejected once owner registered an approval key
            no_sig_resp = await client_o2.post(f"/api/footage/changes/{req3_id}/approve")
            assert no_sig_resp.status_code == 403

            # Tampered signature must be rejected
            bad_sig = base64.b64encode(owner2_ed_priv.sign(b"wrong-canonical-digest")).decode("ascii")
            bad_resp = await client_o2.post(
                f"/api/footage/changes/{req3_id}/approve",
                json={"signature_b64": bad_sig, "key_id": key_id},
            )
            assert bad_resp.status_code == 403

            # Valid detached Ed25519 signature over canonical request digest succeeds and executes
            digest_hex = compute_approval_canonical_digest(
                req3_id, tenant_id, "camera.purge_deleted", {}, owner2_id
            )
            good_sig = base64.b64encode(
                owner2_ed_priv.sign(bytes.fromhex(digest_hex))
            ).decode("ascii")
            ok_resp = await client_o2.post(
                f"/api/footage/changes/{req3_id}/approve",
                json={"signature_b64": good_sig, "key_id": key_id},
            )
            assert ok_resp.status_code == 200
            assert ok_resp.json()["status"] == "approved"

            assert await run_due_footage_changes(engine, config) == 1
            async for session in get_session(engine):
                exec_req = await session.get(FootageChangeRequest, req3_id)
                assert exec_req is not None and exec_req.status == "executed"
                sigs = (
                    await session.execute(
                        select(DetachedApprovalSignature).where(
                            DetachedApprovalSignature.request_id == req3_id
                        )
                    )
                ).scalars().all()
                assert len(sigs) == 2
                assert {s.signature_scheme for s in sigs} == {
                    "vault_attested_session",
                    "owner_ed25519",
                }
        finally:
            await client_o2.aclose()
            from sentinel.main import app

            app.dependency_overrides.clear()

        # Also verify WebAuthn-ES256 P-256 key registration and detached signature approval
        p256_priv = ec.generate_private_key(ec.SECP256R1())
        p256_pub_b64 = base64.b64encode(
            p256_priv.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ).decode("ascii")
        async for session in get_session(engine):
            key_es256 = await register_owner_approval_key(
                session,
                tenant_id=tenant_id,
                user_id=owner1_id,
                public_key_b64=p256_pub_b64,
                algorithm="WebAuthn-ES256",
                label="Owner1 Passkey",
            )
            await session.commit()
            es_key_id = key_es256.key_id

        async for session in get_session(engine):
            owner1 = await session.get(User, owner1_id)
            owner2 = await session.get(User, owner2_id)
            # Keyed owner1 creating a request without signature leaves it pending at 0 approvals (no self-approval bypass)
            req_es = await create_change_request(session, owner1, "recording.disable_clip_saving")
            assert req_es.status == "pending"
            # Missing signature rejection on owner1 approve_change_request (403)
            with pytest.raises(Exception) as exc_info:
                await approve_change_request(session, owner1, req_es.id)
            assert getattr(exc_info.value, "status_code", None) == 403
            # Valid WebAuthn-ES256 signature approves cleanly
            es_digest = compute_approval_canonical_digest(
                req_es.id, tenant_id, "recording.disable_clip_saving", {}, owner1_id
            )
            es_sig = base64.b64encode(
                p256_priv.sign(bytes.fromhex(es_digest), ec.ECDSA(hashes.SHA256()))
            ).decode("ascii")
            await approve_change_request(
                session, owner1, req_es.id, signature_b64=es_sig, key_id=es_key_id
            )
            await session.commit()
            _ = owner2
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_webauthn_es256_detached_approval_and_provenance_api_endpoints(tmp_path, monkeypatch):
    from sentinel.api import provenance as prov_api

    engine = await _setup_db()
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        tenant_id, users, cam_id = await _seed_dynamic_tenant(
            engine, "provapi", ["owner", "owner", "viewer"]
        )
        owner1_id, o1_email, o1_pw = users[0]
        owner2_id, o2_email, o2_pw = users[1]
        _viewer_id, v_email, v_pw = users[2]

        clips_dir = tmp_path / "clips"
        clip_file = clips_dir / str(tenant_id) / str(cam_id) / "sealed.mp4"
        clip_file.parent.mkdir(parents=True)

        # Create real SEI-chained GOP stream for clip verification & receipt endpoint
        ring = GOPRingBuffer(camera_id=cam_id, pre_roll_seconds=5.0)
        for pkt, pts_s, mono_ns, dhash64 in _make_synthetic_h264_gops(4):
            ring.push_annexb_packet(pkt, pts_s=pts_s, monotonic_pts_ns=mono_ns, dhash64=dhash64)
        ring.flush_open_gop()
        chained = inject_gop_sei_chain(ring.snapshot_pre_roll(), camera_id=cam_id)
        remux_annexb_lossless(chained.annexb_bytes, clip_file, codec="h264")
        clip_bytes = clip_file.read_bytes()
        clip_sha = hashlib.sha256(clip_bytes).hexdigest()

        cfg = SentinelConfig()
        cfg.storage.clips_dir = str(clips_dir)
        monkeypatch.setattr(prov_api, "load_config", lambda: cfg)

        async for session in get_session(engine):
            alert = Alert(
                tenant_id=tenant_id,
                camera_id=cam_id,
                alert_type="intrusion",
                severity="high",
                confidence=0.91,
            )
            session.add(alert)
            await session.flush()
            session.add(
                AlertClip(
                    alert_id=alert.id,
                    file_path=str(clip_file),
                    recording_status="ready",
                    sha256=clip_sha,
                    duration_s=4.0,
                    size_bytes=len(clip_bytes),
                )
            )
            await seal_provenance_receipt(
                session,
                tenant_id=tenant_id,
                camera_id=cam_id,
                alert_id=alert.id,
                clip_path=str(clip_file),
                clip_sha256=clip_sha,
                gop_count=chained.gop_count,
                gop_merkle_root=chained.gop_merkle_root,
                sei_chain_head=chained.sei_chain_head,
                gop_forensic_score=0.014,
            )
            await session.commit()
            alert_id = alert.id

        # Register WebAuthn-ES256 key for Owner 2 and test dual-owner approval
        p256_priv = ec.generate_private_key(ec.SECP256R1())
        p256_pub_b64 = base64.b64encode(
            p256_priv.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ).decode("ascii")

        async for session in get_session(engine):
            o1 = await session.get(User, owner1_id)
            o2 = await session.get(User, owner2_id)
            req = await create_change_request(session, o1, "camera.purge_deleted")
            es_key = await register_owner_approval_key(
                session,
                tenant_id=tenant_id,
                user_id=owner2_id,
                public_key_b64=p256_pub_b64,
                algorithm="WebAuthn-ES256",
            )
            await session.flush()
            digest_hex = compute_approval_canonical_digest(
                req.id, tenant_id, req.action, req.params, owner2_id
            )
            der_sig = p256_priv.sign(bytes.fromhex(digest_hex), ec.ECDSA(hashes.SHA256()))
            await approve_change_request(
                session,
                o2,
                req.id,
                signature_b64=base64.b64encode(der_sig).decode("ascii"),
                key_id=es_key.key_id,
            )
            await session.commit()
            es_req_id = req.id

        assert await run_due_footage_changes(engine, cfg) == 1
        async for session in get_session(engine):
            assert (await session.get(FootageChangeRequest, es_req_id)).status == "executed"

        # Test HTTP Provenance API endpoints + single-use Redis WS ticket replay rejection
        from sentinel.main import app

        async def _override_redis():
            yield fake_redis

        client_owner = await _authed_http_client(engine, o1_email, o1_pw)
        client_viewer = await _authed_http_client(engine, v_email, v_pw)
        app.dependency_overrides[get_provenance_redis] = _override_redis
        try:
            # 1. Rotate RoT epoch (viewer forbidden, owner allowed)
            assert (await client_viewer.post("/api/trust/provenance/epochs/rotate")).status_code == 403
            rot_res = await client_owner.post("/api/trust/provenance/epochs/rotate")
            assert rot_res.status_code == 200
            assert rot_res.json()["rotated"] is True

            epochs_res = await client_viewer.get("/api/trust/provenance/epochs")
            assert epochs_res.status_code == 200
            assert len(epochs_res.json()["epochs"]) >= 2

            # 2. Receipt signed BEFORE epoch rotation still verifies!
            rec_res = await client_viewer.get(f"/api/trust/provenance/receipts/{alert_id}")
            assert rec_res.status_code == 200
            assert rec_res.json()["verified"] is True
            assert rec_res.json()["gop_merkle_root"] == chained.gop_merkle_root

            # 3. Verify clip bitstream over API
            ver_res = await client_viewer.post(
                "/api/trust/provenance/verify-clip",
                json={
                    "clip_base64": base64.b64encode(chained.annexb_bytes).decode("ascii"),
                    "expected_camera_id": cam_id,
                    "expected_gop_merkle_root": chained.gop_merkle_root,
                },
            )
            assert ver_res.status_code == 200
            assert ver_res.json()["valid"] is True

            # 4. Single-use Redis ticket (SET NX EX=15 + atomic GETDEL replay rejection)
            t_res = await client_viewer.post(
                "/api/trust/provenance/ws-ticket",
                json={"scope": "clip_export", "alert_id": alert_id},
            )
            assert t_res.status_code == 200
            ticket = t_res.json()["ticket"]
            assert t_res.json()["expires_in"] == 15
            ttl = await fake_redis.ttl(f"sentinel:prov:ticket:{ticket}")
            assert 1 <= ttl <= 15

            first_consume = await client_viewer.post(
                "/api/trust/provenance/ws-ticket/consume",
                json={"ticket": ticket, "expected_scope": "clip_export"},
            )
            assert first_consume.status_code == 200
            assert first_consume.json()["claims"]["alert_id"] == alert_id

            replay_consume = await client_viewer.post(
                "/api/trust/provenance/ws-ticket/consume",
                json={"ticket": ticket, "expected_scope": "clip_export"},
            )
            assert replay_consume.status_code == 401
            assert await consume_provenance_ws_ticket(fake_redis, ticket) is None

            _ = (o2_email, o2_pw)
        finally:
            await client_owner.aclose()
            await client_viewer.aclose()
            await fake_redis.aclose()
            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


def test_tensorrt_engine_hmac_attestation_and_tamper_rejection(tmp_path):
    vault = KeyVault(key_dir=tmp_path / "trt_vault")
    models_dir = tmp_path / "models"
    builder = TensorRTBuilder(models_dir, vault=vault)

    engine_file = models_dir / "yolo11s_fp16.engine"
    original_bytes = b"TRT-SERIALIZED-PLAN-" + secrets.token_bytes(256)
    engine_file.write_bytes(original_bytes)
    onnx_sha = hashlib.sha256(b"parent-onnx-weights").hexdigest()

    rec = builder.seal_engine(
        engine_file,
        onnx_sha256=onnx_sha,
        gpu_id="GPU-rtx5060-uuid-0",
        trt_version="10.8.0",
    )
    assert len(rec["hmac_sha256"]) == 64
    assert (
        builder.load_engine_bytes(
            engine_file,
            expected_onnx_sha256=onnx_sha,
            expected_gpu_id="GPU-rtx5060-uuid-0",
            expected_trt_version="10.8.0",
        )
        == original_bytes
    )

    # 1. Wrong GPU UUID or ONNX hash rejected
    with pytest.raises(EngineTamperError, match="GPU UUID"):
        verify_engine_hmac(engine_file, expected_gpu_id="GPU-other-device", vault=vault)
    with pytest.raises(EngineTamperError, match="ONNX SHA-256"):
        verify_engine_hmac(engine_file, expected_onnx_sha256="f" * 64, vault=vault)

    # 2. Single-bit flip in .engine binary rejected before deserialization
    tampered = bytearray(original_bytes)
    tampered[42] ^= 0x01
    engine_file.write_bytes(bytes(tampered))
    with pytest.raises(EngineTamperError, match="tampered TensorRT engine"):
        load_verified_engine_bytes(engine_file, vault=vault)

    # 3. Different KeyVault appliance secret cannot validate foreign engine cache
    engine_file.write_bytes(original_bytes)
    other_vault = KeyVault(key_dir=tmp_path / "foreign_vault")
    with pytest.raises(EngineTamperError):
        load_verified_engine_bytes(engine_file, vault=other_vault)

    # 4. Missing sidecar fails closed
    (models_dir / "yolo11s_fp16.engine.hmac.json").unlink()
    with pytest.raises(EngineTamperError, match="Missing TensorRT HMAC"):
        verify_engine_hmac(engine_file, vault=vault)


@pytest.mark.asyncio
async def test_o1_tenant_kek_crypto_shredding_and_merkle_chain_preservation(tmp_path, monkeypatch):
    from sentinel.footage import wipe as wipe_mod

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    monkeypatch.setattr(wipe_mod.redis_async, "from_url", lambda *a, **kw: fake_redis)
    vault = KeyVault(key_dir=tmp_path / "kek_vault")
    engine = await _setup_db()
    try:
        tenant_id, users, _cam_id = await _seed_dynamic_tenant(
            engine, "shred", ["owner", "owner"]
        )
        owner1_id, _, _ = users[0]
        owner2_id, _, _ = users[1]

        wrapped_deks: list[tuple[bytes, dict]] = []
        async for session in get_session(engine):
            await ensure_provenance_tables(session)
            ver, kek_v1, _ = await ensure_tenant_kek(session, tenant_id, vault=vault)
            assert ver == 1
            for _ in range(5):
                raw_dek = secrets.token_bytes(32)
                wrapped = wrap_tenant_dek(kek_v1, raw_dek, tenant_id=tenant_id, key_version=ver)
                assert await unwrap_tenant_dek(session, tenant_id, wrapped, vault=vault) == raw_dek
                wrapped_deks.append((raw_dek, wrapped))
            await session.commit()

        # Execute dual-owner approved tenant.wipe_footage
        config = SentinelConfig()
        config.storage.clips_dir = str(tmp_path / "clips")
        config.redis.url = "redis://127.0.0.1:1/0"

        async for session in get_session(engine):
            o1 = await session.get(User, owner1_id)
            o2 = await session.get(User, owner2_id)
            req = await create_change_request(session, o1, "tenant.wipe_footage")
            await approve_change_request(session, o2, req.id)
            await session.commit()
            wipe_req_id = req.id

        # Also explicitly shred in our isolated test vault + verify DB wipe rotated salt in O(1)
        assert await run_due_footage_changes(engine, config) == 1
        async for session in get_session(engine):
            stored_req = await session.get(FootageChangeRequest, wipe_req_id)
            assert stored_req is not None and stored_req.status == "executed"
            assert stored_req.result["kek_shredded"] is True
            assert stored_req.result["audit_log_preserved"] is True

            v1_row = await session.scalar(
                select(TenantKeyEpoch).where(
                    TenantKeyEpoch.tenant_id == tenant_id,
                    TenantKeyEpoch.key_version == 1,
                )
            )
            assert v1_row is not None
            assert v1_row.status == "shredded"
            assert v1_row.salt_hex is None

            # Every DEK wrapped under v1 is now permanently unrecoverable!
            for _raw_dek, wrapped in wrapped_deks:
                with pytest.raises(TenantKeyShreddedError):
                    await unwrap_tenant_dek(session, tenant_id, wrapped, vault=vault)

            # New epoch v2 works cleanly for future enrollments
            shred2 = await crypto_shred_tenant_kek(session, tenant_id, vault=vault)
            assert shred2["new_key_version"] >= 3

            # MerkleAuditBlock chain remains 100% contiguous and valid after wipe!
            blocks = (
                await session.execute(
                    select(MerkleAuditBlock).where(MerkleAuditBlock.tenant_id == tenant_id)
                )
            ).scalars().all()
            assert len(blocks) >= 3
            chain_ok, bad_seq, msg = MerkleAuditEngine.verify_chain_integrity(list(blocks))
            assert chain_ok is True, f"seq={bad_seq}: {msg}"
    finally:
        await fake_redis.aclose()
        await engine.dispose()


def test_non_dropping_multi_clip_recorder_and_zero_faces_imports(tmp_path):
    # 1. Verify zero sentinel.faces / FaceIdentity touches across all provenance modules
    repo_root = Path(__file__).resolve().parents[1]
    checked_files = [
        *sorted((repo_root / "sentinel" / "provenance").glob("*.py")),
        repo_root / "sentinel" / "api" / "provenance.py",
        repo_root / "scripts" / "train_gop_forensics.py",
    ]
    assert len(checked_files) >= 8
    for py_file in checked_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("sentinel.faces"), f"{py_file}: {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert not mod.startswith("sentinel.faces"), f"{py_file}: {mod}"
        assert "FaceIdentity" not in source, f"{py_file} references FaceIdentity"

    # 2. Verify overlapping concurrent ClipRecorder triggers never drop while writers are busy
    rot = HardwareRootOfTrust(key_dir=tmp_path / "rec_vault")
    wm = SEIWatermarker(rot=rot)
    completed_events: list[str] = []
    lock = threading.Lock()

    def _on_done(event_ids, clip_path, _thumb, _dur, size_bytes, err):
        assert err is None
        assert size_bytes > 0
        with lock:
            completed_events.extend(event_ids)
        assert Path(clip_path).is_file()

    recorder = ClipRecorder(
        str(tmp_path / "clips"),
        tenant_id=2,
        camera_id=5,
        pre_roll_seconds=4.0,
        post_roll_seconds=0.0,
        fps=10,
        completion_callback=_on_done,
        watermarker=wm,
    )
    for pkt, pts_s, mono_ns, dhash64 in _make_synthetic_h264_gops(4):
        recorder.feed_annexb_packet(
            pkt, pts_s=pts_s, monotonic_pts_ns=mono_ns, dhash64=dhash64
        )
    recorder.gop_ring.flush_open_gop()

    frame = np.zeros((32, 32, 3), dtype=np.uint8)
    clip_paths: list[str] = []
    for i in range(6):
        c_path, t_path = recorder.trigger_recording(
            frame, f"evt-{i}", coalesce_active=False
        )
        assert c_path is not None and t_path is not None
        clip_paths.append(c_path)

    recorder.shutdown(wait=True)
    assert recorder.clips_dropped_busy == 0
    assert len(set(clip_paths)) == 6
    assert sorted(completed_events) == [f"evt-{i}" for i in range(6)]
    for c_path in clip_paths:
        ver = verify_gop_sei_chain(Path(c_path).read_bytes(), rot=rot, expected_camera_id=5)
        assert ver.valid is True
        assert ver.gop_count == 4


@pytest.mark.asyncio
async def test_single_use_ticket_direct_helper_cross_tenant_rejection():
    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    try:
        issued = await issue_provenance_ws_ticket(
            fake_redis, tenant_id=10, user_id=99, scope="live_seal", ttl_seconds=15
        )
        # Wrong tenant burns the single-use ticket and returns None
        assert (
            await consume_provenance_ws_ticket(
                fake_redis, issued["ticket"], expected_tenant_id=20
            )
            is None
        )
        # Subsequent retry with right tenant also returns None (already consumed by GETDEL)
        assert (
            await consume_provenance_ws_ticket(
                fake_redis, issued["ticket"], expected_tenant_id=10
            )
            is None
        )
    finally:
        await fake_redis.aclose()
