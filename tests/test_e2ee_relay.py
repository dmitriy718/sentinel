"""Sentinel 4.0 Task 18 tests (F4.16): Zero-knowledge E2EE relay, AES-GCM & GF(256) Shamir."""

from __future__ import annotations

import os

import pytest

from sentinel.security.e2ee_relay import (
    decrypt_e2ee_payload,
    encrypt_e2ee_payload,
    shamir_recover,
    shamir_split,
    validate_zero_custody_envelope,
)


def test_shamir_gf256_threshold_recovery_and_aes_gcm_aad():
    dek = os.urandom(32)
    shares = shamir_split(dek, threshold=2, num_shares=3)
    assert len(shares) == 3

    # Any 2 shares recover exact DEK
    assert shamir_recover([shares[0], shares[1]]) == dek
    assert shamir_recover([shares[0], shares[2]]) == dek
    assert shamir_recover([shares[1], shares[2]]) == dek

    # Insufficient shares fail cleanly
    with pytest.raises(ValueError, match="threshold"):
        shamir_recover([shares[0]])

    # AES-256-GCM envelope with camera+seq AAD binding
    env = encrypt_e2ee_payload(b"secret-camera-chunk", dek, camera_id=4, seq=99)
    assert b"secret-camera-chunk" not in env["ciphertext"]
    assert decrypt_e2ee_payload(env, dek, camera_id=4, seq=99) == b"secret-camera-chunk"

    # Moving ciphertext to wrong camera or wrong seq fails AEAD tag check
    with pytest.raises(Exception):
        decrypt_e2ee_payload(env, dek, camera_id=5, seq=99)
    with pytest.raises(Exception):
        decrypt_e2ee_payload(env, dek, camera_id=4, seq=100)

    # Zero-custody validator blocks plaintext secrets from touching server DB
    with pytest.raises(ValueError, match="plaintext"):
        validate_zero_custody_envelope({"private_key": "abc", "ciphertext_b64": "xyz"})


@pytest.mark.asyncio
async def test_e2ee_envelope_api_enforces_zero_custody(authed_client):
    bad = await authed_client.post(
        "/api/e2ee/envelopes",
        json={
            "key_kind": "shamir_share",
            "public_key_b64": "AAAA",
            "wrapped_envelope": {"raw_dek": "forbidden", "ciphertext_b64": "xyz"},
        },
    )
    assert bad.status_code == 422

    ok = await authed_client.post(
        "/api/e2ee/envelopes",
        json={
            "key_kind": "shamir_share",
            "public_key_b64": "cHVibGljLWtleQ==",
            "wrapped_envelope": {"share_index": 1, "nonce_b64": "AAAA", "ciphertext_b64": "BBBB"},
        },
    )
    assert ok.status_code == 201
    listed = await authed_client.get("/api/e2ee/envelopes")
    assert listed.status_code == 200 and len(listed.json()["envelopes"]) == 1
