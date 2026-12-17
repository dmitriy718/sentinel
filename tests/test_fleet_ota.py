"""Sentinel 4.0 Task 19 tests (F4.17): TUF-style signed OTA, anti-rollback & canary rollback."""

from __future__ import annotations

import pytest

from sentinel.fleet.ota import (
    OTAVerificationError,
    build_signed_ota_manifest,
    evaluate_canary_rollout,
    verify_ota_manifest,
)
from sentinel.security.hardware_rot import HardwareRootOfTrust


def test_ota_manifest_signature_and_monotonic_anti_rollback(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    bundle = build_signed_ota_manifest(
        bundle_id="ota-4.0.0-rc1",
        ota_sequence=5,
        target_version="4.0.0",
        artifact_sha256="ab" * 32,
        rot=rot,
    )
    # Valid against lower sequence 4
    verify_ota_manifest(bundle["manifest"], bundle["signature_b64"], current_sequence=4, public_key_pem=rot.public_key_pem)

    # Anti-rollback blocks replay or downgrade sequence <= 5
    with pytest.raises(OTAVerificationError, match="rollback"):
        verify_ota_manifest(bundle["manifest"], bundle["signature_b64"], current_sequence=5, public_key_pem=rot.public_key_pem)

    # Tampering artifact hash fails closed
    tampered = dict(bundle["manifest"])
    tampered["artifact_sha256"] = "cd" * 32
    with pytest.raises(OTAVerificationError, match="signature"):
        verify_ota_manifest(tampered, bundle["signature_b64"], current_sequence=4, public_key_pem=rot.public_key_pem)

    # Canary health gate promotes clean cohort and rolls back failing cohort
    assert evaluate_canary_rollout(healthy_nodes=10, total_nodes=10, crash_rate=0.0) == "rolled_out"
    assert evaluate_canary_rollout(healthy_nodes=8, total_nodes=10, crash_rate=0.20) == "rolled_back"


@pytest.mark.asyncio
async def test_fleet_ota_api_owner_only_and_rollback(authed_client, viewer_client):
    viewer, _ = viewer_client
    from sentinel.security.hardware_rot import global_hardware_rot

    bundle = build_signed_ota_manifest(
        bundle_id="ota-bundle-400",
        ota_sequence=2,
        target_version="4.0.0",
        artifact_sha256="ef" * 32,
        rot=global_hardware_rot,
    )

    denied = await viewer.post("/api/fleet/ota/bundles", json=bundle)
    assert denied.status_code == 403

    created = await authed_client.post("/api/fleet/ota/bundles", json=bundle)
    assert created.status_code == 201
    assert created.json()["status"] == "canary_active"

    # Anti-rollback blocks same sequence=2
    dup = build_signed_ota_manifest(
        bundle_id="ota-bundle-replay",
        ota_sequence=2,
        target_version="4.0.0",
        artifact_sha256="ef" * 32,
        rot=global_hardware_rot,
    )
    bad_seq = await authed_client.post("/api/fleet/ota/bundles", json=dup)
    assert bad_seq.status_code == 409

    # Failing canary report automatically triggers rollback
    rb = await authed_client.post(
        "/api/fleet/ota/bundles/ota-bundle-400/canary-report",
        json={"healthy_nodes": 4, "total_nodes": 5, "crash_rate": 0.2},
    )
    assert rb.status_code == 200
    assert rb.json()["status"] == "rolled_back"
