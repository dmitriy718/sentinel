"""Heatmap API — retrieve spatial detection density data per camera."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.heatmap import HeatmapData
from sentinel.models.user import User
from sentinel.services.heatmap import GRID_COLS, GRID_ROWS, get_current_heatmap

router = APIRouter(prefix="/api/heatmap", tags=["heatmap"])


class HeatmapResponse(BaseModel):
    camera_id: int
    grid_rows: int
    grid_cols: int
    grid_data: list[list[int]]
    total_detections: int
    source: str  # "live" or "stored"


@router.get("/{camera_id}", response_model=HeatmapResponse)
async def get_heatmap(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get live heatmap data from Redis for a camera."""
    # Verify camera belongs to tenant
    cam_result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id, Camera.tenant_id == user.tenant_id
        )
    )
    if cam_result.scalar_one_or_none() is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Camera not found")

    config = load_config()
    r = redis_lib.from_url(config.redis.url)
    try:
        grid = get_current_heatmap(r, camera_id)
        total = sum(sum(row) for row in grid)
    finally:
        r.close()

    return HeatmapResponse(
        camera_id=camera_id,
        grid_rows=GRID_ROWS,
        grid_cols=GRID_COLS,
        grid_data=grid,
        total_detections=total,
        source="live",
    )


@router.get("/{camera_id}/history", response_model=list[HeatmapResponse])
async def get_heatmap_history(
    camera_id: int,
    hours: int = Query(24, le=168),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Get stored heatmap history for a camera."""
    cam_result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id, Camera.tenant_id == user.tenant_id
        )
    )
    if cam_result.scalar_one_or_none() is None:
        from fastapi import HTTPException
        raise HTTPException(status_code=404, detail="Camera not found")

    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    result = await session.execute(
        select(HeatmapData)
        .where(
            HeatmapData.camera_id == camera_id,
            HeatmapData.tenant_id == user.tenant_id,
            HeatmapData.period_start >= cutoff,
        )
        .order_by(HeatmapData.period_start.desc())
    )

    return [
        HeatmapResponse(
            camera_id=h.camera_id,
            grid_rows=h.grid_rows,
            grid_cols=h.grid_cols,
            grid_data=h.grid_data,
            total_detections=h.total_detections,
            source="stored",
        )
        for h in result.scalars().all()
    ]
