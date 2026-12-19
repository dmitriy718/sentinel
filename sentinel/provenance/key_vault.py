"""Capability-probed TPM 2.0 & forward-secure ratcheted KeyVault + O(1) tenant KEK shredding.

Eliminates plaintext ``NoEncryption()`` Ed25519 PEM files on disk:
- **TPM 2.0 Backend** (when ``/dev/tpmrm0`` + ``tpm2_pytss`` are operational): seals root
  material to PCRs ``(0, 7)`` and locks active unsealed seed bytes into non-swappable RAM
  via ``mlock(2)``.
- **Forward-Secure Software Ratchet Backend**: evolves epoch signing seed one-way via
  ``S_{e+1} = HMAC-SHA256(S_e, b"sentinel-epoch-next-v1")`` and derives per-epoch
  Ed25519 seed ``k_e = HMAC-SHA256(S_e, b"sentinel-epoch-sign-v1")``, zeroizing ``S_e``
  and ``k_e`` ``bytearray`` buffers in-place immediately on use/rotation and sealing only
  ``S_current`` on disk under machine-bound ``AES-256-GCM``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from contextlib import contextmanager
import base64
import ctypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import hmac
import importlib.util
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import socket
import tempfile
import threading
from typing import Any, Literal, Protocol, runtime_checkable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.provenance.models import (
    RatchetEpochPublicKey,
    TenantKeyEpoch,
    ensure_provenance_tables,
)

logger = logging.getLogger("sentinel.provenance.key_vault")

EPOCH_NEXT_DOMAIN = b"sentinel-epoch-next-v1"
EPOCH_SIGN_DOMAIN = b"sentinel-epoch-sign-v1"
LEGACY_MIGRATE_DOMAIN = b"sentinel-legacy-migrate-v1"
VAULT_WRAP_INFO = b"sentinel-vault-aes256gcm-wrap-v1"
QUORUM_MAC_INFO = b"sentinel-quorum-approval-mac-v1"
TRT_HMAC_INFO = b"sentinel-tensorrt-engine-hmac-v1"
TENANT_KEK_MASTER_INFO = b"sentinel-tenant-kek-master-v1"
TENANT_KEK_INFO = b"tenant-kek-v1"

LEGACY_PEM_FILENAME = "sentinel_rot_ed25519.pem"
SEALED_STATE_FILENAME = "vault_state.sealed.json"
MASTER_SALT_FILENAME = ".vault_master_salt"
EPOCH_LEDGER_FILENAME = "epoch_ledger.json"


class KeyVaultError(RuntimeError):
    """Raised when sealed vault state or key attestation is invalid or tampered."""


class TenantKeyShreddedError(KeyVaultError):
    """Raised when attempting to unwrap media encrypted under a crypto-shredded tenant KEK."""


@dataclass(frozen=True)
class EpochPublicRecord:
    """Public verification metadata for a single signing epoch (zero private material)."""

    vault_id: str
    epoch_id: int
    backend_type: str
    public_key_b64: str
    public_key_pem: str
    public_key_fingerprint: str
    prev_epoch_fingerprint: str
    sealed_at: str


def zeroize_bytearray(buf: bytearray | None) -> None:
    """Overwrite a mutable bytearray buffer with zero bytes in-place."""
    if buf is None or len(buf) == 0:
        return
    try:
        arr_type = ctypes.c_char * len(buf)
        c_buf = arr_type.from_buffer(buf)
        ctypes.memset(ctypes.addressof(c_buf), 0, len(buf))
    except (TypeError, ValueError, BufferError):
        for idx in range(len(buf)):
            buf[idx] = 0


def _try_mlock(buf: bytearray) -> bool:
    """Best-effort mlock(2) on Linux to prevent swapping active seed pages to disk."""
    if len(buf) == 0 or os.name != "posix":
        return False
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        arr_type = ctypes.c_char * len(buf)
        c_buf = arr_type.from_buffer(buf)
        res = libc.mlock(ctypes.c_void_p(ctypes.addressof(c_buf)), ctypes.c_size_t(len(buf)))
        return res == 0
    except Exception:
        return False


def _try_munlock(buf: bytearray) -> None:
    if len(buf) == 0 or os.name != "posix":
        return
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        arr_type = ctypes.c_char * len(buf)
        c_buf = arr_type.from_buffer(buf)
        libc.munlock(ctypes.c_void_p(ctypes.addressof(c_buf)), ctypes.c_size_t(len(buf)))
    except Exception:
        pass


def default_key_vault_dir() -> Path:
    """Resolve shared persistent KeyVault directory across multi-container deployments."""
    env_dir = os.environ.get("SENTINEL_KEY_VAULT_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    from sentinel.utils.security import _default_secret_dir  # noqa: PLC0415

    return Path(_default_secret_dir()) / "key_vault"


def _read_machine_binding() -> bytes:
    """Read host machine-id material used in machine-bound HKDF wrapping key derivation."""
    override = os.environ.get("SENTINEL_VAULT_MACHINE_ID")
    if override:
        return override.encode("utf-8")
    host_machine_id = os.environ.get("SENTINEL_HOST_MACHINE_ID_FILE", "/host/machine-id")
    for candidate in (host_machine_id, "/etc/machine-id", "/var/lib/dbus/machine-id"):
        if not candidate:
            continue
        path = Path(candidate)
        if path.is_file():
            try:
                raw = path.read_text(encoding="utf-8").strip()
                if raw:
                    return raw.encode("utf-8")
            except OSError:
                continue
    return f"host:{socket.gethostname()}".encode("utf-8")


def _hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int = 32) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=length,
        salt=salt,
        info=info,
    ).derive(ikm)


def _shred_file(path: Path) -> None:
    """Overwrite a legacy plaintext key file with random + zero passes before unlinking."""
    if not path.exists():
        return
    try:
        size = max(64, path.stat().st_size)
        with path.open("r+b") as handle:
            handle.seek(0)
            handle.write(secrets.token_bytes(size))
            handle.flush()
            os.fsync(handle.fileno())
            handle.seek(0)
            handle.write(b"\x00" * size)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        pass
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _atomic_write_private(path: Path, content: bytes) -> None:
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        os.chmod(path, 0o600)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def probe_tpm2_capability() -> tuple[bool, bool]:
    """Return ``(device_node_present, tpm_esapi_available)``.

    Reports ``tpm_esapi_available=True`` ONLY when a TPM 2.0 device node
    (``/dev/tpmrm0`` or ``/dev/tpm0``) is accessible AND ``tpm2_pytss`` ESAPI
    is importable and opens a live TCTI context.
    """
    dev_path = next((p for p in ("/dev/tpmrm0", "/dev/tpm0") if os.path.exists(p)), None)
    if dev_path is None:
        return False, False
    if importlib.util.find_spec("tpm2_pytss") is None:
        return True, False
    if not os.access(dev_path, os.R_OK | os.W_OK):
        return True, False
    try:
        from tpm2_pytss import ESAPI  # type: ignore[import-not-found]  # noqa: PLC0415

        with ESAPI(tcti=f"device:{dev_path}"):
            return True, True
    except Exception:
        return True, False


CustodyAssurance = Literal["hardware_tpm2", "external_secret_kms", "host_bound_only"]

DEFAULT_TPM_PCRS: tuple[int, ...] = (0, 7)
MIN_EXTERNAL_WRAP_KEY_BYTES = 32


@runtime_checkable
class TPM2Backend(Protocol):
    """Minimal TPM 2.0 ESAPI seal/unseal protocol for hardware and deterministic tests."""

    def seal(
        self,
        secret: bytes,
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> dict[str, Any]: ...

    def unseal(
        self,
        blob: dict[str, Any],
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> bytes: ...


class _PyTSSTPM2Backend:
    """Real TPM 2.0 ESAPI primary SRK + PCR (0, 7) policy seal/unseal via ``tpm2_pytss``."""

    def __init__(self, device_path: str) -> None:
        self.device_path = device_path

    def _pcr_selection_expr(self, pcr_indices: tuple[int, ...]) -> str:
        joined = ",".join(str(int(idx)) for idx in pcr_indices)
        return f"sha256:{joined}"

    def _create_srk(self, esapi: Any) -> Any:
        from tpm2_pytss import (  # type: ignore[import-not-found]  # noqa: PLC0415
            ESYS_TR,
            TPM2_ALG,
            TPM2B_PUBLIC,
            TPM2B_SENSITIVE_CREATE,
            TPMA_OBJECT,
            TPMT_PUBLIC,
            TPMT_SYM_DEF_OBJECT,
            TPMS_ECC_PARMS,
            TPM2_ECC,
            TPMT_ECC_SCHEME,
            TPMT_KDF_SCHEME,
        )

        srk_public = TPM2B_PUBLIC(
            publicArea=TPMT_PUBLIC(
                type=TPM2_ALG.ECC,
                nameAlg=TPM2_ALG.SHA256,
                objectAttributes=(
                    TPMA_OBJECT.RESTRICTED
                    | TPMA_OBJECT.DECRYPT
                    | TPMA_OBJECT.FIXEDTPM
                    | TPMA_OBJECT.FIXEDPARENT
                    | TPMA_OBJECT.SENSITIVEDATAORIGIN
                    | TPMA_OBJECT.USERWITHAUTH
                ),
                parameters=TPMS_ECC_PARMS(
                    symmetric=TPMT_SYM_DEF_OBJECT(
                        algorithm=TPM2_ALG.AES,
                        keyBits=128,
                        mode=TPM2_ALG.CFB,
                    ),
                    scheme=TPMT_ECC_SCHEME(scheme=TPM2_ALG.NULL),
                    curveID=TPM2_ECC.NIST_P256,
                    kdf=TPMT_KDF_SCHEME(scheme=TPM2_ALG.NULL),
                ),
            )
        )
        handle, _, _, _, _ = esapi.create_primary(
            TPM2B_SENSITIVE_CREATE(),
            srk_public,
            primary_handle=ESYS_TR.OWNER,
        )
        return handle

    def seal(
        self,
        secret: bytes,
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> dict[str, Any]:
        del aad  # Bound at the AEAD layer by TPM2WrapProvider.
        from tpm2_pytss import (  # type: ignore[import-not-found]  # noqa: PLC0415
            ESAPI,
            TPM2_ALG,
            TPM2_SE,
            TPM2B_PUBLIC,
            TPM2B_SENSITIVE_CREATE,
            TPMA_OBJECT,
            TPML_PCR_SELECTION,
            TPMS_SENSITIVE_CREATE,
            TPMT_PUBLIC,
        )

        pcr_sel = TPML_PCR_SELECTION.parse(self._pcr_selection_expr(pcr_indices))
        with ESAPI(tcti=f"device:{self.device_path}") as esapi:
            srk = self._create_srk(esapi)
            trial_session = None
            try:
                trial_session = esapi.start_auth_session(
                    tpm_key=None,
                    bind=None,
                    session_type=TPM2_SE.TRIAL,
                    auth_hash=TPM2_ALG.SHA256,
                )
                esapi.policy_pcr(trial_session, b"", pcr_sel)
                policy_digest = esapi.policy_get_digest(trial_session)

                in_sensitive = TPM2B_SENSITIVE_CREATE(
                    sensitive=TPMS_SENSITIVE_CREATE(data=secret)
                )
                in_public = TPM2B_PUBLIC(
                    publicArea=TPMT_PUBLIC(
                        type=TPM2_ALG.KEYEDHASH,
                        nameAlg=TPM2_ALG.SHA256,
                        objectAttributes=(
                            TPMA_OBJECT.FIXEDTPM | TPMA_OBJECT.FIXEDPARENT
                        ),
                        authPolicy=policy_digest,
                    )
                )
                out_private, out_public, _, _, _ = esapi.create(
                    srk, in_sensitive, in_public
                )
                return {
                    "pcr_bank": "sha256",
                    "pcr_indices": list(pcr_indices),
                    "policy_digest_hex": bytes(policy_digest).hex(),
                    "public_b64": base64.b64encode(bytes(out_public.marshal())).decode("ascii"),
                    "private_b64": base64.b64encode(bytes(out_private.marshal())).decode("ascii"),
                }
            finally:
                if trial_session is not None:
                    try:
                        esapi.flush_context(trial_session)
                    except Exception:
                        pass
                try:
                    esapi.flush_context(srk)
                except Exception:
                    pass

    def unseal(
        self,
        blob: dict[str, Any],
        *,
        pcr_indices: tuple[int, ...] = DEFAULT_TPM_PCRS,
        aad: bytes = b"",
    ) -> bytes:
        del aad  # Bound at the AEAD layer by TPM2WrapProvider.
        from tpm2_pytss import (  # type: ignore[import-not-found]  # noqa: PLC0415
            ESAPI,
            TPM2_ALG,
            TPM2_SE,
            TPM2B_PRIVATE,
            TPM2B_PUBLIC,
            TPML_PCR_SELECTION,
        )

        pub_bytes = base64.b64decode(blob["public_b64"])
        priv_bytes = base64.b64decode(blob["private_b64"])
        in_public, _ = TPM2B_PUBLIC.unmarshal(pub_bytes)
        in_private, _ = TPM2B_PRIVATE.unmarshal(priv_bytes)
        pcr_sel = TPML_PCR_SELECTION.parse(self._pcr_selection_expr(pcr_indices))

        with ESAPI(tcti=f"device:{self.device_path}") as esapi:
            srk = self._create_srk(esapi)
            obj_handle = None
            policy_session = None
            try:
                obj_handle = esapi.load(srk, in_private, in_public)
                policy_session = esapi.start_auth_session(
                    tpm_key=None,
                    bind=None,
                    session_type=TPM2_SE.POLICY,
                    auth_hash=TPM2_ALG.SHA256,
                )
                esapi.policy_pcr(policy_session, b"", pcr_sel)
                unsealed = esapi.unseal(obj_handle, session1=policy_session)
                return bytes(unsealed)
            finally:
                if policy_session is not None:
                    try:
                        esapi.flush_context(policy_session)
                    except Exception:
                        pass
                if obj_handle is not None:
                    try:
                        esapi.flush_context(obj_handle)
                    except Exception:
                        pass
                try:
                    esapi.flush_context(srk)
                except Exception:
                    pass


def _detect_pytss_backend(device_path: str | None = None) -> _PyTSSTPM2Backend | None:
    candidates = [device_path] if device_path else ["/dev/tpmrm0", "/dev/tpm0"]
    dev = next((p for p in candidates if p and os.path.exists(p)), None)
    if dev is None:
        return None
    if importlib.util.find_spec("tpm2_pytss") is None:
        return None
    if not os.access(dev, os.R_OK | os.W_OK):
        return None
    try:
        from tpm2_pytss import ESAPI  # type: ignore[import-not-found]  # noqa: PLC0415

        with ESAPI(tcti=f"device:{dev}"):
            return _PyTSSTPM2Backend(dev)
    except Exception:
        return None


def _normalize_external_secret_bytes(raw: bytes, *, source_label: str) -> bytes:
    """Validate an external wrapping secret has >= 32 bytes (256-bit minimum entropy)."""
    if not raw:
        raise KeyVaultError(f"External wrap key from {source_label} is empty")
    if len(raw) == MIN_EXTERNAL_WRAP_KEY_BYTES:
        if not raw.strip():
            raise KeyVaultError(f"External wrap key from {source_label} is blank/whitespace")
        return raw
    candidate = raw.rstrip(b"\r\n") if len(raw) > MIN_EXTERNAL_WRAP_KEY_BYTES else raw.strip()
    if not candidate or not candidate.strip():
        raise KeyVaultError(f"External wrap key from {source_label} is empty")
    if len(candidate) < MIN_EXTERNAL_WRAP_KEY_BYTES:
        raise KeyVaultError(
            f"External wrap key from {source_label} must be at least "
            f"{MIN_EXTERNAL_WRAP_KEY_BYTES} bytes (256 bits), got {len(candidate)} bytes"
        )
    return candidate


def _forbidden_colocation_roots(
    vault_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> list[Path]:
    """Identify vault and sentinel-data roots where an external wrap key must not reside."""
    roots: list[Path] = []
    if vault_dir is not None:
        v_resolved = Path(vault_dir).expanduser().resolve()
        roots.append(v_resolved)
        if v_resolved.name == "key_vault" and v_resolved.parent.name == "secrets":
            roots.append(v_resolved.parent)
        for parent in v_resolved.parents:
            if parent.name == "sentinel-data":
                roots.append(parent)
                break
    if data_dir is not None:
        roots.append(Path(data_dir).expanduser().resolve())
    deduped: list[Path] = []
    for root in roots:
        if root not in deduped:
            deduped.append(root)
    return deduped


class VaultWrapProvider(ABC):
    """Abstract custody provider that wraps and unwraps KeyVault sealed state."""

    backend_type: str
    custody_assurance: CustodyAssurance

    @property
    @abstractmethod
    def tpm_sealed_active(self) -> bool:
        """True ONLY when real or injected TPM 2.0 ESAPI seal/unseal actually succeeded."""

    @property
    @abstractmethod
    def wrap_key_separated(self) -> bool:
        """True when wrapping secret custody is separated from host-id + sentinel-data."""

    @abstractmethod
    def derive_wrap_key(self, salt: bytes) -> bytes:
        """Derive a 32-byte AES-256-GCM wrapping key for ``salt``."""

    @abstractmethod
    def seal_blob(
        self,
        plaintext: bytes,
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> dict[str, Any]:
        """Seal ``plaintext`` under this provider's custody boundary bound to ``aad``."""

    @abstractmethod
    def unseal_blob(
        self,
        sealed: dict[str, Any],
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> bytes:
        """Unseal a sealed envelope dict bound to ``aad`` or raise :class:`KeyVaultError`."""

    @abstractmethod
    def status(self) -> dict[str, Any]:
        """Return honest, serializable custody telemetry for this provider."""

    def clear_cached_keys(self) -> None:
        """Zeroize any ephemeral or cached key material held by this provider."""


class TPM2WrapProvider(VaultWrapProvider):
    """TPM 2.0 ESAPI primary + PCR (0, 7) sealing provider with injectable backend hook."""

    backend_type: str = "tpm2_pcr_sealed"
    custody_assurance: CustodyAssurance = "hardware_tpm2"

    def __init__(
        self,
        *,
        pcr_indices: Sequence[int] = DEFAULT_TPM_PCRS,
        tpm_backend: TPM2Backend | None = None,
        device_path: str | None = None,
    ) -> None:
        self.pcr_indices: tuple[int, ...] = tuple(int(i) for i in pcr_indices)
        if not self.pcr_indices:
            raise ValueError("TPM2WrapProvider requires at least one PCR index")
        self._tpm_backend: TPM2Backend | None = (
            tpm_backend if tpm_backend is not None else _detect_pytss_backend(device_path)
        )
        self._tpm_sealed_active: bool = False
        self._cached_root_blob: dict[str, Any] | None = None

    @property
    def is_available(self) -> bool:
        return self._tpm_backend is not None

    @property
    def tpm_sealed_active(self) -> bool:
        return bool(self._tpm_sealed_active)

    @property
    def wrap_key_separated(self) -> bool:
        return bool(self._tpm_sealed_active)

    def _require_backend(self) -> TPM2Backend:
        if self._tpm_backend is None:
            self._tpm_sealed_active = False
            raise KeyVaultError(
                "TPM 2.0 ESAPI backend is unavailable (requires /dev/tpmrm0 + tpm2_pytss)"
            )
        return self._tpm_backend

    def derive_wrap_key(self, salt: bytes) -> bytes:
        backend = self._require_backend()
        if self._cached_root_blob is None:
            root_seed = bytearray(secrets.token_bytes(32))
            try:
                self._cached_root_blob = backend.seal(
                    bytes(root_seed), pcr_indices=self.pcr_indices
                )
            except Exception as exc:
                self._tpm_sealed_active = False
                raise KeyVaultError(f"TPM 2.0 PCR seal failed: {exc}") from exc
            finally:
                zeroize_bytearray(root_seed)
        try:
            unsealed = bytearray(
                backend.unseal(self._cached_root_blob, pcr_indices=self.pcr_indices)
            )
        except Exception as exc:
            self._tpm_sealed_active = False
            raise KeyVaultError(f"TPM 2.0 PCR {self.pcr_indices} unseal refused: {exc}") from exc
        try:
            self._tpm_sealed_active = True
            return _hkdf_sha256(bytes(unsealed), salt, VAULT_WRAP_INFO, 32)
        finally:
            zeroize_bytearray(unsealed)

    def seal_blob(
        self,
        plaintext: bytes,
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> dict[str, Any]:
        backend = self._require_backend()
        effective_salt = salt if salt is not None else secrets.token_bytes(32)
        ephemeral_key = bytearray(secrets.token_bytes(32))
        aead_key: bytearray | None = None
        verify_key: bytearray | None = None
        try:
            try:
                tpm_blob = backend.seal(
                    bytes(ephemeral_key),
                    pcr_indices=self.pcr_indices,
                    aad=aad,
                )
                verify_key = bytearray(
                    backend.unseal(
                        tpm_blob,
                        pcr_indices=self.pcr_indices,
                        aad=aad,
                    )
                )
            except Exception as exc:
                self._tpm_sealed_active = False
                raise KeyVaultError(
                    f"TPM 2.0 ESAPI PCR {self.pcr_indices} seal/unseal verification failed: {exc}"
                ) from exc

            if not hmac.compare_digest(bytes(verify_key), bytes(ephemeral_key)):
                self._tpm_sealed_active = False
                raise KeyVaultError("TPM 2.0 ESAPI seal/unseal round-trip mismatch")

            aead_key = bytearray(
                _hkdf_sha256(bytes(ephemeral_key), effective_salt, VAULT_WRAP_INFO, 32)
            )
            nonce = secrets.token_bytes(12)
            ciphertext = AESGCM(bytes(aead_key)).encrypt(nonce, plaintext, aad)
            self._tpm_sealed_active = True

            result: dict[str, Any] = {
                "wrap_scheme": "tpm2_pcr_sealed_v1",
                "pcr_indices": list(self.pcr_indices),
                "tpm_blob": tpm_blob,
                "nonce_b64": base64.b64encode(nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            }
            if salt is None:
                result["salt_b64"] = base64.b64encode(effective_salt).decode("ascii")
            return result
        finally:
            zeroize_bytearray(ephemeral_key)
            zeroize_bytearray(verify_key)
            zeroize_bytearray(aead_key)

    def unseal_blob(
        self,
        sealed: dict[str, Any],
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> bytes:
        backend = self._require_backend()
        tpm_blob = sealed.get("tpm_blob")
        if not isinstance(tpm_blob, dict):
            self._tpm_sealed_active = False
            raise KeyVaultError("Sealed vault state does not contain a TPM 2.0 sealed blob")

        raw_pcrs = sealed.get("pcr_indices")
        pcr_indices = (
            tuple(int(i) for i in raw_pcrs)
            if isinstance(raw_pcrs, (list, tuple)) and raw_pcrs
            else self.pcr_indices
        )
        effective_salt = (
            base64.b64decode(sealed["salt_b64"]) if "salt_b64" in sealed else salt
        )
        if effective_salt is None:
            raise KeyVaultError("Missing salt for TPM2WrapProvider unseal")

        ephemeral_key: bytearray | None = None
        aead_key: bytearray | None = None
        try:
            try:
                ephemeral_key = bytearray(
                    backend.unseal(tpm_blob, pcr_indices=pcr_indices, aad=aad)
                )
            except Exception as exc:
                self._tpm_sealed_active = False
                raise KeyVaultError(
                    f"TPM 2.0 PCR {pcr_indices} unseal refused: {exc}"
                ) from exc

            aead_key = bytearray(
                _hkdf_sha256(bytes(ephemeral_key), effective_salt, VAULT_WRAP_INFO, 32)
            )
            nonce = base64.b64decode(sealed["nonce_b64"])
            ciphertext = base64.b64decode(sealed["ciphertext_b64"])
            plaintext = AESGCM(bytes(aead_key)).decrypt(nonce, ciphertext, aad)
            self._tpm_sealed_active = True
            return plaintext
        except KeyVaultError:
            raise
        except Exception as exc:
            self._tpm_sealed_active = False
            raise KeyVaultError(f"Failed to unseal TPM 2.0 AEAD payload: {exc}") from exc
        finally:
            zeroize_bytearray(ephemeral_key)
            zeroize_bytearray(aead_key)

    def status(self) -> dict[str, Any]:
        return {
            "backend_type": self.backend_type,
            "custody_assurance": self.custody_assurance,
            "tpm_sealed_active": self.tpm_sealed_active,
            "wrap_key_separated": self.wrap_key_separated,
            "tpm_available": self.is_available,
            "pcr_indices": list(self.pcr_indices),
        }

    def clear_cached_keys(self) -> None:
        self._cached_root_blob = None


class ExternalSecretWrapProvider(VaultWrapProvider):
    """External secret / KMS wrapping provider kept strictly outside ``sentinel-data``."""

    backend_type: str = "external_secret_kek"
    custody_assurance: CustodyAssurance = "external_secret_kms"

    def __init__(
        self,
        *,
        key_file: str | Path | None = None,
        secret_bytes: bytes | str | None = None,
        kms_unwrap_fn: Callable[[bytes], bytes] | None = None,
        kms_context: bytes = b"sentinel-vault-kek-v1",
        bind_machine_id: bool | None = None,
        vault_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
        environment: str | None = None,
    ) -> None:
        self._key_file: Path | None = None
        self._secret_buf: bytearray | None = None
        self._kms_unwrap_fn: Callable[[bytes], bytes] | None = None
        self._kms_context: bytes = kms_context
        self._colocated: bool = False

        if bind_machine_id is None:
            env_bind = os.environ.get("SENTINEL_VAULT_BIND_MACHINE_ID", "true").strip().lower()
            self.bind_machine_id = env_bind not in {"0", "false", "no", "off"}
        else:
            self.bind_machine_id = bool(bind_machine_id)

        if kms_unwrap_fn is not None:
            if not callable(kms_unwrap_fn):
                raise KeyVaultError("kms_unwrap_fn must be callable")
            self._kms_unwrap_fn = kms_unwrap_fn
            self.key_source = "kms_callback"
        elif key_file is not None:
            self._key_file = Path(key_file).expanduser()
            self.key_source = "key_file"
            self._read_key_file_validated()
        elif secret_bytes is not None:
            raw_secret = (
                secret_bytes.encode("utf-8") if isinstance(secret_bytes, str) else bytes(secret_bytes)
            )
            normalized = _normalize_external_secret_bytes(raw_secret, source_label="secret_bytes")
            self._secret_buf = bytearray(normalized)
            self.key_source = "direct_secret"
        else:
            env_file = (os.environ.get("SENTINEL_VAULT_WRAP_KEY_FILE") or "").strip()
            env_secret = os.environ.get("SENTINEL_VAULT_WRAP_KEY") or ""
            if env_file:
                self._key_file = Path(env_file).expanduser()
                self.key_source = "key_file"
                self._read_key_file_validated()
            elif env_secret:
                normalized = _normalize_external_secret_bytes(
                    env_secret.encode("utf-8"),
                    source_label="SENTINEL_VAULT_WRAP_KEY",
                )
                self._secret_buf = bytearray(normalized)
                self.key_source = "env_secret"
            else:
                raise KeyVaultError(
                    "ExternalSecretWrapProvider requires key_file, secret_bytes, kms_unwrap_fn, "
                    "SENTINEL_VAULT_WRAP_KEY_FILE, or SENTINEL_VAULT_WRAP_KEY"
                )

        if vault_dir is not None or data_dir is not None:
            self.validate_separation(
                vault_dir=vault_dir,
                data_dir=data_dir,
                environment=environment,
            )

    @property
    def tpm_sealed_active(self) -> bool:
        return False

    @property
    def wrap_key_separated(self) -> bool:
        return not self._colocated

    @property
    def colocated_warning(self) -> bool:
        return self._colocated

    def _read_key_file_validated(self) -> bytes:
        assert self._key_file is not None
        if not self._key_file.is_file():
            raise KeyVaultError(
                f"External vault wrap key file does not exist or is not a regular file: {self._key_file}"
            )
        try:
            raw = self._key_file.read_bytes()
        except OSError as exc:
            raise KeyVaultError(
                f"Unable to read external vault wrap key file {self._key_file}: {exc}"
            ) from exc
        return _normalize_external_secret_bytes(
            raw, source_label=f"SENTINEL_VAULT_WRAP_KEY_FILE ({self._key_file})"
        )

    @staticmethod
    def is_path_colocated(
        key_file: str | Path,
        *,
        vault_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
    ) -> Path | None:
        """Return the matched vault/data root if ``key_file`` is co-located inside it, else None."""
        key_resolved = Path(key_file).expanduser().resolve()
        for root in _forbidden_colocation_roots(vault_dir=vault_dir, data_dir=data_dir):
            if key_resolved == root or key_resolved.is_relative_to(root):
                return root
        return None

    def validate_separation(
        self,
        *,
        vault_dir: str | Path | None = None,
        data_dir: str | Path | None = None,
        environment: str | None = None,
    ) -> bool:
        """Verify key_file is NOT inside vault_dir or sentinel-data; refuse in production."""
        if self._key_file is None:
            return True
        matched_root = self.is_path_colocated(
            self._key_file, vault_dir=vault_dir, data_dir=data_dir
        )
        if matched_root is None:
            self._colocated = False
            return True

        self._colocated = True
        env_mode = (
            environment
            or os.environ.get("SENTINEL_ENVIRONMENT")
            or os.environ.get("SENTINEL_ENV")
            or ""
        ).strip().lower()
        msg = (
            f"External vault wrap key file {self._key_file} is co-located inside "
            f"{matched_root}; store it strictly outside sentinel-data (e.g., /run/secrets/vault_wrap_key)"
        )
        logger.warning(msg)
        if env_mode == "production":
            raise KeyVaultError(msg)
        return False

    def _load_external_secret_into_bytearray(self) -> bytearray:
        if self._kms_unwrap_fn is not None:
            try:
                raw = self._kms_unwrap_fn(self._kms_context)
            except Exception as exc:
                raise KeyVaultError(f"KMS wrap key unwrap callback failed: {exc}") from exc
            if not isinstance(raw, (bytes, bytearray)):
                raise KeyVaultError("kms_unwrap_fn must return bytes")
            normalized = _normalize_external_secret_bytes(
                bytes(raw), source_label="kms_unwrap_fn"
            )
            return bytearray(normalized)
        if self._key_file is not None:
            return bytearray(self._read_key_file_validated())
        if self._secret_buf is not None and any(b != 0 for b in self._secret_buf):
            return bytearray(self._secret_buf)
        raise KeyVaultError("External wrap key material has been zeroized or is unavailable")

    def derive_wrap_key(self, salt: bytes) -> bytes:
        ext_secret = self._load_external_secret_into_bytearray()
        ikm = bytearray(b"sentinel-ext-kek-v1:")
        try:
            ikm.extend(ext_secret)
            if self.bind_machine_id:
                ikm.extend(b"|machine:")
                ikm.extend(_read_machine_binding())
            return _hkdf_sha256(bytes(ikm), salt, VAULT_WRAP_INFO, 32)
        finally:
            zeroize_bytearray(ext_secret)
            zeroize_bytearray(ikm)

    def seal_blob(
        self,
        plaintext: bytes,
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> dict[str, Any]:
        effective_salt = salt if salt is not None else secrets.token_bytes(32)
        wrap_key = bytearray(self.derive_wrap_key(effective_salt))
        try:
            nonce = secrets.token_bytes(12)
            ciphertext = AESGCM(bytes(wrap_key)).encrypt(nonce, plaintext, aad)
            result: dict[str, Any] = {
                "wrap_scheme": "aes256gcm_external_kek_v1",
                "machine_bound": self.bind_machine_id,
                "key_source": self.key_source,
                "nonce_b64": base64.b64encode(nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            }
            if salt is None:
                result["salt_b64"] = base64.b64encode(effective_salt).decode("ascii")
            return result
        finally:
            zeroize_bytearray(wrap_key)

    def unseal_blob(
        self,
        sealed: dict[str, Any],
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> bytes:
        effective_salt = (
            base64.b64decode(sealed["salt_b64"]) if "salt_b64" in sealed else salt
        )
        if effective_salt is None:
            raise KeyVaultError("Missing salt for ExternalSecretWrapProvider unseal")
        wrap_key = bytearray(self.derive_wrap_key(effective_salt))
        try:
            nonce = base64.b64decode(sealed["nonce_b64"])
            ciphertext = base64.b64decode(sealed["ciphertext_b64"])
            return AESGCM(bytes(wrap_key)).decrypt(nonce, ciphertext, aad)
        except Exception as exc:
            raise KeyVaultError(f"Failed to unseal KeyVault AEAD state: {exc}") from exc
        finally:
            zeroize_bytearray(wrap_key)

    def status(self) -> dict[str, Any]:
        return {
            "backend_type": self.backend_type,
            "custody_assurance": self.custody_assurance,
            "tpm_sealed_active": False,
            "wrap_key_separated": self.wrap_key_separated,
            "key_source": self.key_source,
            "bind_machine_id": self.bind_machine_id,
            "colocated_warning": self._colocated,
        }

    def clear_cached_keys(self) -> None:
        if self._secret_buf is not None:
            zeroize_bytearray(self._secret_buf)


class HostBoundSoftwareWrapProvider(VaultWrapProvider):
    """Explicit fallback provider bound solely to host machine-id + vault salt.

    Preserves 100% backward compatibility with legacy v1 sealed vaults while
    honestly declaring ``custody_assurance="host_bound_only"`` and
    ``wrap_key_separated=False``.
    """

    backend_type: str = "host_bound_software_ratchet"
    custody_assurance: CustodyAssurance = "host_bound_only"

    @property
    def tpm_sealed_active(self) -> bool:
        return False

    @property
    def wrap_key_separated(self) -> bool:
        return False

    def derive_wrap_key(self, salt: bytes) -> bytes:
        return _hkdf_sha256(
            _read_machine_binding(),
            salt,
            VAULT_WRAP_INFO,
            32,
        )

    def seal_blob(
        self,
        plaintext: bytes,
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> dict[str, Any]:
        effective_salt = salt if salt is not None else secrets.token_bytes(32)
        wrap_key = bytearray(self.derive_wrap_key(effective_salt))
        try:
            nonce = secrets.token_bytes(12)
            ciphertext = AESGCM(bytes(wrap_key)).encrypt(nonce, plaintext, aad)
            result: dict[str, Any] = {
                "wrap_scheme": "aes256gcm_host_bound_v1",
                "nonce_b64": base64.b64encode(nonce).decode("ascii"),
                "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
            }
            if salt is None:
                result["salt_b64"] = base64.b64encode(effective_salt).decode("ascii")
            return result
        finally:
            zeroize_bytearray(wrap_key)

    def unseal_blob(
        self,
        sealed: dict[str, Any],
        aad: bytes,
        *,
        salt: bytes | None = None,
    ) -> bytes:
        effective_salt = (
            base64.b64decode(sealed["salt_b64"]) if "salt_b64" in sealed else salt
        )
        if effective_salt is None:
            raise KeyVaultError("Missing salt for HostBoundSoftwareWrapProvider unseal")
        wrap_key = bytearray(self.derive_wrap_key(effective_salt))
        try:
            nonce = base64.b64decode(sealed["nonce_b64"])
            ciphertext = base64.b64decode(sealed["ciphertext_b64"])
            return AESGCM(bytes(wrap_key)).decrypt(nonce, ciphertext, aad)
        except Exception as exc:
            raise KeyVaultError(f"Failed to unseal KeyVault AEAD state: {exc}") from exc
        finally:
            zeroize_bytearray(wrap_key)

    def status(self) -> dict[str, Any]:
        return {
            "backend_type": self.backend_type,
            "custody_assurance": self.custody_assurance,
            "tpm_sealed_active": False,
            "wrap_key_separated": False,
        }


def select_default_wrap_provider(
    *,
    vault_dir: Path | None = None,
    environment: str | None = None,
) -> VaultWrapProvider:
    """Auto-select strongest available wrap custody provider.

    Priority: ``TPM2WrapProvider`` -> ``ExternalSecretWrapProvider`` ->
    ``HostBoundSoftwareWrapProvider``.
    """
    _, tpm_esapi_available = probe_tpm2_capability()
    if tpm_esapi_available:
        tpm_provider = TPM2WrapProvider()
        if tpm_provider.is_available:
            return tpm_provider

    env_file = (os.environ.get("SENTINEL_VAULT_WRAP_KEY_FILE") or "").strip()
    env_key = os.environ.get("SENTINEL_VAULT_WRAP_KEY") or ""
    if env_file or env_key:
        return ExternalSecretWrapProvider(
            vault_dir=vault_dir,
            environment=environment,
        )

    return HostBoundSoftwareWrapProvider()


def _public_record_from_pub(
    pub: ed25519.Ed25519PublicKey,
    *,
    vault_id: str,
    epoch_id: int,
    backend_type: str,
    prev_fingerprint: str,
    sealed_at: str | None = None,
) -> EpochPublicRecord:
    raw_pub = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pem_pub = pub.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    fingerprint = hashlib.sha256(pem_pub.encode("utf-8")).hexdigest()
    return EpochPublicRecord(
        vault_id=vault_id,
        epoch_id=epoch_id,
        backend_type=backend_type,
        public_key_b64=base64.b64encode(raw_pub).decode("ascii"),
        public_key_pem=pem_pub,
        public_key_fingerprint=fingerprint,
        prev_epoch_fingerprint=prev_fingerprint,
        sealed_at=sealed_at or datetime.now(timezone.utc).isoformat(),
    )


class KeyVault:
    """Forward-secure ratcheted Ed25519 key vault with explicit custody wrap providers."""

    def __init__(
        self,
        key_dir: str | Path | None = None,
        wrap_provider: VaultWrapProvider | None = None,
    ) -> None:
        resolved_dir = Path(key_dir) if key_dir is not None else default_key_vault_dir()
        self.key_dir = resolved_dir
        self._lock = threading.RLock()

        tpm_dev, _tpm_esapi_available = probe_tpm2_capability()
        self.tpm_device_present = tpm_dev

        self._persistent = self._ensure_dir()
        env_mode = (
            os.environ.get("SENTINEL_ENVIRONMENT")
            or os.environ.get("SENTINEL_ENV")
            or ""
        ).strip().lower()
        if env_mode == "production" and not self._persistent:
            raise KeyVaultError(
                f"KeyVault persistence is required in production, but {self.key_dir} is not writable"
            )

        if wrap_provider is not None:
            if not isinstance(wrap_provider, VaultWrapProvider):
                raise KeyVaultError("wrap_provider must be a VaultWrapProvider instance")
            if isinstance(wrap_provider, ExternalSecretWrapProvider):
                wrap_provider.validate_separation(
                    vault_dir=self.key_dir,
                    environment=env_mode,
                )
            self._wrap_provider: VaultWrapProvider = wrap_provider
        else:
            self._wrap_provider = select_default_wrap_provider(
                vault_dir=self.key_dir,
                environment=env_mode,
            )

        self._vault_salt = self._load_or_create_salt()
        self.vault_id = hashlib.sha256(self._vault_salt).hexdigest()[:16]

        self._epoch_seed = bytearray(32)
        self._appliance_mac_root = bytearray(32)
        self._mlocked = False
        self._epoch_id = 0
        self._epoch_ledger: dict[int, EpochPublicRecord] = {}
        self._current_public_key: ed25519.Ed25519PublicKey | None = None
        self._sealed_mtime_ns: int | None = None

        with self._file_lock():
            self._initialize_or_unseal()

    @property
    def wrap_provider(self) -> VaultWrapProvider:
        return self._wrap_provider

    @property
    def backend_type(self) -> str:
        return self._wrap_provider.backend_type

    @property
    def custody_assurance(self) -> CustodyAssurance:
        return self._wrap_provider.custody_assurance

    @property
    def tpm_sealed_active(self) -> bool:
        return bool(self._wrap_provider.tpm_sealed_active)

    @property
    def wrap_key_separated(self) -> bool:
        return bool(self._wrap_provider.wrap_key_separated)

    def status(self) -> dict[str, Any]:
        """Return honest KeyVault custody and sealing telemetry."""
        with self._lock:
            return {
                "vault_id": self.vault_id,
                "epoch_id": self._epoch_id,
                "backend_type": self.backend_type,
                "custody_assurance": self.custody_assurance,
                "tpm_device_present": self.tpm_device_present,
                "tpm_sealed_active": self.tpm_sealed_active,
                "wrap_key_separated": self.wrap_key_separated,
                "mlocked": self._mlocked,
                "persistent": self._persistent,
                "provider": self._wrap_provider.status(),
            }

    @contextmanager
    def _file_lock(self):
        if not self._persistent:
            yield
            return
        lock_path = self.key_dir / ".vault.lock"
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def _sync_from_disk_if_rotated_locked(self) -> None:
        """Reload sealed state and zeroize stale epoch seed if another process rotated epochs."""
        if not self._persistent:
            return
        sealed_path = self.key_dir / SEALED_STATE_FILENAME
        try:
            st = sealed_path.stat()
        except OSError:
            return
        if self._sealed_mtime_ns is not None and st.st_mtime_ns == self._sealed_mtime_ns:
            return
        with self._file_lock():
            try:
                st = sealed_path.stat()
            except OSError:
                return
            if self._sealed_mtime_ns is not None and st.st_mtime_ns == self._sealed_mtime_ns:
                return
            old_seed = self._epoch_seed
            if self._mlocked:
                _try_munlock(old_seed)
            self._epoch_seed = bytearray(32)
            self._initialize_or_unseal()
            zeroize_bytearray(old_seed)

    def _ensure_dir(self) -> bool:
        try:
            self.key_dir.mkdir(parents=True, exist_ok=True)
            probe = self.key_dir / f".probe_{os.getpid()}_{secrets.token_hex(4)}"
            probe.write_bytes(b"ok")
            probe.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def _load_or_create_salt(self) -> bytes:
        if not self._persistent:
            return secrets.token_bytes(32)
        salt_path = self.key_dir / MASTER_SALT_FILENAME
        if salt_path.is_file():
            raw = salt_path.read_bytes()
            if len(raw) == 32:
                return raw
        salt = secrets.token_bytes(32)
        _atomic_write_private(salt_path, salt)
        return salt

    def _load_ledger_disk(self) -> dict[int, EpochPublicRecord]:
        if not self._persistent:
            return {}
        ledger_path = self.key_dir / EPOCH_LEDGER_FILENAME
        if not ledger_path.is_file():
            return {}
        try:
            data = json.loads(ledger_path.read_text(encoding="utf-8"))
            entries = data.get("epochs", [])
            loaded: dict[int, EpochPublicRecord] = {}
            for item in entries:
                rec = EpochPublicRecord(**item)
                loaded[rec.epoch_id] = rec
            return loaded
        except Exception as exc:
            raise KeyVaultError(f"Corrupted epoch public key ledger: {exc}") from exc

    def _save_ledger_disk(self) -> None:
        if not self._persistent:
            return
        ledger_path = self.key_dir / EPOCH_LEDGER_FILENAME
        ordered = [asdict(self._epoch_ledger[eid]) for eid in sorted(self._epoch_ledger)]
        payload = json.dumps(
            {"schema_version": 1, "vault_id": self.vault_id, "epochs": ordered},
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
        _atomic_write_private(ledger_path, payload)

    def _aad_for_epoch(self, epoch_id: int) -> bytes:
        return f"sentinel-key-vault-v1|{self.vault_id}|epoch:{epoch_id}".encode("ascii")

    def _build_sealed_envelope(
        self,
        provider: VaultWrapProvider,
        plaintext: bytes,
        *,
        epoch_id: int,
        rewrapped_from: str | None = None,
    ) -> dict[str, Any]:
        aad = self._aad_for_epoch(epoch_id)
        sealed_blob = provider.seal_blob(plaintext, aad, salt=self._vault_salt)
        envelope: dict[str, Any] = {
            "schema_version": 2,
            "vault_id": self.vault_id,
            "backend_type": provider.backend_type,
            "wrap_backend": provider.backend_type,
            "custody_assurance": provider.custody_assurance,
            "wrap_key_separated": bool(provider.wrap_key_separated),
            "epoch_id": epoch_id,
            "sealed_at": datetime.now(timezone.utc).isoformat(),
            **sealed_blob,
        }
        if rewrapped_from is not None:
            envelope["rewrapped_from"] = rewrapped_from
        return envelope

    def _seal_current_state(self) -> None:
        if not self._persistent:
            return
        sealed_path = self.key_dir / SEALED_STATE_FILENAME
        plaintext = bytearray(64)
        plaintext[:32] = self._epoch_seed
        plaintext[32:] = self._appliance_mac_root
        try:
            envelope = self._build_sealed_envelope(
                self._wrap_provider,
                bytes(plaintext),
                epoch_id=self._epoch_id,
            )
            _atomic_write_private(
                sealed_path,
                json.dumps(envelope, indent=2, sort_keys=True).encode("utf-8"),
            )
            try:
                self._sealed_mtime_ns = sealed_path.stat().st_mtime_ns
            except OSError:
                self._sealed_mtime_ns = None
        finally:
            zeroize_bytearray(plaintext)

    def _derive_epoch_public_key(self) -> ed25519.Ed25519PublicKey:
        sign_seed = bytearray(
            hmac.new(bytes(self._epoch_seed), EPOCH_SIGN_DOMAIN, hashlib.sha256).digest()
        )
        try:
            priv = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(sign_seed))
            return priv.public_key()
        finally:
            zeroize_bytearray(sign_seed)

    def _initialize_or_unseal(self) -> None:
        self._epoch_ledger = self._load_ledger_disk()
        sealed_path = self.key_dir / SEALED_STATE_FILENAME
        legacy_pem_path = self.key_dir / LEGACY_PEM_FILENAME

        if self._persistent and sealed_path.is_file():
            try:
                envelope = json.loads(sealed_path.read_text(encoding="utf-8"))
                epoch_id = int(envelope["epoch_id"])
                raw = bytearray(
                    self._wrap_provider.unseal_blob(
                        envelope,
                        self._aad_for_epoch(epoch_id),
                        salt=self._vault_salt,
                    )
                )
            except KeyVaultError:
                raise
            except Exception as exc:
                raise KeyVaultError(f"Failed to unseal KeyVault AEAD state: {exc}") from exc
            try:
                if len(raw) != 64:
                    raise KeyVaultError("Invalid unsealed KeyVault payload size")
                self._epoch_id = epoch_id
                self._epoch_seed[:] = raw[:32]
                self._appliance_mac_root[:] = raw[32:]
            finally:
                zeroize_bytearray(raw)

            if legacy_pem_path.exists():
                _shred_file(legacy_pem_path)

            self._mlocked = _try_mlock(self._epoch_seed)
            pub = self._derive_epoch_public_key()
            self._current_public_key = pub
            try:
                self._sealed_mtime_ns = sealed_path.stat().st_mtime_ns
            except OSError:
                self._sealed_mtime_ns = None
            if self._epoch_id not in self._epoch_ledger:
                prev_fp = (
                    self._epoch_ledger[self._epoch_id - 1].public_key_fingerprint
                    if (self._epoch_id - 1) in self._epoch_ledger
                    else "0" * 64
                )
                self._epoch_ledger[self._epoch_id] = _public_record_from_pub(
                    pub,
                    vault_id=self.vault_id,
                    epoch_id=self._epoch_id,
                    backend_type=self.backend_type,
                    prev_fingerprint=prev_fp,
                )
                self._save_ledger_disk()
            return

        # Migrate and shred any legacy plaintext PEM file if present.
        if self._persistent and legacy_pem_path.is_file():
            try:
                pem_bytes = legacy_pem_path.read_bytes()
                legacy_priv = serialization.load_pem_private_key(pem_bytes, password=None)
                if isinstance(legacy_priv, ed25519.Ed25519PrivateKey):
                    legacy_pub = legacy_priv.public_key()
                    rec0 = _public_record_from_pub(
                        legacy_pub,
                        vault_id=self.vault_id,
                        epoch_id=0,
                        backend_type="legacy_pem_migrated",
                        prev_fingerprint="0" * 64,
                    )
                    self._epoch_ledger[0] = rec0
                    raw_seed = bytearray(
                        legacy_priv.private_bytes(
                            encoding=serialization.Encoding.Raw,
                            format=serialization.PrivateFormat.Raw,
                            encryption_algorithm=serialization.NoEncryption(),
                        )
                    )
                    try:
                        next_seed = hmac.new(
                            bytes(raw_seed), LEGACY_MIGRATE_DOMAIN, hashlib.sha256
                        ).digest()
                        self._epoch_seed[:] = next_seed
                    finally:
                        zeroize_bytearray(raw_seed)
                    self._appliance_mac_root[:] = secrets.token_bytes(32)
                    self._epoch_id = 1
                    _shred_file(legacy_pem_path)
                    self._mlocked = _try_mlock(self._epoch_seed)
                    pub1 = self._derive_epoch_public_key()
                    self._current_public_key = pub1
                    self._epoch_ledger[1] = _public_record_from_pub(
                        pub1,
                        vault_id=self.vault_id,
                        epoch_id=1,
                        backend_type=self.backend_type,
                        prev_fingerprint=rec0.public_key_fingerprint,
                    )
                    self._seal_current_state()
                    self._save_ledger_disk()
                    return
            except Exception as exc:
                logger.warning("Legacy PEM migration failed (%s); initializing fresh vault", exc)
                _shred_file(legacy_pem_path)

        # Fresh genesis initialization at epoch 0.
        self._epoch_id = 0
        self._epoch_seed[:] = secrets.token_bytes(32)
        self._appliance_mac_root[:] = secrets.token_bytes(32)
        self._mlocked = _try_mlock(self._epoch_seed)
        pub = self._derive_epoch_public_key()
        self._current_public_key = pub
        self._epoch_ledger[0] = _public_record_from_pub(
            pub,
            vault_id=self.vault_id,
            epoch_id=0,
            backend_type=self.backend_type,
            prev_fingerprint="0" * 64,
        )
        self._seal_current_state()
        self._save_ledger_disk()

    @property
    def current_epoch_id(self) -> int:
        with self._lock:
            self._sync_from_disk_if_rotated_locked()
            return self._epoch_id

    @property
    def public_key(self) -> ed25519.Ed25519PublicKey:
        with self._lock:
            self._sync_from_disk_if_rotated_locked()
            if self._current_public_key is None:
                raise KeyVaultError("KeyVault public key is not initialized")
            return self._current_public_key

    @property
    def public_key_pem(self) -> str:
        with self._lock:
            return self._epoch_ledger[self._epoch_id].public_key_pem

    @property
    def public_key_b64(self) -> str:
        with self._lock:
            return self._epoch_ledger[self._epoch_id].public_key_b64

    @property
    def public_key_fingerprint(self) -> str:
        with self._lock:
            return self._epoch_ledger[self._epoch_id].public_key_fingerprint

    def inspect_active_seed_reference(self) -> bytearray:
        """Return direct reference to the active mutable seed buffer (for zeroization tests)."""
        return self._epoch_seed

    def _refresh_ledger_from_disk_locked(self) -> None:
        """Reload public epoch ledger from disk so cross-container rotations are visible."""
        if not self._persistent:
            return
        try:
            disk_epochs = self._load_ledger_disk()
        except KeyVaultError:
            return
        for eid, rec in disk_epochs.items():
            self._epoch_ledger[eid] = rec

    def get_epoch_record(self, epoch_id: int | None = None) -> EpochPublicRecord | None:
        with self._lock:
            target = self._epoch_id if epoch_id is None else int(epoch_id)
            rec = self._epoch_ledger.get(target)
            if rec is None:
                self._refresh_ledger_from_disk_locked()
                rec = self._epoch_ledger.get(target)
            return rec

    def get_epoch_public_key_pem(self, epoch_id: int | None = None) -> str | None:
        rec = self.get_epoch_record(epoch_id)
        return rec.public_key_pem if rec is not None else None

    def is_enrolled_public_key_pem(
        self,
        public_key_pem: str,
        *,
        epoch_id: int | None = None,
        expected_fingerprint: str | None = None,
    ) -> bool:
        """Confirm ``public_key_pem`` matches an enrolled epoch in this appliance's ledger."""
        try:
            loaded = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
            if not isinstance(loaded, ed25519.Ed25519PublicKey):
                return False
            canonical_pem = loaded.public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            ).decode("utf-8")
            fp = hashlib.sha256(canonical_pem.encode("utf-8")).hexdigest()
        except Exception:
            return False

        if expected_fingerprint is not None and not hmac.compare_digest(
            fp, expected_fingerprint.lower()
        ):
            return False

        with self._lock:
            if epoch_id is not None:
                rec = self._epoch_ledger.get(int(epoch_id))
                if rec is None:
                    self._refresh_ledger_from_disk_locked()
                    rec = self._epoch_ledger.get(int(epoch_id))
                return rec is not None and hmac.compare_digest(
                    rec.public_key_fingerprint.lower(), fp
                )

            if any(
                hmac.compare_digest(r.public_key_fingerprint.lower(), fp)
                for r in self._epoch_ledger.values()
            ):
                return True
            self._refresh_ledger_from_disk_locked()
            return any(
                hmac.compare_digest(r.public_key_fingerprint.lower(), fp)
                for r in self._epoch_ledger.values()
            )

    def list_epochs(self) -> list[EpochPublicRecord]:
        with self._lock:
            self._refresh_ledger_from_disk_locked()
            return [self._epoch_ledger[eid] for eid in sorted(self._epoch_ledger)]

    def rotate_epoch(self) -> EpochPublicRecord:
        """One-way ratchet ``S_{e+1} = HMAC-SHA256(S_e, 'sentinel-epoch-next-v1')`` and zeroize ``S_e``."""
        with self._lock, self._file_lock():
            self._sync_from_disk_if_rotated_locked()
            old_seed_ref = self._epoch_seed
            prev_fp = self._epoch_ledger[self._epoch_id].public_key_fingerprint
            next_seed = bytearray(
                hmac.new(bytes(old_seed_ref), EPOCH_NEXT_DOMAIN, hashlib.sha256).digest()
            )
            if self._mlocked:
                _try_munlock(old_seed_ref)
            # Zeroize old seed bytearray in-place before advancing reference!
            zeroize_bytearray(old_seed_ref)

            self._epoch_seed = next_seed
            self._mlocked = _try_mlock(self._epoch_seed)
            self._epoch_id += 1

            pub = self._derive_epoch_public_key()
            self._current_public_key = pub
            record = _public_record_from_pub(
                pub,
                vault_id=self.vault_id,
                epoch_id=self._epoch_id,
                backend_type=self.backend_type,
                prev_fingerprint=prev_fp,
            )
            self._epoch_ledger[self._epoch_id] = record
            self._seal_current_state()
            self._save_ledger_disk()
            return record

    def sign_bytes(self, data: bytes) -> bytes:
        """Sign data with transient epoch Ed25519 key ``k_e`` and immediately zeroize ``k_e``."""
        with self._lock:
            self._sync_from_disk_if_rotated_locked()
            sign_seed = bytearray(
                hmac.new(bytes(self._epoch_seed), EPOCH_SIGN_DOMAIN, hashlib.sha256).digest()
            )
            try:
                priv = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(sign_seed))
                return priv.sign(data)
            finally:
                zeroize_bytearray(sign_seed)

    def sign_with_epoch(self, data: bytes) -> tuple[int, bytes, str]:
        """Atomically return ``(epoch_id, signature_bytes, public_key_fingerprint)``."""
        with self._lock:
            self._sync_from_disk_if_rotated_locked()
            sig = self.sign_bytes(data)
            rec = self._epoch_ledger[self._epoch_id]
            return self._epoch_id, sig, rec.public_key_fingerprint

    def verify_bytes(
        self,
        data: bytes,
        signature: bytes,
        *,
        epoch_id: int | None = None,
        public_key_pem: str | None = None,
        fingerprint: str | None = None,
    ) -> bool:
        """Verify an Ed25519 signature against explicit PEM, specific epoch, or historical ledger."""
        try:
            if public_key_pem:
                pub = serialization.load_pem_public_key(public_key_pem.encode("utf-8"))
                if not isinstance(pub, ed25519.Ed25519PublicKey):
                    return False
                pub.verify(signature, data)
                return True

            def _verify_candidates(records: list[EpochPublicRecord]) -> bool:
                for rec in records:
                    raw_pub = base64.b64decode(rec.public_key_b64)
                    pub = ed25519.Ed25519PublicKey.from_public_bytes(raw_pub)
                    try:
                        pub.verify(signature, data)
                        return True
                    except InvalidSignature:
                        continue
                return False

            with self._lock:
                candidates: list[EpochPublicRecord] = []
                if epoch_id is not None:
                    rec = self._epoch_ledger.get(int(epoch_id))
                    if rec is None:
                        self._refresh_ledger_from_disk_locked()
                        rec = self._epoch_ledger.get(int(epoch_id))
                    if rec is not None:
                        candidates.append(rec)
                elif fingerprint is not None:
                    candidates.extend(
                        r for r in self._epoch_ledger.values() if r.public_key_fingerprint == fingerprint
                    )
                    if not candidates:
                        self._refresh_ledger_from_disk_locked()
                        candidates.extend(
                            r
                            for r in self._epoch_ledger.values()
                            if r.public_key_fingerprint == fingerprint
                        )
                else:
                    for eid in sorted(self._epoch_ledger, reverse=True):
                        candidates.append(self._epoch_ledger[eid])

            if _verify_candidates(candidates):
                return True

            if epoch_id is None and fingerprint is None and self._persistent:
                known_ids = {r.epoch_id for r in candidates}
                with self._lock:
                    self._refresh_ledger_from_disk_locked()
                    extra = [
                        self._epoch_ledger[eid]
                        for eid in sorted(self._epoch_ledger, reverse=True)
                        if eid not in known_ids
                    ]
                if extra and _verify_candidates(extra):
                    return True
            return False
        except Exception:
            return False

    def derive_quorum_mac_key(self) -> bytes:
        with self._lock:
            return _hkdf_sha256(bytes(self._appliance_mac_root), self._vault_salt, QUORUM_MAC_INFO, 32)

    def derive_trt_hmac_key(self) -> bytes:
        with self._lock:
            return _hkdf_sha256(bytes(self._appliance_mac_root), self._vault_salt, TRT_HMAC_INFO, 32)

    def derive_tenant_master_key(self) -> bytes:
        with self._lock:
            return _hkdf_sha256(
                bytes(self._appliance_mac_root), self._vault_salt, TENANT_KEK_MASTER_INFO, 32
            )

    def compute_quorum_mac(self, message: bytes) -> str:
        key = bytearray(self.derive_quorum_mac_key())
        try:
            return hmac.new(bytes(key), message, hashlib.sha256).hexdigest()
        finally:
            zeroize_bytearray(key)

    def verify_quorum_mac(self, message: bytes, mac_hex: str) -> bool:
        expected = self.compute_quorum_mac(message)
        return hmac.compare_digest(expected, mac_hex.lower())

    def rewrap_sealed_state(self, new_provider: VaultWrapProvider) -> dict[str, Any]:
        """Atomically re-seal active vault state under ``new_provider`` with zero epoch loss.

        Decrypts the current sealed state using the active provider, seals it under
        ``new_provider``, verifies an unseal round-trip before and after atomic disk
        replacement (``.tmp`` + ``fsync`` + ``os.replace`` under ``flock``), switches
        the active provider, and zeroizes old key material.
        """
        if not isinstance(new_provider, VaultWrapProvider):
            raise KeyVaultError("new_provider must be a VaultWrapProvider instance")
        env_mode = (
            os.environ.get("SENTINEL_ENVIRONMENT")
            or os.environ.get("SENTINEL_ENV")
            or ""
        ).strip().lower()
        if isinstance(new_provider, ExternalSecretWrapProvider):
            new_provider.validate_separation(
                vault_dir=self.key_dir,
                environment=env_mode,
            )

        with self._lock, self._file_lock():
            self._sync_from_disk_if_rotated_locked()
            old_provider = self._wrap_provider
            old_backend = old_provider.backend_type
            old_assurance = old_provider.custody_assurance

            sealed_path = self.key_dir / SEALED_STATE_FILENAME
            aad = self._aad_for_epoch(self._epoch_id)
            plaintext: bytearray | None = None
            roundtrip: bytearray | None = None
            disk_roundtrip: bytearray | None = None
            try:
                if self._persistent and sealed_path.is_file():
                    old_envelope = json.loads(sealed_path.read_text(encoding="utf-8"))
                    old_epoch_id = int(old_envelope["epoch_id"])
                    if old_epoch_id != self._epoch_id:
                        raise KeyVaultError(
                            f"Sealed state epoch mismatch during rewrap ({old_epoch_id} != {self._epoch_id})"
                        )
                    plaintext = bytearray(
                        old_provider.unseal_blob(old_envelope, aad, salt=self._vault_salt)
                    )
                    if len(plaintext) != 64:
                        raise KeyVaultError("Invalid unsealed KeyVault payload size during rewrap")
                else:
                    plaintext = bytearray(64)
                    plaintext[:32] = self._epoch_seed
                    plaintext[32:] = self._appliance_mac_root

                new_envelope = self._build_sealed_envelope(
                    new_provider,
                    bytes(plaintext),
                    epoch_id=self._epoch_id,
                    rewrapped_from=old_backend,
                )
                roundtrip = bytearray(
                    new_provider.unseal_blob(new_envelope, aad, salt=self._vault_salt)
                )
                if not hmac.compare_digest(bytes(roundtrip), bytes(plaintext)):
                    raise KeyVaultError("Rewrap unseal round-trip verification failed")

                if self._persistent:
                    _atomic_write_private(
                        sealed_path,
                        json.dumps(new_envelope, indent=2, sort_keys=True).encode("utf-8"),
                    )
                    persisted_envelope = json.loads(sealed_path.read_text(encoding="utf-8"))
                    disk_roundtrip = bytearray(
                        new_provider.unseal_blob(persisted_envelope, aad, salt=self._vault_salt)
                    )
                    if not hmac.compare_digest(bytes(disk_roundtrip), bytes(plaintext)):
                        raise KeyVaultError("Post-write rewrap verification failed")
                    try:
                        self._sealed_mtime_ns = sealed_path.stat().st_mtime_ns
                    except OSError:
                        self._sealed_mtime_ns = None

                self._wrap_provider = new_provider
                if old_provider is not new_provider:
                    old_provider.clear_cached_keys()

                return {
                    "ok": True,
                    "vault_id": self.vault_id,
                    "epoch_id": self._epoch_id,
                    "previous_backend": old_backend,
                    "previous_custody_assurance": old_assurance,
                    "new_backend": new_provider.backend_type,
                    "new_custody_assurance": new_provider.custody_assurance,
                    "tpm_sealed_active": self.tpm_sealed_active,
                    "wrap_key_separated": self.wrap_key_separated,
                    "roundtrip_verified": True,
                    "epochs_preserved": len(self._epoch_ledger),
                    "rewrapped_at": new_envelope["sealed_at"],
                }
            finally:
                zeroize_bytearray(plaintext)
                zeroize_bytearray(roundtrip)
                zeroize_bytearray(disk_roundtrip)

    @classmethod
    def verify_recovery(
        cls,
        backup_dir: str | Path,
        wrap_provider: VaultWrapProvider,
        *,
        sample_signatures: Sequence[tuple[int, bytes, bytes]] | None = None,
    ) -> dict[str, Any]:
        """Verify a backed-up KeyVault directory unseals cleanly under ``wrap_provider``.

        Performs non-destructive recovery verification in an isolated temporary copy:
        unseals the vault, validates the epoch public key chain, runs a live sign/verify
        self-test, and verifies all provided ``sample_signatures`` ``(epoch_id, data, sig)``.
        Raises :class:`KeyVaultError` when the wrap key is wrong/missing or state is corrupt.
        """
        if not isinstance(wrap_provider, VaultWrapProvider):
            raise KeyVaultError("wrap_provider must be a VaultWrapProvider instance")
        src_dir = Path(backup_dir).expanduser()
        if not src_dir.is_dir():
            raise KeyVaultError(f"Backup vault directory does not exist: {src_dir}")

        sealed_src = src_dir / SEALED_STATE_FILENAME
        salt_src = src_dir / MASTER_SALT_FILENAME
        ledger_src = src_dir / EPOCH_LEDGER_FILENAME
        if not sealed_src.is_file() or not salt_src.is_file():
            raise KeyVaultError(
                f"Backup vault directory {src_dir} is missing required sealed vault files"
            )

        with tempfile.TemporaryDirectory(prefix="sentinel_kv_recovery_") as tmp_name:
            tmp_dir = Path(tmp_name)
            shutil.copy2(sealed_src, tmp_dir / SEALED_STATE_FILENAME)
            shutil.copy2(salt_src, tmp_dir / MASTER_SALT_FILENAME)
            if ledger_src.is_file():
                shutil.copy2(ledger_src, tmp_dir / EPOCH_LEDGER_FILENAME)

            restored = cls(key_dir=tmp_dir, wrap_provider=wrap_provider)
            try:
                epochs = restored.list_epochs()
                if not epochs:
                    raise KeyVaultError("Recovered vault contains an empty epoch ledger")

                by_id = {rec.epoch_id: rec for rec in epochs}
                for rec in epochs:
                    loaded_pub = serialization.load_pem_public_key(
                        rec.public_key_pem.encode("utf-8")
                    )
                    if not isinstance(loaded_pub, ed25519.Ed25519PublicKey):
                        raise KeyVaultError(f"Epoch {rec.epoch_id} does not hold an Ed25519 key")
                    expected_fp = hashlib.sha256(rec.public_key_pem.encode("utf-8")).hexdigest()
                    if not hmac.compare_digest(expected_fp, rec.public_key_fingerprint):
                        raise KeyVaultError(
                            f"Epoch {rec.epoch_id} public key fingerprint mismatch"
                        )
                    if (rec.epoch_id - 1) in by_id:
                        prev_rec = by_id[rec.epoch_id - 1]
                        if not hmac.compare_digest(
                            rec.prev_epoch_fingerprint, prev_rec.public_key_fingerprint
                        ):
                            raise KeyVaultError(
                                f"Broken epoch chain between epoch {prev_rec.epoch_id} and {rec.epoch_id}"
                            )

                challenge = b"sentinel-recovery-probe-" + secrets.token_bytes(16)
                eid, sig, fp = restored.sign_with_epoch(challenge)
                if not restored.verify_bytes(challenge, sig, epoch_id=eid, fingerprint=fp):
                    raise KeyVaultError("Recovered vault failed live sign/verify self-test")

                verified_samples = 0
                if sample_signatures:
                    for sample_epoch, sample_data, sample_sig in sample_signatures:
                        if not restored.verify_bytes(
                            sample_data, sample_sig, epoch_id=sample_epoch
                        ):
                            raise KeyVaultError(
                                f"Historical signature verification failed for epoch {sample_epoch}"
                            )
                        verified_samples += 1

                return {
                    "ok": True,
                    "backup_dir": str(src_dir),
                    "vault_id": restored.vault_id,
                    "current_epoch_id": restored.current_epoch_id,
                    "epoch_count": len(epochs),
                    "epochs_verified": [rec.epoch_id for rec in epochs],
                    "sample_signatures_verified": verified_samples,
                    "backend_type": restored.backend_type,
                    "custody_assurance": restored.custody_assurance,
                    "tpm_sealed_active": restored.tpm_sealed_active,
                    "wrap_key_separated": restored.wrap_key_separated,
                    "sign_verify_self_test_ok": True,
                }
            finally:
                restored.close()

    def close(self) -> None:
        """Zeroize active seed buffers in RAM upon explicit vault shutdown."""
        with self._lock:
            if self._mlocked:
                _try_munlock(self._epoch_seed)
                self._mlocked = False
            zeroize_bytearray(self._epoch_seed)
            zeroize_bytearray(self._appliance_mac_root)


async def sync_vault_epochs_to_db(session: AsyncSession, vault: KeyVault) -> list[RatchetEpochPublicKey]:
    """Persist any missing public epoch records from ``vault`` into ``ratchet_epoch_pubkeys``."""
    await ensure_provenance_tables(session)
    existing_res = await session.execute(
        select(RatchetEpochPublicKey.epoch_id).where(RatchetEpochPublicKey.vault_id == vault.vault_id)
    )
    existing_ids = set(existing_res.scalars().all())

    inserted: list[RatchetEpochPublicKey] = []
    for rec in vault.list_epochs():
        if rec.epoch_id in existing_ids:
            continue
        row = RatchetEpochPublicKey(
            vault_id=rec.vault_id,
            epoch_id=rec.epoch_id,
            backend_type=rec.backend_type,
            public_key_b64=rec.public_key_b64,
            public_key_pem=rec.public_key_pem,
            public_key_fingerprint=rec.public_key_fingerprint,
            prev_epoch_fingerprint=rec.prev_epoch_fingerprint,
            sealed_at=datetime.fromisoformat(rec.sealed_at),
        )
        session.add(row)
        inserted.append(row)
    if inserted:
        await session.flush()
    return inserted


def derive_tenant_kek_from_salt(vault: KeyVault, salt_bytes: bytes) -> bytes:
    """Compute ``KEK_{tenant,v} = HKDF-SHA256(vault_master, salt_{tenant,v}, b'tenant-kek-v1')``."""
    if len(salt_bytes) < 16:
        raise ValueError("Tenant KEK salt must be at least 16 bytes")
    master = bytearray(vault.derive_tenant_master_key())
    try:
        return _hkdf_sha256(bytes(master), salt_bytes, TENANT_KEK_INFO, 32)
    finally:
        zeroize_bytearray(master)


async def ensure_tenant_kek(
    session: AsyncSession,
    tenant_id: int,
    *,
    vault: KeyVault | None = None,
) -> tuple[int, bytes, TenantKeyEpoch]:
    """Return ``(key_version, kek_bytes, row)`` for the tenant's active crypto-shredding epoch."""
    from sentinel.security.hardware_rot import global_hardware_rot  # noqa: PLC0415

    active_vault = vault or global_hardware_rot.vault
    await ensure_provenance_tables(session)

    res = await session.execute(
        select(TenantKeyEpoch)
        .where(
            TenantKeyEpoch.tenant_id == tenant_id,
            TenantKeyEpoch.status == "active",
        )
        .order_by(TenantKeyEpoch.key_version.desc())
        .limit(1)
    )
    row = res.scalar_one_or_none()
    if row is not None and row.salt_hex:
        salt_bytes = bytes.fromhex(row.salt_hex)
        kek = derive_tenant_kek_from_salt(active_vault, salt_bytes)
        return row.key_version, kek, row

    max_ver_res = await session.execute(
        select(TenantKeyEpoch.key_version)
        .where(TenantKeyEpoch.tenant_id == tenant_id)
        .order_by(TenantKeyEpoch.key_version.desc())
        .limit(1)
    )
    max_ver = max_ver_res.scalar_one_or_none() or 0
    next_ver = max_ver + 1
    salt_bytes = secrets.token_bytes(32)
    kek = derive_tenant_kek_from_salt(active_vault, salt_bytes)
    fingerprint = hashlib.sha256(kek).hexdigest()
    new_row = TenantKeyEpoch(
        tenant_id=tenant_id,
        key_version=next_ver,
        salt_hex=salt_bytes.hex(),
        kek_fingerprint_sha256=fingerprint,
        status="active",
        created_at=datetime.now(timezone.utc),
    )
    session.add(new_row)
    await session.flush()
    return next_ver, kek, new_row


def wrap_tenant_dek(
    kek: bytes,
    dek: bytes,
    *,
    tenant_id: int,
    key_version: int,
) -> dict[str, Any]:
    """Wrap a per-clip/artifact DEK under ``KEK_{tenant,v}`` using AES-256-GCM."""
    nonce = secrets.token_bytes(12)
    aad = f"sentinel-tenant-dek-v1|{tenant_id}|{key_version}".encode("ascii")
    ct = AESGCM(kek).encrypt(nonce, dek, aad)
    return {
        "tenant_id": tenant_id,
        "key_version": key_version,
        "nonce_b64": base64.b64encode(nonce).decode("ascii"),
        "ciphertext_b64": base64.b64encode(ct).decode("ascii"),
    }


async def unwrap_tenant_dek(
    session: AsyncSession,
    tenant_id: int,
    wrapped: dict[str, Any],
    *,
    vault: KeyVault | None = None,
) -> bytes:
    """Unwrap a tenant DEK; raises :class:`TenantKeyShreddedError` once crypto-shredded."""
    from sentinel.security.hardware_rot import global_hardware_rot  # noqa: PLC0415

    active_vault = vault or global_hardware_rot.vault
    await ensure_provenance_tables(session)
    key_version = int(wrapped["key_version"])
    res = await session.execute(
        select(TenantKeyEpoch).where(
            TenantKeyEpoch.tenant_id == tenant_id,
            TenantKeyEpoch.key_version == key_version,
        )
    )
    row = res.scalar_one_or_none()
    if row is None or row.status != "active" or not row.salt_hex or set(row.salt_hex) == {"0"}:
        raise TenantKeyShreddedError(
            f"Tenant {tenant_id} key epoch v{key_version} has been cryptographically shredded"
        )
    kek = bytearray(derive_tenant_kek_from_salt(active_vault, bytes.fromhex(row.salt_hex)))
    try:
        nonce = base64.b64decode(wrapped["nonce_b64"])
        ct = base64.b64decode(wrapped["ciphertext_b64"])
        aad = f"sentinel-tenant-dek-v1|{tenant_id}|{key_version}".encode("ascii")
        return AESGCM(bytes(kek)).decrypt(nonce, ct, aad)
    except Exception as exc:
        raise TenantKeyShreddedError(f"Tenant DEK unwrap failed: {exc}") from exc
    finally:
        zeroize_bytearray(kek)


async def crypto_shred_tenant_kek(
    session: AsyncSession,
    tenant_id: int,
    *,
    vault: KeyVault | None = None,
) -> dict[str, Any]:
    """O(1) tenant crypto-shredding: zeroizes active ``salt_{tenant,v}`` and rotates to ``v+1``."""
    from sentinel.security.hardware_rot import global_hardware_rot  # noqa: PLC0415

    active_vault = vault or global_hardware_rot.vault
    await ensure_provenance_tables(session)
    now = datetime.now(timezone.utc)

    res = await session.execute(
        select(TenantKeyEpoch)
        .where(TenantKeyEpoch.tenant_id == tenant_id)
        .order_by(TenantKeyEpoch.key_version.asc())
    )
    rows = list(res.scalars().all())
    shredded_versions: list[int] = []
    max_version = 0
    for row in rows:
        max_version = max(max_version, row.key_version)
        if row.status == "active" or row.salt_hex is not None:
            row.salt_hex = None
            row.status = "shredded"
            row.shredded_at = now
            shredded_versions.append(row.key_version)

    next_version = max_version + 1
    fresh_salt = secrets.token_bytes(32)
    fresh_kek = bytearray(derive_tenant_kek_from_salt(active_vault, fresh_salt))
    try:
        fresh_fp = hashlib.sha256(bytes(fresh_kek)).hexdigest()
    finally:
        zeroize_bytearray(fresh_kek)

    next_row = TenantKeyEpoch(
        tenant_id=tenant_id,
        key_version=next_version,
        salt_hex=fresh_salt.hex(),
        kek_fingerprint_sha256=fresh_fp,
        status="active",
        created_at=now,
    )
    session.add(next_row)
    await session.flush()
    return {
        "tenant_id": tenant_id,
        "shredded_versions": shredded_versions,
        "new_key_version": next_version,
        "new_kek_fingerprint": fresh_fp,
    }
