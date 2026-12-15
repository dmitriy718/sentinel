"""Natural language video search API — query video history using plain English."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.user import User
from sentinel.patterns.catalog import is_pattern_alert_type
from sentinel.patterns.exclusions import EXCLUDED_DETAIL
from sentinel.services.nl_search import embed_frame, search_frames_db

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
    q: str = Query(..., min_length=2, max_length=200, description="Natural language query"),
    camera_id: int | None = Query(None),
    hours: int = Query(24, ge=1, le=168),
    top_k: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Search indexed video keyframes using natural language queries."""
    results, total_searched = await search_frames_db(
        session=session,
        tenant_id=user.tenant_id,
        query_text=q,
        camera_id=camera_id,
        hours=hours,
        top_k=top_k,
    )

    return NLSearchResponse(
        query=q,
        results=[NLSearchResult(**r) for r in results],
        total_frames_searched=total_searched,
        clip_available=len(results) > 0,
        message="Search completed successfully" if results else "No matching keyframes found",
    )


@router.post("/index-alert/{alert_id}")
async def index_alert_keyframe(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Index an alert's keyframe thumbnail into the vector embedding index."""
    require_write_access(user)
    result = await session.execute(
        select(Alert).where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    if is_pattern_alert_type(alert.alert_type):
        # Early Warning clips are never embedded for search (plan F6).
        raise HTTPException(status_code=403, detail=EXCLUDED_DETAIL)

    clip_result = await session.execute(
        select(AlertClip).where(AlertClip.alert_id == alert_id)
    )
    clip = clip_result.scalar_one_or_none()

    if not clip or not clip.thumbnail_path:
        raise HTTPException(status_code=400, detail="Alert has no thumbnail keyframe to index")

    # Generate embedding
    import cv2
    from pathlib import Path

    thumb_path = Path(clip.thumbnail_path)
    if not thumb_path.is_file():
        raise HTTPException(status_code=404, detail="Thumbnail file not found on disk")

    img_bgr = await asyncio.to_thread(cv2.imread, str(thumb_path))
    if img_bgr is None:
        raise HTTPException(status_code=500, detail="Failed to decode thumbnail image")

    img_rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
    embedding_bytes = await asyncio.to_thread(embed_frame, img_rgb)
    if not embedding_bytes:
        raise HTTPException(status_code=500, detail="Failed to compute frame embedding")

    record = FrameEmbedding(
        tenant_id=user.tenant_id,
        camera_id=alert.camera_id or 1,
        embedding=embedding_bytes,
        thumbnail_path=clip.thumbnail_path,
        detected_objects=[alert.alert_type],
    )
    session.add(record)
    await session.commit()
    return {"status": "indexed", "frame_id": record.id, "alert_id": alert_id}
