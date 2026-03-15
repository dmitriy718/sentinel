"""Analytics API — people counting, traffic data."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert
from sentinel.models.user import User

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


class PeopleCountResponse(BaseModel):
    entered_today: int
    exited_today: int
    currently_inside: int
    camera_id: int | None = None


class HourlyTrafficResponse(BaseModel):
    hour: int
    count: int


class AlertSummaryResponse(BaseModel):
    alert_type: str
    count: int
    last_seen: datetime | None


@router.get("/people-count", response_model=PeopleCountResponse)
async def get_people_count(
    camera_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
):
    """Get current people count.

    Note: In production, this reads from the live counter in the inference
    pipeline via Redis. For now, returns placeholder data until the pipeline
    is integrated with the API via WebSocket/Redis pub-sub.
    """
    # TODO: Read from Redis where the pipeline publishes live counts
    # For now, return the structure so the API contract is established
    return PeopleCountResponse(
        entered_today=0,
        exited_today=0,
        currently_inside=0,
        camera_id=camera_id,
    )


@router.get("/alert-summary", response_model=list[AlertSummaryResponse])
async def get_alert_summary(
    days: int = Query(7, le=90),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get alert counts by type for the last N days."""
    from datetime import timedelta

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)

    result = await session.execute(
        select(
            Alert.alert_type,
            func.count(Alert.id).label("count"),
            func.max(Alert.created_at).label("last_seen"),
        )
        .where(Alert.tenant_id == user.tenant_id, Alert.created_at >= cutoff)
        .group_by(Alert.alert_type)
    )

    return [
        AlertSummaryResponse(alert_type=row[0], count=row[1], last_seen=row[2])
        for row in result.all()
    ]
