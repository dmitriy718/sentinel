"""Analytics API — people counting, traffic data."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from sentinel.api.deps import get_current_user, get_db_session, require_owner_or_admin
from sentinel.config import load_config
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.utils.audit import log_audit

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


class DashboardSummaryResponse(BaseModel):
    alerts_today: int
    unreviewed_alerts: int
    critical_alerts_today: int


class ActivityHeatmapResponse(BaseModel):
    days: list[str]
    hours: list[int]
    counts: list[list[int]]


@router.get("/people-count", response_model=PeopleCountResponse)
async def get_people_count(
    camera_id: Optional[int] = Query(None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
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
        camera_result = await session.execute(
            select(Camera.id).where(
                Camera.tenant_id == user.tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
        camera_ids = {row[0] for row in camera_result}

        if camera_id is not None and camera_id not in camera_ids:
            return PeopleCountResponse(
                entered_today=0,
                exited_today=0,
                currently_inside=0,
                camera_id=camera_id,
            )

        r = redis_async.from_url(
            config.redis.url, socket_connect_timeout=0.5, socket_timeout=0.5
        )
        try:
            if camera_id is not None:
                raw = await r.get(
                    f"sentinel:tenant:{user.tenant_id}:people_count:{camera_id}"
                )
                if raw:
                    data = json.loads(raw)
                    entered = data.get("entered_today", 0)
                    exited = data.get("exited_today", 0)
                    inside = data.get("currently_inside", 0)
            else:
                for owned_camera_id in camera_ids:
                    raw = await r.get(
                        f"sentinel:tenant:{user.tenant_id}:"
                        f"people_count:{owned_camera_id}"
                    )
                    if raw:
                        data = json.loads(raw)
                        entered += data.get("entered_today", 0)
                        exited += data.get("exited_today", 0)
                        inside += data.get("currently_inside", 0)
        finally:
            await r.aclose()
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
    days: int = Query(7, ge=1, le=90),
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


@router.get("/dashboard-summary", response_model=DashboardSummaryResponse)
async def get_dashboard_summary(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Return truthful tenant-wide alert counters for dashboard cards."""
    today = datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    result = await session.execute(
        select(
            func.count(Alert.id),
            func.count(Alert.id).filter(Alert.status == "new"),
            func.count(Alert.id).filter(Alert.severity == "critical"),
        ).where(Alert.tenant_id == user.tenant_id, Alert.created_at >= today)
    )
    alerts_today, unreviewed, critical = result.one()
    return DashboardSummaryResponse(
        alerts_today=alerts_today or 0,
        unreviewed_alerts=unreviewed or 0,
        critical_alerts_today=critical or 0,
    )


@router.get("/activity-heatmap", response_model=ActivityHeatmapResponse)
async def get_activity_heatmap(
    days: int = Query(56, ge=7, le=365),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Aggregate real alert activity by weekday and hour."""
    from datetime import timedelta

    from sqlalchemy import extract

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    weekday = extract("dow", Alert.created_at)
    hour = extract("hour", Alert.created_at)
    result = await session.execute(
        select(weekday, hour, func.count(Alert.id))
        .where(Alert.tenant_id == user.tenant_id, Alert.created_at >= cutoff)
        .group_by(weekday, hour)
    )
    counts = [[0 for _ in range(24)] for _ in range(7)]
    for sunday_based_day, hour_value, count in result:
        if sunday_based_day is None or hour_value is None:
            continue
        try:
            day_idx = int(float(sunday_based_day))
            h_idx = int(float(hour_value))
            monday_based_day = (day_idx + 6) % 7
            if 0 <= monday_based_day < 7 and 0 <= h_idx < 24:
                counts[monday_based_day][h_idx] = int(count or 0)
        except (ValueError, TypeError):
            continue
    return ActivityHeatmapResponse(
        days=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        hours=list(range(24)),
        counts=counts,
    )


@router.get("/active-learning/stats")
async def get_active_learning_stats(
    user: User = Depends(get_current_user),
):
    """Return active learning collection volume, error reasons, and fine-tuning readiness."""
    from sentinel.services.active_learning import ActiveLearningManager

    manager = ActiveLearningManager()
    return manager.get_dataset_stats(user.tenant_id)


@router.post("/active-learning/export")
async def export_active_learning_dataset(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Export the tenant's active learning dataset in YOLO format as a ZIP archive."""
    require_owner_or_admin(user)
    import tempfile
    from pathlib import Path
    from fastapi.responses import FileResponse
    from sentinel.config import load_config
    from sentinel.services.active_learning import ActiveLearningManager

    exports_dir: Path | None = Path(load_config().storage.clips_dir).resolve().parent / "exports"
    try:
        exports_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        exports_dir = None
    manager = ActiveLearningManager()
    with tempfile.NamedTemporaryFile(
        prefix=f"sentinel_al_t{user.tenant_id}_",
        suffix=".zip",
        dir=exports_dir,
        delete=False,
    ) as tmp_handle:
        zip_path = Path(tmp_handle.name)

    try:
        exported_zip = await asyncio.to_thread(
            manager.export_yolo_zip, user.tenant_id, zip_path
        )
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="analytics.active_learning_export",
        resource_type="active_learning_dataset",
        resource_id=str(user.tenant_id),
    )
    await session.commit()

    def _cleanup_export() -> None:
        Path(exported_zip).unlink(missing_ok=True)
        if Path(exported_zip) != zip_path:
            zip_path.unlink(missing_ok=True)

    return FileResponse(
        exported_zip,
        media_type="application/zip",
        filename="yolo_active_learning_dataset.zip",
        background=BackgroundTask(_cleanup_export),
    )
