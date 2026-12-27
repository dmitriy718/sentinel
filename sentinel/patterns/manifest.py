"""Pinned pose model artifact (RTMPose-t body7) — single source of truth.

Provisioned exactly like the face models: ``scripts/download_models.py --pose``
downloads the pinned OpenMMLab zip over HTTPS, checks the zip's SHA-256,
extracts ``end2end.onnx``, checks its SHA-256 and size, and writes a provenance
record next to it. The runtime **never downloads**; :func:`resolve_pose_model`
only verifies the file in ``<models_dir>/pose`` against the hashes pinned here
(sidecar files are never trusted).

Provenance (plan D2, R3): the code is Apache-2.0, but the body7 training mix
includes datasets with research-only terms. Legal sign-off is a **release
gate** recorded in ``docs/legal/MODEL_PROVENANCE.md``; until it is recorded the
status endpoint reports ``provenance: pending_signoff``.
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
from typing import Any, Literal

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

from sentinel.patterns.catalog import MODEL_ID

_CHUNK = 1024 * 1024

STGCN_MODEL_NAME = "sentinel-stgcn-precursor-v1"
STGCN_PT_FILENAME = "stgcn_precursor.pt"
STGCN_ONNX_FILENAME = "stgcn_precursor.onnx"
STGCN_MAX_CHECKPOINT_BYTES = 16 * 1024 * 1024
STGCN_REQUIRED_PROVENANCE = "clean_commercial"
STGCN_ALLOWED_OPSETS: tuple[int, ...] = (17, 18)
STGCN_TEMPORAL_WINDOW = 24
PAIR_FEATURE_DIM = 8
STGCNDatasetKind = Literal["synthetic_clean_room", "consented_field", "hybrid_clean_room"]
STGCN_DATASET_KINDS: tuple[str, ...] = (
    "synthetic_clean_room",
    "consented_field",
    "hybrid_clean_room",
)

SINGLE_PERSON_STGCN_CLASSES: tuple[str, ...] = (
    "rapid_arm_raise",
    "postural_collapse",
    "concealment_tuck",
    "grab_and_egress",
    "evasive_loiter",
)
PAIR_SCENE_PRECURSOR_CLASSES: tuple[str, ...] = (
    "approach_surge",
    "crowd_compression",
    "tandem_tailgate",
)
PRECURSOR_CLASSES: tuple[str, ...] = (
    *SINGLE_PERSON_STGCN_CLASSES,
    *PAIR_SCENE_PRECURSOR_CLASSES,
)


class PoseModelError(RuntimeError):
    """The pose model is missing or fails verification."""


class STGCNManifestError(RuntimeError):
    """The ST-GCN precursor artifact or manifest is missing, tampered, or non-compliant."""


STGCNArtifactError = STGCNManifestError


@dataclass(frozen=True)
class PoseModelSpec:
    name: str
    model_id: str
    filename: str
    zip_url: str
    zip_sha256: str
    zip_size_bytes: int
    member: str
    sha256: str
    size_bytes: int
    spdx: str
    datasets: tuple[str, ...]
    provenance: str
    input_size: tuple[int, int]  # (width, height)
    simcc_split_ratio: float
    output_shapes: tuple[tuple[int, int], tuple[int, int]]  # per-sample (K, Wx), (K, Hy)


_STEM = "rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504"

RTMPOSE_T_BODY7 = PoseModelSpec(
    name="rtmpose-t-body7",
    model_id=MODEL_ID,
    filename="rtmpose-t_body7_end2end.onnx",
    zip_url=(
        "https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/"
        f"{_STEM}.zip"
    ),
    zip_sha256="937003a70832d9cc34ea16927f504792f3133e92dda1b9c626236bbbe9e805cb",
    zip_size_bytes=12_547_710,
    member=f"20230831/rtmpose_onnx/{_STEM}/end2end.onnx",
    sha256="a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f",
    size_bytes=13_350_364,
    spdx="Apache-2.0",
    datasets=(
        "COCO",
        "AI Challenger (AIC)",
        "CrowdPose",
        "MPII",
        "sub-JHMDB",
        "Halpe",
        "PoseTrack18",
    ),
    provenance="pending_signoff",
    input_size=(192, 256),
    simcc_split_ratio=2.0,
    output_shapes=((17, 384), (17, 512)),
)

RTMPOSE_T_COCO_CLEAN = PoseModelSpec(
    name="rtmpose-t-coco-clean",
    model_id="rtmpose-t-coco-clean@4.0.0",
    filename="rtmpose-t_coco_clean.onnx",
    zip_url="",
    zip_sha256="0" * 64,
    zip_size_bytes=0,
    member="rtmpose-t_coco_clean.onnx",
    sha256="0" * 64,
    size_bytes=0,
    spdx="Apache-2.0",
    datasets=("COCO-2017",),
    provenance="clean_commercial",
    input_size=(192, 256),
    simcc_split_ratio=2.0,
    output_shapes=((17, 384), (17, 512)),
)

POSE_MODEL = RTMPOSE_T_BODY7
_SHA_RE = re.compile(r"[0-9a-f]{64}")

if not POSE_MODEL.model_id.endswith("@" + POSE_MODEL.sha256[:8]):  # pragma: no cover - import-time guard
    raise PoseModelError("catalog.MODEL_ID does not match the pinned pose model hash")


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_pose_model(path: Path | str, spec: PoseModelSpec = POSE_MODEL) -> None:
    """Raise :class:`PoseModelError` unless *path* matches the code-pinned spec."""
    path = Path(path)
    if not _SHA_RE.fullmatch(spec.sha256):
        raise PoseModelError(f"Manifest SHA-256 for {spec.name} is malformed")
    if not path.is_file():
        raise PoseModelError(f"Pose model {spec.name} is missing: {path.name}")
    size = path.stat().st_size
    if size != spec.size_bytes:
        raise PoseModelError(f"Pose model {spec.name} size mismatch: expected {spec.size_bytes}, got {size}")
    if not hmac.compare_digest(sha256_file(path), spec.sha256):
        raise PoseModelError(f"Pose model {spec.name} SHA-256 mismatch")


def verify_pose_zip(path: Path | str, spec: PoseModelSpec = POSE_MODEL) -> None:
    path = Path(path)
    if not path.is_file() or path.stat().st_size != spec.zip_size_bytes:
        raise PoseModelError(f"Pose model archive for {spec.name} has the wrong size")
    if not hmac.compare_digest(sha256_file(path), spec.zip_sha256):
        raise PoseModelError(f"Pose model archive for {spec.name} SHA-256 mismatch")


def pose_models_dir(config) -> Path:
    """Where the pose model lives: ``storage.pose_models_dir`` or ``<models_dir>/pose``."""
    configured = getattr(config.storage, "pose_models_dir", None)
    return Path(configured) if configured else Path(config.storage.models_dir) / "pose"


def resolve_pose_model(models_dir: Path | str, spec: PoseModelSpec = POSE_MODEL) -> Path:
    """Verify the pinned model in *models_dir* and return its path (never downloads)."""
    path = Path(models_dir) / spec.filename
    verify_pose_model(path, spec)
    return path


def _clean_pose_model_provisioned(clean_path: Path) -> bool:
    if (
        not _SHA_RE.fullmatch(RTMPOSE_T_COCO_CLEAN.sha256)
        or RTMPOSE_T_COCO_CLEAN.sha256 == "0" * 64
        or RTMPOSE_T_COCO_CLEAN.size_bytes <= 0
    ):
        return False
    try:
        return (
            clean_path.is_file()
            and clean_path.stat().st_size == RTMPOSE_T_COCO_CLEAN.size_bytes
        )
    except OSError:
        return False


def pose_model_provisioned(config) -> bool:
    """Cheap readiness check (size only); the full hash check runs at load."""
    path = pose_models_dir(config) / POSE_MODEL.filename
    clean_path = pose_models_dir(config) / RTMPOSE_T_COCO_CLEAN.filename
    if _clean_pose_model_provisioned(clean_path):
        return True
    try:
        return path.is_file() and path.stat().st_size == POSE_MODEL.size_bytes
    except OSError:
        return False


def select_pose_manifest(models_dir: Path | str) -> PoseModelSpec:
    """Prefer clean-room Apache-2.0 COCO RTMPose if provisioned with pinned hash, else legacy body7."""
    clean_path = Path(models_dir) / RTMPOSE_T_COCO_CLEAN.filename
    if _clean_pose_model_provisioned(clean_path):
        return RTMPOSE_T_COCO_CLEAN
    return POSE_MODEL


# ── ST-GCN precursor artifact manifest & verification ────────────────────────


def _validate_eval_metrics(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise STGCNManifestError("ST-GCN manifest eval_metrics must be a JSON object")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str) or not k:
            raise STGCNManifestError("ST-GCN manifest eval_metrics keys must be non-empty strings")
        if isinstance(v, float) and not math.isfinite(v):
            raise STGCNManifestError(f"ST-GCN manifest eval_metrics[{k!r}] must be finite")
        out[k] = v
    try:
        json.dumps(out, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise STGCNManifestError(f"ST-GCN manifest eval_metrics is not valid JSON: {exc}") from exc
    return out


def _load_ed25519_private_key(private_key_pem: bytes | str | Ed25519PrivateKey) -> Ed25519PrivateKey:
    if isinstance(private_key_pem, Ed25519PrivateKey):
        return private_key_pem
    pem_bytes = private_key_pem.encode("utf-8") if isinstance(private_key_pem, str) else bytes(private_key_pem)
    try:
        loaded = load_pem_private_key(pem_bytes, password=None)
    except Exception as exc:
        raise STGCNManifestError(f"Could not load Ed25519 private key: {exc}") from exc
    if not isinstance(loaded, Ed25519PrivateKey):
        raise STGCNManifestError(f"Expected Ed25519 private key, got {type(loaded).__name__}")
    return loaded


def _load_ed25519_public_key(public_key_pem: bytes | str | Ed25519PublicKey) -> Ed25519PublicKey:
    if isinstance(public_key_pem, Ed25519PublicKey):
        return public_key_pem
    pem_bytes = public_key_pem.encode("utf-8") if isinstance(public_key_pem, str) else bytes(public_key_pem)
    try:
        loaded = load_pem_public_key(pem_bytes)
    except Exception as exc:
        raise STGCNManifestError(f"Could not load Ed25519 public key: {exc}") from exc
    if not isinstance(loaded, Ed25519PublicKey):
        raise STGCNManifestError(f"Expected Ed25519 public key, got {type(loaded).__name__}")
    return loaded


def ed25519_public_key_fingerprint(public_key_pem: bytes | str | Ed25519PublicKey) -> str:
    """Return canonical SHA-256 hex fingerprint of an Ed25519 public key SPKI PEM."""
    pub = _load_ed25519_public_key(public_key_pem)
    canonical_pem = pub.public_bytes(encoding=Encoding.PEM, format=PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(canonical_pem).hexdigest()


@dataclass(frozen=True)
class STGCNManifest:
    """Pinned integrity, provenance, evaluation & signature manifest for ST-GCN precursor artifacts."""

    name: str
    filename: str
    format: str  # "onnx" | "pt"
    sha256: str
    size_bytes: int
    provenance: str
    window_t: int
    solo_classes: tuple[str, ...]
    pair_classes: tuple[str, ...]
    pair_feature_dim: int
    hidden_channels: int = 24
    pair_hidden_channels: int = 24
    solo_temperature: float = 1.0
    pair_temperature: float = 1.0
    opset_version: int | None = None
    created_at: str = ""
    dataset_version: str = ""
    dataset_kind: STGCNDatasetKind = "synthetic_clean_room"
    eval_metrics: dict[str, Any] = field(default_factory=dict)
    signature_b64: str | None = None
    signer_fingerprint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "filename": self.filename,
            "format": self.format,
            "sha256": self.sha256,
            "size_bytes": int(self.size_bytes),
            "provenance": self.provenance,
            "window_t": int(self.window_t),
            "solo_classes": list(self.solo_classes),
            "pair_classes": list(self.pair_classes),
            "pair_feature_dim": int(self.pair_feature_dim),
            "hidden_channels": int(self.hidden_channels),
            "pair_hidden_channels": int(self.pair_hidden_channels),
            "solo_temperature": float(self.solo_temperature),
            "pair_temperature": float(self.pair_temperature),
            "dataset_version": self.dataset_version,
            "dataset_kind": self.dataset_kind,
            "eval_metrics": dict(self.eval_metrics),
            "created_at": self.created_at,
        }
        if self.opset_version is not None:
            payload["opset_version"] = int(self.opset_version)
        if self.signature_b64 is not None:
            payload["signature_b64"] = self.signature_b64
        if self.signer_fingerprint is not None:
            payload["signer_fingerprint"] = self.signer_fingerprint
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> STGCNManifest:
        if not isinstance(raw, dict):
            raise STGCNManifestError("ST-GCN manifest must be a JSON object")
        try:
            name = str(raw.get("name", STGCN_MODEL_NAME))
            filename = str(raw["filename"])
            fmt = str(raw["format"]).strip().lower()
            sha256 = str(raw["sha256"]).strip().lower()
            size_bytes = int(raw["size_bytes"])
            provenance = str(raw["provenance"]).strip()
            window_t = int(raw.get("window_t", STGCN_TEMPORAL_WINDOW))
            solo_classes = tuple(str(c) for c in raw["solo_classes"])
            pair_classes = tuple(str(c) for c in raw["pair_classes"])
            pair_feature_dim = int(raw.get("pair_feature_dim", PAIR_FEATURE_DIM))
            hidden_channels = int(raw.get("hidden_channels", 24))
            pair_hidden_channels = int(raw.get("pair_hidden_channels", 24))
            solo_temperature = float(raw.get("solo_temperature", 1.0))
            pair_temperature = float(raw.get("pair_temperature", 1.0))
            raw_opset = raw.get("opset_version")
            opset_version = int(raw_opset) if raw_opset is not None else None
            created_at = str(raw.get("created_at", ""))
            dataset_version = str(raw.get("dataset_version", "")).strip()
            dataset_kind = str(raw.get("dataset_kind", "synthetic_clean_room")).strip()
            raw_sig = raw.get("signature_b64")
            signature_b64 = str(raw_sig).strip() if raw_sig is not None and str(raw_sig).strip() else None
            raw_fp = raw.get("signer_fingerprint")
            signer_fingerprint = str(raw_fp).strip().lower() if raw_fp is not None and str(raw_fp).strip() else None
        except (KeyError, TypeError, ValueError) as exc:
            raise STGCNManifestError(f"Malformed ST-GCN manifest fields: {exc}") from exc

        eval_metrics = _validate_eval_metrics(raw.get("eval_metrics"))

        if not filename or "\x00" in filename or "/" in filename or "\\" in filename or ".." in Path(filename).parts or Path(filename).name != filename:
            raise STGCNManifestError(
                f"ST-GCN manifest filename {filename!r} must be a bare filename without path separators"
            )
        if fmt not in {"onnx", "pt"}:
            raise STGCNManifestError(f"Unsupported ST-GCN artifact format: {fmt!r}")
        if not _SHA_RE.fullmatch(sha256):
            raise STGCNManifestError("ST-GCN manifest SHA-256 must be 64 lowercase hex characters")
        if size_bytes <= 0 or size_bytes > STGCN_MAX_CHECKPOINT_BYTES:
            raise STGCNManifestError(
                f"ST-GCN artifact size_bytes {size_bytes} out of bounds (1..{STGCN_MAX_CHECKPOINT_BYTES})"
            )
        if window_t != STGCN_TEMPORAL_WINDOW:
            raise STGCNManifestError(f"Expected ST-GCN window_t={STGCN_TEMPORAL_WINDOW}, got {window_t}")
        if pair_feature_dim != PAIR_FEATURE_DIM:
            raise STGCNManifestError(f"Expected pair_feature_dim={PAIR_FEATURE_DIM}, got {pair_feature_dim}")
        if solo_classes != SINGLE_PERSON_STGCN_CLASSES:
            raise STGCNManifestError("ST-GCN manifest solo_classes does not match canonical classes")
        if pair_classes != PAIR_SCENE_PRECURSOR_CLASSES:
            raise STGCNManifestError("ST-GCN manifest pair_classes does not match canonical classes")
        if hidden_channels <= 0 or pair_hidden_channels <= 0:
            raise STGCNManifestError("ST-GCN hidden channel counts must be positive")
        if not math.isfinite(solo_temperature) or solo_temperature <= 0.0:
            raise STGCNManifestError("ST-GCN solo_temperature must be finite and positive")
        if not math.isfinite(pair_temperature) or pair_temperature <= 0.0:
            raise STGCNManifestError("ST-GCN pair_temperature must be finite and positive")
        if fmt == "onnx" and opset_version not in STGCN_ALLOWED_OPSETS:
            raise STGCNManifestError(
                f"ST-GCN ONNX opset_version must be in {STGCN_ALLOWED_OPSETS}, got {opset_version!r}"
            )
        if dataset_kind not in STGCN_DATASET_KINDS:
            raise STGCNManifestError(
                f"ST-GCN dataset_kind must be in {STGCN_DATASET_KINDS}, got {dataset_kind!r}"
            )
        if signer_fingerprint is not None and not _SHA_RE.fullmatch(signer_fingerprint):
            raise STGCNManifestError("ST-GCN manifest signer_fingerprint must be 64 lowercase hex characters")
        return cls(
            name=name,
            filename=filename,
            format=fmt,
            sha256=sha256,
            size_bytes=size_bytes,
            provenance=provenance,
            window_t=window_t,
            solo_classes=solo_classes,
            pair_classes=pair_classes,
            pair_feature_dim=pair_feature_dim,
            hidden_channels=hidden_channels,
            pair_hidden_channels=pair_hidden_channels,
            solo_temperature=solo_temperature,
            pair_temperature=pair_temperature,
            opset_version=opset_version,
            created_at=created_at,
            dataset_version=dataset_version,
            dataset_kind=dataset_kind,  # type: ignore[arg-type]
            eval_metrics=eval_metrics,
            signature_b64=signature_b64,
            signer_fingerprint=signer_fingerprint,
        )


def stgcn_manifest_signing_payload(manifest_dict: Mapping[str, Any] | STGCNManifest) -> bytes:
    """Return canonical UTF-8 sorted compact JSON preimage excluding signature fields."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, STGCNManifest) else manifest_dict
    if not isinstance(raw, Mapping):
        raise STGCNManifestError("ST-GCN manifest signing payload must be a mapping")
    stripped = {
        k: v
        for k, v in raw.items()
        if k not in {"signature_b64", "signer_fingerprint"}
    }
    try:
        return json.dumps(stripped, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise STGCNManifestError(f"Could not canonicalize ST-GCN manifest for signing: {exc}") from exc


def sign_stgcn_manifest(
    manifest_dict: Mapping[str, Any] | STGCNManifest,
    private_key_pem: bytes | str | Ed25519PrivateKey,
) -> dict[str, Any]:
    """Sign a manifest dict with Ed25519 and return a copy with ``signature_b64`` & ``signer_fingerprint``."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, STGCNManifest) else dict(manifest_dict)
    key = _load_ed25519_private_key(private_key_pem)
    preimage = stgcn_manifest_signing_payload(raw)
    sig_bytes = key.sign(preimage)
    out = dict(raw)
    out["signature_b64"] = base64.b64encode(sig_bytes).decode("ascii")
    out["signer_fingerprint"] = ed25519_public_key_fingerprint(key.public_key())
    return out


def verify_stgcn_manifest_signature(
    manifest_dict: Mapping[str, Any] | STGCNManifest,
    public_key_pem: bytes | str | Ed25519PublicKey,
) -> bool:
    """Verify Ed25519 signature over a manifest dict; fail closed on missing, malformed, or tampered input."""
    raw = manifest_dict.to_dict() if isinstance(manifest_dict, STGCNManifest) else manifest_dict
    if not isinstance(raw, Mapping):
        raise STGCNManifestError("ST-GCN manifest must be a mapping for signature verification")
    sig_b64 = raw.get("signature_b64")
    if not isinstance(sig_b64, str) or not sig_b64.strip():
        raise STGCNManifestError("ST-GCN manifest is missing Ed25519 signature_b64")
    try:
        sig_bytes = base64.b64decode(sig_b64.strip(), validate=True)
    except Exception as exc:
        raise STGCNManifestError(f"ST-GCN manifest signature_b64 is malformed: {exc}") from exc
    if len(sig_bytes) != 64:
        raise STGCNManifestError(
            f"ST-GCN manifest Ed25519 signature must be 64 bytes (got {len(sig_bytes)})"
        )
    pub = _load_ed25519_public_key(public_key_pem)
    expected_fp = ed25519_public_key_fingerprint(pub)
    claimed_fp = raw.get("signer_fingerprint")
    if claimed_fp is not None and str(claimed_fp).strip():
        if not hmac.compare_digest(str(claimed_fp).strip().lower(), expected_fp):
            raise STGCNManifestError("ST-GCN manifest signer_fingerprint does not match pinned public key")
    preimage = stgcn_manifest_signing_payload(raw)
    try:
        pub.verify(sig_bytes, preimage)
    except InvalidSignature as exc:
        raise STGCNManifestError("ST-GCN manifest Ed25519 signature verification failed") from exc
    except Exception as exc:
        raise STGCNManifestError(f"ST-GCN manifest signature verification error: {exc}") from exc
    return True


def stgcn_manifest_path_for(artifact_path: Path | str) -> Path:
    """Return canonical sidecar manifest path ``<filename>.manifest.json``."""
    p = Path(artifact_path)
    return p.with_name(f"{p.name}.manifest.json")


def _resolve_stgcn_manifest_path(artifact_path: Path) -> Path:
    primary = stgcn_manifest_path_for(artifact_path)
    if primary.is_file():
        return primary
    legacy = artifact_path.with_suffix(".manifest.json")
    if legacy.is_file():
        return legacy
    return primary


def write_stgcn_manifest(
    artifact_path: Path | str,
    *,
    format: str | None = None,
    provenance: str = STGCN_REQUIRED_PROVENANCE,
    hidden_channels: int = 24,
    pair_hidden_channels: int = 24,
    solo_temperature: float = 1.0,
    pair_temperature: float = 1.0,
    opset_version: int | None = None,
    dataset_version: str = "",
    dataset_kind: STGCNDatasetKind = "synthetic_clean_room",
    eval_metrics: Mapping[str, Any] | None = None,
    signing_private_key_pem: bytes | str | Ed25519PrivateKey | None = None,
    manifest_out: Path | str | None = None,
) -> STGCNManifest:
    """Hash *artifact_path* in 1 MB chunks, optionally Ed25519-sign, and atomically write its manifest."""
    path = Path(artifact_path)
    if not path.is_file():
        raise STGCNManifestError(f"Cannot write manifest for missing ST-GCN artifact: {path.name}")
    size = path.stat().st_size
    if size <= 0 or size > STGCN_MAX_CHECKPOINT_BYTES:
        raise STGCNManifestError(
            f"ST-GCN artifact {path.name} size {size} exceeds max allowed {STGCN_MAX_CHECKPOINT_BYTES} bytes"
        )
    resolved_fmt = (format or ("onnx" if path.suffix.lower() == ".onnx" else "pt")).strip().lower()
    if resolved_fmt == "onnx" and opset_version is None:
        opset_version = 18
    manifest = STGCNManifest(
        name=STGCN_MODEL_NAME,
        filename=path.name,
        format=resolved_fmt,
        sha256=sha256_file(path),
        size_bytes=size,
        provenance=str(provenance),
        window_t=STGCN_TEMPORAL_WINDOW,
        solo_classes=SINGLE_PERSON_STGCN_CLASSES,
        pair_classes=PAIR_SCENE_PRECURSOR_CLASSES,
        pair_feature_dim=PAIR_FEATURE_DIM,
        hidden_channels=int(hidden_channels),
        pair_hidden_channels=int(pair_hidden_channels),
        solo_temperature=float(solo_temperature),
        pair_temperature=float(pair_temperature),
        opset_version=opset_version,
        created_at=datetime.now(timezone.utc).isoformat(),
        dataset_version=str(dataset_version).strip(),
        dataset_kind=dataset_kind,
        eval_metrics=_validate_eval_metrics(eval_metrics),
    )
    payload = manifest.to_dict()
    if signing_private_key_pem is not None:
        payload = sign_stgcn_manifest(payload, signing_private_key_pem)
    # Validate structural invariants before persisting.
    manifest = STGCNManifest.from_dict(payload)
    target = Path(manifest_out) if manifest_out is not None else stgcn_manifest_path_for(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return manifest


def _load_stgcn_manifest_raw(manifest_path: Path | str) -> tuple[STGCNManifest, dict[str, Any]]:
    path = Path(manifest_path)
    if not path.is_file():
        raise STGCNManifestError(f"ST-GCN manifest missing: {path.name}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise STGCNManifestError(f"Could not parse ST-GCN manifest {path.name}: {exc}") from exc
    if not isinstance(raw, dict):
        raise STGCNManifestError("ST-GCN manifest must be a JSON object")
    return STGCNManifest.from_dict(raw), raw


def load_stgcn_manifest(manifest_path: Path | str) -> STGCNManifest:
    manifest, _raw = _load_stgcn_manifest_raw(manifest_path)
    return manifest


def verify_stgcn_artifact(
    artifact_path: Path | str,
    manifest: STGCNManifest | None = None,
    *,
    max_bytes: int = STGCN_MAX_CHECKPOINT_BYTES,
    required_provenance: str = STGCN_REQUIRED_PROVENANCE,
    signing_public_key_pem: bytes | str | Ed25519PublicKey | None = None,
    require_signature: bool = False,
    require_eval_metrics: bool = False,
    min_val_pr_auc: float | None = None,
    max_shadow_fpr: float | None = None,
) -> STGCNManifest:
    """Verify ST-GCN artifact bounds (<= 16 MB), provenance, SHA-256, optional Ed25519 signature, and quality gates."""
    if min_val_pr_auc is not None:
        if isinstance(min_val_pr_auc, bool) or not math.isfinite(float(min_val_pr_auc)) or not (0.0 <= float(min_val_pr_auc) <= 1.0):
            raise STGCNManifestError("ST-GCN quality gate min_val_pr_auc must be finite and in [0.0, 1.0]")
    if max_shadow_fpr is not None:
        if isinstance(max_shadow_fpr, bool) or not math.isfinite(float(max_shadow_fpr)) or not (0.0 <= float(max_shadow_fpr) <= 1.0):
            raise STGCNManifestError("ST-GCN quality gate max_shadow_fpr must be finite and in [0.0, 1.0]")
    path = Path(artifact_path)
    if not path.is_file():
        raise STGCNManifestError(f"ST-GCN artifact is missing: {path.name}")
    actual_size = path.stat().st_size
    if actual_size <= 0 or actual_size > int(max_bytes):
        raise STGCNManifestError(
            f"ST-GCN artifact {path.name} size {actual_size} bytes exceeds limit ({int(max_bytes)} bytes)"
        )
    if manifest is None:
        resolved, raw_dict = _load_stgcn_manifest_raw(_resolve_stgcn_manifest_path(path))
    else:
        resolved = manifest
        raw_dict = manifest.to_dict()
    if signing_public_key_pem is not None or require_signature:
        if signing_public_key_pem is None:
            raise STGCNManifestError(
                "Ed25519 signing_public_key_pem is required when require_signature=True"
            )
        verify_stgcn_manifest_signature(raw_dict, signing_public_key_pem)
    if manifest is None and resolved.filename != path.name:
        raise STGCNManifestError(
            f"ST-GCN sidecar manifest filename mismatch: expected {resolved.filename!r}, got {path.name!r}"
        )
    if resolved.provenance != required_provenance:
        raise STGCNManifestError(
            f"ST-GCN artifact {path.name} provenance {resolved.provenance!r} != {required_provenance!r}"
        )
    expected_fmt = "onnx" if path.suffix.lower() == ".onnx" else "pt"
    if resolved.format != expected_fmt:
        raise STGCNManifestError(
            f"ST-GCN artifact format mismatch for {path.name}: manifest={resolved.format!r}, file={expected_fmt!r}"
        )
    if actual_size != resolved.size_bytes:
        raise STGCNManifestError(
            f"ST-GCN artifact {path.name} size mismatch: expected {resolved.size_bytes}, got {actual_size}"
        )
    actual_sha = sha256_file(path)
    if not hmac.compare_digest(actual_sha, resolved.sha256):
        raise STGCNManifestError(f"ST-GCN artifact {path.name} SHA-256 mismatch")

    if require_eval_metrics or min_val_pr_auc is not None or max_shadow_fpr is not None:
        metrics = resolved.eval_metrics
        if not metrics:
            raise STGCNManifestError(
                "ST-GCN quality gate failed: manifest eval_metrics is empty or missing"
            )
        if min_val_pr_auc is not None:
            raw_pr_auc = metrics.get("val_pr_auc")
            if (
                raw_pr_auc is None
                or isinstance(raw_pr_auc, bool)
                or not isinstance(raw_pr_auc, (int, float))
                or not math.isfinite(float(raw_pr_auc))
            ):
                raise STGCNManifestError(
                    "ST-GCN quality gate failed: manifest eval_metrics missing valid numeric 'val_pr_auc'"
                )
            if float(raw_pr_auc) < float(min_val_pr_auc):
                raise STGCNManifestError(
                    f"ST-GCN quality gate failed: val_pr_auc={float(raw_pr_auc):.4f} "
                    f"< min_val_pr_auc={float(min_val_pr_auc):.4f}"
                )
        if max_shadow_fpr is not None:
            raw_fpr = metrics.get("shadow_fpr")
            if (
                raw_fpr is None
                or isinstance(raw_fpr, bool)
                or not isinstance(raw_fpr, (int, float))
                or not math.isfinite(float(raw_fpr))
            ):
                raise STGCNManifestError(
                    "ST-GCN quality gate failed: manifest eval_metrics missing valid numeric 'shadow_fpr'"
                )
            if float(raw_fpr) > float(max_shadow_fpr):
                raise STGCNManifestError(
                    f"ST-GCN quality gate failed: shadow_fpr={float(raw_fpr):.4f} "
                    f"> max_shadow_fpr={float(max_shadow_fpr):.4f}"
                )
    return resolved


def resolve_stgcn_model(
    models_dir: Path | str,
    *,
    signing_public_key_pem: bytes | str | Ed25519PublicKey | None = None,
    require_signature: bool = False,
    require_eval_metrics: bool = False,
    min_val_pr_auc: float | None = None,
    max_shadow_fpr: float | None = None,
) -> tuple[Path, STGCNManifest] | None:
    """Prefer verified ONNX over verified PyTorch ST-GCN checkpoint in *models_dir*."""
    base = Path(models_dir)
    for filename in (STGCN_ONNX_FILENAME, STGCN_PT_FILENAME):
        candidate = base / filename
        if candidate.is_file():
            return candidate, verify_stgcn_artifact(
                candidate,
                signing_public_key_pem=signing_public_key_pem,
                require_signature=require_signature,
                require_eval_metrics=require_eval_metrics,
                min_val_pr_auc=min_val_pr_auc,
                max_shadow_fpr=max_shadow_fpr,
            )
    return None


def stgcn_model_provisioned(config: Any) -> Path | None:
    """Return provisioned ST-GCN artifact path in ``risk_models_dir(config)`` (ONNX preferred)."""
    from sentinel.risk.manifest import risk_models_dir  # noqa: PLC0415

    base = risk_models_dir(config)
    for filename in (STGCN_ONNX_FILENAME, STGCN_PT_FILENAME):
        candidate = base / filename
        if candidate.is_file() and _resolve_stgcn_manifest_path(candidate).is_file():
            return candidate
    return None
