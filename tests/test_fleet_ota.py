"""Sentinel 4.5 Rank 35 / F4.17 tests: signed OTA pipeline, streaming artifact verification, staged activation, rollback & Migration 030."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import pytest
from sqlalchemy import delete, select, text

from sentinel.fleet.ota import (
    OTAStateMachine,
    OTAStateTransitionError,
    OTAVerificationError,
    build_signed_ota_manifest,
    evaluate_canary_rollout,
    evaluate_health_gate,
    resolve_ota_release_public_key_pem,
    verify_ota_artifact,
    verify_ota_manifest,
)
from sentinel.migrations.runner import MIGRATION_VERSIONS, run_migrations
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_engine, get_session
from sentinel.models.fleet import FleetOTABundle, OTAAntiRollbackState
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db


def _generate_release_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        encoding=Encoding.PEM,
        format=PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv, pub_pem


async def _drive_bundle_to_active(
    client,
    *,
    bundle_id: str,
    ota_sequence: int,
    target_version: str,
    payload: bytes,
    rot: HardwareRootOfTrust = global_hardware_rot,
) -> dict:
    artifact_sha = hashlib.sha256(payload).hexdigest()
    bundle = build_signed_ota_manifest(
        bundle_id=bundle_id,
        ota_sequence=ota_sequence,
        target_version=target_version,
        artifact_sha256=artifact_sha,
        rot=rot,
    )
    created = await client.post("/api/fleet/ota/bundles", json=bundle)
    assert created.status_code == 201, created.text
    assert created.json()["status"] == "manifest_staged"

    up = await client.post(
        f"/api/fleet/ota/bundles/{bundle_id}/artifact",
        files={"file": (f"{bundle_id}.bin", payload, "application/octet-stream")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["status"] == "artifact_verified"

    staged = await client.post(f"/api/fleet/ota/bundles/{bundle_id}/stage")
    assert staged.status_code == 200, staged.text
    assert staged.json()["status"] == "installed_staged"

    activated = await client.post(
        f"/api/fleet/ota/bundles/{bundle_id}/activate",
        json={"health_ok": True, "error_rate_pct": 0.1, "crash_count": 0},
    )
    assert activated.status_code == 200, activated.text
    assert activated.json()["status"] == "canary_active"
    return activated.json()


def test_ota_manifest_signature_manifest_sha256_and_monotonic_anti_rollback(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    bundle = build_signed_ota_manifest(
        bundle_id="ota-4.5.0-rc1",
        ota_sequence=5,
        target_version="4.5.0",
        artifact_sha256="ab" * 32,
        rot=rot,
    )

    # Valid against lower sequence 4 with matching canonical manifest_sha256
    verified_sha = verify_ota_manifest(
        bundle["manifest"],
        bundle["signature_b64"],
        current_sequence=4,
        manifest_sha256=bundle["manifest_sha256"],
        release_public_key_pem=rot.public_key_pem,
        environment="test",
    )
    assert verified_sha == bundle["manifest_sha256"]

    # Mismatched manifest_sha256 is rejected (F-21 fix)
    with pytest.raises(OTAVerificationError, match="manifest_sha256 mismatch"):
        verify_ota_manifest(
            bundle["manifest"],
            bundle["signature_b64"],
            current_sequence=4,
            manifest_sha256="00" * 32,
            release_public_key_pem=rot.public_key_pem,
            environment="test",
        )

    # Anti-rollback blocks replay or downgrade sequence <= 5
    with pytest.raises(OTAVerificationError, match="rollback"):
        verify_ota_manifest(
            bundle["manifest"],
            bundle["signature_b64"],
            current_sequence=5,
            manifest_sha256=bundle["manifest_sha256"],
            release_public_key_pem=rot.public_key_pem,
            environment="test",
        )

    # Tampering artifact hash fails closed
    tampered = dict(bundle["manifest"])
    tampered["artifact_sha256"] = "cd" * 32
    with pytest.raises(OTAVerificationError, match="signature"):
        verify_ota_manifest(
            tampered,
            bundle["signature_b64"],
            current_sequence=4,
            release_public_key_pem=rot.public_key_pem,
            environment="test",
        )

    # Canary health gate promotes clean cohort and rolls back failing cohort
    assert evaluate_canary_rollout(healthy_nodes=10, total_nodes=10, crash_rate=0.0) == "rolled_out"
    assert evaluate_canary_rollout(healthy_nodes=8, total_nodes=10, crash_rate=0.20) == "rolled_back"


def test_ota_production_refuses_self_signed_local_vault_key_and_requires_release_authority(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_PUBLIC_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", raising=False)

    self_signed = build_signed_ota_manifest(
        bundle_id="ota-prod-selfsigned",
        ota_sequence=1,
        target_version="4.5.0",
        artifact_sha256="aa" * 32,
        rot=global_hardware_rot,
    )

    # Production without configured release-authority pubkey refuses local vault key
    with pytest.raises(OTAVerificationError, match="release-authority public key"):
        verify_ota_manifest(
            self_signed["manifest"],
            self_signed["signature_b64"],
            current_sequence=0,
            manifest_sha256=self_signed["manifest_sha256"],
            environment="production",
        )

    # Production even refuses if local appliance vault key is explicitly passed
    with pytest.raises(OTAVerificationError, match="refuses self-signed local appliance vault key"):
        verify_ota_manifest(
            self_signed["manifest"],
            self_signed["signature_b64"],
            current_sequence=0,
            manifest_sha256=self_signed["manifest_sha256"],
            release_public_key_pem=global_hardware_rot.public_key_pem,
            environment="production",
        )

    # Dedicated external Ed25519 release-authority keypair succeeds in production
    release_priv, release_pub_pem = _generate_release_keypair()
    release_bundle = build_signed_ota_manifest(
        bundle_id="ota-prod-signed",
        ota_sequence=1,
        target_version="4.5.0",
        artifact_sha256="bb" * 32,
        private_key=release_priv,
    )
    pubkey_file = tmp_path / "release-authority.pub.pem"
    pubkey_file.write_text(release_pub_pem, encoding="utf-8")
    monkeypatch.setenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", str(pubkey_file))

    verified = verify_ota_manifest(
        release_bundle["manifest"],
        release_bundle["signature_b64"],
        current_sequence=0,
        manifest_sha256=release_bundle["manifest_sha256"],
        environment="production",
    )
    assert verified == release_bundle["manifest_sha256"]


def test_verify_ota_artifact_streaming_and_security_guards(tmp_path):
    staging_root = tmp_path / "staging"
    staging_root.mkdir()

    # Multi-chunk payload (> 2 x 64 KiB)
    payload = (b"sentinel-ota-firmware-chunk-" * 6000)
    expected_sha = hashlib.sha256(payload).hexdigest()
    artifact = staging_root / "bundle.bin"
    artifact.write_bytes(payload)

    ok, actual, size = verify_ota_artifact(
        artifact, expected_sha, max_bytes=len(payload) + 1024, allowed_root=staging_root
    )
    assert ok is True
    assert actual == expected_sha
    assert size == len(payload)

    # Digest mismatch returns (False, actual, size)
    ok_bad, actual_bad, size_bad = verify_ota_artifact(
        artifact, "00" * 32, allowed_root=staging_root
    )
    assert ok_bad is False
    assert actual_bad == expected_sha
    assert size_bad == len(payload)

    # Size ceiling violation rejected
    with pytest.raises(OTAVerificationError, match="exceeds maximum allowed"):
        verify_ota_artifact(artifact, expected_sha, max_bytes=1024, allowed_root=staging_root)

    # Symlink rejected
    link = staging_root / "link.bin"
    link.symlink_to(artifact)
    with pytest.raises(OTAVerificationError, match="symlink"):
        verify_ota_artifact(link, expected_sha, allowed_root=staging_root)

    # Path traversal rejected
    with pytest.raises(OTAVerificationError, match="traversal"):
        verify_ota_artifact(
            Path(f"{staging_root}/../staging/bundle.bin"), expected_sha, allowed_root=staging_root
        )

    # Empty artifact rejected
    empty = staging_root / "empty.bin"
    empty.write_bytes(b"")
    with pytest.raises(OTAVerificationError, match="empty"):
        verify_ota_artifact(empty, hashlib.sha256(b"").hexdigest(), allowed_root=staging_root)


def test_ota_state_machine_enforces_transitions_and_preconditions():
    # Legal happy path
    OTAStateMachine.assert_valid_transition("manifest_staged", "artifact_verified")
    OTAStateMachine.assert_valid_transition(
        "artifact_verified", "installed_staged", artifact_verified=True
    )
    OTAStateMachine.assert_valid_transition(
        "installed_staged", "canary_active", artifact_verified=True, health_gate_passed=True
    )
    OTAStateMachine.assert_valid_transition(
        "canary_active", "rolled_out", artifact_verified=True, health_gate_passed=True
    )
    OTAStateMachine.assert_valid_transition("canary_active", "rolled_back", artifact_verified=True)

    # Cannot skip directly from manifest_staged to canary_active
    with pytest.raises(OTAStateTransitionError):
        OTAStateMachine.assert_valid_transition(
            "manifest_staged", "canary_active", artifact_verified=True, health_gate_passed=True
        )

    # Cannot stage/activate without artifact_verified
    with pytest.raises(OTAStateTransitionError, match="artifact SHA-256"):
        OTAStateMachine.assert_valid_transition(
            "artifact_verified", "installed_staged", artifact_verified=False
        )
    with pytest.raises(OTAStateTransitionError, match="artifact SHA-256"):
        OTAStateMachine.assert_valid_transition(
            "installed_staged", "canary_active", artifact_verified=False, health_gate_passed=True
        )

    # Cannot activate without passing health gate
    with pytest.raises(OTAStateTransitionError, match="health gate"):
        OTAStateMachine.assert_valid_transition(
            "installed_staged", "canary_active", artifact_verified=True, health_gate_passed=False
        )

    # Health gate helper checks error rate and crash count
    passed, details = evaluate_health_gate(health_ok=True, error_rate_pct=1.2, crash_count=0)
    assert passed is True and details["reasons"] == []
    failed, fail_details = evaluate_health_gate(health_ok=True, error_rate_pct=9.5, crash_count=2)
    assert failed is False
    assert any("crash_count_nonzero" in r for r in fail_details["reasons"])
    assert any("error_rate_pct_exceeded" in r for r in fail_details["reasons"])


@pytest.mark.asyncio
async def test_fleet_ota_api_owner_only_staged_lifecycle_and_guards(
    authed_client, viewer_client, tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_OTA_STAGING_DIR", str(tmp_path / "ota_stage"))
    viewer, _ = viewer_client

    payload = b"sentinel-4.5.0-signed-firmware-image" * 500
    artifact_sha = hashlib.sha256(payload).hexdigest()
    bundle = build_signed_ota_manifest(
        bundle_id="ota-bundle-450",
        ota_sequence=2,
        target_version="4.5.0",
        artifact_sha256=artifact_sha,
        rot=global_hardware_rot,
    )

    # Viewer cannot create bundles or inspect OTA status
    assert (await viewer.post("/api/fleet/ota/bundles", json=bundle)).status_code == 403
    assert (await viewer.get("/api/fleet/ota/status")).status_code == 403

    # Mismatched manifest_sha256 rejected with 422
    bad_digest_req = {**bundle, "manifest_sha256": "ff" * 32}
    bad_digest = await authed_client.post("/api/fleet/ota/bundles", json=bad_digest_req)
    assert bad_digest.status_code == 422

    # Production environment refuses self-signed local vault key (403)
    monkeypatch.setenv("SENTINEL_ENV", "production")
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_PUBLIC_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", raising=False)
    prod_denied = await authed_client.post("/api/fleet/ota/bundles", json=bundle)
    assert prod_denied.status_code == 403
    monkeypatch.setenv("SENTINEL_ENV", "test")

    # Truthful initial status is manifest_staged (never canary_active before artifact verification)
    created = await authed_client.post("/api/fleet/ota/bundles", json=bundle)
    assert created.status_code == 201
    created_data = created.json()
    assert created_data["status"] == "manifest_staged"
    assert created_data["artifact_verified"] is False

    # Anti-rollback blocks duplicate sequence=2
    dup = build_signed_ota_manifest(
        bundle_id="ota-bundle-replay",
        ota_sequence=2,
        target_version="4.5.0",
        artifact_sha256=artifact_sha,
        rot=global_hardware_rot,
    )
    assert (await authed_client.post("/api/fleet/ota/bundles", json=dup)).status_code == 409

    # State machine refuses /stage, /activate, and /canary-report before artifact verification
    assert (await authed_client.post("/api/fleet/ota/bundles/ota-bundle-450/stage")).status_code == 409
    assert (
        await authed_client.post(
            "/api/fleet/ota/bundles/ota-bundle-450/activate", json={"health_ok": True}
        )
    ).status_code == 409
    assert (
        await authed_client.post(
            "/api/fleet/ota/bundles/ota-bundle-450/canary-report",
            json={"healthy_nodes": 5, "total_nodes": 5, "crash_rate": 0.0},
        )
    ).status_code == 409

    # Corrupted artifact upload returns 422, deletes corrupt file, keeps artifact_verified=False
    corrupt_resp = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-450/artifact",
        json={"artifact_b64": base64.b64encode(b"corrupted-bytes").decode("ascii")},
    )
    assert corrupt_resp.status_code == 422
    assert corrupt_resp.json()["detail"]["code"] == "artifact_sha256_mismatch"
    bundle_dir = tmp_path / "ota_stage" / "tenant_1" / "ota-bundle-450"
    assert list(bundle_dir.glob("*")) == []  # corrupt temp file was deleted!

    listed = (await authed_client.get("/api/fleet/ota/bundles")).json()["bundles"]
    assert listed[0]["artifact_verified"] is False
    assert listed[0]["status"] == "manifest_staged"

    # Upload genuine artifact via raw binary stream -> artifact_verified
    ok_upload = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-450/artifact",
        content=payload,
        headers={"content-type": "application/octet-stream"},
    )
    assert ok_upload.status_code == 200
    assert ok_upload.json()["status"] == "artifact_verified"
    assert ok_upload.json()["artifact_verified"] is True
    assert ok_upload.json()["artifact_size_bytes"] == len(payload)

    # Cannot activate before /stage
    assert (
        await authed_client.post(
            "/api/fleet/ota/bundles/ota-bundle-450/activate", json={"health_ok": True}
        )
    ).status_code == 409

    # Stage bundle -> installed_staged
    staged = await authed_client.post("/api/fleet/ota/bundles/ota-bundle-450/stage")
    assert staged.status_code == 200
    assert staged.json()["status"] == "installed_staged"
    assert staged.json()["staged_at"] is not None

    # Failing health gate refuses /activate (422)
    bad_health = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-450/activate",
        json={"health_ok": False, "error_rate_pct": 12.0, "crash_count": 1},
    )
    assert bad_health.status_code == 422
    assert bad_health.json()["detail"]["code"] == "ota_health_gate_failed"

    # Passing health gate transitions to canary_active
    activated = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-450/activate",
        json={"health_ok": True, "error_rate_pct": 0.0, "crash_count": 0},
    )
    assert activated.status_code == 200
    assert activated.json()["status"] == "canary_active"
    assert activated.json()["highest_verified_sequence"] == 2
    assert activated.json()["active_sequence"] == 2

    # Healthy canary promotes to rolled_out
    promoted = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-450/canary-report",
        json={"healthy_nodes": 5, "total_nodes": 5, "crash_rate": 0.0},
    )
    assert promoted.status_code == 200
    assert promoted.json()["status"] == "rolled_out"


@pytest.mark.asyncio
async def test_fleet_ota_canary_rollback_restores_previous_preserves_monotonic_and_logs_merkle(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_OTA_STAGING_DIR", str(tmp_path / "ota_stage"))
    engine = await _setup_db()
    try:
        tenant, _user, _camera = await _seed_base(engine)
        client = await _make_client(engine)
        try:
            b1 = await _drive_bundle_to_active(
                client,
                bundle_id="ota-4.4.0",
                ota_sequence=1,
                target_version="4.4.0",
                payload=b"release-4.4.0-image",
            )
            ok_canary = await client.post(
                "/api/fleet/ota/bundles/ota-4.4.0/canary-report",
                json={"healthy_nodes": 5, "total_nodes": 5, "crash_rate": 0.0},
            )
            assert ok_canary.status_code == 200
            assert ok_canary.json()["status"] == "rolled_out"

            b2 = await _drive_bundle_to_active(
                client,
                bundle_id="ota-4.5.0-bad",
                ota_sequence=2,
                target_version="4.5.0",
                payload=b"release-4.5.0-image",
            )
            assert b2["active_bundle_id"] == b2["id"]
            assert b2["previous_bundle_id"] == b1["id"]

            # Failing canary triggers rollback -> restores b1 active pointer while keeping highest_verified_sequence=2
            rb = await client.post(
                "/api/fleet/ota/bundles/ota-4.5.0-bad/canary-report",
                json={"healthy_nodes": 3, "total_nodes": 5, "crash_rate": 0.25},
            )
            assert rb.status_code == 200
            rb_data = rb.json()
            assert rb_data["status"] == "rolled_back"
            assert rb_data["active_bundle_id"] == b1["id"]
            assert rb_data["active_sequence"] == 1
            assert rb_data["highest_verified_sequence"] == 2

            status_resp = await client.get("/api/fleet/ota/status")
            assert status_resp.status_code == 200
            st = status_resp.json()
            assert st["active_bundle_id"] == b1["id"]
            assert st["active_sequence"] == 1
            assert st["highest_verified_sequence"] == 2

            # Verify Merkle audit chain recorded ota.activated, ota.rolled_out, and ota.rolled_back
            async for session in get_session(engine):
                blocks = (
                    await session.execute(
                        select(MerkleAuditBlock)
                        .where(MerkleAuditBlock.tenant_id == tenant.id)
                        .order_by(MerkleAuditBlock.sequence_number.asc())
                    )
                ).scalars().all()
                actions = [blk.action for blk in blocks]
                assert "ota.activated" in actions
                assert "ota.rolled_out" in actions
                assert "ota.rolled_back" in actions
                rb_block = next(blk for blk in blocks if blk.action == "ota.rolled_back")
                assert rb_block.payload_json["bundle_id"] == "ota-4.5.0-bad"
                assert rb_block.payload_json["restored_bundle_id"] == b1["id"]
                assert rb_block.payload_json["highest_verified_sequence"] == 2

            # Explicit operator rollback also works on rolled_out/active bundles
            b3 = await _drive_bundle_to_active(
                client,
                bundle_id="ota-4.5.1-manual-rb",
                ota_sequence=3,
                target_version="4.5.1",
                payload=b"release-4.5.1-image",
            )
            manual_rb = await client.post(
                "/api/fleet/ota/bundles/ota-4.5.1-manual-rb/rollback",
                json={"reason": "operator_detected_regression"},
            )
            assert manual_rb.status_code == 200
            assert manual_rb.json()["status"] == "rolled_back"
            assert manual_rb.json()["active_bundle_id"] == b1["id"]
            assert manual_rb.json()["highest_verified_sequence"] == 3
            assert b3["id"] != manual_rb.json()["active_bundle_id"]
        finally:
            await client.aclose()
            from sentinel.main import app

            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_fleet_ota_anti_rollback_persists_after_deleting_bundle_rows(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SENTINEL_OTA_STAGING_DIR", str(tmp_path / "ota_stage"))
    engine = await _setup_db()
    try:
        tenant, _user, _camera = await _seed_base(engine)
        client = await _make_client(engine)
        try:
            await _drive_bundle_to_active(
                client,
                bundle_id="ota-seq-5",
                ota_sequence=5,
                target_version="4.5.0",
                payload=b"firmware-seq-5",
            )

            # Prune ALL FleetOTABundle rows directly in DB
            async for session in get_session(engine):
                await session.execute(
                    delete(FleetOTABundle).where(FleetOTABundle.tenant_id == tenant.id)
                )
                await session.commit()
                arb = (
                    await session.execute(
                        select(OTAAntiRollbackState).where(
                            OTAAntiRollbackState.tenant_id == tenant.id
                        )
                    )
                ).scalar_one()
                assert arb.highest_verified_sequence == 5

            # Durable OTAAntiRollbackState still holds highest_verified_sequence == 5
            st = (await client.get("/api/fleet/ota/status")).json()
            assert st["highest_verified_sequence"] == 5

            # Replay (seq=5) and downgrade (seq=4) MUST still be blocked with 409
            for bad_seq in (4, 5):
                downgrade = build_signed_ota_manifest(
                    bundle_id=f"ota-downgrade-{bad_seq}",
                    ota_sequence=bad_seq,
                    target_version="4.4.9",
                    artifact_sha256="cc" * 32,
                    rot=global_hardware_rot,
                )
                resp = await client.post("/api/fleet/ota/bundles", json=downgrade)
                assert resp.status_code == 409, f"Expected 409 for seq={bad_seq}, got {resp.status_code}"

            # Strictly higher sequence=6 is accepted
            next_bundle = build_signed_ota_manifest(
                bundle_id="ota-seq-6",
                ota_sequence=6,
                target_version="4.5.1",
                artifact_sha256="dd" * 32,
                rot=global_hardware_rot,
            )
            ok = await client.post("/api/fleet/ota/bundles", json=next_bundle)
            assert ok.status_code == 201
            assert ok.json()["status"] == "manifest_staged"
        finally:
            await client.aclose()
            from sentinel.main import app

            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_fleet_ota_cross_tenant_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("SENTINEL_OTA_STAGING_DIR", str(tmp_path / "ota_stage"))
    engine = await _setup_db()
    try:
        _tenant_a, _user_a, _cam_a = await _seed_base(engine)
        async for session in get_session(engine):
            tenant_b = Tenant(name="Tenant B", slug="tenant-b")
            session.add(tenant_b)
            await session.flush()
            user_b = User(
                tenant_id=tenant_b.id,
                email="owner-b@test.com",
                password_hash=hash_password("password123"),
                role="owner",
            )
            session.add(user_b)
            await session.commit()

        client_a = await _make_client(engine, email="test@test.com")
        client_b = await _make_client(engine, email="owner-b@test.com")
        try:
            payload = b"tenant-a-firmware"
            bundle = build_signed_ota_manifest(
                bundle_id="ota-tenant-a-only",
                ota_sequence=1,
                target_version="4.5.0",
                artifact_sha256=hashlib.sha256(payload).hexdigest(),
                rot=global_hardware_rot,
            )
            assert (await client_a.post("/api/fleet/ota/bundles", json=bundle)).status_code == 201

            # Tenant B receives 404 on every bundle-targeted operation
            assert (
                await client_b.post(
                    "/api/fleet/ota/bundles/ota-tenant-a-only/artifact",
                    content=payload,
                    headers={"content-type": "application/octet-stream"},
                )
            ).status_code == 404
            assert (
                await client_b.post("/api/fleet/ota/bundles/ota-tenant-a-only/stage")
            ).status_code == 404
            assert (
                await client_b.post(
                    "/api/fleet/ota/bundles/ota-tenant-a-only/activate",
                    json={"health_ok": True},
                )
            ).status_code == 404
            assert (
                await client_b.post(
                    "/api/fleet/ota/bundles/ota-tenant-a-only/canary-report",
                    json={"healthy_nodes": 1, "total_nodes": 1, "crash_rate": 0.0},
                )
            ).status_code == 404
            assert (
                await client_b.post("/api/fleet/ota/bundles/ota-tenant-a-only/rollback")
            ).status_code == 404

            assert (await client_b.get("/api/fleet/ota/bundles")).json()["bundles"] == []
            assert (await client_b.get("/api/fleet/ota/status")).json()["highest_verified_sequence"] == 0
        finally:
            await client_a.aclose()
            await client_b.aclose()
            from sentinel.main import app

            app.dependency_overrides.clear()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_migration_030_ota_anti_rollback_and_staging_idempotent(tmp_path):
    db_path = tmp_path / "pre_030.db"
    engine = get_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                "CREATE TABLE schema_migrations (version VARCHAR(20) PRIMARY KEY, applied_at VARCHAR(40) NOT NULL)"
            )
            await conn.exec_driver_sql(
                "CREATE TABLE tenants (id INTEGER PRIMARY KEY, name VARCHAR(255), slug VARCHAR(63) NOT NULL)"
            )
            await conn.exec_driver_sql(
                """
                CREATE TABLE fleet_ota_bundles (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id INTEGER NOT NULL,
                    bundle_id VARCHAR(64) NOT NULL UNIQUE,
                    ota_sequence INTEGER NOT NULL,
                    target_version VARCHAR(32) NOT NULL,
                    manifest_sha256 VARCHAR(64) NOT NULL,
                    signature_b64 TEXT NOT NULL,
                    status VARCHAR(24) NOT NULL DEFAULT 'pending_quorum',
                    change_request_id INTEGER,
                    created_at DATETIME NOT NULL
                )
                """
            )
            await conn.execute(
                text("INSERT INTO schema_migrations(version, applied_at) VALUES (:v, '2026-12-19T00:00:00Z')"),
                [{"v": v} for v in MIGRATION_VERSIONS if v != "030"],
            )
            await conn.exec_driver_sql(
                "INSERT INTO tenants(id, name, slug) VALUES (1, 'T1', 't1'), (2, 'T2', 't2')"
            )
            await conn.exec_driver_sql(
                """
                INSERT INTO fleet_ota_bundles
                    (id, tenant_id, bundle_id, ota_sequence, target_version, manifest_sha256, signature_b64, status, created_at)
                VALUES
                    (10, 1, 't1-v1', 1, '4.3.0', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', 'sig1', 'rolled_out', '2026-12-01T00:00:00Z'),
                    (11, 1, 't1-v3', 3, '4.4.0', 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb', 'sig3', 'canary_active', '2026-12-10T00:00:00Z'),
                    (12, 2, 't2-v4', 4, '4.4.0', 'cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc', 'sig4', 'rolled_back', '2026-12-12T00:00:00Z')
                """
            )

        assert "030" in MIGRATION_VERSIONS
        applied = await run_migrations(engine)
        assert applied == ["030"]
        # Re-running migrations is strictly idempotent
        assert await run_migrations(engine) == []

        async with engine.connect() as conn:
            cols = {
                row[1]
                for row in (await conn.exec_driver_sql("PRAGMA table_info(fleet_ota_bundles)")).fetchall()
            }
            assert {
                "artifact_sha256",
                "artifact_path",
                "artifact_size_bytes",
                "artifact_verified",
                "staged_at",
                "activated_at",
                "rolled_back_at",
                "health_gate_json",
            } <= cols

            rows = (
                await conn.exec_driver_sql(
                    "SELECT tenant_id, highest_verified_sequence, active_sequence, active_bundle_id, previous_bundle_id "
                    "FROM ota_anti_rollback_state ORDER BY tenant_id"
                )
            ).fetchall()
            assert rows == [
                (1, 3, 3, 11, 10),
                (2, 4, 0, None, None),
            ]
    finally:
        await engine.dispose()


def test_ota_public_key_file_env_var_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """SENTINEL_OTA_PUBLIC_KEY_FILE resolves and verifies identically to SENTINEL_OTA_RELEASE_PUBKEY_PATH."""
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_PUBLIC_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", raising=False)

    release_priv, release_pub_pem = _generate_release_keypair()
    other_priv, other_pub_pem = _generate_release_keypair()
    del other_priv

    pubkey_file = tmp_path / "ota_release.pub.pem"
    pubkey_file.write_text(release_pub_pem, encoding="utf-8")

    bundle = build_signed_ota_manifest(
        bundle_id="ota-parity-451",
        ota_sequence=10,
        target_version="4.5.1",
        artifact_sha256="ef" * 32,
        private_key=release_priv,
    )

    # 1. Resolve via SENTINEL_OTA_RELEASE_PUBKEY_PATH
    monkeypatch.setenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", str(pubkey_file))
    pem_via_path = resolve_ota_release_public_key_pem(environment="production")
    sha_via_path = verify_ota_manifest(
        bundle["manifest"],
        bundle["signature_b64"],
        current_sequence=9,
        manifest_sha256=bundle["manifest_sha256"],
        environment="production",
    )

    # 2. Resolve identically via SENTINEL_OTA_PUBLIC_KEY_FILE
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.setenv("SENTINEL_OTA_PUBLIC_KEY_FILE", str(pubkey_file))
    pem_via_file = resolve_ota_release_public_key_pem(environment="production")
    sha_via_file = verify_ota_manifest(
        bundle["manifest"],
        bundle["signature_b64"],
        current_sequence=9,
        manifest_sha256=bundle["manifest_sha256"],
        environment="production",
    )

    assert pem_via_file == pem_via_path
    assert sha_via_file == sha_via_path == bundle["manifest_sha256"]

    # 3. Conflicting SENTINEL_OTA_RELEASE_PUBKEY_PATH and SENTINEL_OTA_PUBLIC_KEY_FILE fails closed.
    other_file = tmp_path / "other_ota.pub.pem"
    other_file.write_text(other_pub_pem, encoding="utf-8")
    monkeypatch.setenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", str(other_file))
    with pytest.raises(OTAVerificationError, match="Conflicting"):
        resolve_ota_release_public_key_pem(environment="production")

    # 4. Unreadable SENTINEL_OTA_PUBLIC_KEY_FILE fails closed.
    monkeypatch.delenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH", raising=False)
    monkeypatch.setenv("SENTINEL_OTA_PUBLIC_KEY_FILE", str(tmp_path / "missing.pem"))
    with pytest.raises(OTAVerificationError, match="unreadable"):
        resolve_ota_release_public_key_pem(environment="production")
