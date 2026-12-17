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
import re
from dataclasses import dataclass
from pathlib import Path

from sentinel.patterns.catalog import MODEL_ID

_CHUNK = 1024 * 1024


class PoseModelError(RuntimeError):
    """The pose model is missing or fails verification."""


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
