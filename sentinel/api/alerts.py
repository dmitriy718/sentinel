"""Alert list, detail, and clip serving endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User

router = APIRouter(prefix="/api/alerts", tags=["alerts"])


def _safe_path(path: str | None) -> str | None:
    """Strip absolute filesystem prefix from clip/thumbnail paths.

    Converts /mnt/sentinel-data/clips/foo.mp4 -> clips/foo.mp4
    so the frontend can access via /clips/ proxy without leaking server paths.
    """
    if path is None:
        return None
    # Strip everything up to and including the data root
    for prefix in ("/mnt/sentinel-data/", "/opt/sentinel/"):
        if path.startswith(prefix):
            return path[len(prefix):]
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

    class Config:
        from_attributes = True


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

    response = []
    for alert in alerts:
        clip_result = await session.execute(
            select(AlertClip).where(AlertClip.alert_id == alert.id)
        )
        clip = clip_result.scalar_one_or_none()
        resp = AlertResponse.model_validate(alert)
        if clip:
            resp.thumbnail_path = _safe_path(clip.thumbnail_path)
        response.append(resp)

    return response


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
