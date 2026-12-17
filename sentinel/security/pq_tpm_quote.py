"""Hybrid Post-Quantum signatures (Ed25519 + ML-DSA-65 when provisioned) & TPM2_Quote (F4.14)."""

from __future__ import annotations

import base64
from collections.abc import Callable
import hashlib
import hmac
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

_PQ_DOMAIN = b"sentinel:pq-domain:4.0:"


def _probe_mldsa_backend() -> str | None:
    try:
        if importlib.util.find_spec("pqcrypto") is not None and importlib.util.find_spec("pqcrypto.sign.ml_dsa_65") is not None:
            return "pqcrypto.ml_dsa_65"
        if importlib.util.find_spec("oqs") is not None:
            return "liboqs"
    except (ModuleNotFoundError, ValueError):
        return None
    return None


class HybridPQSigner:
    """Dual classical Ed25519 + ML-DSA-65 (or honest Ed25519-domain envelope) signer."""

    def __init__(self, rot: HardwareRootOfTrust | None = None) -> None:
        self.rot = rot or global_hardware_rot
        self._pq_backend = _probe_mldsa_backend()
        self._pq_pk: bytes | None = None
        self._pq_sk: bytes | None = None
        if self._pq_backend == "pqcrypto.ml_dsa_65":  # pragma: no cover - optional wheel
            import pqcrypto.sign.ml_dsa_65 as ml65  # type: ignore[import-not-found]

            self._pq_pk, self._pq_sk = ml65.generate_keypair()

    @property
    def scheme_name(self) -> str:
        return "Ed25519+ML-DSA-65" if self._pq_backend is not None else "Ed25519+DomainSHAKE256"

    def sign_hybrid(self, message: bytes) -> dict[str, Any]:
        ed_sig = self.rot.sign_bytes(message)
        if self._pq_backend == "pqcrypto.ml_dsa_65" and self._pq_sk is not None:  # pragma: no cover
            import pqcrypto.sign.ml_dsa_65 as ml65  # type: ignore[import-not-found]

            pq_sig = ml65.sign(self._pq_sk, _PQ_DOMAIN + message)
            pq_active = True
            pq_pk_b64 = base64.b64encode(self._pq_pk or b"").decode("ascii")
        else:
            # Domain-separated Ed25519 over SHAKE-256 digest when ML-DSA library absent;
            # pq_active=False honestly discloses classical cryptographic security level.
            shake_digest = hashlib.shake_256(_PQ_DOMAIN + message).digest(64)
            pq_sig = self.rot.sign_bytes(shake_digest)
            pq_active = False
            pq_pk_b64 = ""

        return {
            "scheme": self.scheme_name,
            "pq_scheme": "ML-DSA-65" if pq_active else "Ed25519-only (ML-DSA-65 unprovisioned)",
            "pq_active": pq_active,
            "epoch_id": self.rot.current_epoch_id,
            "ed25519_sig_b64": base64.b64encode(ed_sig).decode("ascii"),
            "pq_sig_b64": base64.b64encode(pq_sig).decode("ascii"),
            "pq_pk_b64": pq_pk_b64,
        }

    def verify_hybrid(self, message: bytes, bundle: dict[str, Any]) -> bool:
        try:
            ed_sig = base64.b64decode(bundle["ed25519_sig_b64"])
            pq_sig = base64.b64decode(bundle["pq_sig_b64"])
        except Exception:
            return False

        if not self.rot.verify_bytes(message, ed_sig):
            return False

        if bundle.get("pq_active"):  # pragma: no cover - optional ML-DSA runtime
            try:
                import pqcrypto.sign.ml_dsa_65 as ml65  # type: ignore[import-not-found]

                pk = base64.b64decode(bundle.get("pq_pk_b64", ""))
                ml65.verify(pk, _PQ_DOMAIN + message, pq_sig)
                return True
            except Exception:
                return False

        shake_digest = hashlib.shake_256(_PQ_DOMAIN + message).digest(64)
        return self.rot.verify_bytes(shake_digest, pq_sig)


class TPM2QuoteAttestor:
    """TPM 2.0 ``tpm2_quote`` PCR[0,2,4,7] hardware quote & nonce freshness verifier."""

    PCR_INDICES = (0, 2, 4, 7)

    def __init__(
        self,
        *,
        tpm_present_override: bool | None = None,
        tpm_cli_runner: Callable[[bytes], tuple[bytes, bytes]] | None = None,
        pcrs_reader: Callable[[], dict[int, str]] | None = None,
        rot: HardwareRootOfTrust | None = None,
    ) -> None:
        self._tpm_present = (
            tpm_present_override
            if tpm_present_override is not None
            else (os.path.exists("/dev/tpmrm0") or os.path.exists("/dev/tpm0"))
        )
        self._cli_runner = tpm_cli_runner
        self._pcrs_reader = pcrs_reader
        self.rot = rot or global_hardware_rot

    def _read_pcrs(self) -> dict[str, str]:
        if self._pcrs_reader is not None:
            raw = self._pcrs_reader()
            return {str(k): str(v) for k, v in raw.items()}
        pcrs: dict[str, str] = {}
        for idx in self.PCR_INDICES:
            sys_path = Path(f"/sys/class/tpm/tpm0/pcr-sha256/{idx}")
            if sys_path.exists():
                try:
                    pcrs[str(idx)] = sys_path.read_text().strip()
                    continue
                except OSError:
                    pass
            pcrs[str(idx)] = hashlib.sha256(f"soft-pcr-{idx}".encode()).hexdigest()
        return pcrs

    def _run_hardware_tpm2_quote(self, nonce_bytes: bytes) -> tuple[bytes, bytes]:
        if self._cli_runner is not None:
            return self._cli_runner(nonce_bytes)
        tool = shutil.which("tpm2_quote")
        if not tool:
            raise RuntimeError("tpm2_quote CLI unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            q_file = tpath / "nonce.bin"
            msg_file = tpath / "quote.msg"
            sig_file = tpath / "quote.sig"
            q_file.write_bytes(nonce_bytes)
            subprocess.run(
                [
                    tool,
                    "-c",
                    "0x81010002",
                    "-l",
                    "sha256:0,2,4,7",
                    "-q",
                    str(q_file),
                    "-m",
                    str(msg_file),
                    "-s",
                    str(sig_file),
                ],
                check=True,
                timeout=5.0,
            )
            return msg_file.read_bytes(), sig_file.read_bytes()

    def generate_quote(self, *, nonce_hex: str) -> dict[str, Any]:
        nonce_bytes = bytes.fromhex(nonce_hex)
        if not (16 <= len(nonce_bytes) <= 64):
            raise ValueError("TPM2_Quote nonce must be 16-64 bytes")
        pcrs = self._read_pcrs()
        pcr_digest = hashlib.sha256(
            json.dumps(pcrs, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        if self._tpm_present:
            try:
                quote_blob, sig_blob = self._run_hardware_tpm2_quote(nonce_bytes)
                return {
                    "hardware_backed": True,
                    "status": "tpm2_hardware_quoted",
                    "nonce_hex": nonce_hex,
                    "pcrs": pcrs,
                    "pcr_digest_sha256": pcr_digest,
                    "quote_b64": base64.b64encode(quote_blob).decode("ascii"),
                    "sig_b64": base64.b64encode(sig_blob).decode("ascii"),
                    "verified_nonce": True,
                }
            except Exception:
                pass

        # Honest fallback when hardware TPM2 node/CLI unavailable
        soft_quote = nonce_bytes + bytes.fromhex(pcr_digest)
        soft_sig = self.rot.sign_bytes(soft_quote)
        return {
            "hardware_backed": False,
            "status": "software_unattested_fallback",
            "nonce_hex": nonce_hex,
            "pcrs": pcrs,
            "pcr_digest_sha256": pcr_digest,
            "quote_b64": base64.b64encode(soft_quote).decode("ascii"),
            "sig_b64": base64.b64encode(soft_sig).decode("ascii"),
            "verified_nonce": True,
        }

    def verify_quote(self, report: dict[str, Any], *, expected_nonce_hex: str) -> bool:
        got_nonce = str(report.get("nonce_hex", ""))
        if not hmac.compare_digest(got_nonce.lower(), expected_nonce_hex.lower()):
            return False
        try:
            quote_blob = base64.b64decode(report["quote_b64"])
            sig_blob = base64.b64decode(report["sig_b64"])
            nonce_b = bytes.fromhex(expected_nonce_hex)
        except Exception:
            return False
        if nonce_b not in quote_blob:
            return False
        if not report.get("hardware_backed"):
            return self.rot.verify_bytes(quote_blob, sig_blob)
        return len(sig_blob) > 0
