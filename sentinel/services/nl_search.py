"""Natural language video search — CLIP-based frame embedding and query matching."""

from __future__ import annotations

import logging
import struct
import threading
from typing import Any

import numpy as np

logger = logging.getLogger("sentinel.services.nl_search")

# CLIP model dimensions
EMBEDDING_DIM = 512

# Lazy-loaded CLIP model reference (guarded by _lock for thread safety)
_clip_model = None
_clip_preprocess = None
_clip_tokenize = None
_lock = threading.Lock()


def _load_clip():
    """Lazy-load the CLIP model. Falls back gracefully if not installed."""
    global _clip_model, _clip_preprocess, _clip_tokenize
    if _clip_model is not None:
        return True

    with _lock:
        # Double-check after acquiring lock
        if _clip_model is not None:
            return True

        try:
            import clip
            import torch

            device = "cuda" if torch.cuda.is_available() else "cpu"
            _clip_model, _clip_preprocess = clip.load("ViT-B/32", device=device)
            _clip_tokenize = clip.tokenize
            logger.info("CLIP model loaded on %s", device)
            return True
        except ImportError:
            logger.warning("CLIP not installed — natural language search unavailable")
            return False
        except Exception:
            logger.exception("Failed to load CLIP model")
            return False


def embed_frame(frame_rgb: np.ndarray) -> bytes | None:
    """Generate a CLIP embedding for a video frame.

    Args:
        frame_rgb: RGB numpy array (H, W, 3)

    Returns:
        Embedding as packed bytes, or None if CLIP is unavailable.
    """
    if not _load_clip():
        return None

    try:
        import torch
        from PIL import Image

        image = Image.fromarray(frame_rgb)
        image_input = _clip_preprocess(image).unsqueeze(0)

        device = next(_clip_model.parameters()).device
        image_input = image_input.to(device)

        with torch.no_grad():
            features = _clip_model.encode_image(image_input)
            features = features / features.norm(dim=-1, keepdim=True)

        embedding = features.cpu().numpy().flatten()
        return embedding.astype(np.float32).tobytes()
    except Exception:
        logger.exception("Failed to embed frame")
        return None


def embed_text(query: str) -> np.ndarray | None:
    """Generate a CLIP embedding for a text query.

    Returns:
        Normalized embedding vector, or None if CLIP is unavailable.
    """
    if not _load_clip():
        return None

    try:
        import torch

        text_input = _clip_tokenize([query])
        device = next(_clip_model.parameters()).device
        text_input = text_input.to(device)

        with torch.no_grad():
            features = _clip_model.encode_text(text_input)
            features = features / features.norm(dim=-1, keepdim=True)

        return features.cpu().numpy().flatten()
    except Exception:
        logger.exception("Failed to embed text query")
        return None


def bytes_to_embedding(data: bytes) -> np.ndarray:
    """Convert packed bytes back to a numpy embedding vector."""
    return np.frombuffer(data, dtype=np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Compute cosine similarity between two vectors."""
    dot = np.dot(a, b)
    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return float(dot / (norm_a * norm_b))


def search_embeddings(
    query_embedding: np.ndarray,
    stored_embeddings: list[tuple[int, bytes]],
    top_k: int = 20,
    min_similarity: float = 0.2,
) -> list[tuple[int, float]]:
    """Search stored embeddings for the best matches to a query.

    Args:
        query_embedding: The text query embedding vector.
        stored_embeddings: List of (id, embedding_bytes) tuples.
        top_k: Maximum results to return.
        min_similarity: Minimum cosine similarity threshold.

    Returns:
        List of (id, similarity_score) tuples, sorted by score descending.
    """
    results = []
    for emb_id, emb_bytes in stored_embeddings:
        emb = bytes_to_embedding(emb_bytes)
        score = cosine_similarity(query_embedding, emb)
        if score >= min_similarity:
            results.append((emb_id, score))

    results.sort(key=lambda x: x[1], reverse=True)
    return results[:top_k]
