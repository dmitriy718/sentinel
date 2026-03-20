"""Alert list, detail, clip serving, and CSV export endpoints."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


def _safe_path(path: str | None) -> str | None:
    """Strip absolute filesystem prefix from clip/thumbnail paths.

    Converts /mnt/sentinel-data/clips/foo.mp4 -> /clips/foo.mp4
    so the frontend can use as a direct URL via nginx /clips/ location.
    """
    if path is None:
        return None
    # Strip everything up to and including the data root, keep leading /
    for prefix in ("/mnt/sentinel-data/", "/opt/sentinel/"):
        if path.startswith(prefix):
            return "/" + path[len(prefix):]
    return path.rsplit("/", 1)[-1] if "/" in path else path


class AlertResponse(BaseModel):
    id: int
    camera_id: int
    zone_id: int | None
    alert_type: str
    severity: str
    confidence: float
    status: str
    created_at: datetime
    thumbnail_path: str | None = None
    clip_path: str | None = None

    model_config = ConfigDict(from_attributes=True)


class AlertDetailResponse(AlertResponse):
    clip_path: str | None = None
    clip_duration: float | None = None


@router.get("", response_model=list[AlertResponse])
async def list_alerts(
    camera_id: Optional[int] = Query(None),
    severity: Optional[str] = Query(None),
    alert_type: Optional[str] = Query(None),
    limit: int = Query(50, le=200),
    offset: int = Query(0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = select(Alert).where(Alert.tenant_id == user.tenant_id)
    if camera_id is not None:
        query = query.where(Alert.camera_id == camera_id)
    if severity is not None:
        query = query.where(Alert.severity == severity)
    if alert_type is not None:
        query = query.where(Alert.alert_type == alert_type)
    query = query.order_by(Alert.created_at.desc()).limit(limit).offset(offset)

    result = await session.execute(query)
    alerts = result.scalars().all()

    # Batch-load clips for all alerts to avoid N+1 queries
    clip_map: dict[int, AlertClip] = {}
    alert_ids = [a.id for a in alerts]
    if alert_ids:
        clip_result = await session.execute(
            select(AlertClip).where(AlertClip.alert_id.in_(alert_ids))
        )
        for clip in clip_result.scalars().all():
            clip_map[clip.alert_id] = clip

    response = []
    for alert in alerts:
        resp = AlertResponse.model_validate(alert)
        clip = clip_map.get(alert.id)
        if clip:
            resp.thumbnail_path = _safe_path(clip.thumbnail_path)
            resp.clip_path = _safe_path(clip.file_path)
        response.append(resp)

    return response


@router.get("/export")
async def export_alerts(
    format: str = Query("csv", pattern="^csv$"),
    start: Optional[datetime] = Query(None),
    end: Optional[datetime] = Query(None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Export alerts as CSV with optional date range filtering."""
    query = select(Alert).where(Alert.tenant_id == user.tenant_id)
    if start is not None:
        query = query.where(Alert.created_at >= start)
    if end is not None:
        query = query.where(Alert.created_at <= end)
    query = query.order_by(Alert.created_at.desc())

    result = await session.execute(query)
    alerts = result.scalars().all()

    # Build lookup maps for camera and zone names
    camera_ids = {a.camera_id for a in alerts if a.camera_id is not None}
    zone_ids = {a.zone_id for a in alerts if a.zone_id is not None}

    camera_names: dict[int, str] = {}
    if camera_ids:
        cam_result = await session.execute(
            select(Camera).where(Camera.id.in_(camera_ids))
        )
        camera_names = {c.id: c.name for c in cam_result.scalars().all()}

    zone_names: dict[int, str] = {}
    if zone_ids:
        zone_result = await session.execute(
            select(Zone).where(Zone.id.in_(zone_ids))
        )
        zone_names = {z.id: z.name for z in zone_result.scalars().all()}

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "timestamp", "camera_name", "alert_class", "confidence",
        "severity", "zone_name", "status",
    ])

    for alert in alerts:
        writer.writerow([
            alert.created_at.isoformat() if alert.created_at else "",
            camera_names.get(alert.camera_id, "") if alert.camera_id else "",
            alert.alert_type,
            f"{alert.confidence:.4f}",
            alert.severity,
            zone_names.get(alert.zone_id, "") if alert.zone_id else "",
            alert.status,
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alerts_export.csv"},
    )


@router.get("/{alert_id}", response_model=AlertDetailResponse)
async def get_alert(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Alert).where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    clip_result = await session.execute(
        select(AlertClip).where(AlertClip.alert_id == alert.id)
    )
    clip = clip_result.scalar_one_or_none()

    resp = AlertDetailResponse.model_validate(alert)
    if clip:
        resp.thumbnail_path = _safe_path(clip.thumbnail_path)
        resp.clip_path = _safe_path(clip.file_path)
        resp.clip_duration = clip.duration_s
    return resp


@router.patch("/{alert_id}/status")
async def update_alert_status(
    alert_id: int,
    new_status: str = Query(..., pattern="^(reviewed|false_positive|escalated)$"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Alert).where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    alert = result.scalar_one_or_none()
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    alert.status = new_status
    alert.reviewed_by = user.id
    await log_audit(
        session, user.tenant_id, user.id,
        action="alert.acknowledge", resource_type="alert",
        resource_id=str(alert_id),
        details={"new_status": new_status, "alert_type": alert.alert_type},
    )
    await session.commit()

    # Save false positive data for retraining
    if new_status == "false_positive":
        clip_result = await session.execute(
            select(AlertClip).where(AlertClip.alert_id == alert_id)
        )
        clip = clip_result.scalar_one_or_none()

        from sentinel.storage.false_positives import save_false_positive
        save_false_positive(
            alert_id=alert_id,
            camera_id=alert.camera_id,
            thumbnail_path=clip.thumbnail_path if clip else None,
            bbox=alert.bbox,
            class_name=(alert.metadata_ or {}).get("class_name"),
            confidence=alert.confidence,
        )

    return {"id": alert_id, "status": new_status}
