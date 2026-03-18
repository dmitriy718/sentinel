"""Natural language video search API — query video history using plain English."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.user import User
from sentinel.services.nl_search import embed_text, search_embeddings

router = APIRouter(prefix="/api/nl-search", tags=["nl-search"])


class NLSearchResult(BaseModel):
    frame_id: int
    camera_id: int
    similarity: float
    thumbnail_path: str | None
    detected_objects: list | None
    created_at: str


class NLSearchResponse(BaseModel):
    query: str
    results: list[NLSearchResult]
    total_frames_searched: int
    clip_available: bool
    message: str | None = None


@router.get("", response_model=NLSearchResponse)
async def natural_language_search(
    q: str = Query(..., min_length=3, max_length=200, description="Natural language query"),
    camera_id: int | None = Query(None),
    hours: int = Query(24, le=168),
    top_k: int = Query(20, le=50),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Search video history using natural language.

    Examples:
    - "person in red jacket near back door"
    - "vehicle entering parking lot at night"
    - "someone carrying a box"
    """
    # Generate text embedding
    query_embedding = embed_text(q)
    if query_embedding is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Natural language search is unavailable — the CLIP model could not be loaded. "
                "Ensure the 'clip' and 'torch' packages are installed on this device and that "
                "sufficient GPU/CPU memory is available. Check the system logs for details."
            ),
        )

    # Fetch stored frame embeddings
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(
        FrameEmbedding.id,
        FrameEmbedding.camera_id,
        FrameEmbedding.embedding,
        FrameEmbedding.thumbnail_path,
        FrameEmbedding.detected_objects,
        FrameEmbedding.created_at,
    ).where(
        FrameEmbedding.tenant_id == user.tenant_id,
        FrameEmbedding.created_at >= cutoff,
    )

    if camera_id is not None:
        query = query.where(FrameEmbedding.camera_id == camera_id)

    result = await session.execute(query)
    rows = result.all()

    if not rows:
        return NLSearchResponse(
            query=q,
            results=[],
            total_frames_searched=0,
            clip_available=True,
        )

    # Build embedding list for search
    stored = [(row[0], row[2]) for row in rows]
    matches = search_embeddings(query_embedding, stored, top_k=top_k)

    # Map results back to full frame data
    row_map = {row[0]: row for row in rows}
    results = []
    for frame_id, similarity in matches:
        row = row_map[frame_id]
        results.append(NLSearchResult(
            frame_id=row[0],
            camera_id=row[1],
            similarity=round(similarity, 4),
            thumbnail_path=row[3],
            detected_objects=row[4],
            created_at=row[5].isoformat() if row[5] else "",
        ))

    return NLSearchResponse(
        query=q,
        results=results,
        total_frames_searched=len(rows),
        clip_available=True,
    )
