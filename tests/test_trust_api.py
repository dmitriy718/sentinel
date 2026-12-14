"""API integration tests for Hardware Root of Trust and Evidence Verification endpoints."""

import base64
import pytest


@pytest.mark.asyncio
async def test_trust_api_endpoints(authed_client):
    # 1. Get status
    status_res = await authed_client.get("/api/trust/status")
    assert status_res.status_code == 200
    data = status_res.json()
    assert data["key_algorithm"] == "Ed25519"
    assert "fingerprint_sha256" in data

    # 2. Get public key
    pk_res = await authed_client.get("/api/trust/public-key")
    assert pk_res.status_code == 200
    assert "-----BEGIN PUBLIC KEY-----" in pk_res.text

    # 3. Sign evidence
    raw_payload = b"Secure snapshot frame at timestamp 2026-08-17T20:00:00Z"
    payload_b64 = base64.b64encode(raw_payload).decode("ascii")

    # Users cannot get arbitrary bytes signed (that would forge evidence).
    sign_res = await authed_client.post(
        "/api/trust/sign",
        json={"evidence_type": "alert_snapshot", "payload_base64": payload_b64},
    )
    assert sign_res.status_code in (404, 405)
    from sentinel.security.hardware_rot import global_evidence_signer

    manifest = global_evidence_signer.create_evidence_manifest(
        tenant_id=1,
        evidence_type="alert_snapshot",
        payload_bytes=raw_payload,
        metadata={"camera_name": "Lobby Main", "alert_id": 501},
    )
    assert manifest["version"] == "1.0"
    assert manifest["evidence"]["evidence_type"] == "alert_snapshot"

    # 4. Verify valid evidence manifest
    verify_res = await authed_client.post(
        "/api/trust/verify",
        json={
            "manifest": manifest,
            "payload_base64": payload_b64,
        },
    )
    assert verify_res.status_code == 200
    verify_data = verify_res.json()
    assert verify_data["valid"] is True
    assert verify_data["evidence_id"] == manifest["evidence"]["evidence_id"]

    # 5. Verify fails with tampered payload
    tampered_b64 = base64.b64encode(b"Tampered bytes content").decode("ascii")
    tampered_res = await authed_client.post(
        "/api/trust/verify",
        json={
            "manifest": manifest,
            "payload_base64": tampered_b64,
        },
    )
    assert tampered_res.status_code == 200
    assert tampered_res.json()["valid"] is False
