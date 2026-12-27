"""Alert list, detail, clip serving, and CSV export endpoints."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import math
import mimetypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.api.provenance import resolve_tenant_clip_path
from sentinel.config import load_config
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.utils.audit import log_audit
from sentinel.utils.export import csv_safe
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select

router = APIRouter(prefix="/api/alerts", tags=["alerts"])
_EXPORT_LIMIT = 5_000


def _media_url(alert_id: int, kind: str, path: str | None) -> str | None:
    """Return an authenticated API URL without exposing a filesystem path."""
    return f"/api/alerts/media/{alert_id}/{kind}" if path else None


class AlertResponse(BaseModel):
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


class AlertDetailResponse(AlertResponse):
    clip_path: str | None = None
    clip_duration: float | None = None


class EvidenceReceipt(BaseModel):
    alert_id: int
    clip_id: int
    algorithm: str = "SHA-256"
    recorded_sha256: str | None
    observed_sha256: str
    verified: bool
    size_bytes: int
    finalized_at: str | None
    checked_at: str


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


@router.get("", response_model=list[AlertResponse])
async def list_alerts(
    camera_id: Optional[int] = Query(None),
    severity: Optional[str] = Query(None),
    alert_type: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = tenant_select(Alert, user.tenant_id)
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
            resp.thumbnail_path = _media_url(alert.id, "thumbnail", clip.thumbnail_path)
            resp.clip_path = _media_url(alert.id, "clip", clip.file_path)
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
    if start is not None and end is not None:
        if end < start:
            raise HTTPException(status_code=400, detail="end must be after start")
        if end - start > timedelta(days=366):
            raise HTTPException(
                status_code=400,
                detail="Export date range cannot exceed 366 days",
            )
    query = tenant_select(Alert, user.tenant_id)
    if start is not None:
        query = query.where(Alert.created_at >= start)
    if end is not None:
        query = query.where(Alert.created_at <= end)
    query = query.order_by(Alert.created_at.desc()).limit(_EXPORT_LIMIT + 1)

    result = await session.execute(query)
    alerts = result.scalars().all()
    if len(alerts) > _EXPORT_LIMIT:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Export exceeds {_EXPORT_LIMIT} rows; choose a smaller date range"
            ),
        )

    # Build lookup maps for camera and zone names
    camera_ids = {a.camera_id for a in alerts if a.camera_id is not None}
    zone_ids = {a.zone_id for a in alerts if a.zone_id is not None}

    camera_names: dict[int, str] = {}
    if camera_ids:
        cam_result = await session.execute(
            tenant_select(Camera, user.tenant_id, Camera.id.in_(camera_ids))
        )
        camera_names = {c.id: c.name for c in cam_result.scalars().all()}

    zone_names: dict[int, str] = {}
    if zone_ids:
        zone_result = await session.execute(
            select(Zone)
            .join(Camera, Camera.id == Zone.camera_id)
            .where(Camera.tenant_id == user.tenant_id, Zone.id.in_(zone_ids))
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
            csv_safe(alert.created_at.isoformat() if alert.created_at else ""),
            csv_safe(camera_names.get(alert.camera_id, "") if alert.camera_id else ""),
            csv_safe(alert.alert_type),
            f"{alert.confidence:.4f}",
            csv_safe(alert.severity),
            csv_safe(zone_names.get(alert.zone_id, "") if alert.zone_id else ""),
            csv_safe(alert.status),
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=alerts_export.csv"},
    )


@router.get("/media/{alert_id}/{kind}")
async def get_alert_media(
    alert_id: int,
    kind: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Serve tenant-owned evidence without exposing the clips directory."""
    if kind not in {"clip", "thumbnail"}:
        raise HTTPException(status_code=404, detail="Media not found")
    result = await session.execute(
        select(AlertClip)
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(Alert.id == alert_id, Alert.tenant_id == user.tenant_id)
    )
    clip = result.scalar_one_or_none()
    if clip is None:
        raise HTTPException(status_code=404, detail="Media not found")

    selected = clip.file_path if kind == "clip" else clip.thumbnail_path
    path = resolve_tenant_clip_path(
        selected,
        clips_dir=load_config().storage.clips_dir,
        tenant_id=user.tenant_id,
    )
    if path is None:
        raise HTTPException(status_code=404, detail="Media not found")
    media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name if kind == "clip" else None,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/{alert_id}/thumbnail")
async def get_alert_thumbnail(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Authenticated tenant-scoped alert thumbnail endpoint."""
    return await get_alert_media(alert_id, "thumbnail", user, session)


@router.get("/{alert_id}/receipt", response_model=EvidenceReceipt)
async def get_evidence_receipt(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Verify a tenant-owned clip and return its compact integrity receipt."""
    result = await session.execute(
        select(AlertClip)
        .join(Alert, Alert.id == AlertClip.alert_id)
        .where(
            Alert.id == alert_id,
            Alert.tenant_id == user.tenant_id,
            AlertClip.recording_status == "ready",
        )
    )
    clip = result.scalar_one_or_none()
    if clip is None:
        raise HTTPException(status_code=404, detail="Ready evidence not found")

    path = resolve_tenant_clip_path(
        clip.file_path,
        clips_dir=load_config().storage.clips_dir,
        tenant_id=user.tenant_id,
    )
    if path is None:
        raise HTTPException(status_code=404, detail="Evidence file not found")
    observed = await asyncio.to_thread(_sha256_file, path)
    # Viewing evidence never writes it. A clip without a hash recorded at
    # finalization is reported as unverified instead of trusting today's file.
    return EvidenceReceipt(
        alert_id=alert_id,
        clip_id=clip.id,
        recorded_sha256=clip.sha256,
        observed_sha256=observed,
        verified=clip.sha256 is not None and clip.sha256 == observed,
        size_bytes=clip.size_bytes,
        finalized_at=(
            clip.finalized_at.isoformat() if clip.finalized_at else None
        ),
        checked_at=datetime.now(timezone.utc).isoformat(),
    )


@router.get("/{alert_id}", response_model=AlertDetailResponse)
async def get_alert(
    alert_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    alert = await get_tenant_entity(session, Alert, alert_id, user.tenant_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    clip_result = await session.execute(
        select(AlertClip).where(AlertClip.alert_id == alert.id)
    )
    clip = clip_result.scalar_one_or_none()

    resp = AlertDetailResponse.model_validate(alert)
    if clip:
        resp.thumbnail_path = _media_url(alert.id, "thumbnail", clip.thumbnail_path)
        resp.clip_path = _media_url(alert.id, "clip", clip.file_path)
        resp.clip_duration = clip.duration_s
    return resp


@router.patch("/{alert_id}/status")
async def update_alert_status(
    alert_id: int,
    new_status: str = Query(..., pattern="^(reviewed|false_positive|escalated)$"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    alert = await get_tenant_entity(session, Alert, alert_id, user.tenant_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    if (
        alert.status == "escalated"
        and new_status != "escalated"
        and user.role != "owner"
        and not user.is_platform_admin
    ):
        raise HTTPException(
            status_code=403,
            detail="Only tenant owners may downgrade an escalated alert",
        )

    alert.status = new_status
    alert.reviewed_by = user.id
    if new_status == "escalated" and alert.evidence_protected_at is None:
        alert.evidence_protected_at = datetime.now(timezone.utc)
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
        config = load_config()
        await asyncio.to_thread(
            save_false_positive,
            alert_id=alert_id,
            camera_id=alert.camera_id,
            thumbnail_path=clip.thumbnail_path if clip else None,
            bbox=alert.bbox,
            class_name=(alert.metadata_ or {}).get("class_name"),
            confidence=alert.confidence,
            data_dir=str(Path(config.storage.clips_dir).resolve().parent),
            tenant_id=user.tenant_id,
        )

    return {"id": alert_id, "status": new_status}


_ALLOWED_BBOX_KEYS = frozenset(
    {
        "x",
        "y",
        "w",
        "h",
        "x1",
        "y1",
        "x2",
        "y2",
        "xmin",
        "ymin",
        "xmax",
        "ymax",
        "x_min",
        "y_min",
        "x_max",
        "y_max",
    }
)


class AlertFeedbackRequest(BaseModel):
    is_false_positive: bool
    reason: str = Field(default="other", max_length=64)
    notes: str | None = Field(default=None, max_length=2000)
    corrected_class: str | None = Field(default=None, max_length=64)
    corrected_bbox: dict | None = None

    @field_validator("corrected_bbox")
    @classmethod
    def validate_corrected_bbox(cls, value: dict | None) -> dict | None:
        if value is None:
            return None
        if len(value) > 4:
            raise ValueError("corrected_bbox must contain at most 4 coordinates")
        clean: dict[str, float] = {}
        for k, v in value.items():
            if not isinstance(k, str) or k not in _ALLOWED_BBOX_KEYS:
                raise ValueError(f"Unsupported corrected_bbox key: {k!r}")
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise ValueError(f"corrected_bbox[{k!r}] must be a finite number")
            clean[k] = float(v)
        return clean


@router.post("/{alert_id}/feedback")
async def submit_alert_feedback(
    alert_id: int,
    body: AlertFeedbackRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Record operator verification or false-positive feedback for active learning."""
    require_write_access(user)
    alert = await get_tenant_entity(session, Alert, alert_id, user.tenant_id)
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")

    new_status = "false_positive" if body.is_false_positive else "reviewed"
    if (
        alert.status == "escalated"
        and new_status != "escalated"
        and user.role != "owner"
        and not user.is_platform_admin
    ):
        raise HTTPException(
            status_code=403,
            detail="Only tenant owners may downgrade an escalated alert",
        )
    alert.status = new_status
    alert.reviewed_by = user.id

    clip_result = await session.execute(
        select(AlertClip).where(AlertClip.alert_id == alert_id)
    )
    clip = clip_result.scalar_one_or_none()

    from sentinel.services.active_learning import ActiveLearningManager, FeedbackSubmission

    manager = ActiveLearningManager()
    submission = FeedbackSubmission(
        alert_id=alert_id,
        camera_id=alert.camera_id,
        is_false_positive=body.is_false_positive,
        reason=body.reason,
        notes=body.notes,
        corrected_class=body.corrected_class,
        corrected_bbox=body.corrected_bbox,
        submitted_by=user.id,
    )
    await asyncio.to_thread(
        manager.record_feedback,
        submission=submission,
        thumbnail_path=clip.thumbnail_path if clip else None,
        original_bbox=alert.bbox,
        original_class=(alert.metadata_ or {}).get("class_name") or alert.alert_type,
        confidence=alert.confidence,
        tenant_id=user.tenant_id,
    )

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="alert.active_learning_feedback",
        resource_type="alert",
        resource_id=str(alert_id),
        details={"status": new_status, "reason": body.reason},
    )
    await session.commit()
    return {"id": alert_id, "status": new_status, "reason": body.reason, "recorded": True}
