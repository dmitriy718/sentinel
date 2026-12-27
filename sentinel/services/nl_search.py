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
from sentinel.utils.vector_search import VectorMatrixIndex, cosine_similarity_pair, l2_normalize_vec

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
    if not data or len(data) % 4 != 0:
        return None
    if np is not None:
        arr = np.frombuffer(data, dtype=np.float32)
        if arr.size == 0 or not np.all(np.isfinite(arr)):
            return None
        return arr
    count = len(data) // 4
    if count == 0:
        return None
    vals = struct.unpack(f"{count}f", data)
    if not all(math.isfinite(v) for v in vals):
        return None
    return vals


def cosine_similarity(a: Any, b: Any) -> float:
    """Compute normalized cosine similarity between vectors."""
    return cosine_similarity_pair(a, b)


def _vector_rank_items(
    query_vec: Any,
    items: list[tuple[Any, bytes]],
    *,
    top_k: int,
    min_similarity: float,
) -> list[tuple[Any, float]]:
    """Score `(item, embedding_bytes)` via AVX BLAS / HNSW when numpy & uniform dims apply."""
    if not items or query_vec is None or top_k <= 0:
        return []
    decoded = [(item, bytes_to_embedding(raw)) for item, raw in items]
    decoded = [(item, vec) for item, vec in decoded if vec is not None and len(vec) > 0]
    if not decoded:
        return []
    q_dim = len(query_vec)
    if np is not None and all(len(v) == q_dim for _, v in decoded):
        idx = VectorMatrixIndex([v for _, v in decoded])
        q_norm = l2_normalize_vec(query_vec)
        hits = idx.top_k(q_norm, k=len(decoded) if idx._hnsw is None else min(len(decoded), max(top_k * 4, top_k)))
        results = [(decoded[row_i][0], score) for row_i, score in hits if score >= min_similarity]
        return results[:top_k]
    ranked = [
        (item, score)
        for item, vec in decoded
        if (score := cosine_similarity(query_vec, vec)) >= min_similarity
    ]
    ranked.sort(key=lambda x: x[1], reverse=True)
    return ranked[:top_k]


def search_embeddings(
    query_embedding: Any,
    stored_embeddings: list[tuple[int, bytes]],
    top_k: int = 20,
    min_similarity: float = 0.2,
) -> list[tuple[int, float]]:
    """Search stored embeddings for the best matches to a query."""
    return _vector_rank_items(
        query_embedding,
        stored_embeddings,
        top_k=top_k,
        min_similarity=min_similarity,
    )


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

    clamped_hours = max(1, min(8760, int(hours)))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=clamped_hours)
    stmt = select(FrameEmbedding).where(
        FrameEmbedding.tenant_id == tenant_id,
        FrameEmbedding.created_at >= cutoff,
    )
    if camera_id is not None:
        stmt = stmt.where(FrameEmbedding.camera_id == camera_id)
    stmt = stmt.order_by(FrameEmbedding.created_at.desc()).limit(5000)

    result = await session.execute(stmt)
    records = result.scalars().all()

    top_matches = _vector_rank_items(
        query_vec,
        [(r, r.embedding) for r in records],
        top_k=top_k,
        min_similarity=min_similarity,
    )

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
