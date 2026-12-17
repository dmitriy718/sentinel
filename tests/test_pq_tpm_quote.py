"""Sentinel 4.0 Task 16 tests (F4.14): Hybrid Ed25519 + ML-DSA-65 composition & TPM2_Quote."""

from __future__ import annotations

import os
import pytest

from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.security.pq_tpm_quote import (
    HybridPQSigner,
    TPM2QuoteAttestor,
)


def test_hybrid_pq_signer_composition_requires_both_signatures(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    signer = HybridPQSigner(rot=rot)
    msg = b"epoch-merkle-root-digest-1234"
    bundle = signer.sign_hybrid(msg)
    assert "ed25519_sig_b64" in bundle
    assert "pq_scheme" in bundle and "pq_sig_b64" in bundle
    assert signer.verify_hybrid(msg, bundle) is True

    # Mutating message breaks verification
    assert signer.verify_hybrid(msg + b"!", bundle) is False

    # Downgrade / stripping classical OR PQ signature fails closed when PQ key is active
    if bundle["pq_active"]:
        stripped = dict(bundle)
        stripped["pq_sig_b64"] = "AAAA"
        assert signer.verify_hybrid(msg, stripped) is False
        stripped_ed = dict(bundle)
        stripped_ed["ed25519_sig_b64"] = "AAAA"
        assert signer.verify_hybrid(msg, stripped_ed) is False


def test_tpm2_quote_replay_protection_and_honest_hw_reporting():
    nonce_hex = os.urandom(16).hex()
    attestor = TPM2QuoteAttestor(
        tpm_present_override=False,
        pcrs_reader=lambda: {0: "aa" * 32, 2: "bb" * 32, 4: "cc" * 32, 7: "dd" * 32},
    )
    q = attestor.generate_quote(nonce_hex=nonce_hex)
    assert q["hardware_backed"] is False
    assert q["status"] == "software_unattested_fallback"
    assert attestor.verify_quote(q, expected_nonce_hex=nonce_hex) is True

    # Replay / wrong nonce fails closed
    assert attestor.verify_quote(q, expected_nonce_hex=os.urandom(16).hex()) is False

    # Mocked real hardware TPM2 quote mode
    hw_attestor = TPM2QuoteAttestor(
        tpm_present_override=True,
        tpm_cli_runner=lambda nonce_b: (b"quote_blob_" + nonce_b, b"sig_blob"),
        pcrs_reader=lambda: {0: "11" * 32, 2: "22" * 32, 4: "33" * 32, 7: "44" * 32},
    )
    qh = hw_attestor.generate_quote(nonce_hex=nonce_hex)
    assert qh["hardware_backed"] is True
    assert qh["status"] == "tpm2_hardware_quoted"
    assert set(qh["pcrs"].keys()) == {"0", "2", "4", "7"}
    assert hw_attestor.verify_quote(qh, expected_nonce_hex=nonce_hex) is True


@pytest.mark.asyncio
async def test_trust_tpm_quote_and_pq_status_endpoints(authed_client):
    pq_res = await authed_client.get("/api/trust/pq-status")
    assert pq_res.status_code == 200
    assert "pq_scheme" in pq_res.json()

    nonce = os.urandom(16).hex()
    q_res = await authed_client.post("/api/trust/tpm-quote", json={"nonce_hex": nonce})
    assert q_res.status_code == 200
    body = q_res.json()
    assert body["nonce_hex"] == nonce
    assert body["verified_nonce"] is True
