"""Multi-Modal Acoustic Anomaly Detection API Router."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services.acoustic_detector import global_acoustic_detector

router = APIRouter(prefix="/api/acoustic", tags=["acoustic"])


class UpdateAcousticConfigRequest(BaseModel):
    is_enabled: bool = True
    sensitivity_level: str = Field("medium", pattern=r"^(low|medium|high)$")
    detect_gunshot: bool = True
    detect_glass_break: bool = True
    detect_alarm: bool = True
    detect_screaming: bool = True
    min_confidence_threshold: float = Field(0.75, ge=0.5, le=0.99)


class AnalyzeAudioPayload(BaseModel):
    camera_id: int
    audio_pcm_base64: str
    sample_rate: int = Field(16000, ge=8000, le=48000)
    correlated_alert_id: int | None = None


@router.get("/config/{camera_id}", summary="Get camera acoustic detection configuration")
async def get_acoustic_config(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve acoustic detection sensitivity and active classes for a camera."""
    cam_res = await db.execute(
        select(Camera).where(Camera.tenant_id == current_user.tenant_id, Camera.id == camera_id)
    )
    if not cam_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    cfg_res = await db.execute(
        select(AcousticConfig).where(
            AcousticConfig.tenant_id == current_user.tenant_id,
            AcousticConfig.camera_id == camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if not cfg:
        cfg = AcousticConfig(tenant_id=current_user.tenant_id, camera_id=camera_id)
        db.add(cfg)
        await db.commit()
        await db.refresh(cfg)

    return cfg.to_dict()


@router.put("/config/{camera_id}", summary="Update camera acoustic detection configuration")
async def update_acoustic_config(
    camera_id: int,
    payload: UpdateAcousticConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update camera audio anomaly sensitivity and classification targets."""
    require_owner(current_user)

    cam_res = await db.execute(
        select(Camera).where(Camera.tenant_id == current_user.tenant_id, Camera.id == camera_id)
    )
    if not cam_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    cfg_res = await db.execute(
        select(AcousticConfig).where(
            AcousticConfig.tenant_id == current_user.tenant_id,
            AcousticConfig.camera_id == camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if not cfg:
        cfg = AcousticConfig(tenant_id=current_user.tenant_id, camera_id=camera_id)
        db.add(cfg)

    cfg.is_enabled = payload.is_enabled
    cfg.sensitivity_level = payload.sensitivity_level
    cfg.detect_gunshot = payload.detect_gunshot
    cfg.detect_glass_break = payload.detect_glass_break
    cfg.detect_alarm = payload.detect_alarm
    cfg.detect_screaming = payload.detect_screaming
    cfg.min_confidence_threshold = payload.min_confidence_threshold

    await db.commit()
    await db.refresh(cfg)
    return cfg.to_dict()


@router.post("/analyze", summary="Analyze PCM audio buffer for acoustic anomalies")
async def analyze_audio(
    payload: AnalyzeAudioPayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Analyze a base64 PCM audio chunk and record any detected anomalies."""
    try:
        raw_pcm = base64.b64decode(payload.audio_pcm_base64)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid base64 audio payload")

    cfg_res = await db.execute(
        select(AcousticConfig).where(
            AcousticConfig.tenant_id == current_user.tenant_id,
            AcousticConfig.camera_id == payload.camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()

    detections = global_acoustic_detector.analyze_pcm_buffer(
        raw_bytes=raw_pcm,
        sample_rate=payload.sample_rate,
        detect_gunshot=cfg.detect_gunshot if cfg else True,
        detect_glass_break=cfg.detect_glass_break if cfg else True,
        detect_alarm=cfg.detect_alarm if cfg else True,
        detect_screaming=cfg.detect_screaming if cfg else True,
        min_confidence=cfg.min_confidence_threshold if cfg else 0.70,
    )

    created_events: list[dict[str, Any]] = []
    for d in detections:
        event = AcousticEventLog(
            tenant_id=current_user.tenant_id,
            camera_id=payload.camera_id,
            anomaly_type=d["anomaly_type"],
            confidence=d["confidence"],
            decibel_level=d["decibel_level"],
            correlated_alert_id=payload.correlated_alert_id,
        )
        db.add(event)
        await db.commit()
        await db.refresh(event)
        created_events.append(event.to_dict())

    return {
        "camera_id": payload.camera_id,
        "anomalies_detected_count": len(detections),
        "detections": detections,
        "logged_events": created_events,
    }


@router.get("/events", summary="List detected acoustic events")
async def list_acoustic_events(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve logged acoustic anomalies and multi-modal vision correlation."""
    res = await db.execute(
        select(AcousticEventLog)
        .where(AcousticEventLog.tenant_id == current_user.tenant_id)
        .order_by(AcousticEventLog.id.desc())
        .limit(100)
    )
    events = [e.to_dict() for e in res.scalars().all()]
    return {
        "total_events": len(events),
        "events": events,
    }
