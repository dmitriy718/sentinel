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


def pose_model_provisioned(config) -> bool:
    """Cheap readiness check (size only); the full hash check runs at load."""
    path = pose_models_dir(config) / POSE_MODEL.filename
    clean_path = pose_models_dir(config) / RTMPOSE_T_COCO_CLEAN.filename
    if clean_path.is_file() and clean_path.stat().st_size > 1024:
        return True
    try:
        return path.is_file() and path.stat().st_size == POSE_MODEL.size_bytes
    except OSError:
        return False


def select_pose_manifest(models_dir: Path | str) -> PoseModelSpec:
    """Prefer clean-room Apache-2.0 COCO RTMPose if provisioned, else legacy body7."""
    clean_path = Path(models_dir) / RTMPOSE_T_COCO_CLEAN.filename
    if clean_path.is_file() and clean_path.stat().st_size > 1024:
        return RTMPOSE_T_COCO_CLEAN
    return POSE_MODEL


# ── ST-GCN precursor artifact manifest & verification ────────────────────────


@dataclass(frozen=True)
class STGCNManifest:
    """Pinned integrity & provenance manifest for ST-GCN precursor artifacts."""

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
            "created_at": self.created_at,
        }
        if self.opset_version is not None:
            payload["opset_version"] = int(self.opset_version)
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
        except (KeyError, TypeError, ValueError) as exc:
            raise STGCNManifestError(f"Malformed ST-GCN manifest fields: {exc}") from exc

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
        )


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
    manifest_out: Path | str | None = None,
) -> STGCNManifest:
    """Hash *artifact_path* in 1 MB chunks and atomically write its manifest."""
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
    )
    # Validate structural invariants before persisting.
    STGCNManifest.from_dict(manifest.to_dict())
    target = Path(manifest_out) if manifest_out is not None else stgcn_manifest_path_for(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    return manifest


def load_stgcn_manifest(manifest_path: Path | str) -> STGCNManifest:
    path = Path(manifest_path)
    if not path.is_file():
        raise STGCNManifestError(f"ST-GCN manifest missing: {path.name}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise STGCNManifestError(f"Could not parse ST-GCN manifest {path.name}: {exc}") from exc
    return STGCNManifest.from_dict(raw)


def verify_stgcn_artifact(
    artifact_path: Path | str,
    manifest: STGCNManifest | None = None,
    *,
    max_bytes: int = STGCN_MAX_CHECKPOINT_BYTES,
    required_provenance: str = STGCN_REQUIRED_PROVENANCE,
) -> STGCNManifest:
    """Verify ST-GCN artifact bounds (<= 16 MB), clean provenance, and chunked SHA-256."""
    path = Path(artifact_path)
    if not path.is_file():
        raise STGCNManifestError(f"ST-GCN artifact is missing: {path.name}")
    actual_size = path.stat().st_size
    if actual_size <= 0 or actual_size > int(max_bytes):
        raise STGCNManifestError(
            f"ST-GCN artifact {path.name} size {actual_size} bytes exceeds limit ({int(max_bytes)} bytes)"
        )
    resolved = manifest if manifest is not None else load_stgcn_manifest(_resolve_stgcn_manifest_path(path))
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
    return resolved


def resolve_stgcn_model(models_dir: Path | str) -> tuple[Path, STGCNManifest] | None:
    """Prefer verified ONNX over verified PyTorch ST-GCN checkpoint in *models_dir*."""
    base = Path(models_dir)
    for filename in (STGCN_ONNX_FILENAME, STGCN_PT_FILENAME):
        candidate = base / filename
        if candidate.is_file():
            return candidate, verify_stgcn_artifact(candidate)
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
