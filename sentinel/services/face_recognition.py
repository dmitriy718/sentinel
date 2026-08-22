"""Face recognition service — detection, embedding, and matching."""

from __future__ import annotations

import logging
import math
import struct
import threading
from pathlib import Path
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

from sentinel.config import SentinelConfig, load_config

logger = logging.getLogger("sentinel.services.face_recognition")

EMBEDDING_DIM = 512
MATCH_THRESHOLD = 0.6  # cosine similarity threshold for positive match

# Lazy-loaded model references (guarded by _lock for thread safety)
_detector = None
_recognizer = None
_lock = threading.Lock()
_loaded_signature: tuple[str, str, int] | None = None


class FaceModelUnavailable(RuntimeError):
    """Raised when biometric processing is disabled or not provisioned."""


class FaceEnrollmentError(ValueError):
    """Raised when an enrollment photo cannot produce one safe face sample."""


def _model_directory(config: SentinelConfig) -> Path:
    root = Path(config.storage.models_dir) / "insightface"
    return root / "models" / config.inference.face_model


def model_status(config: SentinelConfig | None = None) -> dict[str, Any]:
    """Report readiness without importing or loading the model into memory."""
    config = config or load_config()
    model_name = config.inference.face_model
    model_dir = _model_directory(config)
    if not config.inference.face_recognition_enabled:
        return {
            "available": False,
            "enabled": False,
            "model": f"insightface/{model_name}",
            "reason": "Face recognition is disabled in Sentinel configuration.",
        }
    if not model_dir.is_dir() or not any(model_dir.glob("*.onnx")):
        return {
            "available": False,
            "enabled": True,
            "model": f"insightface/{model_name}",
            "reason": f"Provisioned model not found at {model_dir}.",
        }
    try:
        import insightface  # noqa: F401
    except ImportError:
        return {
            "available": False,
            "enabled": True,
            "model": f"insightface/{model_name}",
            "reason": "The optional InsightFace runtime is not installed.",
        }
    return {
        "available": True,
        "enabled": True,
        "model": f"insightface/{model_name}",
        "reason": None,
    }


def _load_models(config: SentinelConfig | None = None) -> bool:
    """Lazy-load InsightFace models. Returns True if successful."""
    global _detector, _recognizer, _loaded_signature
    config = config or load_config()
    status = model_status(config)
    if not status["available"]:
        logger.warning("Face recognition unavailable: %s", status["reason"])
        return False

    signature = (
        str(Path(config.storage.models_dir).resolve()),
        config.inference.face_model,
        config.inference.face_detection_size,
    )
    if _detector is not None and _loaded_signature == signature:
        return True

    with _lock:
        # Double-check after acquiring lock
        if _detector is not None and _loaded_signature == signature:
            return True

        try:
            from insightface.app import FaceAnalysis

            root = Path(config.storage.models_dir) / "insightface"
            providers = [
                "TensorrtExecutionProvider",
                "CUDAExecutionProvider",
                "CPUExecutionProvider",
            ]
            _detector = FaceAnalysis(
                name=config.inference.face_model,
                root=str(root),
                allowed_modules=["detection", "recognition"],
                providers=providers,
            )
            size = config.inference.face_detection_size
            _detector.prepare(ctx_id=0, det_size=(size, size))
            _recognizer = _detector  # FaceAnalysis includes both
            _loaded_signature = signature
            logger.info(
                "InsightFace model loaded (model=%s, input=%dx%d)",
                config.inference.face_model,
                size,
                size,
            )
            return True
        except ImportError:
            logger.warning("InsightFace not installed — facial recognition unavailable")
            return False
        except Exception:
            logger.exception("Failed to load InsightFace models")
            return False


def detect_faces(
    frame_bgr: np.ndarray,
    config: SentinelConfig | None = None,
) -> list[dict]:
    """Detect faces in a frame and return bounding boxes + embeddings.

    Returns list of dicts with keys: bbox, embedding, det_score
    """
    if not _load_models(config):
        return []

    try:
        faces = _detector.get(frame_bgr)
        results = []
        for face in faces:
            bbox = face.bbox.astype(int).tolist()
            results.append({
                "bbox": {
                    "x1": bbox[0], "y1": bbox[1],
                    "x2": bbox[2], "y2": bbox[3],
                },
                "embedding": face.embedding,
                "det_score": float(face.det_score),
            })
        return results
    except Exception:
        logger.exception("Face detection failed")
        return []


def embedding_to_bytes(embedding: Any) -> bytes:
    """Serialize a face embedding to bytes for database storage."""
    if np is not None:
        vector = np.asarray(embedding, dtype=np.float32).reshape(-1)
        if vector.size != EMBEDDING_DIM or not np.isfinite(vector).all():
            raise ValueError(f"Face embedding must contain {EMBEDDING_DIM} finite values")
        if float(np.linalg.norm(vector)) <= 0:
            raise ValueError("Face embedding cannot be a zero vector")
        return vector.tobytes()

    # Pure Python fallback
    try:
        flat = [float(x) for x in embedding]
    except Exception as exc:
        raise ValueError("Invalid face embedding elements") from exc
    if len(flat) != EMBEDDING_DIM or not all(math.isfinite(x) for x in flat):
        raise ValueError(f"Face embedding must contain {EMBEDDING_DIM} finite values")
    norm = math.sqrt(sum(x * x for x in flat))
    if norm <= 0:
        raise ValueError("Face embedding cannot be a zero vector")
    return struct.pack(f"{EMBEDDING_DIM}f", *flat)


def bytes_to_embedding(data: bytes) -> Any:
    """Deserialize bytes back to a face embedding vector."""
    expected_size = EMBEDDING_DIM * 4
    if len(data) != expected_size:
        raise ValueError(f"Stored face embedding must be {expected_size} bytes")
    if np is not None:
        vector = np.frombuffer(data, dtype=np.float32)
        if not np.isfinite(vector).all():
            raise ValueError("Stored face embedding contains non-finite values")
        return vector

    flat = struct.unpack(f"{EMBEDDING_DIM}f", data)
    if not all(math.isfinite(x) for x in flat):
        raise ValueError("Stored face embedding contains non-finite values")
    return flat


def cosine_similarity(a: Any, b: Any) -> float:
    """Compute cosine similarity between two face embeddings."""
    if a is None or b is None:
        return 0.0
    if np is not None and isinstance(a, np.ndarray) and isinstance(b, np.ndarray):
        dot = np.dot(a, b)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(dot / (norm_a * norm_b))

    try:
        min_len = min(len(a), len(b))
        if min_len == 0:
            return 0.0
        dot = sum(float(x) * float(y) for x, y in zip(a[:min_len], b[:min_len]))
        sum_a = sum(float(x) * float(x) for x in a[:min_len])
        sum_b = sum(float(x) * float(x) for x in b[:min_len])
        if sum_a <= 0 or sum_b <= 0:
            return 0.0
        return float(dot / (math.sqrt(sum_a) * math.sqrt(sum_b)))
    except Exception:
        return 0.0


def match_face(
    query_embedding: Any,
    known_faces: list[tuple[int, str, str, bytes, bool]],
) -> tuple[int | None, str | None, str | None, float, bool]:
    """Match a detected face against the known faces database.

    Args:
        query_embedding: The detected face's embedding vector.
        known_faces: List of (id, name, label, embedding_bytes, alert_on_sight) tuples.

    Returns:
        (known_face_id, name, label, similarity, alert_on_sight) or
        (None, None, None, best_score, False) if no match above threshold.
    """
    best_match = (None, None, None, 0.0, False)

    for face_id, name, label, emb_bytes, alert_on_sight in known_faces:
        try:
            stored_emb = bytes_to_embedding(emb_bytes)
        except ValueError:
            logger.warning("Skipping malformed stored embedding for known face %s", face_id)
            continue
        score = cosine_similarity(query_embedding, stored_emb)
        if score > best_match[3]:
            best_match = (face_id, name, label, score, alert_on_sight)

    if best_match[3] >= MATCH_THRESHOLD:
        return best_match

    return (None, None, None, best_match[3], False)


def enroll_face_image(
    image_bytes: bytes,
    config: SentinelConfig | None = None,
) -> tuple[bytes, bytes]:
    """Validate a photo and return a normalized embedding plus JPEG thumbnail."""
    config = config or load_config()
    status = model_status(config)
    if not status["available"]:
        raise FaceModelUnavailable(status["reason"])
    if len(image_bytes) > 5 * 1024 * 1024:
        raise FaceEnrollmentError("Enrollment photo must be 5 MB or smaller")

    try:
        import cv2
    except ImportError as exc:
        raise FaceModelUnavailable("OpenCV is required for face enrollment.") from exc

    encoded = np.frombuffer(image_bytes, dtype=np.uint8)
    frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    if frame is None:
        raise FaceEnrollmentError("Enrollment photo is not a supported image")
    height, width = frame.shape[:2]
    if width < 80 or height < 80:
        raise FaceEnrollmentError("Enrollment photo is too small")
    if width * height > 16_000_000:
        raise FaceEnrollmentError("Enrollment photo exceeds the 16 megapixel limit")

    detected = detect_faces(frame, config)
    if len(detected) != 1:
        detail = "No face was detected" if not detected else "Use a photo containing exactly one face"
        raise FaceEnrollmentError(detail)

    sample = detected[0]
    embedding = embedding_to_bytes(sample["embedding"])
    bbox = sample["bbox"]
    x1 = max(0, int(bbox["x1"]))
    y1 = max(0, int(bbox["y1"]))
    x2 = min(width, int(bbox["x2"]))
    y2 = min(height, int(bbox["y2"]))
    if x2 <= x1 or y2 <= y1:
        raise FaceEnrollmentError("Detected face has an invalid bounding box")

    pad_x = max(8, (x2 - x1) // 5)
    pad_y = max(8, (y2 - y1) // 5)
    crop = frame[
        max(0, y1 - pad_y):min(height, y2 + pad_y),
        max(0, x1 - pad_x):min(width, x2 + pad_x),
    ]
    max_side = max(crop.shape[:2])
    if max_side > 512:
        scale = 512 / max_side
        crop = cv2.resize(
            crop,
            (max(1, int(crop.shape[1] * scale)), max(1, int(crop.shape[0] * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, thumbnail = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 85])
    if not ok:
        raise FaceEnrollmentError("Could not create the enrollment thumbnail")
    return embedding, thumbnail.tobytes()


def is_available(config: SentinelConfig | None = None) -> bool:
    """Check readiness without loading model weights into RAM."""
    return bool(model_status(config)["available"])
