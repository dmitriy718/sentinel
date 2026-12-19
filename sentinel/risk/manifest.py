"""Pinned manifest and SHA-256 verification for custom-trained FP16 E-Net ONNX models.

Privacy invariant: E-Net operates exclusively over allowlisted physical scalar
sequences ``(B, T=8, D=25)`` from :data:`sentinel.patterns.catalog.FEATURE_ALLOWLIST`.
Nothing in :mod:`sentinel.risk` ever imports ``sentinel.faces.*`` or persists
tracker IDs, bounding boxes, crops, or biometric identifiers.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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

    def to_dict(self) -> dict[str, Any]:
        return {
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
        }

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
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, KeyError) and exc.args and exc.args[0] == "name":
                raise ENetManifestError(
                    f"E-Net manifest schema mismatch: missing 'name' (expected {ENET_MODEL_NAME!r})"
                ) from exc
            raise ENetManifestError(f"Malformed E-Net manifest fields: {exc}") from exc

        if name != ENET_MODEL_NAME:
            raise ENetManifestError(
                f"E-Net manifest schema mismatch: expected name={ENET_MODEL_NAME!r}, got {name!r}"
            )
        if not _SHA_RE.fullmatch(sha256):
            raise ENetManifestError("Manifest SHA-256 must be 64 lowercase hex characters")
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
        )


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
    manifest_out: Path | str | None = None,
) -> ENetManifest:
    """Compute SHA-256 and byte size of *onnx_path* and atomically write its manifest."""
    path = Path(onnx_path)
    if not path.is_file():
        raise ENetManifestError(f"Cannot write manifest for missing ONNX file: {path.name}")
    mgf_clean = {pat: float((null_mgf_log_z or {}).get(pat, 0.0)) for pat in ENET_PATTERNS}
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
    )
    target = Path(manifest_out) if manifest_out is not None else manifest_path_for(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return manifest


def load_enet_manifest(manifest_path: Path | str) -> ENetManifest:
    path = Path(manifest_path)
    if not path.is_file():
        raise ENetManifestError(f"E-Net manifest missing: {path.name}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ENetManifestError(f"Could not parse E-Net manifest {path.name}: {exc}") from exc
    return ENetManifest.from_dict(raw)


def verify_enet_model(
    onnx_path: Path | str,
    manifest: ENetManifest | None = None,
) -> ENetManifest:
    """Verify *onnx_path* size and SHA-256 against *manifest* (or its sibling manifest file)."""
    path = Path(onnx_path)
    if not path.is_file():
        raise ENetManifestError(f"E-Net ONNX model is missing: {path.name}")
    resolved = manifest if manifest is not None else load_enet_manifest(manifest_path_for(path))
    actual_size = path.stat().st_size
    if actual_size != resolved.size_bytes:
        raise ENetManifestError(
            f"E-Net ONNX size mismatch for {path.name}: expected {resolved.size_bytes}, got {actual_size}"
        )
    actual_sha = sha256_file(path)
    if not hmac.compare_digest(actual_sha, resolved.sha256):
        raise ENetManifestError(f"E-Net ONNX SHA-256 mismatch for {path.name}")
    return resolved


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
