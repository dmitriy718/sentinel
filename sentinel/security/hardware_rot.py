"""Hardware Root of Trust (TPM 2.0 & Forward-Secure Ratcheted KeyVault) and Evidence Signing."""

from __future__ import annotations

import base64
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import threading
from typing import Any, Callable, TypeVar

from sentinel.provenance.key_vault import (
    EpochPublicRecord,
    KeyVault,
    VaultWrapProvider,
    default_key_vault_dir,
)

logger = logging.getLogger("sentinel.security.trust")


class HardwareRootOfTrust:
    """
    Manages cryptographic hardware root of trust via capability-probed TPM 2.0 or
    forward-secure ratcheted AEAD KeyVault (zero plaintext PEM private keys on disk).
    """

    def __init__(
        self,
        key_dir: str | Path | None = None,
        wrap_provider: VaultWrapProvider | None = None,
    ) -> None:
        self.key_dir = Path(key_dir) if key_dir is not None else default_key_vault_dir()
        self._tpm_present = self._check_tpm()
        self._fuse_secure_boot = self._check_tegra_fuses()
        self.vault = KeyVault(key_dir=self.key_dir, wrap_provider=wrap_provider)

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

    @property
    def current_epoch_id(self) -> int:
        """Active forward-secure signing epoch index."""
        return self.vault.current_epoch_id

    @property
    def public_key_pem(self) -> str:
        """Export current epoch public key in PEM format."""
        return self.vault.public_key_pem

    @property
    def public_key_fingerprint(self) -> str:
        """SHA-256 fingerprint of the current epoch public key."""
        return self.vault.public_key_fingerprint

    def rotate_epoch(self) -> EpochPublicRecord:
        """Advance the forward-secure signing ratchet and zeroize previous epoch key material."""
        return self.vault.rotate_epoch()

    def get_epoch_history(self) -> list[dict[str, Any]]:
        """Return public verification metadata for all historical and active epochs."""
        return [asdict(rec) for rec in self.vault.list_epochs()]

    def get_status(self) -> dict[str, Any]:
        """Hardware root of trust telemetry."""
        vault_status = self.vault.status()
        if self.vault.tpm_sealed_active:
            hardware_type = "TPM 2.0"
        elif self.vault.custody_assurance == "external_secret_kms":
            hardware_type = "External Secret / KMS Wrapped Ratchet"
        else:
            hardware_type = "Software Forward-Secure Ratchet"
        return {
            "tpm_2_0_present": self._tpm_present,
            "tpm_sealed_active": bool(self.vault.tpm_sealed_active),
            "tegra_secure_boot_fused": self._fuse_secure_boot,
            "hardware_type": hardware_type,
            "key_algorithm": "Ed25519",
            "key_type": (
                "Hardware-Bound HSM"
                if self.vault.tpm_sealed_active
                else "Forward-Secure Ratcheted RoT"
            ),
            "backend_type": self.vault.backend_type,
            "vault_backend": self.vault.backend_type,
            "custody_assurance": self.vault.custody_assurance,
            "wrap_key_separated": bool(self.vault.wrap_key_separated),
            "wrap_provider": vault_status["provider"],
            "forward_secure": True,
            "epoch_id": self.current_epoch_id,
            "fingerprint_sha256": self.public_key_fingerprint,
            "signature_scheme": "Ed25519-SHA512",
        }

    def status(self) -> dict[str, Any]:
        """Alias for :meth:`get_status` exposing full custody and RoT telemetry."""
        return self.get_status()

    def sign_bytes(self, data: bytes) -> bytes:
        """Cryptographically sign raw data bytes with the active epoch key."""
        return self.vault.sign_bytes(data)

    def verify_bytes(
        self,
        data: bytes,
        signature: bytes,
        public_key_pem: str | None = None,
        *,
        epoch_id: int | None = None,
        fingerprint: str | None = None,
    ) -> bool:
        """Verify signature against explicit PEM, specific epoch, or historical epoch ledger."""
        return self.vault.verify_bytes(
            data,
            signature,
            epoch_id=epoch_id,
            public_key_pem=public_key_pem,
            fingerprint=fingerprint,
        )


class EvidenceSigner:
    """
    Creates tamper-evident cryptographic manifests for alerts, video clips, and incident records.
    """

    def __init__(self, rot: HardwareRootOfTrust | None = None) -> None:
        self.rot = rot if rot is not None else get_hardware_rot()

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

        with self.rot.vault._lock:
            epoch_id = self.rot.current_epoch_id
            pub_pem = self.rot.public_key_pem
            pub_fp = self.rot.public_key_fingerprint
            canonical_data = {
                "evidence_id": evidence_id,
                "tenant_id": tenant_id,
                "evidence_type": evidence_type,
                "payload_sha256": payload_hash,
                "payload_size_bytes": payload_size_bytes,
                "timestamp": timestamp,
                "epoch_id": epoch_id,
                "public_key_fingerprint": pub_fp,
                "metadata": metadata or {},
            }
            canonical_bytes = json.dumps(canonical_data, sort_keys=True).encode("utf-8")
            signature_raw = self.rot.sign_bytes(canonical_bytes)
            status_snapshot = self.rot.get_status()

        signature_b64 = base64.b64encode(signature_raw).decode("ascii")
        return {
            "version": "1.0",
            "evidence": canonical_data,
            "signature": {
                "algorithm": "Ed25519",
                "epoch_id": epoch_id,
                "signature_base64": signature_b64,
                "public_key_pem": pub_pem,
                "hardware_root_of_trust": status_snapshot,
            },
        }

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

            if payload_bytes is not None:
                calc_hash = hashlib.sha256(payload_bytes).hexdigest()
                expected_hash = evidence.get("payload_sha256")
                if calc_hash != expected_hash:
                    return (
                        False,
                        f"Payload SHA-256 mismatch (expected {expected_hash}, calculated {calc_hash})",
                    )

            canonical_bytes = json.dumps(evidence, sort_keys=True).encode("utf-8")
            sig_raw = base64.b64decode(sig_info.get("signature_base64", ""))
            pub_pem = sig_info.get("public_key_pem") or None
            ev_epoch = evidence.get("epoch_id")
            sig_epoch = sig_info.get("epoch_id")
            ev_fp = evidence.get("public_key_fingerprint")

            if (
                isinstance(ev_epoch, int)
                and not isinstance(ev_epoch, bool)
                and isinstance(sig_epoch, int)
                and not isinstance(sig_epoch, bool)
                and ev_epoch != sig_epoch
            ):
                return False, "Epoch mismatch between evidence and signature blocks"

            resolved_epoch: int | None = None
            if isinstance(ev_epoch, int) and not isinstance(ev_epoch, bool):
                resolved_epoch = int(ev_epoch)
            elif isinstance(sig_epoch, int) and not isinstance(sig_epoch, bool):
                resolved_epoch = int(sig_epoch)

            resolved_fp = ev_fp if isinstance(ev_fp, str) and ev_fp else None

            if pub_pem is not None:
                if not isinstance(pub_pem, str) or not self.rot.vault.is_enrolled_public_key_pem(
                    pub_pem,
                    epoch_id=resolved_epoch,
                    expected_fingerprint=resolved_fp,
                ):
                    return (
                        False,
                        "Untrusted public_key_pem is not enrolled in appliance KeyVault ledger",
                    )

            valid = self.rot.verify_bytes(
                canonical_bytes,
                sig_raw,
                public_key_pem=None,
                epoch_id=resolved_epoch,
                fingerprint=resolved_fp,
            )
            if not valid:
                return False, "Cryptographic digital signature verification failed"

            return True, "Evidence signature and payload integrity verified successfully"
        except Exception as e:
            return False, f"Verification failed with error: {str(e)}"


_T = TypeVar("_T")


class _LazyProxy:
    """Thread-safe lazy proxy deferring KeyVault initialization until first attribute access."""

    def __init__(self, factory: Callable[[], _T]) -> None:
        object.__setattr__(self, "_factory", factory)
        object.__setattr__(self, "_instance", None)
        object.__setattr__(self, "_lock", threading.RLock())

    def _get(self) -> _T:
        inst = object.__getattribute__(self, "_instance")
        if inst is None:
            lock = object.__getattribute__(self, "_lock")
            with lock:
                inst = object.__getattribute__(self, "_instance")
                if inst is None:
                    inst = object.__getattribute__(self, "_factory")()
                    object.__setattr__(self, "_instance", inst)
        return inst

    def __bool__(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._get(), name, value)

    def __delattr__(self, name: str) -> None:
        delattr(self._get(), name)

    def __repr__(self) -> str:
        inst = object.__getattribute__(self, "_instance")
        if inst is None:
            return f"<LazyProxy uninitialized factory={object.__getattribute__(self, '_factory').__name__}>"
        return repr(inst)


_singleton_lock = threading.RLock()
_global_hardware_rot: HardwareRootOfTrust | None = None
_global_evidence_signer: EvidenceSigner | None = None


def get_hardware_rot() -> HardwareRootOfTrust:
    """Return the lazily initialized process-wide :class:`HardwareRootOfTrust` singleton."""
    global _global_hardware_rot
    if _global_hardware_rot is None:
        with _singleton_lock:
            if _global_hardware_rot is None:
                _global_hardware_rot = HardwareRootOfTrust()
    return _global_hardware_rot


def get_evidence_signer() -> EvidenceSigner:
    """Return the lazily initialized process-wide :class:`EvidenceSigner` singleton."""
    global _global_evidence_signer
    if _global_evidence_signer is None:
        with _singleton_lock:
            if _global_evidence_signer is None:
                _global_evidence_signer = EvidenceSigner(get_hardware_rot())
    return _global_evidence_signer


# Backward-compatible lazy singleton proxies (no import-time KeyVault filesystem side effects)
global_hardware_rot: HardwareRootOfTrust = _LazyProxy(get_hardware_rot)  # type: ignore[assignment]
global_evidence_signer: EvidenceSigner = _LazyProxy(get_evidence_signer)  # type: ignore[assignment]
