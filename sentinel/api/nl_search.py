"""Natural language video search API — query video history using plain English."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.user import User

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
    hours: int = Query(24, ge=1, le=168),
    top_k: int = Query(20, ge=1, le=50),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Report the optional feature honestly until its worker is installed."""
    raise HTTPException(
        status_code=503,
        detail=(
            "Natural-language video search is not enabled in this release. "
            "Structured Smart Search remains available."
        ),
    )
