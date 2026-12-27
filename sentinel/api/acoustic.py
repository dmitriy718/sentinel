"""Multi-Modal Acoustic Anomaly Detection API Router."""

from __future__ import annotations

import asyncio
import base64
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_strict_owner,
    require_write_access,
)
from sentinel.footage.coverage import gate_coverage_change
from sentinel.footage.policy import require_footage_owner
from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.alert import Alert
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.sensors.acoustic_doa import AcousticArrayStage
from sentinel.sensors.fusion import SensorObservation
from sentinel.services.acoustic_detector import global_acoustic_detector
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/acoustic", tags=["acoustic"])

_acoustic_stages_lock = threading.Lock()
_acoustic_stages: dict[tuple[int, int], AcousticArrayStage] = {}


def _get_acoustic_stage(
    tenant_id: int, camera_id: int, mic_spacing_m: float
) -> AcousticArrayStage:
    """Return a persistent tenant- and camera-scoped AcousticArrayStage."""
    key = (int(tenant_id), int(camera_id))
    with _acoustic_stages_lock:
        stage = _acoustic_stages.get(key)
        if stage is None:
            stage = AcousticArrayStage(mic_spacing_m=mic_spacing_m)
            _acoustic_stages[key] = stage
        else:
            stage.mic_spacing_m = float(mic_spacing_m)
        return stage


def reset_acoustic_stages() -> None:
    """Clear cached tenant-scoped AcousticArrayStage instances."""
    with _acoustic_stages_lock:
        _acoustic_stages.clear()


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
    audio_pcm_base64: str = Field(..., min_length=4, max_length=24_000_000)
    sample_rate: int = Field(16000, ge=8000, le=48000)
    correlated_alert_id: int | None = None


async def _require_tenant_camera(
    db: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    cam_res = await db.execute(
        select(Camera).where(
            Camera.tenant_id == tenant_id,
            Camera.id == camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    cam = cam_res.scalar_one_or_none()
    if cam is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found"
        )
    return cam


def _decode_and_analyze_pcm(
    audio_pcm_base64: str,
    sample_rate: int,
    detect_gunshot: bool,
    detect_glass_break: bool,
    detect_alarm: bool,
    detect_screaming: bool,
    min_confidence: float,
) -> list[dict[str, Any]]:
    raw_pcm = base64.b64decode(audio_pcm_base64, validate=True)
    return global_acoustic_detector.analyze_pcm_buffer(
        raw_bytes=raw_pcm,
        sample_rate=sample_rate,
        detect_gunshot=detect_gunshot,
        detect_glass_break=detect_glass_break,
        detect_alarm=detect_alarm,
        detect_screaming=detect_screaming,
        min_confidence=min_confidence,
    )


@router.get("/config/{camera_id}", summary="Get camera acoustic detection configuration")
async def get_acoustic_config(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve acoustic detection sensitivity and active classes for a camera."""
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)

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


@router.put(
    "/config/{camera_id}",
    summary="Update camera acoustic detection configuration",
    response_model=None,
)
async def update_acoustic_config(
    camera_id: int,
    payload: UpdateAcousticConfigRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any] | Response:
    """Update camera audio anomaly sensitivity and classification targets."""
    require_write_access(current_user)
    require_owner(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)

    cfg_res = await db.execute(
        select(AcousticConfig).where(
            AcousticConfig.tenant_id == current_user.tenant_id,
            AcousticConfig.camera_id == camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    weakening = cfg is not None and (
        (cfg.is_enabled and not payload.is_enabled)
        or (payload.min_confidence_threshold > cfg.min_confidence_threshold)
    )
    if weakening:
        require_footage_owner(current_user)
        require_strict_owner(current_user)
        gated = await gate_coverage_change(
            db,
            current_user,
            "acoustic.update_config",
            target={"camera_id": camera_id},
            body=payload,
            summary=f"Weaken or disable acoustic detection on camera {camera_id}",
        )
        if gated is not None:
            return gated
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

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="acoustic.update_config",
        resource_type="camera",
        resource_id=str(camera_id),
        details=payload.model_dump(),
    )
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
    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

    if payload.correlated_alert_id is not None:
        alert_res = await db.execute(
            select(Alert).where(
                Alert.id == payload.correlated_alert_id,
                Alert.tenant_id == current_user.tenant_id,
            )
        )
        if alert_res.scalar_one_or_none() is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Alert not found"
            )

    cfg_res = await db.execute(
        select(AcousticConfig).where(
            AcousticConfig.tenant_id == current_user.tenant_id,
            AcousticConfig.camera_id == payload.camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()

    try:
        detections = await asyncio.to_thread(
            _decode_and_analyze_pcm,
            payload.audio_pcm_base64,
            payload.sample_rate,
            cfg.detect_gunshot if cfg else True,
            cfg.detect_glass_break if cfg else True,
            cfg.detect_alarm if cfg else True,
            cfg.detect_screaming if cfg else True,
            cfg.min_confidence_threshold if cfg else 0.70,
        )
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 audio payload",
        )

    created_events: list[dict[str, Any]] = []
    new_rows: list[AcousticEventLog] = []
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
        new_rows.append(event)

    if new_rows:
        await log_audit(
            db,
            current_user.tenant_id,
            current_user.id,
            action="acoustic.analyze",
            resource_type="camera",
            resource_id=str(payload.camera_id),
            details={"anomalies_detected_count": len(new_rows)},
        )
        await db.commit()
        for event in new_rows:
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


class AcousticDOARequest(BaseModel):
    camera_id: int
    stereo_pcm_base64: str = Field(..., min_length=8, max_length=1_048_576)
    sample_rate: int = Field(16000, ge=8000, le=48000)
    mic_spacing_m: float = Field(0.12, gt=0.01, le=2.0)


def _decode_and_analyze_doa(
    stereo_pcm_base64: str,
    stage: AcousticArrayStage,
    camera_id: int,
    sample_rate: int,
) -> Any:
    import numpy as np

    raw = base64.b64decode(stereo_pcm_base64, validate=True)
    if len(raw) % 2 != 0:
        raise ValueError("Stereo 16-bit PCM byte length must be even")
    pcm = np.frombuffer(raw, dtype="<i2")
    n_samples = int(pcm.size)
    if n_samples < 16 or n_samples % 2 != 0:
        raise ValueError("Stereo 16-bit PCM requires even sample count")
    stereo = (pcm.reshape(2, n_samples // 2).astype(np.float32)) * (1.0 / 32767.0)
    return stage.analyze_multichannel(camera_id, stereo, sample_rate=sample_rate)


@router.post("/doa", summary="Estimate acoustic source azimuth via GCC-PHAT (F4.12)")
async def estimate_acoustic_doa(
    payload: AcousticDOARequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    from sentinel.api.sensors import get_fusion_engine

    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)
    stage = _get_acoustic_stage(
        current_user.tenant_id, payload.camera_id, payload.mic_spacing_m
    )
    try:
        res = await asyncio.to_thread(
            _decode_and_analyze_doa,
            payload.stereo_pcm_base64,
            stage,
            payload.camera_id,
            payload.sample_rate,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc) or "Invalid base64 stereo PCM payload") from exc
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Invalid base64 stereo PCM payload") from exc

    fusion_engine = get_fusion_engine()
    acoustic_conf = (
        min(1.0, max(0.5, res.coherence + 0.3))
        if res.rms_db >= stage.rms_trigger_db
        else 0.0
    )
    fusion_engine.ingest(
        SensorObservation(
            tenant_id=current_user.tenant_id,
            camera_id=payload.camera_id,
            sensor_id=f"acoustic:{payload.camera_id}",
            modality="acoustic",
            monotonic_ts=fusion_engine.now(),
            confidence=acoustic_conf,
            event_type="acoustic_doa",
            payload={
                "azimuth_deg": res.azimuth_deg,
                "tau_s": res.tau_s,
                "coherence": res.coherence,
                "rms_db": res.rms_db,
            },
        )
    )
    return {
        "camera_id": res.camera_id,
        "azimuth_deg": res.azimuth_deg,
        "tau_s": res.tau_s,
        "coherence": res.coherence,
        "rms_db": res.rms_db,
        "emit_alert": res.emit_alert,
    }
