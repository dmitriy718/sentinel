"""Face recognition service — detection, embedding, and matching."""

from __future__ import annotations

import logging
import threading

import numpy as np

logger = logging.getLogger("sentinel.services.face_recognition")

EMBEDDING_DIM = 512
MATCH_THRESHOLD = 0.6  # cosine similarity threshold for positive match

# Lazy-loaded model references (guarded by _lock for thread safety)
_detector = None
_recognizer = None
_lock = threading.Lock()


def _load_models() -> bool:
    """Lazy-load InsightFace models. Returns True if successful."""
    global _detector, _recognizer
    if _detector is not None:
        return True

    with _lock:
        # Double-check after acquiring lock
        if _detector is not None:
            return True

        try:
            import insightface
            from insightface.app import FaceAnalysis

            _detector = FaceAnalysis(
                name="buffalo_s",  # lightweight model suitable for Jetson
                allowed_modules=["detection", "recognition"],
                providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
            )
            _detector.prepare(ctx_id=0, det_size=(640, 640))
            _recognizer = _detector  # FaceAnalysis includes both
            logger.info("InsightFace models loaded")
            return True
        except ImportError:
            logger.warning("InsightFace not installed — facial recognition unavailable")
            return False
        except Exception:
            logger.exception("Failed to load InsightFace models")
            return False


def detect_faces(frame_rgb: np.ndarray) -> list[dict]:
    """Detect faces in a frame and return bounding boxes + embeddings.

    Returns list of dicts with keys: bbox, embedding, det_score
    """
    if not _load_models():
        return []

    try:
        faces = _detector.get(frame_rgb)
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


def embedding_to_bytes(embedding: np.ndarray) -> bytes:
    """Serialize a face embedding to bytes for database storage."""
    return embedding.astype(np.float32).tobytes()


def bytes_to_embedding(data: bytes) -> np.ndarray:
    """Deserialize bytes back to a face embedding vector."""
    return np.frombuffer(data, dtype=np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Compute cosine similarity between two face embeddings."""
    dot = np.dot(a, b)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(dot / (norm_a * norm_b))


def match_face(
    query_embedding: np.ndarray,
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
        stored_emb = bytes_to_embedding(emb_bytes)
        score = cosine_similarity(query_embedding, stored_emb)
        if score > best_match[3]:
            best_match = (face_id, name, label, score, alert_on_sight)

    if best_match[3] >= MATCH_THRESHOLD:
        return best_match

    return (None, None, None, best_match[3], False)


def is_available() -> bool:
    """Check if facial recognition models can be loaded."""
    try:
        import insightface  # noqa: F401
        return True
    except ImportError:
        return False
