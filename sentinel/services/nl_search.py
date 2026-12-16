"""Natural language video search — SigLIP / MobileCLIP keyframe embedding and query matching.

Provides fast visual semantic search across indexed camera keyframes and alert snapshots,
allowing operators to search using natural English queries (e.g. "person in yellow jacket near entrance").
"""

from __future__ import annotations

import logging
import math
import struct
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.frame_embedding import FrameEmbedding

logger = logging.getLogger("sentinel.services.nl_search")

# Embedding dimensions (SigLIP / CLIP standard)
EMBEDDING_DIM = 512

# Lazy-loaded model references (guarded by _lock)
_model = None
_preprocess = None
_tokenize = None
_backend_type = "none"
_lock = threading.Lock()


def _load_vision_language_model() -> str:
    """Lazy-load SigLIP, MobileCLIP, or standard CLIP model."""
    global _model, _preprocess, _tokenize, _backend_type
    if _model is not None:
        return _backend_type

    with _lock:
        if _model is not None:
            return _backend_type

        # 1. Try SigLIP / OpenCLIP strictly from local offline cache (no runtime network fetches)
        try:
            import os  # noqa: PLC0415

            import open_clip  # noqa: PLC0415
            import torch  # noqa: PLC0415

            if not torch.cuda.is_available():
                raise RuntimeError("NL search CLIP model requires CUDA GPU (CPU fallback disabled)")
            local_siglip = os.environ.get("SENTINEL_SIGLIP_WEIGHTS", "").strip()
            if not local_siglip:
                raise RuntimeError("Local offline SigLIP checkpoint (SENTINEL_SIGLIP_WEIGHTS) is not provisioned")
            model, _, preprocess = open_clip.create_model_and_transforms(
                "ViT-B-16-SigLIP", pretrained=local_siglip, device="cuda"
            )
            tokenizer = open_clip.get_tokenizer("ViT-B-16-SigLIP")
            _model = model
            _preprocess = preprocess
            _tokenize = tokenizer
            _backend_type = "siglip"
            logger.info("Loaded offline SigLIP vision-language model on CUDA")
            return _backend_type
        except Exception:
            pass

        # 2. Try local OpenAI CLIP checkpoint without downloads
        try:
            import os  # noqa: PLC0415

            import clip  # noqa: PLC0415
            import torch  # noqa: PLC0415

            if not torch.cuda.is_available():
                raise RuntimeError("NL search CLIP model requires CUDA GPU (CPU fallback disabled)")
            local_clip = os.environ.get("SENTINEL_CLIP_WEIGHTS", "").strip()
            if not local_clip:
                raise RuntimeError("Local offline CLIP checkpoint is not provisioned")
            _model, _preprocess = clip.load(local_clip, device="cuda")
            _tokenize = clip.tokenize
            _backend_type = "clip"
            logger.info("Loaded offline CLIP model on CUDA")
            return _backend_type
        except Exception:
            pass

        # Fail closed cleanly rather than downloading unpinned weights or faking semantic search with random word hashes.
        _backend_type = "unavailable"
        return _backend_type


def embed_frame(frame_rgb: Any) -> bytes | None:
    """Generate a vector embedding for a video frame (RGB array)."""
    backend = _load_vision_language_model()

    if backend in {"siglip", "clip"}:
        try:
            import torch  # noqa: PLC0415
            from PIL import Image  # noqa: PLC0415

            image = Image.fromarray(frame_rgb)
            image_input = _preprocess(image).unsqueeze(0)
            device = next(_model.parameters()).device
            image_input = image_input.to(device)

            with torch.no_grad():
                features = _model.encode_image(image_input)
                features = features / features.norm(dim=-1, keepdim=True)

            if np is not None:
                embedding = features.cpu().numpy().flatten().astype(np.float32)
                return embedding.tobytes()
            flat_list = features.cpu().squeeze().tolist()
            return struct.pack(f"{len(flat_list)}f", *flat_list)
        except Exception:
            logger.exception("Failed to embed frame with %s", backend)
            return None

    return None


def embed_text(query: str) -> Any:
    """Generate a normalized vector embedding for a text query."""
    backend = _load_vision_language_model()

    if backend in {"siglip", "clip"}:
        try:
            import torch  # noqa: PLC0415

            device = next(_model.parameters()).device
            text_input = _tokenize([query]).to(device)
            with torch.no_grad():
                features = _model.encode_text(text_input)

            features = features / features.norm(dim=-1, keepdim=True)
            if np is not None:
                return features.cpu().numpy().flatten().astype(np.float32)
            return features.cpu().squeeze().tolist()
        except Exception:
            logger.exception("Failed to embed text query with %s", backend)
            return None

    return None


def bytes_to_embedding(data: bytes) -> Any:
    """Convert packed float32 bytes back to a vector representation."""
    if not data:
        return None
    if np is not None:
        return np.frombuffer(data, dtype=np.float32)
    count = len(data) // 4
    if count == 0:
        return None
    return struct.unpack(f"{count}f", data)


def cosine_similarity(a: Any, b: Any) -> float:
    """Compute normalized cosine similarity between vectors."""
    if a is None or b is None:
        return 0.0
    if np is not None and isinstance(a, np.ndarray) and isinstance(b, np.ndarray):
        min_len = min(len(a), len(b))
        if min_len == 0:
            return 0.0
        a_sub = a[:min_len]
        b_sub = b[:min_len]
        dot = float(np.dot(a_sub, b_sub))
        norm_a = float(np.linalg.norm(a_sub))
        norm_b = float(np.linalg.norm(b_sub))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.clip(dot / (norm_a * norm_b), -1.0, 1.0))

    # Pure Python fallback for list/tuple representations
    try:
        min_len = min(len(a), len(b))
        if min_len == 0:
            return 0.0
        dot = 0.0
        sum_sq_a = 0.0
        sum_sq_b = 0.0
        for i in range(min_len):
            ai = float(a[i])
            bi = float(b[i])
            dot += ai * bi
            sum_sq_a += ai * ai
            sum_sq_b += bi * bi
        if sum_sq_a <= 0.0 or sum_sq_b <= 0.0:
            return 0.0
        norm = math.sqrt(sum_sq_a) * math.sqrt(sum_sq_b)
        sim = dot / norm
        return max(-1.0, min(1.0, sim))
    except Exception:
        return 0.0


def search_embeddings(
    query_embedding: Any,
    stored_embeddings: list[tuple[int, bytes]],
    top_k: int = 20,
    min_similarity: float = 0.2,
) -> list[tuple[int, float]]:
    """Search stored embeddings for the best matches to a query."""
    results = []
    for emb_id, emb_bytes in stored_embeddings:
        emb = bytes_to_embedding(emb_bytes)
        score = cosine_similarity(query_embedding, emb)
        if score >= min_similarity:
            results.append((emb_id, score))

    results.sort(key=lambda x: x[1], reverse=True)
    return results[:top_k]


async def search_frames_db(
    session: AsyncSession,
    tenant_id: int,
    query_text: str,
    *,
    camera_id: int | None = None,
    hours: int = 24,
    top_k: int = 20,
    min_similarity: float = 0.1,
) -> tuple[list[dict[str, Any]], int]:
    """Query frame embeddings in database, returning ranked matching keyframes."""
    query_vec = embed_text(query_text)
    if query_vec is None:
        return [], 0

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    stmt = select(FrameEmbedding).where(
        FrameEmbedding.tenant_id == tenant_id,
        FrameEmbedding.created_at >= cutoff,
    )
    if camera_id is not None:
        stmt = stmt.where(FrameEmbedding.camera_id == camera_id)

    result = await session.execute(stmt)
    records = result.scalars().all()

    ranked: list[tuple[FrameEmbedding, float]] = []
    for record in records:
        emb = bytes_to_embedding(record.embedding)
        score = cosine_similarity(query_vec, emb)
        if score >= min_similarity:
            ranked.append((record, score))

    ranked.sort(key=lambda x: x[1], reverse=True)
    top_matches = ranked[:top_k]

    results = [
        {
            "frame_id": record.id,
            "camera_id": record.camera_id,
            "similarity": round(score, 4),
            "thumbnail_path": record.thumbnail_path,
            "detected_objects": record.detected_objects or [],
            "created_at": record.created_at.isoformat() if record.created_at else "",
        }
        for record, score in top_matches
    ]
    return results, len(records)
