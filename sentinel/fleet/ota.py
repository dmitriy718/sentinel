"""TUF-style signed OTA bundle verification, monotonic anti-rollback & canary gating (F4.17)."""

from __future__ import annotations

import base64
import hashlib
import json
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot


class OTAVerificationError(ValueError):
    """Raised on invalid OTA manifest signature or monotonic anti-rollback violation."""


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_signed_ota_manifest(
    *,
    bundle_id: str,
    ota_sequence: int,
    target_version: str,
    artifact_sha256: str,
    canary_percent: int = 10,
    rot: HardwareRootOfTrust | None = None,
) -> dict[str, Any]:
    signer = rot or global_hardware_rot
    manifest = {
        "bundle_id": str(bundle_id),
        "ota_sequence": int(ota_sequence),
        "target_version": str(target_version),
        "artifact_sha256": str(artifact_sha256),
        "canary_percent": max(1, min(100, int(canary_percent))),
        "public_key_fingerprint": signer.public_key_fingerprint,
    }
    raw = _canonical(manifest)
    sig = signer.sign_bytes(raw)
    return {
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "signature_b64": base64.b64encode(sig).decode("ascii"),
    }


def verify_ota_manifest(
    manifest: dict[str, Any],
    signature_b64: str,
    *,
    current_sequence: int,
    public_key_pem: str | None = None,
) -> None:
    try:
        seq = int(manifest["ota_sequence"])
    except (KeyError, TypeError, ValueError) as exc:
        raise OTAVerificationError("Malformed OTA manifest ota_sequence") from exc

    if seq <= int(current_sequence):
        raise OTAVerificationError(
            f"OTA anti-rollback blocked: sequence {seq} <= active {current_sequence}"
        )

    raw = _canonical(manifest)
    try:
        sig_bytes = base64.b64decode(signature_b64)
        pem = public_key_pem or global_hardware_rot.public_key_pem
        pub = load_pem_public_key(pem.encode("utf-8"))
        assert isinstance(pub, Ed25519PublicKey)
        pub.verify(sig_bytes, raw)
    except Exception as exc:
        raise OTAVerificationError("Invalid OTA manifest Ed25519 signature") from exc


def evaluate_canary_rollout(
    *,
    healthy_nodes: int,
    total_nodes: int,
    crash_rate: float,
    max_crash_rate: float = 0.05,
) -> str:
    """Promote clean canary cohorts or automatically roll back unhealthy ones."""
    if total_nodes <= 0 or healthy_nodes < total_nodes or crash_rate > max_crash_rate:
        return "rolled_back"
    return "rolled_out"
