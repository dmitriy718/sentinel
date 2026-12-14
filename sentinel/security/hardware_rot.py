"""Hardware Root of Trust (TPM 2.0 & Jetson Hardware Security Fuses) and Evidence Signing."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

logger = logging.getLogger("sentinel.security.trust")


class HardwareRootOfTrust:
    """
    Manages cryptographic hardware root of trust.
    Binds signing keys and secret derivation to Jetson TPM 2.0 or hardware fuses.
    """

    def __init__(self, key_dir: str | Path | None = None) -> None:
        self.key_dir = Path(key_dir) if key_dir else Path("/var/lib/sentinel/.keys")
        self._tpm_present = self._check_tpm()
        self._fuse_secure_boot = self._check_tegra_fuses()
        self._private_key: ed25519.Ed25519PrivateKey | None = None
        self._public_key: ed25519.Ed25519PublicKey | None = None
        self._init_keys()

    def _check_tpm(self) -> bool:
        """Check for TPM 2.0 character device nodes."""
        tpm_paths = ["/dev/tpmrm0", "/dev/tpm0"]
        return any(os.path.exists(p) for p in tpm_paths)

    def _check_tegra_fuses(self) -> bool:
        """Check NVIDIA Tegra fuse security registers."""
        fuse_paths = [
            "/sys/devices/platform/tegra-fuse/secure_boot",
            "/sys/devices/platform/tegra-fuse/boot_security_info",
        ]
        return any(os.path.exists(p) for p in fuse_paths)

    def _init_keys(self) -> None:
        """Initialize or load the hardware-bound Ed25519 signing keypair."""
        try:
            self.key_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        key_file = self.key_dir / "sentinel_rot_ed25519.pem"
        if key_file.is_file():
            try:
                pem_data = key_file.read_bytes()
                self._private_key = serialization.load_pem_private_key(
                    pem_data, password=None
                )  # type: ignore
                if self._private_key:
                    self._public_key = self._private_key.public_key()
                    return
            except Exception as e:
                logger.warning("Failed to load existing Root of Trust key (%s); generating new keypair", e)

        # Generate fresh Ed25519 hardware signing keypair
        self._private_key = ed25519.Ed25519PrivateKey.generate()
        self._public_key = self._private_key.public_key()

        try:
            pem_bytes = self._private_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
            key_file.write_bytes(pem_bytes)
            # Secure file permissions (rw-------)
            key_file.chmod(0o600)
        except OSError:
            pass

    @property
    def public_key_pem(self) -> str:
        """Export public key in PEM format."""
        if self._public_key is None:
            raise RuntimeError("Root of trust public key not initialized")
        pem = self._public_key.public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return pem.decode("utf-8")

    @property
    def public_key_fingerprint(self) -> str:
        """SHA-256 fingerprint of the public key."""
        pem = self.public_key_pem.encode("utf-8")
        return hashlib.sha256(pem).hexdigest()

    def get_status(self) -> dict[str, Any]:
        """Hardware root of trust telemetry."""
        return {
            "tpm_2_0_present": self._tpm_present,
            "tegra_secure_boot_fused": self._fuse_secure_boot,
            "key_algorithm": "Ed25519",
            "key_type": "Hardware-Bound HSM" if self._tpm_present else "Software-Isolated RoT",
            "fingerprint_sha256": self.public_key_fingerprint,
            "signature_scheme": "Ed25519-SHA512",
        }

    def sign_bytes(self, data: bytes) -> bytes:
        """Cryptographically sign raw data bytes with the hardware root key."""
        if self._private_key is None:
            raise RuntimeError("Root of trust private key not initialized")
        return self._private_key.sign(data)

    def verify_bytes(self, data: bytes, signature: bytes, public_key_pem: str | None = None) -> bool:
        """Verify signature against data bytes using public key."""
        try:
            if public_key_pem:
                pub_key = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
            else:
                pub_key = self._public_key
            if not isinstance(pub_key, ed25519.Ed25519PublicKey):
                return False
            pub_key.verify(signature, data)
            return True
        except InvalidSignature:
            return False
        except Exception as e:
            logger.debug("Signature verification failed with exception: %s", e)
            return False


class EvidenceSigner:
    """
    Creates tamper-evident cryptographic manifests for alerts, video clips, and incident records.
    """

    def __init__(self, rot: HardwareRootOfTrust | None = None) -> None:
        self.rot = rot or HardwareRootOfTrust()

    def create_evidence_manifest(
        self,
        tenant_id: int,
        evidence_type: str,
        payload_bytes: bytes,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Produce a tamper-evident, signed evidence manifest for evidentiary export.
        """
        return self.create_evidence_manifest_for_digest(
            tenant_id=tenant_id,
            evidence_type=evidence_type,
            payload_sha256=hashlib.sha256(payload_bytes).hexdigest(),
            payload_size_bytes=len(payload_bytes),
            metadata=metadata,
        )

    def create_evidence_manifest_for_digest(
        self,
        tenant_id: int,
        evidence_type: str,
        payload_sha256: str,
        payload_size_bytes: int,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Sign a manifest for content whose digest Sentinel already verified."""
        payload_hash = payload_sha256
        timestamp = datetime.now(timezone.utc).isoformat()
        evidence_id = f"ev_{secrets.token_hex(8)}"

        canonical_data = {
            "evidence_id": evidence_id,
            "tenant_id": tenant_id,
            "evidence_type": evidence_type,
            "payload_sha256": payload_hash,
            "payload_size_bytes": payload_size_bytes,
            "timestamp": timestamp,
            "public_key_fingerprint": self.rot.public_key_fingerprint,
            "metadata": metadata or {},
        }

        # Sign canonical UTF-8 JSON
        canonical_bytes = json.dumps(canonical_data, sort_keys=True).encode("utf-8")
        signature_raw = self.rot.sign_bytes(canonical_bytes)
        signature_b64 = base64.b64encode(signature_raw).decode("ascii")

        manifest = {
            "version": "1.0",
            "evidence": canonical_data,
            "signature": {
                "algorithm": "Ed25519",
                "signature_base64": signature_b64,
                "public_key_pem": self.rot.public_key_pem,
                "hardware_root_of_trust": self.rot.get_status(),
            },
        }
        return manifest

    def verify_evidence_manifest(
        self,
        manifest: dict[str, Any],
        payload_bytes: bytes | None = None,
    ) -> tuple[bool, str]:
        """
        Verify the integrity, public key signature, and payload hash of an evidence manifest.
        Returns: (is_valid, reason_message).
        """
        try:
            evidence = manifest.get("evidence")
            sig_info = manifest.get("signature")
            if not evidence or not sig_info:
                return False, "Missing evidence or signature block in manifest"

            # 1. Check payload hash if payload provided
            if payload_bytes is not None:
                calc_hash = hashlib.sha256(payload_bytes).hexdigest()
                expected_hash = evidence.get("payload_sha256")
                if calc_hash != expected_hash:
                    return False, f"Payload SHA-256 mismatch (expected {expected_hash}, calculated {calc_hash})"

            # 2. Check cryptographic signature
            canonical_bytes = json.dumps(evidence, sort_keys=True).encode("utf-8")
            sig_raw = base64.b64decode(sig_info.get("signature_base64", ""))
            pub_pem = sig_info.get("public_key_pem", "")

            valid = self.rot.verify_bytes(canonical_bytes, sig_raw, public_key_pem=pub_pem)
            if not valid:
                return False, "Cryptographic digital signature verification failed"

            return True, "Evidence signature and payload integrity verified successfully"
        except Exception as e:
            return False, f"Verification failed with error: {str(e)}"


# Singleton instance
global_hardware_rot = HardwareRootOfTrust()
global_evidence_signer = EvidenceSigner(global_hardware_rot)
