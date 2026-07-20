"""Smart search endpoint — query detections by class, date, camera, confidence."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, and_
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.alerts import _media_url
from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User

router = APIRouter(prefix="/api/search", tags=["search"])


class SearchResult(BaseModel):
    id: int
    camera_id: int | None
    zone_id: int | None
    alert_type: str
    severity: str
    confidence: float
    status: str
    created_at: datetime
    thumbnail_path: str | None = None
    clip_path: str | None = None

    model_config = ConfigDict(from_attributes=True)


@router.get("", response_model=list[SearchResult])
async def search_detections(
    alert_type: Optional[str] = Query(None, description="Filter by detection class (person, vehicle, etc.)"),
    camera_id: Optional[int] = Query(None, description="Filter by camera"),
    date_from: Optional[datetime] = Query(None, description="Start date (ISO format)"),
    date_to: Optional[datetime] = Query(None, description="End date (ISO format)"),
    min_confidence: Optional[float] = Query(None, ge=0.0, le=1.0, description="Minimum confidence threshold"),
    severity: Optional[str] = Query(None, description="Filter by severity"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Search past detections with rich filtering."""
    conditions = [Alert.tenant_id == user.tenant_id]

    if alert_type is not None:
        conditions.append(Alert.alert_type == alert_type)
    if camera_id is not None:
        conditions.append(Alert.camera_id == camera_id)
    if date_from is not None:
        conditions.append(Alert.created_at >= date_from)
    if date_to is not None:
        conditions.append(Alert.created_at <= date_to)
    if min_confidence is not None:
        conditions.append(Alert.confidence >= min_confidence)
    if severity is not None:
        conditions.append(Alert.severity == severity)

    query = (
        select(Alert)
        .where(and_(*conditions))
        .order_by(Alert.created_at.desc())
        .limit(limit)
        .offset(offset)
    )

    result = await session.execute(query)
    alerts = result.scalars().all()

    alert_ids = [alert.id for alert in alerts]
    clip_map: dict[int, AlertClip] = {}
    if alert_ids:
        clip_result = await session.execute(
            select(AlertClip).where(AlertClip.alert_id.in_(alert_ids))
        )
        clip_map = {clip.alert_id: clip for clip in clip_result.scalars().all()}

    response = []
    for alert in alerts:
        clip = clip_map.get(alert.id)
        item = SearchResult.model_validate(alert)
        if clip:
            item.thumbnail_path = _media_url(
                alert.id, "thumbnail", clip.thumbnail_path
            )
            item.clip_path = _media_url(alert.id, "clip", clip.file_path)
        response.append(item)

    return response
