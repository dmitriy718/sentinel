"""Pinned manifest and SHA-256 verification for custom-trained FP16 E-Net ONNX models.

Privacy invariant: E-Net operates exclusively over allowlisted physical scalar
sequences ``(B, T=8, D=25)`` from :data:`sentinel.patterns.catalog.FEATURE_ALLOWLIST`.
Nothing in :mod:`sentinel.risk` ever imports ``sentinel.faces.*`` or persists
tracker IDs, bounding boxes, crops, or biometric identifiers.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)

from sentinel.patterns.catalog import FEATURE_ALLOWLIST, PATTERNS, SCORER_VERSION

_CHUNK = 1024 * 1024
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")

ENET_MODEL_NAME = "sentinel-enet-conformal-v2"
ENET_FILENAME = "enet_fp16.onnx"
ENET_MANIFEST_FILENAME = "enet_fp16.manifest.json"
ENET_OPSET_VERSION = 18
ENET_WINDOW_T = 8
ENET_FEATURES: tuple[str, ...] = tuple(sorted(FEATURE_ALLOWLIST))
ENET_PATTERNS: tuple[str, ...] = tuple(sorted(PATTERNS))
ENET_BUCKETS: tuple[int, ...] = (1, 2, 4, 8, 16)
ENET_GPU_MEM_LIMIT_BYTES: int = 12 * 1024 * 1024
ENET_DEFAULT_DELTA_BOUND: float = 1.5


class ENetManifestError(RuntimeError):
    """Raised when an E-Net ONNX artifact or manifest is missing or invalid."""


def _validate_calibration_summary(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ENetManifestError("E-Net manifest calibration_summary must be a JSON object")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k:
            raise ENetManifestError("E-Net manifest calibration_summary keys must be non-empty strings")
        if isinstance(v, float) and not math.isfinite(v):
            raise ENetManifestError(f"E-Net manifest calibration_summary[{k!r}] must be finite")
        out[k] = v
    try:
        json.dumps(out, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ENetManifestError(f"E-Net manifest calibration_summary is not valid JSON: {exc}") from exc
    return out


def _load_ed25519_private_key(private_key_pem: bytes | str | Ed25519PrivateKey) -> Ed25519PrivateKey:
    if isinstance(private_key_pem, Ed25519PrivateKey):
        return private_key_pem
    pem_bytes = private_key_pem.encode("utf-8") if isinstance(private_key_pem, str) else bytes(private_key_pem)
    try:
        loaded = load_pem_private_key(pem_bytes, password=None)
    except Exception as exc:
        raise ENetManifestError(f"Could not load Ed25519 private key: {exc}") from exc
    if not isinstance(loaded, Ed25519PrivateKey):
        raise ENetManifestError(f"Expected Ed25519 private key, got {type(loaded).__name__}")
    return loaded


def _load_ed25519_public_key(public_key_pem: bytes | str | Ed25519PublicKey) -> Ed25519PublicKey:
    if isinstance(public_key_pem, Ed25519PublicKey):
        return public_key_pem
    pem_bytes = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else bytes(public_key_pem)
    try:
        loaded = load_pem_public_key(pem_bytes)
    except Exception as exc:
        raise ENetManifestError(f"Could not load Ed25519 public key: {exc}") from exc
    if not isinstance(loaded, Ed25519PublicKey):
        raise ENetManifestError(f"Expected Ed25519 public key, got {type(loaded).__name__}")
    return loaded


def ed25519_public_key_fingerprint(public_key_pem: bytes | str | Ed25519PublicKey) -> str:
    """Return canonical SHA-256 hex fingerprint of an Ed25519 public key SPKI PEM."""
    pub = _load_ed25519_public_key(public_key_pem)
    canonical_pem = pub.public_bytes(encoding=Encoding.PEM, format=PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(canonical_pem).hexdigest()


@dataclass(frozen=True)
class ENetManifest:
    name: str
    filename: str
    sha256: str
    size_bytes: int
    opset_version: int
    dtype: str
    window_t: int
    features: tuple[str, ...]
    patterns: tuple[str, ...]
    delta_bound: float
    null_mgf_log_z: dict[str, float]
    scorer_version: str
    created_at: str
    calibration_dataset_sha256: str = ""
    calibration_summary: dict[str, Any] = field(default_factory=dict)
    signature_b64: str | None = None
    signer_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "filename": self.filename,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "opset_version": self.opset_version,
            "dtype": self.dtype,
            "window_t": self.window_t,
            "features": list(self.features),
            "patterns": list(self.patterns),
            "delta_bound": self.delta_bound,
            "null_mgf_log_z": dict(self.null_mgf_log_z),
            "scorer_version": self.scorer_version,
            "created_at": self.created_at,
            "calibration_dataset_sha256": self.calibration_dataset_sha256,
            "calibration_summary": dict(self.calibration_summary),
        }
        if self.signature_b64 is not None:
            payload["signature_b64"] = self.signature_b64
        if self.signer_fingerprint is not None:
            payload["signer_fingerprint"] = self.signer_fingerprint
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ENetManifest:
        if not isinstance(raw, dict):
            raise ENetManifestError("E-Net manifest must be a JSON object")
        try:
            name = str(raw["name"]).strip()
            sha256 = str(raw["sha256"]).strip().lower()
            size_bytes = int(raw["size_bytes"])
            opset_version = int(raw.get("opset_version", ENET_OPSET_VERSION))
            window_t = int(raw.get("window_t", ENET_WINDOW_T))
            features = tuple(str(f) for f in raw["features"])
            patterns = tuple(str(p) for p in raw["patterns"])
            delta_bound = float(raw.get("delta_bound", ENET_DEFAULT_DELTA_BOUND))
            raw_mgf = raw.get("null_mgf_log_z") or {}
            raw_cal_sha = raw.get("calibration_dataset_sha256")
            calibration_dataset_sha256 = (
                str(raw_cal_sha).strip().lower() if raw_cal_sha is not None and str(raw_cal_sha).strip() else ""
            )
            raw_sig = raw.get("signature_b64")
            signature_b64 = str(raw_sig).strip() if raw_sig is not None and str(raw_sig).strip() else None
            raw_fp = raw.get("signer_fingerprint")
            signer_fingerprint = str(raw_fp).strip().lower() if raw_fp is not None and str(raw_fp).strip() else None
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, KeyError) and exc.args and exc.args[0] == "name":
                raise ENetManifestError(
                    f"E-Net manifest schema mismatch: missing 'name' (expected {ENET_MODEL_NAME!r})"
                ) from exc
            raise ENetManifestError(f"Malformed E-Net manifest fields: {exc}") from exc

        calibration_summary = _validate_calibration_summary(raw.get("calibration_summary"))

        if name != ENET_MODEL_NAME:
            raise ENetManifestError(
                f"E-Net manifest schema mismatch: expected name={ENET_MODEL_NAME!r}, got {name!r}"
            )
        if not _SHA_RE.fullmatch(sha256):
            raise ENetManifestError("Manifest SHA-256 must be 64 lowercase hex characters")
        if calibration_dataset_sha256 and not _SHA_RE.fullmatch(calibration_dataset_sha256):
            raise ENetManifestError(
                "Manifest calibration_dataset_sha256 must be empty or 64 lowercase hex characters"
            )
        if signer_fingerprint is not None and not _SHA_RE.fullmatch(signer_fingerprint):
            raise ENetManifestError("Manifest signer_fingerprint must be 64 lowercase hex characters")
        if size_bytes <= 0:
            raise ENetManifestError("Manifest size_bytes must be positive")
        if opset_version != ENET_OPSET_VERSION:
            raise ENetManifestError(f"Expected opset {ENET_OPSET_VERSION}, got {opset_version}")
        if window_t != ENET_WINDOW_T:
            raise ENetManifestError(f"Expected window_t={ENET_WINDOW_T}, got {window_t}")
        disallowed = [f for f in features if f not in FEATURE_ALLOWLIST]
        if disallowed:
            raise ValueError(f"Manifest contains non-allowlisted features: {disallowed}")
        if features != ENET_FEATURES:
            raise ENetManifestError(
                f"Manifest feature ordering does not match canonical FEATURE_ALLOWLIST "
                f"(expected {len(ENET_FEATURES)} features, got {len(features)})"
            )
        if patterns != ENET_PATTERNS:
            raise ENetManifestError(
                f"Manifest pattern ordering does not match canonical PATTERNS "
                f"(expected {len(ENET_PATTERNS)} patterns, got {len(patterns)})"
            )
        if not math.isfinite(delta_bound) or delta_bound <= 0.0 or delta_bound > 5.0:
            raise ENetManifestError("Manifest delta_bound must be in (0, 5]")

        null_mgf_log_z: dict[str, float] = {}
        for pat in ENET_PATTERNS:
            val = float(raw_mgf.get(pat, 0.0))
            if not math.isfinite(val):
                raise ENetManifestError(f"Non-finite null_mgf_log_z for pattern {pat!r}")
            null_mgf_log_z[pat] = val

        return cls(
            name=name,
            filename=str(raw.get("filename", ENET_FILENAME)),
            sha256=sha256,
            size_bytes=size_bytes,
            opset_version=opset_version,
            dtype=str(raw.get("dtype", "float16")),
            window_t=window_t,
            features=features,
            patterns=patterns,
            delta_bound=delta_bound,
            null_mgf_log_z=null_mgf_log_z,
            scorer_version=str(raw.get("scorer_version", SCORER_VERSION)),
            created_at=str(raw.get("created_at", "")),
            calibration_dataset_sha256=calibration_dataset_sha256,
            calibration_summary=calibration_summary,
            signature_b64=signature_b64,
            signer_fingerprint=signer_fingerprint,
        )


def enet_manifest_signing_payload(manifest_dict: Mapping[str, Any] | ENetManifest) -> bytes:
    """Return canonical UTF-8 sorted compact JSON preimage excluding signature fields."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, ENetManifest) else manifest_dict
    if not isinstance(raw, Mapping):
        raise ENetManifestError("E-Net manifest signing payload must be a mapping")
    stripped = {
        k: v
        for k, v in raw.items()
        if k not in {"signature_b64", "signer_fingerprint"}
    }
    try:
        return json.dumps(stripped, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ENetManifestError(f"Could not canonicalize E-Net manifest for signing: {exc}") from exc


def sign_enet_manifest(
    manifest_dict: Mapping[str, Any] | ENetManifest,
    private_key_pem: bytes | str | Ed25519PrivateKey,
) -> dict[str, Any]:
    """Sign an E-Net manifest with Ed25519 and return a copy with ``signature_b64`` & ``signer_fingerprint``."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, ENetManifest) else dict(manifest_dict)
    key = _load_ed25519_private_key(private_key_pem)
    preimage = enet_manifest_signing_payload(raw)
    sig_bytes = key.sign(preimage)
    out = dict(raw)
    out["signature_b64"] = base64.b64encode(sig_bytes).decode("ascii")
    out["signer_fingerprint"] = ed25519_public_key_fingerprint(key.public_key())
    return out


def verify_enet_manifest_signature(
    manifest_dict: Mapping[str, Any] | ENetManifest,
    public_key_pem: bytes | str | Ed25519PublicKey,
) -> bool:
    """Verify Ed25519 signature over an E-Net manifest; fail closed on missing, malformed, or tampered input."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, ENetManifest) else manifest_dict
    if not isinstance(raw, Mapping):
        raise ENetManifestError("E-Net manifest must be a mapping for signature verification")
    sig_b64 = raw.get("signature_b64")
    if not isinstance(sig_b64, str) or not sig_b64.strip():
        raise ENetManifestError("E-Net manifest is missing Ed25519 signature_b64")
    try:
        sig_bytes = base64.b64decode(sig_b64.strip(), validate=True)
    except Exception as exc:
        raise ENetManifestError(f"E-Net manifest signature_b64 is malformed: {exc}") from exc
    if len(sig_bytes) != 64:
        raise ENetManifestError(
            f"E-Net manifest Ed25519 signature must be 64 bytes (got {len(sig_bytes)})"
        )
    pub = _load_ed25519_public_key(public_key_pem)
    expected_fp = ed25519_public_key_fingerprint(pub)
    claimed_fp = raw.get("signer_fingerprint")
    if claimed_fp is not None and str(claimed_fp).strip():
        if not hmac.compare_digest(str(claimed_fp).strip().lower(), expected_fp):
            raise ENetManifestError("E-Net manifest signer_fingerprint does not match pinned public key")
    preimage = enet_manifest_signing_payload(raw)
    try:
        pub.verify(sig_bytes, preimage)
    except InvalidSignature as exc:
        raise ENetManifestError("E-Net manifest Ed25519 signature verification failed") from exc
    except Exception as exc:
        raise ENetManifestError(f"E-Net manifest signature verification error: {exc}") from exc
    return True


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_path_for(onnx_path: Path | str) -> Path:
    p = Path(onnx_path)
    if p.name == ENET_FILENAME:
        return p.with_name(ENET_MANIFEST_FILENAME)
    return p.with_suffix(".manifest.json")


def write_enet_manifest(
    onnx_path: Path | str,
    *,
    null_mgf_log_z: dict[str, float] | None = None,
    delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
    scorer_version: str = SCORER_VERSION,
    calibration_dataset_sha256: str = "",
    calibration_summary: Mapping[str, Any] | None = None,
    signing_private_key_pem: bytes | str | Ed25519PrivateKey | None = None,
    manifest_out: Path | str | None = None,
) -> ENetManifest:
    """Compute SHA-256 and byte size of *onnx_path*, optionally Ed25519-sign, and atomically write its manifest."""
    path = Path(onnx_path)
    if not path.is_file():
        raise ENetManifestError(f"Cannot write manifest for missing ONNX file: {path.name}")
    mgf_clean = {pat: float((null_mgf_log_z or {}).get(pat, 0.0)) for pat in ENET_PATTERNS}
    cal_sha = str(calibration_dataset_sha256 or "").strip().lower()
    if cal_sha and not _SHA_RE.fullmatch(cal_sha):
        raise ENetManifestError(
            "Manifest calibration_dataset_sha256 must be empty or 64 lowercase hex characters"
        )
    cal_summary = _validate_calibration_summary(calibration_summary)
    manifest = ENetManifest(
        name=ENET_MODEL_NAME,
        filename=path.name,
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
        opset_version=ENET_OPSET_VERSION,
        dtype="float16",
        window_t=ENET_WINDOW_T,
        features=ENET_FEATURES,
        patterns=ENET_PATTERNS,
        delta_bound=float(delta_bound),
        null_mgf_log_z=mgf_clean,
        scorer_version=scorer_version,
        created_at=datetime.now(timezone.utc).isoformat(),
        calibration_dataset_sha256=cal_sha,
        calibration_summary=cal_summary,
    )
    payload = manifest.to_dict()
    if signing_private_key_pem is not None:
        payload = sign_enet_manifest(payload, signing_private_key_pem)
    manifest = ENetManifest.from_dict(payload)
    target = Path(manifest_out) if manifest_out is not None else manifest_path_for(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return manifest


def _load_enet_manifest_raw(manifest_path: Path | str) -> tuple[ENetManifest, dict[str, Any]]:
    path = Path(manifest_path)
    if not path.is_file():
        raise ENetManifestError(f"E-Net manifest missing: {path.name}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ENetManifestError(f"Could not parse E-Net manifest {path.name}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ENetManifestError("E-Net manifest must be a JSON object")
    return ENetManifest.from_dict(raw), raw


def load_enet_manifest(manifest_path: Path | str) -> ENetManifest:
    manifest, _raw = _load_enet_manifest_raw(manifest_path)
    return manifest


def verify_enet_artifact(
    onnx_path: Path | str,
    manifest: ENetManifest | None = None,
    *,
    signing_public_key_pem: bytes | str | Ed25519PublicKey | None = None,
    require_signature: bool = False,
) -> ENetManifest:
    """Verify *onnx_path* size, SHA-256, and optional Ed25519 manifest signature (fail closed)."""
    path = Path(onnx_path)
    if not path.is_file():
        raise ENetManifestError(f"E-Net ONNX model is missing: {path.name}")
    if manifest is None:
        resolved, raw_dict = _load_enet_manifest_raw(manifest_path_for(path))
    else:
        resolved = manifest
        raw_dict = manifest.to_dict()
    if signing_public_key_pem is not None or require_signature:
        if signing_public_key_pem is None:
            raise ENetManifestError(
                "Ed25519 signing_public_key_pem is required when require_signature=True"
            )
        verify_enet_manifest_signature(raw_dict, signing_public_key_pem)
    actual_size = path.stat().st_size
    if actual_size != resolved.size_bytes:
        raise ENetManifestError(
            f"E-Net ONNX size mismatch for {path.name}: expected {resolved.size_bytes}, got {actual_size}"
        )
    actual_sha = sha256_file(path)
    if not hmac.compare_digest(actual_sha, resolved.sha256):
        raise ENetManifestError(f"E-Net ONNX SHA-256 mismatch for {path.name}")
    return resolved


verify_enet_model = verify_enet_artifact


def risk_models_dir(config: Any) -> Path:
    configured = getattr(getattr(config, "storage", None), "risk_models_dir", None)
    if configured:
        return Path(configured)
    models_dir = getattr(getattr(config, "storage", None), "models_dir", "models")
    return Path(models_dir) / "risk"


def enet_model_provisioned(config: Any) -> bool:
    base = risk_models_dir(config)
    onnx_path = base / ENET_FILENAME
    m_path = base / ENET_MANIFEST_FILENAME
    if not (onnx_path.is_file() and m_path.is_file()):
        return False
    try:
        m = load_enet_manifest(m_path)
        return onnx_path.stat().st_size == m.size_bytes
    except (ENetManifestError, OSError, ValueError):
        return False
