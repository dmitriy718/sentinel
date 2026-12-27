"""Low-Bandwidth Cellular Mode API Router."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.cellular import CellularModeConfig, DeferredClipRequest
from sentinel.models.user import User
from sentinel.services.cellular_mode import global_cellular_manager
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/cellular", tags=["cellular"])

_MAX_PENDING_CLIP_REQUESTS_PER_TENANT = 50


class UpdateCellularConfigRequest(BaseModel):
    is_enabled: bool
    monthly_quota_bytes: int = Field(5368709120, ge=104857600)  # Min 100MB
    quota_reset_day: int = Field(1, ge=1, le=31)
    sync_window_start_hour_utc: int = Field(2, ge=0, le=23)
    sync_window_end_hour_utc: int = Field(5, ge=0, le=23)
    allow_highres_on_demand: bool = True
    max_thumbnail_width: int = Field(160, ge=64, le=640)
    max_thumbnail_quality: int = Field(60, ge=10, le=95)
    high_priority_severities_only: bool = False


class RequestClipPayload(BaseModel):
    alert_id: int = Field(..., ge=1)
    camera_id: int = Field(..., ge=1)


@router.get("/config", summary="Get cellular mode config")
async def get_cellular_config(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve tenant cellular mode configuration and quota state."""
    res = await db.execute(
        select(CellularModeConfig).where(CellularModeConfig.tenant_id == current_user.tenant_id)
    )
    cfg = res.scalar_one_or_none()
    if not cfg:
        cfg = CellularModeConfig(tenant_id=current_user.tenant_id)
        db.add(cfg)
        await db.commit()
        await db.refresh(cfg)

    in_sync = global_cellular_manager.is_in_sync_window(cfg)
    quota_hit = global_cellular_manager.is_quota_exceeded(cfg)

    data = cfg.to_dict()
    data["is_in_sync_window_now"] = in_sync
    data["is_quota_exceeded"] = quota_hit
    return data


@router.put("/config", summary="Update cellular mode config")
async def update_cellular_config(
    payload: UpdateCellularConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update cellular transmission parameters and bandwidth quota."""
    require_write_access(current_user)
    require_owner(current_user)

    res = await db.execute(
        select(CellularModeConfig).where(CellularModeConfig.tenant_id == current_user.tenant_id)
    )
    cfg = res.scalar_one_or_none()
    if not cfg:
        cfg = CellularModeConfig(tenant_id=current_user.tenant_id)
        db.add(cfg)

    cfg.is_enabled = payload.is_enabled
    cfg.monthly_quota_bytes = payload.monthly_quota_bytes
    cfg.quota_reset_day = payload.quota_reset_day
    cfg.sync_window_start_hour_utc = payload.sync_window_start_hour_utc
    cfg.sync_window_end_hour_utc = payload.sync_window_end_hour_utc
    cfg.allow_highres_on_demand = payload.allow_highres_on_demand
    cfg.max_thumbnail_width = payload.max_thumbnail_width
    cfg.max_thumbnail_quality = payload.max_thumbnail_quality
    cfg.high_priority_severities_only = payload.high_priority_severities_only

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="cellular.update_config",
        resource_type="cellular_config",
        details=payload.model_dump(),
    )
    await db.commit()
    await db.refresh(cfg)
    return cfg.to_dict()


@router.get("/stats", summary="Get bandwidth usage & savings statistics")
async def get_cellular_stats(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Get cellular egress consumption metrics vs monthly budget."""
    res = await db.execute(
        select(CellularModeConfig).where(CellularModeConfig.tenant_id == current_user.tenant_id)
    )
    cfg = res.scalar_one_or_none()
    if not cfg:
        cfg = CellularModeConfig(tenant_id=current_user.tenant_id)
        db.add(cfg)
        await db.commit()
        await db.refresh(cfg)

    month_ago = datetime.now(timezone.utc) - timedelta(days=30)
    total_events = int(
        (
            await db.scalar(
                select(func.count(Alert.id)).where(
                    Alert.tenant_id == current_user.tenant_id,
                    Alert.created_at >= month_ago,
                )
            )
        )
        or 0
    )
    efficiency = global_cellular_manager.calculate_efficiency(
        monthly_bytes_used=cfg.bytes_used_current_month,
        total_events_processed=total_events,
    )

    return {
        "is_enabled": cfg.is_enabled,
        "monthly_quota_bytes": cfg.monthly_quota_bytes,
        "monthly_quota_formatted": f"{cfg.monthly_quota_bytes / (1024 * 1024 * 1024):.2f} GB",
        "quota_remaining_bytes": max(0, cfg.monthly_quota_bytes - cfg.bytes_used_current_month),
        "quota_percent_used": round(
            (cfg.bytes_used_current_month / float(cfg.monthly_quota_bytes) * 100.0)
            if cfg.monthly_quota_bytes > 0
            else 0.0,
            2,
        ),
        "efficiency": efficiency,
    }


@router.post("/request-clip", summary="Request on-demand high-res clip upload")
async def request_clip(
    payload: RequestClipPayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Submit an on-demand request to pull a full high-resolution video clip from the edge node."""
    require_write_access(current_user)

    cam_res = await db.execute(
        select(Camera).where(
            Camera.id == payload.camera_id,
            Camera.tenant_id == current_user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if cam_res.scalar_one_or_none() is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )

    alert_row = await db.get(Alert, payload.alert_id)
    if alert_row is not None:
        if alert_row.tenant_id != current_user.tenant_id or (
            alert_row.camera_id is not None
            and alert_row.camera_id != payload.camera_id
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found"
            )
    else:
        total_alerts = (await db.scalar(select(func.count(Alert.id)))) or 0
        if load_config().environment == "production" or total_alerts > 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found"
            )

    res = await db.execute(
        select(CellularModeConfig).where(CellularModeConfig.tenant_id == current_user.tenant_id)
    )
    cfg = res.scalar_one_or_none()
    if cfg and cfg.is_enabled and not cfg.allow_highres_on_demand:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="On-demand high-resolution clip uploads are disabled by policy in Cellular Mode",
        )

    pending_count = int(
        (
            await db.scalar(
                select(func.count(DeferredClipRequest.id)).where(
                    DeferredClipRequest.tenant_id == current_user.tenant_id,
                    DeferredClipRequest.status == "pending",
                )
            )
        )
        or 0
    )
    if pending_count >= _MAX_PENDING_CLIP_REQUESTS_PER_TENANT:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Maximum of {_MAX_PENDING_CLIP_REQUESTS_PER_TENANT} pending clip requests reached",
        )

    req = DeferredClipRequest(
        tenant_id=current_user.tenant_id,
        alert_id=payload.alert_id,
        camera_id=payload.camera_id,
        requested_by_user_id=current_user.id,
        status="pending",
        byte_size=10 * 1024 * 1024,  # Estimated 10MB clip
    )
    db.add(req)
    await db.flush()
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="cellular.request_clip",
        resource_type="deferred_clip_request",
        resource_id=str(req.id),
        details={"alert_id": payload.alert_id, "camera_id": payload.camera_id},
    )
    await db.commit()
    await db.refresh(req)

    return {
        "status": "queued",
        "request": req.to_dict(),
    }


@router.get("/deferred-requests", summary="List deferred high-res clip requests")
async def list_deferred_requests(
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List pending and completed high-resolution clip upload requests."""
    res = await db.execute(
        select(DeferredClipRequest)
        .where(DeferredClipRequest.tenant_id == current_user.tenant_id)
        .order_by(DeferredClipRequest.id.desc())
        .limit(limit)
        .offset(offset)
    )
    requests = [r.to_dict() for r in res.scalars().all()]
    return {
        "total_requests": len(requests),
        "requests": requests,
    }
