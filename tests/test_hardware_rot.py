"""Unit tests for Hardware Root of Trust and Evidence Signer."""

import json
from sentinel.security.hardware_rot import (
    EvidenceSigner,
    HardwareRootOfTrust,
)


def test_hardware_rot_key_generation(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path)
    status = rot.get_status()
    assert status["key_algorithm"] == "Ed25519"
    assert len(status["fingerprint_sha256"]) == 64
    assert "-----BEGIN PUBLIC KEY-----" in rot.public_key_pem

    # Re-instantiate from existing directory; should load same key
    rot2 = HardwareRootOfTrust(key_dir=tmp_path)
    assert rot2.public_key_fingerprint == rot.public_key_fingerprint


def test_hardware_rot_signing_and_verification(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path)
    payload = b"Sentinel incident footage frame checksum payload 12345"

    sig = rot.sign_bytes(payload)
    assert len(sig) == 64

    # Valid verification
    assert rot.verify_bytes(payload, sig) is True

    # Tampered payload fails
    assert rot.verify_bytes(payload + b"_corrupted", sig) is False

    # External key verification fails
    rot_other = HardwareRootOfTrust(key_dir=tmp_path / "other")
    assert rot_other.verify_bytes(payload, sig) is False


def test_evidence_signer_manifest_lifecycle(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path)
    signer = EvidenceSigner(rot=rot)

    evidence_data = b"Video clip frame bytes sequence 0xDEADBEEF"
    manifest = signer.create_evidence_manifest(
        tenant_id=1,
        evidence_type="video_clip",
        payload_bytes=evidence_data,
        metadata={"camera_id": 3, "incident_id": 99},
    )

    assert manifest["version"] == "1.0"
    assert manifest["evidence"]["evidence_type"] == "video_clip"
    assert manifest["evidence"]["tenant_id"] == 1
    assert "signature_base64" in manifest["signature"]

    # 1. Verify valid manifest with original payload
    valid, msg = signer.verify_evidence_manifest(manifest, payload_bytes=evidence_data)
    assert valid is True
    assert "verified successfully" in msg

    # 2. Verify without payload (verifies signature on canonical metadata block)
    valid_no_payload, _ = signer.verify_evidence_manifest(manifest)
    assert valid_no_payload is True

    # 3. Verify fails when payload is tampered
    tampered_data = b"Tampered video bytes"
    invalid_payload, err_msg = signer.verify_evidence_manifest(manifest, payload_bytes=tampered_data)
    assert invalid_payload is False
    assert "SHA-256 mismatch" in err_msg

    # 4. Verify fails when metadata in manifest is tampered
    manifest_tampered = json.loads(json.dumps(manifest))
    manifest_tampered["evidence"]["tenant_id"] = 999  # Tamper with tenant
    invalid_sig, err_sig = signer.verify_evidence_manifest(manifest_tampered, payload_bytes=evidence_data)
    assert invalid_sig is False
