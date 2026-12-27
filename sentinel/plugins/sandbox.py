"""Declarative Signed ONNX Plugin Protocol & Isolated Subprocess Sandbox (Rank 36).

Executes Ed25519-signed ONNX vision detector bundles inside a dedicated
``multiprocessing.get_context("spawn")`` isolated worker process that:

- strips parent environment variables (retaining only minimal safe PATH / thread caps),
- applies OS resource limits via ``resource.setrlimit`` (``RLIMIT_CORE=0``,
  ``RLIMIT_CPU``, ``RLIMIT_AS``, ``RLIMIT_NOFILE``),
- re-verifies the streaming SHA-256 digest of ``model.onnx`` read-only from disk
  before instantiating ``onnxruntime.InferenceSession``,
- returns validated, bounded detections over IPC Pipe, and
- is immediately terminated (``proc.kill(); proc.join()``) if ``timeout_ms`` is exceeded.

Arbitrary user Python code is NEVER executed in-process or in the worker.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import re
import resource
import stat
import tempfile
import time
from typing import Any, Callable, Literal, Sequence

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_public_key,
)

from sentinel.gpu_runtime.vram_ledger import VRAMAllocationError
from sentinel.plugins.base import PluginManifest, VisionDetectorPlugin

PluginExecutionMode = Literal["builtin", "signed_onnx_sandbox", "metadata_only"]
PluginCapabilityGrant = Literal["vision_detect", "read_frame_readonly"]

ALLOWED_CAPABILITY_GRANTS: frozenset[str] = frozenset(
    {"vision_detect", "read_frame_readonly"}
)
DEFAULT_ONNX_CAPABILITIES: tuple[PluginCapabilityGrant, ...] = (
    "vision_detect",
    "read_frame_readonly",
)
BUILTIN_PLUGIN_IDS: frozenset[str] = frozenset({"sentinel-ppe-compliance"})

CPU_EP = "CPUExecutionProvider"
CUDA_EP = "CUDAExecutionProvider"

DEFAULT_SANDBOX_MAX_MEMORY_MB = 2048
MIN_SANDBOX_MAX_MEMORY_MB = 256
MAX_SANDBOX_MAX_MEMORY_MB = 16384

DEFAULT_SANDBOX_TIMEOUT_MS = 5000
MIN_SANDBOX_TIMEOUT_MS = 50
MAX_SANDBOX_TIMEOUT_MS = 30000

MAX_ONNX_MODEL_BYTES = 256 * 1024 * 1024  # 256 MiB
HASH_CHUNK_BYTES = 64 * 1024  # 64 KiB streaming chunks
MAX_DETECTIONS_PER_FRAME = 256
SANDBOX_NOFILE_LIMIT = 256

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class PluginSandboxError(VRAMAllocationError, ValueError):
    """Raised when a plugin violates sandbox, capability, signature, VRAM, or isolation rules."""


class PluginCapabilityError(PluginSandboxError):
    """Raised when a plugin requests disallowed or malformed capability grants."""


class PluginSignatureError(PluginSandboxError):
    """Raised when a signed ONNX plugin bundle fails Ed25519 signature or SHA-256 verification."""


class PluginNotExecutableError(RuntimeError):
    """Raised when attempting to execute a metadata-only plugin."""


class PluginTimeoutError(TimeoutError):
    """Raised when a sandboxed plugin worker exceeds its wall-clock timeout and is killed."""


class PluginSandboxExecutionError(RuntimeError):
    """Raised when a sandboxed plugin worker crashes or returns an invalid payload."""


@dataclass(frozen=True)
class SignedONNXBundle:
    """Declarative Ed25519-signed ONNX model bundle specification."""

    onnx_model_path: str
    onnx_sha256: str
    manifest_signature_b64: str
    signing_public_key_pem: str
    capabilities: tuple[PluginCapabilityGrant, ...] = DEFAULT_ONNX_CAPABILITIES
    max_memory_mb: int = DEFAULT_SANDBOX_MAX_MEMORY_MB
    timeout_ms: int = DEFAULT_SANDBOX_TIMEOUT_MS

    def to_dict(self) -> dict[str, Any]:
        return {
            "onnx_model_path": self.onnx_model_path,
            "onnx_sha256": self.onnx_sha256.lower(),
            "manifest_signature_b64": self.manifest_signature_b64,
            "signing_public_key_pem": self.signing_public_key_pem,
            "capabilities": list(self.capabilities),
            "max_memory_mb": int(self.max_memory_mb),
            "timeout_ms": int(self.timeout_ms),
        }


def allowed_plugin_roots() -> list[Path]:
    """Return filesystem directories permitted to host plugin artifacts."""
    roots: list[Path] = [
        Path(__file__).resolve().parent,
        (Path(__file__).resolve().parents[2] / "plugins").resolve(),
    ]
    custom_dir = (os.environ.get("SENTINEL_PLUGINS_DIR") or "").strip()
    if custom_dir:
        roots.append(Path(custom_dir).resolve())
    env = (
        os.environ.get("SENTINEL_ENVIRONMENT")
        or os.environ.get("SENTINEL_ENV")
        or "development"
    ).strip().lower()
    if env in {"test", "testing"}:
        roots.append(Path(tempfile.gettempdir()).resolve())
    return roots


def is_under_allowed_plugin_root(path: Path) -> bool:
    """Return True if ``path`` resolves inside an allowed plugin root directory."""
    resolved = path.resolve()
    return any(
        resolved == root or root in resolved.parents
        for root in allowed_plugin_roots()
    )


def validate_capabilities(
    capabilities: Sequence[str] | None,
    *,
    default_if_none: tuple[str, ...] = (),
    require_non_empty: bool = False,
) -> tuple[PluginCapabilityGrant, ...]:
    """Validate capability grants against the strict allowlist.

    Explicitly rejects forbidden capabilities such as ``"faces"``, ``"network"``,
    ``"filesystem_write"``, and ``"shell"``.
    """
    if capabilities is None:
        if require_non_empty and not default_if_none:
            raise PluginCapabilityError(
                "Executable plugin must declare at least one allowed capability grant"
            )
        return tuple(default_if_none)  # type: ignore[return-value]

    if isinstance(capabilities, (str, bytes)) or not isinstance(capabilities, Sequence):
        raise PluginCapabilityError("capabilities must be a list of capability grant strings")

    validated: list[PluginCapabilityGrant] = []
    seen: set[str] = set()
    for raw_cap in capabilities:
        if not isinstance(raw_cap, str) or not raw_cap.strip():
            raise PluginCapabilityError("Each capability grant must be a non-empty string")
        cap = raw_cap.strip()
        if cap not in ALLOWED_CAPABILITY_GRANTS:
            raise PluginCapabilityError(
                f"Forbidden plugin capability grant {cap!r}; "
                f"allowed capabilities are {sorted(ALLOWED_CAPABILITY_GRANTS)}"
            )
        if cap not in seen:
            seen.add(cap)
            validated.append(cap)  # type: ignore[arg-type]

    if require_non_empty and not validated:
        raise PluginCapabilityError(
            "Executable plugin must declare at least one allowed capability grant"
        )
    return tuple(validated)


def _normalize_pem_bytes(pem: bytes | str) -> bytes:
    raw = pem.encode("utf-8") if isinstance(pem, str) else bytes(pem)
    text_val = raw.decode("utf-8", errors="strict").strip()
    if "\\n" in text_val and "\n" not in text_val:
        text_val = text_val.replace("\\n", "\n").strip()
    return (text_val + "\n").encode("utf-8")


def _active_plugin_environment(environment: str | None = None) -> str:
    if environment is not None and str(environment).strip():
        return str(environment).strip().lower()
    return (
        os.environ.get("SENTINEL_ENVIRONMENT")
        or os.environ.get("SENTINEL_ENV")
        or "development"
    ).strip().lower()


def _load_ed25519_public_key_and_spki(pem: bytes | str) -> tuple[Ed25519PublicKey, bytes]:
    try:
        pem_bytes = _normalize_pem_bytes(pem)
        pub_key = load_pem_public_key(pem_bytes)
    except Exception as exc:
        raise PluginSignatureError("Invalid plugin signing Ed25519 public key PEM") from exc
    if not isinstance(pub_key, Ed25519PublicKey):
        raise PluginSignatureError("Plugin signing public key must be Ed25519")
    spki = pub_key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    return pub_key, spki


def resolve_trusted_plugin_public_key_pem(
    *,
    environment: str | None = None,
) -> bytes | None:
    """Resolve the operator-configured plugin signing trust anchor PEM.

    Reads ``SENTINEL_PLUGIN_SIGNING_KEY_FILE`` (matching ``sentinel/capabilities.py``)
    or ``SENTINEL_PLUGIN_SIGNING_KEY_PEM``. In production, an operator-configured
    trust anchor is mandatory (self-signed caller-supplied keys are refused).
    In development/test without a configured anchor, returns ``None`` so caller-key
    verification remains available for local testing.
    """
    env = _active_plugin_environment(environment)
    file_pem: bytes | None = None
    env_pem: bytes | None = None

    key_file = (os.environ.get("SENTINEL_PLUGIN_SIGNING_KEY_FILE") or "").strip()
    if key_file:
        key_path = Path(key_file)
        try:
            content = key_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise PluginSignatureError(
                f"Configured plugin signing public key file is unreadable: {key_path}"
            ) from exc
        if not content:
            raise PluginSignatureError(
                f"Configured plugin signing public key file is empty: {key_path}"
            )
        _pub, file_pem = _load_ed25519_public_key_and_spki(content)

    raw_env_pem = (os.environ.get("SENTINEL_PLUGIN_SIGNING_KEY_PEM") or "").strip()
    if raw_env_pem:
        _pub, env_pem = _load_ed25519_public_key_and_spki(raw_env_pem)

    if file_pem is not None and env_pem is not None:
        if not hmac.compare_digest(file_pem, env_pem):
            raise PluginSignatureError(
                "Conflicting SENTINEL_PLUGIN_SIGNING_KEY_FILE and SENTINEL_PLUGIN_SIGNING_KEY_PEM keys"
            )

    resolved = file_pem or env_pem
    if resolved is None and env == "production":
        raise PluginSignatureError(
            "Production signed ONNX plugin verification requires an operator-configured trust anchor "
            "(configure SENTINEL_PLUGIN_SIGNING_KEY_FILE or SENTINEL_PLUGIN_SIGNING_KEY_PEM)"
        )
    return resolved


def validate_sha256_hex(digest: Any, *, label: str = "onnx_sha256") -> str:
    """Validate and normalize a 64-character hex SHA-256 digest."""
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest.strip()):
        raise PluginSignatureError(
            f"Malformed {label}: expected 64-character hexadecimal SHA-256 digest"
        )
    return digest.strip().lower()


def compute_file_sha256(
    path: Path | str,
    *,
    max_bytes: int = MAX_ONNX_MODEL_BYTES,
) -> str:
    """Stream-compute SHA-256 of a regular non-symlink file read-only in 64 KiB chunks."""
    file_path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(file_path, flags)
    except OSError as exc:
        raise PluginSignatureError(f"ONNX model artifact unreadable or symlink: {exc}") from exc

    hasher = hashlib.sha256()
    total = 0
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise PluginSignatureError("ONNX model artifact must be a regular file")
        if st.st_size <= 0:
            raise PluginSignatureError("ONNX model artifact must not be empty")
        if st.st_size > max_bytes:
            raise PluginSignatureError(
                f"ONNX model artifact exceeds max size ({st.st_size} > {max_bytes} bytes)"
            )
        while True:
            chunk = fh.read(HASH_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise PluginSignatureError(
                    f"ONNX model artifact exceeds max size ({total} > {max_bytes} bytes)"
                )
            hasher.update(chunk)
    return hasher.hexdigest()


def canonical_plugin_manifest_bytes(
    *,
    plugin_id: str,
    version: str,
    plugin_type: str,
    onnx_sha256: str,
    capabilities: Sequence[str],
    output_classes: Sequence[str],
    max_memory_mb: int,
    timeout_ms: int,
) -> bytes:
    """Serialize canonical signed plugin manifest fields deterministically for Ed25519."""
    payload = {
        "capabilities": sorted(str(c) for c in capabilities),
        "max_memory_mb": int(max_memory_mb),
        "onnx_sha256": str(onnx_sha256).strip().lower(),
        "output_classes": [str(c) for c in output_classes],
        "plugin_id": str(plugin_id),
        "plugin_type": str(plugin_type),
        "timeout_ms": int(timeout_ms),
        "version": str(version),
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_onnx_plugin_manifest(
    *,
    private_key: Ed25519PrivateKey,
    plugin_id: str,
    version: str,
    plugin_type: str,
    onnx_sha256: str,
    capabilities: Sequence[str] = DEFAULT_ONNX_CAPABILITIES,
    output_classes: Sequence[str] = (),
    max_memory_mb: int = DEFAULT_SANDBOX_MAX_MEMORY_MB,
    timeout_ms: int = DEFAULT_SANDBOX_TIMEOUT_MS,
) -> str:
    """Create a base64-encoded Ed25519 signature over the canonical plugin manifest."""
    canonical = canonical_plugin_manifest_bytes(
        plugin_id=plugin_id,
        version=version,
        plugin_type=plugin_type,
        onnx_sha256=onnx_sha256,
        capabilities=capabilities,
        output_classes=output_classes,
        max_memory_mb=max_memory_mb,
        timeout_ms=timeout_ms,
    )
    sig = private_key.sign(canonical)
    return base64.b64encode(sig).decode("ascii")


def validate_onnx_model_path(raw_path: Any) -> Path:
    """Validate that ``raw_path`` targets an existing regular ``.onnx`` file under allowed roots."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise PluginSignatureError("onnx_model_path must be a non-empty string")
    text_path = raw_path.strip()
    if "\x00" in text_path:
        raise PluginSignatureError("onnx_model_path contains forbidden NUL byte")
    if (
        ".." in Path(text_path).parts
        or ".." in text_path.split("/")
        or ".." in text_path.split("\\")
    ):
        raise PluginSignatureError("onnx_model_path contains forbidden path traversal")

    cand = Path(text_path)
    if cand.suffix.lower() != ".onnx":
        raise PluginSignatureError("onnx_model_path must reference a .onnx model file")

    try:
        resolved = cand.resolve(strict=True)
    except OSError as exc:
        raise PluginSignatureError(f"onnx_model_path does not exist: {exc}") from exc

    if resolved.suffix.lower() != ".onnx":
        raise PluginSignatureError("Resolved onnx_model_path must end with .onnx")
    if not is_under_allowed_plugin_root(resolved):
        raise PluginSignatureError(
            "onnx_model_path resolves outside allowed plugin directories"
        )
    st = resolved.stat()
    if not stat.S_ISREG(st.st_mode):
        raise PluginSignatureError("onnx_model_path must be a regular file")
    return resolved


def parse_signed_onnx_bundle(
    runtime_config: dict[str, Any] | None,
) -> SignedONNXBundle | None:
    """Extract a ``SignedONNXBundle`` from ``runtime_config`` if present.

    Returns ``None`` when no signed ONNX fields are present (metadata-only).
    Raises ``PluginSignatureError`` / ``PluginCapabilityError`` if partial or
    malformed signed-bundle fields are supplied (never silently downgrades).
    """
    if not isinstance(runtime_config, dict):
        return None

    bundle_markers = (
        "signed_onnx_bundle",
        "onnx_model_path",
        "onnx_sha256",
        "manifest_signature_b64",
        "signing_public_key_pem",
    )
    if not any(k in runtime_config and runtime_config[k] is not None for k in bundle_markers):
        return None

    nested = runtime_config.get("signed_onnx_bundle")
    if isinstance(nested, SignedONNXBundle):
        return nested

    source: dict[str, Any]
    if nested is not None:
        if not isinstance(nested, dict):
            raise PluginSignatureError("signed_onnx_bundle must be a JSON object")
        source = dict(nested)
    else:
        source = dict(runtime_config)

    if not source.get("signing_public_key_pem"):
        trusted_pem = resolve_trusted_plugin_public_key_pem()
        if trusted_pem is not None:
            source["signing_public_key_pem"] = trusted_pem.decode("utf-8").strip()

    missing = [
        k
        for k in (
            "onnx_model_path",
            "onnx_sha256",
            "manifest_signature_b64",
            "signing_public_key_pem",
        )
        if not source.get(k)
    ]
    if missing:
        raise PluginSignatureError(
            f"Incomplete signed ONNX bundle; missing required fields: {missing}"
        )

    raw_caps = source.get("capabilities")
    if raw_caps is None:
        raw_caps = runtime_config.get("capabilities")
    caps = validate_capabilities(
        raw_caps,
        default_if_none=DEFAULT_ONNX_CAPABILITIES,
        require_non_empty=True,
    )

    raw_mem = source.get(
        "max_memory_mb",
        runtime_config.get("max_memory_mb", DEFAULT_SANDBOX_MAX_MEMORY_MB),
    )
    raw_timeout = source.get(
        "timeout_ms",
        runtime_config.get("timeout_ms", DEFAULT_SANDBOX_TIMEOUT_MS),
    )
    if isinstance(raw_mem, bool) or isinstance(raw_timeout, bool):
        raise PluginSignatureError("max_memory_mb and timeout_ms must be integers")
    try:
        max_memory_mb = int(raw_mem)
        timeout_ms = int(raw_timeout)
    except (TypeError, ValueError) as exc:
        raise PluginSignatureError(
            "max_memory_mb and timeout_ms must be valid integers"
        ) from exc

    if not (MIN_SANDBOX_MAX_MEMORY_MB <= max_memory_mb <= MAX_SANDBOX_MAX_MEMORY_MB):
        raise PluginSignatureError(
            f"max_memory_mb must be in [{MIN_SANDBOX_MAX_MEMORY_MB}, {MAX_SANDBOX_MAX_MEMORY_MB}]"
        )
    if not (MIN_SANDBOX_TIMEOUT_MS <= timeout_ms <= MAX_SANDBOX_TIMEOUT_MS):
        raise PluginSignatureError(
            f"timeout_ms must be in [{MIN_SANDBOX_TIMEOUT_MS}, {MAX_SANDBOX_TIMEOUT_MS}]"
        )

    return SignedONNXBundle(
        onnx_model_path=str(source["onnx_model_path"]),
        onnx_sha256=validate_sha256_hex(source["onnx_sha256"]),
        manifest_signature_b64=str(source["manifest_signature_b64"]).strip(),
        signing_public_key_pem=str(source["signing_public_key_pem"]).strip(),
        capabilities=caps,
        max_memory_mb=max_memory_mb,
        timeout_ms=timeout_ms,
    )


def verify_signed_onnx_bundle(
    *,
    bundle: SignedONNXBundle,
    plugin_id: str,
    version: str,
    plugin_type: str,
    output_classes: Sequence[str],
    trusted_public_key_pem: bytes | str | None = None,
    environment: str | None = None,
) -> Path:
    """Verify capability allowlist, Ed25519 manifest signature, and streaming ONNX SHA-256.

    When an operator trust anchor is configured via ``SENTINEL_PLUGIN_SIGNING_KEY_FILE``
    or ``SENTINEL_PLUGIN_SIGNING_KEY_PEM`` (or whenever ``SENTINEL_ENV == "production"``),
    the bundle signature MUST verify against that trust anchor and untrusted caller-supplied
    self-signed keys are rejected.

    Returns the validated, resolved ``Path`` to ``model.onnx``.
    """
    caps = validate_capabilities(
        bundle.capabilities,
        require_non_empty=True,
    )
    if not (MIN_SANDBOX_MAX_MEMORY_MB <= int(bundle.max_memory_mb) <= MAX_SANDBOX_MAX_MEMORY_MB):
        raise PluginSignatureError(
            f"max_memory_mb must be in [{MIN_SANDBOX_MAX_MEMORY_MB}, {MAX_SANDBOX_MAX_MEMORY_MB}]"
        )
    if not (MIN_SANDBOX_TIMEOUT_MS <= int(bundle.timeout_ms) <= MAX_SANDBOX_TIMEOUT_MS):
        raise PluginSignatureError(
            f"timeout_ms must be in [{MIN_SANDBOX_TIMEOUT_MS}, {MAX_SANDBOX_TIMEOUT_MS}]"
        )

    expected_sha256 = validate_sha256_hex(bundle.onnx_sha256)
    resolved_model_path = validate_onnx_model_path(bundle.onnx_model_path)

    anchor_pem: bytes | None = (
        _normalize_pem_bytes(trusted_public_key_pem)
        if trusted_public_key_pem is not None
        else resolve_trusted_plugin_public_key_pem(environment=environment)
    )

    canonical = canonical_plugin_manifest_bytes(
        plugin_id=plugin_id,
        version=version,
        plugin_type=plugin_type,
        onnx_sha256=expected_sha256,
        capabilities=caps,
        output_classes=output_classes,
        max_memory_mb=bundle.max_memory_mb,
        timeout_ms=bundle.timeout_ms,
    )

    try:
        sig_bytes = base64.b64decode(bundle.manifest_signature_b64, validate=True)
        if anchor_pem is not None:
            anchor_pub, anchor_spki = _load_ed25519_public_key_and_spki(anchor_pem)
            if (bundle.signing_public_key_pem or "").strip():
                _caller_pub, caller_spki = _load_ed25519_public_key_and_spki(
                    bundle.signing_public_key_pem
                )
                if not hmac.compare_digest(caller_spki, anchor_spki):
                    raise PluginSignatureError(
                        "Untrusted plugin signing public key: caller-supplied key does not match "
                        "operator-configured trust anchor"
                    )
            anchor_pub.verify(sig_bytes, canonical)
        else:
            pub_key, _caller_spki = _load_ed25519_public_key_and_spki(
                bundle.signing_public_key_pem
            )
            pub_key.verify(sig_bytes, canonical)
    except PluginSignatureError:
        raise
    except Exception as exc:
        raise PluginSignatureError(
            "Invalid plugin manifest Ed25519 signature"
        ) from exc

    actual_sha256 = compute_file_sha256(resolved_model_path)
    if not hmac.compare_digest(actual_sha256, expected_sha256):
        raise PluginSignatureError(
            f"ONNX model SHA-256 mismatch: expected {expected_sha256}, got {actual_sha256}"
        )

    return resolved_model_path


# ── Isolated Subprocess Worker Implementation ─────────────────────────────


def _clamp_rlimit(res: int, desired: int) -> tuple[int, int]:
    """Apply ``resource.setrlimit`` safely clamped to the existing hard limit."""
    _cur_soft, cur_hard = resource.getrlimit(res)
    if cur_hard != resource.RLIM_INFINITY and desired > cur_hard:
        target = cur_hard
    else:
        target = desired
    resource.setrlimit(res, (target, target))
    return resource.getrlimit(res)


def _apply_worker_isolation(
    *,
    max_memory_mb: int,
    timeout_ms: int,
) -> dict[str, Any]:
    """Strip environment variables and enforce OS resource limits inside the child worker."""
    os.environ.clear()
    os.environ["PATH"] = "/usr/bin:/bin"
    os.environ["OMP_NUM_THREADS"] = "1"
    os.environ["OPENBLAS_NUM_THREADS"] = "1"
    os.environ["MKL_NUM_THREADS"] = "1"

    limits_applied: dict[str, Any] = {
        "worker_pid": os.getpid(),
        "env_keys": sorted(os.environ.keys()),
    }

    # Disable core dumps so process memory cannot be spilled to disk.
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (OSError, ValueError):
        pass
    limits_applied["rlimit_core"] = list(resource.getrlimit(resource.RLIMIT_CORE))

    # Cap CPU seconds proportional to timeout_ms.
    cpu_seconds = max(1, math.ceil(timeout_ms / 1000.0) + 1)
    try:
        limits_applied["rlimit_cpu"] = list(
            _clamp_rlimit(resource.RLIMIT_CPU, cpu_seconds)
        )
    except (OSError, ValueError):
        limits_applied["rlimit_cpu"] = list(resource.getrlimit(resource.RLIMIT_CPU))

    # Cap open file descriptors.
    try:
        limits_applied["rlimit_nofile"] = list(
            _clamp_rlimit(resource.RLIMIT_NOFILE, SANDBOX_NOFILE_LIMIT)
        )
    except (OSError, ValueError):
        limits_applied["rlimit_nofile"] = list(resource.getrlimit(resource.RLIMIT_NOFILE))

    # Cap virtual address space when non-zero & supported.
    if max_memory_mb > 0 and hasattr(resource, "RLIMIT_AS"):
        as_bytes = int(max_memory_mb) * 1024 * 1024
        try:
            limits_applied["rlimit_as"] = list(
                _clamp_rlimit(resource.RLIMIT_AS, as_bytes)
            )
        except (OSError, ValueError):
            limits_applied["rlimit_as"] = list(resource.getrlimit(resource.RLIMIT_AS))

    return limits_applied


def _ort_type_to_numpy_dtype(ort_type: str) -> Any:
    import numpy as np

    mapping = {
        "tensor(float)": np.float32,
        "tensor(float16)": np.float16,
        "tensor(double)": np.float64,
        "tensor(uint8)": np.uint8,
        "tensor(int8)": np.int8,
        "tensor(int32)": np.int32,
        "tensor(int64)": np.int64,
    }
    return mapping.get(ort_type, np.float32)


def _prepare_onnx_input(frame: Any, input_meta: Any) -> Any:
    """Deterministically adapt an input image frame to match the ONNX model's input tensor."""
    import numpy as np

    dtype = _ort_type_to_numpy_dtype(str(getattr(input_meta, "type", "tensor(float)")))
    raw_shape = list(getattr(input_meta, "shape", []) or [])

    if frame is None:
        arr = np.zeros((64, 64, 3), dtype=np.uint8)
    else:
        arr = np.asarray(frame)
        if arr.ndim == 2:
            arr = arr[:, :, None]
        elif arr.ndim != 3:
            arr = np.zeros((64, 64, 3), dtype=np.uint8)

    h, w, c = arr.shape
    rank = len(raw_shape)

    def _dim(idx: int, default: int) -> int:
        val = raw_shape[idx] if idx < len(raw_shape) else None
        return int(val) if isinstance(val, int) and val > 0 else default

    if rank in (1, 2):
        # Compact feature vector input (e.g. [1, 4] or [4]): deterministic frame statistics
        feat_len = _dim(1 if rank == 2 else 0, 4)
        mean_val = float(arr.mean()) / 255.0 if arr.size > 0 else 0.0
        base = [float(h), float(w), float(c), mean_val]
        vec = np.zeros((feat_len,), dtype=dtype)
        for i in range(min(feat_len, len(base))):
            vec[i] = base[i]
        return vec.reshape((_dim(0, 1), feat_len)) if rank == 2 else vec

    if rank in (3, 4):
        has_batch = rank == 4
        dims = raw_shape[1:] if has_batch else raw_shape
        # Heuristic: NCHW if first spatial/channel dim is 1 or 3 and last is not 1 or 3
        is_chw = (dims[0] in (1, 3)) and (dims[2] not in (1, 3))
        if is_chw:
            target_c = _dim(1 if has_batch else 0, c)
            target_h = _dim(2 if has_batch else 1, h)
            target_w = _dim(3 if has_batch else 2, w)
        else:
            target_h = _dim(1 if has_batch else 0, h)
            target_w = _dim(2 if has_batch else 1, w)
            target_c = _dim(3 if has_batch else 2, c)

        # Deterministic nearest-neighbor resize via index sampling
        y_idx = np.linspace(0, max(h - 1, 0), target_h).astype(np.int64)
        x_idx = np.linspace(0, max(w - 1, 0), target_w).astype(np.int64)
        resized = arr[np.ix_(y_idx, x_idx)]
        if resized.shape[2] < target_c:
            pad = np.zeros((target_h, target_w, target_c - resized.shape[2]), dtype=resized.dtype)
            resized = np.concatenate([resized, pad], axis=2)
        elif resized.shape[2] > target_c:
            resized = resized[:, :, :target_c]

        if np.issubdtype(dtype, np.floating):
            tensor = resized.astype(dtype) / 255.0
        else:
            tensor = resized.astype(dtype)

        if is_chw:
            tensor = np.transpose(tensor, (2, 0, 1))
        if has_batch:
            tensor = np.expand_dims(tensor, axis=0)
        return np.ascontiguousarray(tensor, dtype=dtype)

    # Generic fallback matching concrete shape
    concrete = tuple(_dim(i, 1) for i in range(max(rank, 1)))
    return np.zeros(concrete, dtype=dtype)


def _parse_onnx_detections(
    outputs: list[Any],
    *,
    output_classes: list[str],
    confidence_threshold: float,
    frame_shape: tuple[int, int],
) -> list[dict[str, Any]]:
    """Validate and bound raw ONNX detection tensor rows into Sentinel detection dicts."""
    import numpy as np

    if not outputs:
        return []

    raw = np.asarray(outputs[0], dtype=np.float64)
    if raw.ndim == 3 and raw.shape[0] == 1:
        raw = raw[0]
    if raw.ndim == 1 and raw.size in (5, 6):
        raw = raw.reshape((1, raw.size))
    if raw.ndim != 2 or raw.shape[1] < 5:
        return []

    max_coord = max(frame_shape[0], frame_shape[1], 1) * 4
    detections: list[dict[str, Any]] = []
    for row in raw[:MAX_DETECTIONS_PER_FRAME]:
        if not all(math.isfinite(float(v)) for v in row[: min(6, len(row))]):
            continue
        x1, y1, x2, y2, conf = (
            float(row[0]),
            float(row[1]),
            float(row[2]),
            float(row[3]),
            float(row[4]),
        )
        conf = max(0.0, min(1.0, conf))
        if conf < confidence_threshold:
            continue
        cls_idx = int(round(float(row[5]))) if raw.shape[1] >= 6 else 0
        if 0 <= cls_idx < len(output_classes):
            class_name = str(output_classes[cls_idx])
        else:
            class_name = f"class_{max(0, cls_idx)}"

        def _clamp_coord(v: float) -> int:
            return int(max(0, min(max_coord, round(v))))

        detections.append(
            {
                "bbox": [
                    _clamp_coord(x1),
                    _clamp_coord(y1),
                    _clamp_coord(x2),
                    _clamp_coord(y2),
                ],
                "class_name": class_name,
                "confidence": round(conf, 4),
            }
        )
    return detections


def _onnx_sandbox_worker(payload: dict[str, Any], conn: Any) -> None:
    """Isolated spawn-process entry point executing ONLY a verified ONNX model."""
    try:
        telemetry = _apply_worker_isolation(
            max_memory_mb=int(payload["max_memory_mb"]),
            timeout_ms=int(payload["timeout_ms"]),
        )

        model_path = Path(str(payload["onnx_model_path"]))
        expected_sha256 = str(payload["onnx_sha256"]).lower()
        actual_sha256 = compute_file_sha256(model_path)
        if not hmac.compare_digest(actual_sha256, expected_sha256):
            conn.send(
                {
                    "ok": False,
                    "error_type": "integrity_error",
                    "error": (
                        f"ONNX model SHA-256 mismatch inside sandbox worker: "
                        f"expected {expected_sha256}, got {actual_sha256}"
                    ),
                    "sandbox_telemetry": telemetry,
                }
            )
            return

        import onnxruntime as ort

        sess_options = ort.SessionOptions()
        sess_options.intra_op_num_threads = 1
        sess_options.inter_op_num_threads = 1
        sess_options.enable_mem_pattern = False

        # Run deterministically on CPU inside the memory-capped subprocess to avoid
        # GPU driver unified-memory virtual address mappings blowing past RLIMIT_AS.
        session = ort.InferenceSession(
            str(model_path),
            sess_options=sess_options,
            providers=["CPUExecutionProvider"],
        )
        inputs = session.get_inputs()
        if not inputs:
            conn.send(
                {
                    "ok": False,
                    "error_type": "execution_error",
                    "error": "ONNX model defines no inputs",
                    "sandbox_telemetry": telemetry,
                }
            )
            return

        frame = payload.get("frame")
        frame_shape = tuple(payload.get("frame_shape", (720, 1280)))
        feed = {inputs[0].name: _prepare_onnx_input(frame, inputs[0])}
        raw_outputs = session.run(None, feed)
        detections = _parse_onnx_detections(
            raw_outputs,
            output_classes=list(payload.get("output_classes", [])),
            confidence_threshold=float(payload.get("confidence_threshold", 0.4)),
            frame_shape=(int(frame_shape[0]), int(frame_shape[1])),
        )
        telemetry["onnx_sha256_verified"] = True
        telemetry["providers"] = list(session.get_providers())
        telemetry["execution_provider"] = CPU_EP
        conn.send(
            {
                "ok": True,
                "detections": detections,
                "sandbox_telemetry": telemetry,
            }
        )
    except Exception as exc:  # pragma: no cover - defensive IPC reporting
        try:
            conn.send(
                {
                    "ok": False,
                    "error_type": "execution_error",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


class SandboxedONNXPluginRunner(VisionDetectorPlugin):
    """Executes a verified signed ONNX detector model inside a spawn-isolated worker process."""

    def __init__(
        self,
        manifest: PluginManifest,
        *,
        bundle: SignedONNXBundle,
        verified_model_path: Path,
        execution_provider: str = CPU_EP,
        _worker_target: Callable[[dict[str, Any], Any], None] | None = None,
    ) -> None:
        super().__init__(manifest)
        self.bundle = bundle
        self.verified_model_path = verified_model_path
        self.execution_provider: str = str(execution_provider or CPU_EP)
        self._worker_target = _worker_target or _onnx_sandbox_worker
        self.last_execution_telemetry: dict[str, Any] | None = None

    def initialize(self, config: dict[str, Any] | None = None) -> None:
        verify_signed_onnx_bundle(
            bundle=self.bundle,
            plugin_id=self.manifest.plugin_id,
            version=self.manifest.version,
            plugin_type=self.manifest.plugin_type.value,
            output_classes=self.manifest.output_classes,
        )
        self.is_initialized = True

    def detect(
        self,
        frame: Any,
        confidence_threshold: float = 0.4,
    ) -> list[dict[str, Any]]:
        """Run verified ONNX inference in an isolated spawn worker with strict timeout kill."""
        caps = set(self.bundle.capabilities)
        if "vision_detect" not in caps or "read_frame_readonly" not in caps:
            raise PluginCapabilityError(
                f"Plugin '{self.manifest.plugin_id}' lacks required capabilities "
                "('vision_detect' and 'read_frame_readonly')"
            )

        if frame is not None and hasattr(frame, "shape"):
            h, w = int(frame.shape[0]), int(frame.shape[1])
            if h > 2160 or w > 3840:
                raise PluginSandboxError(
                    f"Frame dimensions ({h}x{w}) exceed maximum sandbox input bounds (2160x3840)"
                )
            frame_shape = (h, w)
        else:
            frame_shape = (720, 1280)

        payload: dict[str, Any] = {
            "plugin_id": self.manifest.plugin_id,
            "onnx_model_path": str(self.verified_model_path),
            "onnx_sha256": self.bundle.onnx_sha256.lower(),
            "output_classes": list(self.manifest.output_classes),
            "confidence_threshold": float(confidence_threshold),
            "max_memory_mb": int(self.bundle.max_memory_mb),
            "timeout_ms": int(self.bundle.timeout_ms),
            "frame": frame,
            "frame_shape": frame_shape,
        }

        ctx = mp.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(
            target=self._worker_target,
            args=(payload, child_conn),
            daemon=True,
        )

        timeout_s = max(0.05, float(self.bundle.timeout_ms) / 1000.0)
        proc.start()
        child_conn.close()

        try:
            deadline = time.monotonic() + timeout_s
            ready = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if parent_conn.poll(min(remaining, 0.05)):
                    ready = True
                    break
                if not proc.is_alive():
                    ready = parent_conn.poll(0.05)
                    break

            if not ready:
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=2.0)
                raise PluginTimeoutError(
                    f"Sandboxed plugin '{self.manifest.plugin_id}' exceeded "
                    f"timeout of {self.bundle.timeout_ms}ms and was killed"
                )

            try:
                result = parent_conn.recv()
            except EOFError as exc:
                proc.join(timeout=2.0)
                raise PluginSandboxExecutionError(
                    f"Sandboxed plugin '{self.manifest.plugin_id}' worker exited "
                    f"without returning a result (exitcode={proc.exitcode})"
                ) from exc

            proc.join(timeout=2.0)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)
        finally:
            try:
                parent_conn.close()
            except Exception:
                pass
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=1.0)

        if not isinstance(result, dict):
            raise PluginSandboxExecutionError("Sandboxed plugin worker returned malformed IPC payload")

        self.last_execution_telemetry = result.get("sandbox_telemetry")
        if not result.get("ok"):
            err_type = result.get("error_type")
            err_msg = str(result.get("error") or "Unknown sandbox worker error")
            if err_type == "integrity_error":
                raise PluginSignatureError(err_msg)
            raise PluginSandboxExecutionError(err_msg)

        detections = result.get("detections")
        if not isinstance(detections, list):
            raise PluginSandboxExecutionError("Sandboxed plugin worker returned invalid detections list")
        return detections[:MAX_DETECTIONS_PER_FRAME]
