"""Single source of truth for face model artifacts.

Every artifact is pinned by filename, a commit-pinned URL, SHA-256, and size.
:func:`verify_artifact` checks a file **only** against the hash and size pinned
in this module.  Sidecar ``.sha256`` / provenance files are deliberately never
consulted, so a tampered model plus a tampered sidecar is still refused.

Upstream: https://github.com/opencv/opencv_zoo (git-LFS objects). The pinned
commit below contains all three files; the SHA-256/size values equal the git-LFS
pointer ``oid``/``size`` at that commit and were verified on download.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

OPENCV_ZOO_COMMIT = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
_ZOO_RAW = f"https://github.com/opencv/opencv_zoo/raw/{OPENCV_ZOO_COMMIT}"

_CHUNK = 1024 * 1024


class FaceModelError(RuntimeError):
    """A face model artifact is missing or fails verification."""


@dataclass(frozen=True)
class FaceModelSpec:
    name: str
    filename: str
    url: str
    sha256: str
    size_bytes: int
    spdx: str
    source: str
    purpose: str


FACE_MODELS: dict[str, FaceModelSpec] = {
    "yunet-2026may": FaceModelSpec(
        name="yunet-2026may",
        filename="face_detection_yunet_2026may.onnx",
        url=f"{_ZOO_RAW}/models/face_detection_yunet/face_detection_yunet_2026may.onnx",
        sha256="ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0",
        size_bytes=229_738,
        spdx="MIT",
        source=(
            "opencv/opencv_zoo models/face_detection_yunet "
            "(re-export of 2023mar with symbolic height/width input dims)"
        ),
        purpose="detector (runtime default; dynamic input, run at 160x160)",
    ),
    "yunet-2023mar": FaceModelSpec(
        name="yunet-2023mar",
        filename="face_detection_yunet_2023mar.onnx",
        url=f"{_ZOO_RAW}/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
        sha256="8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
        size_bytes=232_589,
        spdx="MIT",
        source="opencv/opencv_zoo models/face_detection_yunet",
        purpose="detector (fixed 640x640 input; parity tests / mosaic fallback only)",
    ),
    "sface-2021dec": FaceModelSpec(
        name="sface-2021dec",
        filename="face_recognition_sface_2021dec.onnx",
        url=f"{_ZOO_RAW}/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
        sha256="0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
        size_bytes=38_696_353,
        spdx="Apache-2.0",
        source="opencv/opencv_zoo models/face_recognition_sface",
        purpose="embedder (128-d, 112x112 aligned RGB input)",
    ),
}

DETECTOR_MODEL = "yunet-2026may"
EMBEDDER_MODEL = "sface-2021dec"
#: Models the runtime needs. ``yunet-2023mar`` is optional (parity/fallback).
REQUIRED_FACE_MODELS: tuple[str, ...] = (DETECTOR_MODEL, EMBEDDER_MODEL)

_SHA_RE = re.compile(r"[0-9a-f]{64}")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_artifact(spec: FaceModelSpec, path: Path | str) -> None:
    """Raise :class:`FaceModelError` unless *path* matches the code-pinned spec."""
    path = Path(path)
    if not _SHA_RE.fullmatch(spec.sha256):
        raise FaceModelError(f"Manifest SHA-256 for {spec.name} is malformed")
    if not path.is_file():
        raise FaceModelError(f"Face model {spec.name} is missing: {path}")
    size = path.stat().st_size
    if size != spec.size_bytes:
        raise FaceModelError(
            f"Face model {spec.name} size mismatch: expected {spec.size_bytes}, got {size}"
        )
    actual = sha256_file(path)
    if not hmac.compare_digest(actual, spec.sha256):
        raise FaceModelError(f"Face model {spec.name} SHA-256 mismatch: {path}")


def resolve_face_models(
    models_dir: Path | str,
    names: Iterable[str] = REQUIRED_FACE_MODELS,
    *,
    manifest: Mapping[str, FaceModelSpec] = FACE_MODELS,
) -> dict[str, Path]:
    """Verify each required model in *models_dir* and return name -> path.

    Never downloads anything (startup must not touch the network).
    """
    base = Path(models_dir)
    resolved: dict[str, Path] = {}
    for name in names:
        spec = manifest.get(name)
        if spec is None:
            raise FaceModelError(f"Unknown face model: {name}")
        path = base / spec.filename
        verify_artifact(spec, path)
        resolved[name] = path
    return resolved


def face_models_dir(config) -> Path:
    """Where face models live: ``storage.face_models_dir`` or ``<models_dir>/face``."""
    configured = getattr(config.storage, "face_models_dir", None)
    return Path(configured) if configured else Path(config.storage.models_dir) / "face"
