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
from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

OPENCV_ZOO_COMMIT = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
_ZOO_RAW = f"https://github.com/opencv/opencv_zoo/raw/{OPENCV_ZOO_COMMIT}"

_CHUNK = 1024 * 1024


class FaceModelError(RuntimeError):
    """A face model artifact is missing or fails verification."""


class UnknownEmbeddingModelError(FaceModelError, ValueError):
    """Raised when an embedding model id is not registered in EMBEDDING_MODELS."""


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
    metadata: Mapping[str, Any] | None = field(default=None, hash=False)


SUPPORTED_ENCRYPTION_VERSIONS: frozenset[str] = frozenset({"v1", "v2"})
DEFAULT_ENCRYPTION_VERSION = "v1"


@dataclass(frozen=True)
class EmbeddingModelSpec:
    """Canonical specification for a registered face embedding model.

    Every persisted embedding and wire payload MUST reference a registered
    :class:`EmbeddingModelSpec` so model IDs, vector dimensions, input sizes, and
    encryption AAD versions are never guessed or silently mismatched.
    """

    model_id: str
    dim: int
    input_size: tuple[int, int] = (112, 112)
    encryption_version: str = DEFAULT_ENCRYPTION_VERSION
    norm: str = "l2"
    sha256: str = ""
    size_bytes: int = 0
    commercial_clean: bool = True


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

PAD_MODEL = "minifasnet-v2-80"
PAD_OUTPUT_CONVENTION: dict[str, Any] = {
    "live_index": 1,
    "spoof_indices": [0, 2],
    "input_size": [80, 80],
}

#: Dedicated registry for Presentation-Attack Detection (PAD) models.
#: Kept separate from ``FACE_MODELS`` so detector/embedder manifests stay exact.
#: Upstream weights come from minivision-ai/Silent-Face-Anti-Spoofing
#: (2.7_80x80_MiniFASNetV2, Apache-2.0), exported to ONNX (opset 17) and hosted
#: as an immutable GitHub release asset in yakhyo/face-anti-spoofing (Apache-2.0).
#: Operators may still override the pinned digest via ``faces.pad_model_sha256``
#: for a site-exported ONNX artifact.
PAD_MODELS: dict[str, FaceModelSpec] = {
    PAD_MODEL: FaceModelSpec(
        name=PAD_MODEL,
        filename="minifasnet_v2_80x80.onnx",
        url="https://github.com/yakhyo/face-anti-spoofing/releases/download/weights/MiniFASNetV2.onnx",
        sha256="b32929adc2d9c34b9486f8c4c7bc97c1b69bc0ea9befefc380e4faae4e463907",
        size_bytes=1_743_581,
        spdx="Apache-2.0",
        source=(
            "minivision-ai/Silent-Face-Anti-Spoofing 2.7_80x80_MiniFASNetV2 "
            "(ONNX opset 17 release via yakhyo/face-anti-spoofing, Apache-2.0)"
        ),
        purpose="presentation-attack detection (80x80 BGR [0..255] liveness classifier, 3-class softmax)",
        metadata={
            "live_index": 1,
            "spoof_indices": [0, 2],
            "input_size": [80, 80],
            "input_color": "bgr",
            "input_range": [0.0, 255.0],
            "crop_scale": 2.7,
            "upstream_repo": "https://github.com/minivision-ai/Silent-Face-Anti-Spoofing",
            "upstream_artifact": "resources/anti_spoof_models/2.7_80x80_MiniFASNetV2.pth",
            "onnx_release_repo": "https://github.com/yakhyo/face-anti-spoofing",
            "pin_required_in_production": True,
        },
    ),
}

_MAX_MODEL_ID_LEN = 32
_MIN_EMBEDDING_DIM = 16
_MAX_EMBEDDING_DIM = 4096

EMBEDDING_MODELS: dict[str, EmbeddingModelSpec] = {
    EMBEDDER_MODEL: EmbeddingModelSpec(
        model_id=EMBEDDER_MODEL,
        dim=128,
        input_size=(112, 112),
        encryption_version=DEFAULT_ENCRYPTION_VERSION,
        norm="l2",
        sha256=FACE_MODELS[EMBEDDER_MODEL].sha256,
        size_bytes=FACE_MODELS[EMBEDDER_MODEL].size_bytes,
        commercial_clean=True,
    ),
}

_SHA_RE = re.compile(r"[0-9a-f]{64}")


def validate_embedding_model_spec(spec: EmbeddingModelSpec) -> None:
    """Validate an :class:`EmbeddingModelSpec` before registration."""
    if not isinstance(spec, EmbeddingModelSpec):
        raise ValueError("spec must be an EmbeddingModelSpec")
    model_id = spec.model_id
    if (
        not isinstance(model_id, str)
        or not model_id
        or model_id != model_id.strip()
        or len(model_id) > _MAX_MODEL_ID_LEN
        or "|" in model_id
        or ":" in model_id
    ):
        raise ValueError(
            f"Invalid embedding model_id {model_id!r}: must be 1..{_MAX_MODEL_ID_LEN} "
            "trimmed chars without '|' or ':'"
        )
    if (
        isinstance(spec.dim, bool)
        or not isinstance(spec.dim, int)
        or not (_MIN_EMBEDDING_DIM <= spec.dim <= _MAX_EMBEDDING_DIM)
    ):
        raise ValueError(
            f"Invalid embedding dim {spec.dim!r} for {model_id!r}: "
            f"must be an integer in [{_MIN_EMBEDDING_DIM}, {_MAX_EMBEDDING_DIM}]"
        )
    if (
        not isinstance(spec.input_size, tuple)
        or len(spec.input_size) != 2
        or any(isinstance(v, bool) or not isinstance(v, int) or v <= 0 for v in spec.input_size)
    ):
        raise ValueError(f"Invalid input_size {spec.input_size!r} for {model_id!r}")
    if spec.encryption_version not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise ValueError(
            f"Unsupported encryption_version {spec.encryption_version!r} for {model_id!r}"
        )
    if spec.norm not in {"l2", "none"}:
        raise ValueError(f"Unsupported norm {spec.norm!r} for {model_id!r}")
    if spec.sha256 and not _SHA_RE.fullmatch(spec.sha256):
        raise ValueError(f"Malformed sha256 for {model_id!r}")
    if isinstance(spec.size_bytes, bool) or not isinstance(spec.size_bytes, int) or spec.size_bytes < 0:
        raise ValueError(f"Invalid size_bytes {spec.size_bytes!r} for {model_id!r}")


def get_embedding_model_spec(model_id: str) -> EmbeddingModelSpec:
    """Return the registered :class:`EmbeddingModelSpec` or fail closed."""
    if not isinstance(model_id, str) or not model_id:
        raise UnknownEmbeddingModelError(f"Unknown or empty embedding model: {model_id!r}")
    spec = EMBEDDING_MODELS.get(model_id)
    if spec is None:
        raise UnknownEmbeddingModelError(f"Unregistered embedding model: {model_id!r}")
    return spec


def register_embedding_model_spec(
    spec: EmbeddingModelSpec,
    *,
    overwrite: bool = False,
) -> EmbeddingModelSpec:
    """Validate and register an embedding model spec (e.g. a 512-D or custom model)."""
    validate_embedding_model_spec(spec)
    existing = EMBEDDING_MODELS.get(spec.model_id)
    if existing is not None and not overwrite:
        if existing == spec:
            return existing
        raise ValueError(
            f"Embedding model {spec.model_id!r} is already registered with a different specification"
        )
    EMBEDDING_MODELS[spec.model_id] = spec
    return spec


def unregister_embedding_model_spec(model_id: str) -> EmbeddingModelSpec | None:
    """Remove a non-default registered embedding model (primarily for tests)."""
    if model_id == EMBEDDER_MODEL:
        raise ValueError(f"Cannot unregister built-in embedding model {EMBEDDER_MODEL!r}")
    return EMBEDDING_MODELS.pop(model_id, None)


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


def _pad_env_is_production() -> bool:
    raw = os.getenv("SENTINEL_ENVIRONMENT") or os.getenv("SENTINEL_ENV") or ""
    return raw.strip().lower() == "production"


def verify_pad_model(
    models_dir: Path | str,
    *,
    name: str = PAD_MODEL,
    manifest: Mapping[str, FaceModelSpec] = PAD_MODELS,
    expected_sha256: str | None = None,
    expected_size_bytes: int | None = None,
    allow_unpinned_dev: bool = False,
) -> Path:
    """Verify the pinned PAD model artifact in *models_dir* and return its path.

    Rules:
    - File must exist and be non-empty.
    - Whenever a pinned SHA-256 is available (from ``expected_sha256``,
      ``spec.sha256``, or ``SENTINEL_FACES__PAD_MODEL_SHA256`` /
      ``SENTINEL_FACES_PAD_MODEL_SHA256``), it MUST be a valid 64-hex digest and
      match the on-disk file byte-for-byte.
    - Whenever ``expected_size_bytes`` or ``spec.size_bytes`` is > 0, the file
      size MUST match.
    - When no SHA-256 digest is pinned, verification fails closed unless
      ``allow_unpinned_dev=True`` AND the process is NOT running in production.
    """
    spec = manifest.get(name)
    if spec is None:
        raise FaceModelError(f"Unknown PAD model: {name}")
    path = Path(models_dir) / spec.filename
    if not path.is_file():
        raise FaceModelError(f"PAD model {spec.name} is missing: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise FaceModelError(f"PAD model {spec.name} is empty: {path}")

    env_sha = (
        os.getenv("SENTINEL_FACES__PAD_MODEL_SHA256")
        or os.getenv("SENTINEL_FACES_PAD_MODEL_SHA256")
        or ""
    )
    override_sha = (expected_sha256 or env_sha).strip().lower()
    spec_sha = (spec.sha256 or "").strip().lower()
    pinned_sha = override_sha or spec_sha

    if expected_size_bytes is not None:
        pinned_size = expected_size_bytes
    elif override_sha and spec_sha and override_sha != spec_sha:
        # Operator explicitly pinned a custom site-exported ONNX artifact; do not
        # reject it against the default release asset's byte length.
        pinned_size = 0
    else:
        pinned_size = spec.size_bytes

    if pinned_size and pinned_size > 0 and size != pinned_size:
        raise FaceModelError(
            f"PAD model {spec.name} size mismatch: expected {pinned_size}, got {size}"
        )

    if pinned_sha:
        if not _SHA_RE.fullmatch(pinned_sha):
            raise FaceModelError(f"Manifest SHA-256 for PAD model {spec.name} is malformed")
        actual = sha256_file(path)
        if not hmac.compare_digest(actual, pinned_sha):
            raise FaceModelError(f"PAD model {spec.name} SHA-256 mismatch: {path}")
        return path

    if not allow_unpinned_dev or _pad_env_is_production():
        raise FaceModelError(
            f"PAD model {spec.name} requires a pinned SHA-256 digest "
            "(set faces.pad_model_sha256 or pin sha256 in PAD_MODELS)"
        )
    return path


def pad_model_status(config, *, allow_unpinned_dev: bool = False) -> tuple[bool, str | None]:
    """Return ``(verified, reason_or_none)`` for the configured PAD model."""
    faces_cfg = getattr(config, "faces", None)
    expected_sha = getattr(faces_cfg, "pad_model_sha256", None) if faces_cfg is not None else None
    is_prod = str(getattr(config, "environment", "")).strip().lower() == "production"
    try:
        verify_pad_model(
            face_models_dir(config),
            expected_sha256=expected_sha,
            allow_unpinned_dev=allow_unpinned_dev and not is_prod,
        )
        return True, None
    except (FaceModelError, OSError) as exc:
        return False, str(exc)


def pad_model_provisioned(config, *, allow_unpinned_dev: bool = False) -> bool:
    """Return True when the pinned PAD model exists and passes verification."""
    ok, _reason = pad_model_status(config, allow_unpinned_dev=allow_unpinned_dev)
    return ok
