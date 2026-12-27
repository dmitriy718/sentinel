"""TUF-style signed OTA bundle verification, streaming artifact hashing, staged state machine & anti-rollback (F4.17 / Rank 35)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_public_key,
)

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

ARTIFACT_CHUNK_BYTES = 64 * 1024  # 64 KiB streaming chunks
DEFAULT_MAX_ARTIFACT_BYTES = 512 * 1024 * 1024  # 512 MiB default ceiling
_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class OTAVerificationError(ValueError):
    """Raised on invalid OTA manifest digest/signature, trust root policy, artifact violation, or anti-rollback."""


class OTAStateTransitionError(ValueError):
    """Raised on illegal OTA lifecycle state transitions or unmet verification/health preconditions."""


def canonical_manifest_bytes(manifest: Any) -> bytes:
    """Serialize an OTA manifest deterministically for SHA-256 and Ed25519 signing/verification."""
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")


# Backwards-compatible internal alias
_canonical = canonical_manifest_bytes


def validate_bundle_id(bundle_id: Any) -> str:
    """Validate bundle_id as a safe, traversal-free identifier."""
    if not isinstance(bundle_id, str) or not _BUNDLE_ID_RE.fullmatch(bundle_id):
        raise OTAVerificationError(
            "Malformed OTA bundle_id: must be 1-64 chars of [A-Za-z0-9._-] starting with alphanumeric"
        )
    if ".." in bundle_id:
        raise OTAVerificationError("Malformed OTA bundle_id: path traversal sequence forbidden")
    return bundle_id


def validate_sha256_hex(digest: Any, *, label: str = "sha256") -> str:
    """Validate and normalize a 64-character hexadecimal SHA-256 digest."""
    if not isinstance(digest, str) or not _SHA256_HEX_RE.fullmatch(digest.strip()):
        raise OTAVerificationError(f"Malformed OTA {label}: expected 64-character hex SHA-256")
    return digest.strip().lower()


def _normalize_pem_bytes(pem: bytes | str) -> bytes:
    raw = pem.encode("utf-8") if isinstance(pem, str) else bytes(pem)
    text_val = raw.decode("utf-8", errors="strict").strip()
    if "\\n" in text_val and "\n" not in text_val:
        text_val = text_val.replace("\\n", "\n").strip()
    return (text_val + "\n").encode("utf-8")


def _active_environment(environment: str | None = None, config: Any | None = None) -> str:
    if environment is not None and str(environment).strip():
        return str(environment).strip().lower()
    if config is not None and getattr(config, "environment", None):
        return str(config.environment).strip().lower()
    raw = os.getenv("SENTINEL_ENVIRONMENT") or os.getenv("SENTINEL_ENV")
    if raw and raw.strip():
        return raw.strip().lower()
    try:
        from sentinel.config import load_config  # noqa: PLC0415

        return str(load_config().environment).strip().lower()
    except Exception:
        return "development"


def resolve_ota_release_public_key_pem(
    *,
    release_public_key_pem: bytes | str | None = None,
    public_key_pem: bytes | str | None = None,
    environment: str | None = None,
    config: Any | None = None,
) -> bytes:
    """Resolve the OTA release-authority Ed25519 public key PEM.

    In production, a dedicated release-authority public key is mandatory and the
    local appliance's own HardwareRootOfTrust vault key is explicitly refused so
    a compromised appliance cannot self-sign malicious OTA updates.
    """
    env = _active_environment(environment=environment, config=config)

    explicit: bytes | None = None
    if release_public_key_pem is not None and public_key_pem is not None:
        norm_rel = _normalize_pem_bytes(release_public_key_pem)
        norm_pub = _normalize_pem_bytes(public_key_pem)
        if not hmac.compare_digest(norm_rel, norm_pub):
            raise OTAVerificationError(
                "Conflicting release_public_key_pem and public_key_pem arguments"
            )
        explicit = norm_rel
    elif release_public_key_pem is not None:
        explicit = _normalize_pem_bytes(release_public_key_pem)
    elif public_key_pem is not None:
        explicit = _normalize_pem_bytes(public_key_pem)

    resolved: bytes | None = explicit
    if resolved is None:
        env_pem = os.getenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM")
        if env_pem and env_pem.strip():
            resolved = _normalize_pem_bytes(env_pem)

    if resolved is None:
        rel_path = (os.getenv("SENTINEL_OTA_RELEASE_PUBKEY_PATH") or "").strip()
        pub_file = (os.getenv("SENTINEL_OTA_PUBLIC_KEY_FILE") or "").strip()

        def _read_pubkey_file(path_str: str) -> bytes:
            key_path = Path(path_str)
            try:
                content = key_path.read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise OTAVerificationError(
                    f"Configured OTA release-authority public key path is unreadable: {key_path}"
                ) from exc
            if not content:
                raise OTAVerificationError(
                    f"Configured OTA release-authority public key file is empty: {key_path}"
                )
            return _normalize_pem_bytes(content)

        rel_pem = _read_pubkey_file(rel_path) if rel_path else None
        file_pem = _read_pubkey_file(pub_file) if pub_file else None
        if rel_pem is not None and file_pem is not None:
            if not hmac.compare_digest(rel_pem, file_pem):
                raise OTAVerificationError(
                    "Conflicting SENTINEL_OTA_RELEASE_PUBKEY_PATH and SENTINEL_OTA_PUBLIC_KEY_FILE keys"
                )
            resolved = rel_pem
        elif rel_pem is not None:
            resolved = rel_pem
        elif file_pem is not None:
            resolved = file_pem
        elif config is not None:
            cfg_path = getattr(config, "ota_release_pubkey_path", None)
            if cfg_path and str(cfg_path).strip():
                resolved = _read_pubkey_file(str(cfg_path).strip())

    if env == "production":
        if resolved is None:
            raise OTAVerificationError(
                "Production OTA verification requires a dedicated release-authority public key "
                "(configure SENTINEL_OTA_RELEASE_PUBKEY_PATH, SENTINEL_OTA_PUBLIC_KEY_FILE, "
                "or SENTINEL_OTA_RELEASE_PUBKEY_PEM); refusing local appliance vault key"
            )
        try:
            local_vault_pem = _normalize_pem_bytes(global_hardware_rot.public_key_pem)
            if hmac.compare_digest(resolved, local_vault_pem):
                raise OTAVerificationError(
                    "Production OTA verification refuses self-signed local appliance vault key; "
                    "configure an external release-authority public key"
                )
        except OTAVerificationError:
            raise
        except Exception:
            # If local vault isn't initialized, we still have an explicit external release key.
            pass
        return resolved

    if resolved is not None:
        return resolved

    return _normalize_pem_bytes(global_hardware_rot.public_key_pem)


def build_signed_ota_manifest(
    *,
    bundle_id: str,
    ota_sequence: int,
    target_version: str,
    artifact_sha256: str,
    canary_percent: int = 10,
    rot: HardwareRootOfTrust | None = None,
    private_key: Ed25519PrivateKey | None = None,
) -> dict[str, Any]:
    """Build and Ed25519-sign a canonical OTA bundle manifest."""
    clean_bundle_id = validate_bundle_id(bundle_id)
    clean_artifact_sha = validate_sha256_hex(artifact_sha256, label="artifact_sha256")
    if isinstance(ota_sequence, bool) or int(ota_sequence) <= 0:
        raise OTAVerificationError("OTA manifest ota_sequence must be a positive integer")

    if private_key is not None:
        pub_pem = private_key.public_key().public_bytes(
            encoding=Encoding.PEM,
            format=PublicFormat.SubjectPublicKeyInfo,
        )
        fingerprint = hashlib.sha256(pub_pem).hexdigest()
        sign_fn = private_key.sign
    else:
        signer = rot or global_hardware_rot
        fingerprint = signer.public_key_fingerprint
        sign_fn = signer.sign_bytes

    manifest = {
        "bundle_id": clean_bundle_id,
        "ota_sequence": int(ota_sequence),
        "target_version": str(target_version),
        "artifact_sha256": clean_artifact_sha,
        "canary_percent": max(1, min(100, int(canary_percent))),
        "public_key_fingerprint": fingerprint,
    }
    raw = canonical_manifest_bytes(manifest)
    sig = sign_fn(raw)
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
    manifest_sha256: str | None = None,
    release_public_key_pem: bytes | str | None = None,
    public_key_pem: bytes | str | None = None,
    environment: str | None = None,
    config: Any | None = None,
) -> str:
    """Verify canonical manifest_sha256, monotonic anti-rollback sequence, and Ed25519 signature.

    Returns the verified canonical ``manifest_sha256`` hex digest.
    """
    if not isinstance(manifest, dict):
        raise OTAVerificationError("Malformed OTA manifest: expected JSON object")

    validate_bundle_id(manifest.get("bundle_id"))
    target_version = manifest.get("target_version")
    if not isinstance(target_version, str) or not target_version.strip():
        raise OTAVerificationError("Malformed OTA manifest target_version")
    validate_sha256_hex(manifest.get("artifact_sha256"), label="artifact_sha256")

    raw_seq = manifest.get("ota_sequence")
    if isinstance(raw_seq, bool):
        raise OTAVerificationError("Malformed OTA manifest ota_sequence")
    try:
        seq = int(raw_seq)
    except (KeyError, TypeError, ValueError) as exc:
        raise OTAVerificationError("Malformed OTA manifest ota_sequence") from exc
    if seq <= 0:
        raise OTAVerificationError("Malformed OTA manifest ota_sequence: must be positive")

    raw = canonical_manifest_bytes(manifest)
    expected_sha = hashlib.sha256(raw).hexdigest()
    if manifest_sha256 is not None:
        provided_sha = validate_sha256_hex(manifest_sha256, label="manifest_sha256")
        if not hmac.compare_digest(provided_sha, expected_sha):
            raise OTAVerificationError(
                "OTA manifest_sha256 mismatch against canonical manifest bytes"
            )

    if seq <= int(current_sequence):
        raise OTAVerificationError(
            f"OTA anti-rollback blocked: sequence {seq} <= active {current_sequence}"
        )

    pem_bytes = resolve_ota_release_public_key_pem(
        release_public_key_pem=release_public_key_pem,
        public_key_pem=public_key_pem,
        environment=environment,
        config=config,
    )

    try:
        sig_bytes = base64.b64decode(signature_b64, validate=True)
        pub = load_pem_public_key(pem_bytes)
        if not isinstance(pub, Ed25519PublicKey):
            raise OTAVerificationError("OTA release public key must be Ed25519")
        pub.verify(sig_bytes, raw)
    except OTAVerificationError:
        raise
    except Exception as exc:
        raise OTAVerificationError("Invalid OTA manifest Ed25519 signature") from exc

    return expected_sha


def verify_ota_artifact(
    artifact_path: Path | str,
    expected_sha256: str,
    *,
    max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    allowed_root: Path | None = None,
) -> tuple[bool, str, int]:
    """Stream-verify an OTA artifact's SHA-256 in 64 KiB chunks without loading into RAM.

    Rejects path traversal, symlinks, non-regular files, empty files, and size violations
    by raising ``OTAVerificationError``. Returns ``(matched, actual_sha256, size_bytes)``.
    """
    expected_norm = validate_sha256_hex(expected_sha256, label="expected_sha256")
    if max_bytes <= 0:
        raise OTAVerificationError("max_bytes must be positive")

    path = Path(artifact_path)
    if ".." in path.parts:
        raise OTAVerificationError("OTA artifact path traversal is forbidden")

    if allowed_root is not None:
        root_resolved = Path(allowed_root).resolve()
        # Reject any symlink along the relative path inside allowed_root
        probe = path
        while True:
            if probe.is_symlink():
                raise OTAVerificationError(f"OTA artifact symlink is forbidden: {probe}")
            if probe == probe.parent:
                break
            try:
                if probe.resolve() == root_resolved:
                    break
            except OSError:
                break
            probe = probe.parent
        try:
            resolved_path = path.resolve(strict=True)
        except OSError as exc:
            raise OTAVerificationError(f"OTA artifact file not found: {path}") from exc
        if not resolved_path.is_relative_to(root_resolved):
            raise OTAVerificationError("OTA artifact path escapes staging root")

    if path.is_symlink():
        raise OTAVerificationError("OTA artifact symlink is forbidden")

    try:
        st = os.lstat(path)
    except OSError as exc:
        raise OTAVerificationError(f"OTA artifact file not accessible: {path}") from exc

    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise OTAVerificationError("OTA artifact must be a regular file (symlinks/special files forbidden)")

    if st.st_size <= 0:
        raise OTAVerificationError("OTA artifact file is empty")
    if st.st_size > max_bytes:
        raise OTAVerificationError(
            f"OTA artifact size {st.st_size} exceeds maximum allowed {max_bytes} bytes"
        )

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise OTAVerificationError(f"Failed to open OTA artifact safely: {exc}") from exc

    hasher = hashlib.sha256()
    total_bytes = 0
    try:
        with os.fdopen(fd, "rb") as fh:
            while True:
                chunk = fh.read(ARTIFACT_CHUNK_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise OTAVerificationError(
                        f"OTA artifact stream exceeded maximum allowed {max_bytes} bytes"
                    )
                hasher.update(chunk)
    except OTAVerificationError:
        raise
    except OSError as exc:
        raise OTAVerificationError(f"Failed while reading OTA artifact: {exc}") from exc

    if total_bytes <= 0:
        raise OTAVerificationError("OTA artifact file is empty")

    actual_sha256 = hasher.hexdigest()
    matched = hmac.compare_digest(actual_sha256, expected_norm)
    return matched, actual_sha256, total_bytes


def evaluate_health_gate(
    *,
    health_ok: bool,
    error_rate_pct: float = 0.0,
    crash_count: int = 0,
    max_error_rate_pct: float = 5.0,
    checks: dict[str, Any] | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Evaluate activation/rollout health-gate preconditions."""
    reasons: list[str] = []
    if not bool(health_ok):
        reasons.append("health_ok_false")
    if isinstance(crash_count, bool) or int(crash_count) != 0:
        reasons.append(f"crash_count_nonzero:{int(crash_count)}")
    err_rate = float(error_rate_pct) if not isinstance(error_rate_pct, bool) else math.nan
    max_rate = float(max_error_rate_pct) if not isinstance(max_error_rate_pct, bool) else math.nan
    if not math.isfinite(err_rate) or not math.isfinite(max_rate):
        reasons.append("error_rate_pct_non_finite")
    elif err_rate < 0.0 or max_rate < 0.0 or err_rate > max_rate:
        reasons.append(
            f"error_rate_pct_exceeded:{err_rate:.3f}>{max_rate:.3f}"
        )

    passed = len(reasons) == 0
    details = {
        "passed": passed,
        "health_ok": bool(health_ok),
        "error_rate_pct": err_rate if math.isfinite(err_rate) else None,
        "max_error_rate_pct": max_rate if math.isfinite(max_rate) else None,
        "crash_count": int(crash_count),
        "checks": dict(checks or {}),
        "reasons": reasons,
        "evaluated_at": datetime.now(timezone.utc).isoformat(),
    }
    return passed, details


class OTAStateMachine:
    """Explicit OTA bundle lifecycle state machine enforcing artifact & health preconditions."""

    VALID_STATES: frozenset[str] = frozenset(
        {
            "manifest_staged",
            "artifact_verified",
            "installed_staged",
            "canary_active",
            "rolled_out",
            "rolled_back",
            "failed",
        }
    )

    ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
        "manifest_staged": frozenset({"artifact_verified", "failed"}),
        "artifact_verified": frozenset({"installed_staged", "failed"}),
        "installed_staged": frozenset({"canary_active", "rolled_back", "failed"}),
        "canary_active": frozenset({"rolled_out", "rolled_back", "failed"}),
        "rolled_out": frozenset({"rolled_back"}),
        "rolled_back": frozenset(),
        "failed": frozenset(),
    }

    ARTIFACT_REQUIRED_STATES: frozenset[str] = frozenset(
        {"installed_staged", "canary_active", "rolled_out"}
    )
    HEALTH_GATE_REQUIRED_STATES: frozenset[str] = frozenset(
        {"canary_active", "rolled_out"}
    )

    @classmethod
    def assert_valid_transition(
        cls,
        current: str,
        target: str,
        *,
        artifact_verified: bool = False,
        health_gate_passed: bool = False,
    ) -> None:
        """Validate a state transition and enforce artifact/health gate invariants."""
        if current not in cls.VALID_STATES:
            raise OTAStateTransitionError(f"Unknown current OTA state: {current!r}")
        if target not in cls.VALID_STATES:
            raise OTAStateTransitionError(f"Unknown target OTA state: {target!r}")
        if target not in cls.ALLOWED_TRANSITIONS[current]:
            raise OTAStateTransitionError(
                f"Illegal OTA transition from {current!r} to {target!r}"
            )
        if target in cls.ARTIFACT_REQUIRED_STATES and not artifact_verified:
            raise OTAStateTransitionError(
                f"Cannot transition OTA bundle to {target!r} before artifact SHA-256 is verified"
            )
        if target in cls.HEALTH_GATE_REQUIRED_STATES and not health_gate_passed:
            raise OTAStateTransitionError(
                f"Cannot transition OTA bundle to {target!r} without a passing health gate"
            )

    @classmethod
    def can_transition(
        cls,
        current: str,
        target: str,
        *,
        artifact_verified: bool = False,
        health_gate_passed: bool = False,
    ) -> bool:
        try:
            cls.assert_valid_transition(
                current,
                target,
                artifact_verified=artifact_verified,
                health_gate_passed=health_gate_passed,
            )
            return True
        except OTAStateTransitionError:
            return False


def evaluate_canary_rollout(
    *,
    healthy_nodes: int,
    total_nodes: int,
    crash_rate: float,
    max_crash_rate: float = 0.05,
) -> str:
    """Promote clean canary cohorts or automatically roll back unhealthy ones."""
    if isinstance(crash_rate, bool) or isinstance(max_crash_rate, bool):
        return "rolled_back"
    cr = float(crash_rate)
    mcr = float(max_crash_rate)
    if (
        not math.isfinite(cr)
        or not math.isfinite(mcr)
        or cr < 0.0
        or mcr < 0.0
        or total_nodes <= 0
        or healthy_nodes < total_nodes
        or cr > mcr
    ):
        return "rolled_back"
    return "rolled_out"
