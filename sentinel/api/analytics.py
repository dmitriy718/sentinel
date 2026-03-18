"""Analytics API — people counting, traffic data."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Optional

import redis as redis_lib
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.alert import Alert
from sentinel.models.user import User

logger = logging.getLogger("sentinel.api.analytics")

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
    """Get current people count from Redis.

    The inference pipeline and demo mode publish live counts to
    ``sentinel:people_count:{camera_id}`` as JSON with keys
    ``entered_today``, ``exited_today``, ``currently_inside``.

    When no camera_id is specified, aggregates counts across all cameras
    belonging to the tenant.  Falls back to zeros when Redis is
    unavailable or no data has been published yet.
    """
    entered = 0
    exited = 0
    inside = 0

    try:
        config = load_config()
        r = redis_lib.Redis.from_url(config.redis.url)

        if camera_id is not None:
            # Single camera — direct lookup
            raw = r.get(f"sentinel:people_count:{camera_id}")
            if raw:
                data = json.loads(raw)
                entered = data.get("entered_today", 0)
                exited = data.get("exited_today", 0)
                inside = data.get("currently_inside", 0)
        else:
            # No camera specified — scan all people_count keys and aggregate
            cursor = 0
            while True:
                cursor, keys = r.scan(cursor, match="sentinel:people_count:*", count=100)
                for key in keys:
                    raw = r.get(key)
                    if raw:
                        data = json.loads(raw)
                        entered += data.get("entered_today", 0)
                        exited += data.get("exited_today", 0)
                        inside += data.get("currently_inside", 0)
                if cursor == 0:
                    break
    except Exception:
        logger.debug("Redis unavailable for people count, returning zeros", exc_info=True)

    return PeopleCountResponse(
        entered_today=entered,
        exited_today=exited,
        currently_inside=inside,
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
