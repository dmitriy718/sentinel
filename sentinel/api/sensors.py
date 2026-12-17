"""Sensor registration and multi-modal ingest API endpoints (F4.09, F4.10)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.camera import Camera
from sentinel.models.sensor import RadarSensor, ThermalConfig
from sentinel.models.user import User
from sentinel.sensors.radar_mmwave import RadarSensorAdapter, RadarTarget, validate_radar_endpoint
from sentinel.sensors.thermal_lwir import RadiometricConfig, ThermalHotspotDetector

router = APIRouter(prefix="/api/sensors", tags=["sensors"])

_global_radar_adapter = RadarSensorAdapter()
_global_thermal_detector = ThermalHotspotDetector(hold_s=0.0)


class RadarSensorCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    endpoint: str = Field(..., min_length=5, max_length=512)
    protocol: str = Field("ti_tlv_tcp", max_length=24)
    camera_id: int | None = None
    floor_plan_id: int | None = None
    privacy_only: bool = True

    @field_validator("endpoint")
    @classmethod
    def _check_endpoint(cls, value: str) -> str:
        return validate_radar_endpoint(value)


class RadarPointIn(BaseModel):
    target_id: int
    range_m: float = Field(..., ge=0.0, le=100.0)
    azimuth_deg: float = Field(0.0, ge=-90.0, le=90.0)
    velocity_mps: float = 0.0
    snr_db: float = 0.0
    z_height_m: float = 1.5
    elevation_deg: float = 0.0


class RadarIngestRequest(BaseModel):
    targets: list[RadarPointIn] = Field(default_factory=list, max_length=128)


@router.post("/radar", status_code=status.HTTP_201_CREATED)
async def create_radar_sensor(
    body: RadarSensorCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    row = RadarSensor(
        tenant_id=user.tenant_id,
        floor_plan_id=body.floor_plan_id,
        name=body.name,
        endpoint_uri=body.endpoint,
        protocol=body.protocol,
        privacy_only=body.privacy_only,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "name": row.name,
        "endpoint": row.endpoint_uri,
        "protocol": row.protocol,
        "privacy_only": row.privacy_only,
        "is_enabled": row.is_enabled,
    }


@router.get("/radar")
async def list_radar_sensors(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(select(RadarSensor).where(RadarSensor.tenant_id == user.tenant_id))
    ).scalars().all()
    return {
        "sensors": [
            {
                "id": r.id,
                "name": r.name,
                "endpoint": r.endpoint_uri,
                "protocol": r.protocol,
                "privacy_only": r.privacy_only,
                "is_enabled": r.is_enabled,
            }
            for r in rows
        ]
    }


@router.post("/radar/{sensor_id}/ingest")
async def ingest_radar_points(
    sensor_id: int,
    body: RadarIngestRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    sensor = (
        await session.execute(
            select(RadarSensor).where(
                RadarSensor.id == sensor_id,
                RadarSensor.tenant_id == user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if sensor is None:
        raise HTTPException(status_code=404, detail="Radar sensor not found")
    targets = [
        RadarTarget(
            target_id=t.target_id,
            range_m=t.range_m,
            azimuth_deg=t.azimuth_deg,
            velocity_mps=t.velocity_mps,
            snr_db=t.snr_db,
            z_height_m=t.z_height_m,
            elevation_deg=t.elevation_deg,
        )
        for t in body.targets
    ]
    res = _global_radar_adapter.ingest_points(
        sensor.id, targets, privacy_only=bool(sensor.privacy_only)
    )
    return {
        "sensor_id": res.sensor_id,
        "target_count": res.target_count,
        "fall_confirmed": res.fall_confirmed,
        "emit_alert": res.emit_alert,
        "optical_capture_allowed": res.optical_capture_allowed,
        "min_range_m": res.min_range_m,
    }


class ThermalConfigCreate(BaseModel):
    camera_id: int
    radiometric_format: str = Field("flir_u16", max_length=32)
    gain_k_per_count: float = Field(0.04, gt=0.0)
    offset_k: float = 0.0
    emissivity: float = Field(0.95, ge=0.05, le=1.0)
    alarm_temp_c: float = Field(65.0, ge=-20.0, le=500.0)
    coupled_ptz_camera_id: int | None = None


class ThermalEvaluateRequest(BaseModel):
    peak_raw_count: int = Field(..., ge=0, le=65535)


@router.post("/thermal", status_code=status.HTTP_201_CREATED)
async def upsert_thermal_config(
    body: ThermalConfigCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    cam = (
        await session.execute(
            select(Camera).where(
                Camera.id == body.camera_id,
                Camera.tenant_id == user.tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if cam is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    cfg = (
        await session.execute(
            select(ThermalConfig).where(
                ThermalConfig.tenant_id == user.tenant_id,
                ThermalConfig.camera_id == body.camera_id,
            )
        )
    ).scalar_one_or_none()
    if cfg is None:
        cfg = ThermalConfig(
            tenant_id=user.tenant_id,
            camera_id=body.camera_id,
            radiometric_format=body.radiometric_format,
            gain_k_per_count=body.gain_k_per_count,
            offset_k=body.offset_k,
            emissivity=body.emissivity,
            alarm_temp_c=body.alarm_temp_c,
            coupled_ptz_camera_id=body.coupled_ptz_camera_id,
        )
        session.add(cfg)
    else:
        cfg.radiometric_format = body.radiometric_format
        cfg.gain_k_per_count = body.gain_k_per_count
        cfg.offset_k = body.offset_k
        cfg.emissivity = body.emissivity
        cfg.alarm_temp_c = body.alarm_temp_c
        cfg.coupled_ptz_camera_id = body.coupled_ptz_camera_id
    await session.commit()
    await session.refresh(cfg)
    return {"id": cfg.id, "camera_id": cfg.camera_id, "alarm_temp_c": cfg.alarm_temp_c}


@router.post("/thermal/{camera_id}/evaluate")
async def evaluate_thermal_hotspot(
    camera_id: int,
    body: ThermalEvaluateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    import numpy as np

    require_write_access(user)
    cfg_row = (
        await session.execute(
            select(ThermalConfig).where(
                ThermalConfig.tenant_id == user.tenant_id,
                ThermalConfig.camera_id == camera_id,
            )
        )
    ).scalar_one_or_none()
    if cfg_row is None:
        raise HTTPException(status_code=404, detail="Thermal configuration not found")

    cfg = RadiometricConfig(
        gain_k_per_count=cfg_row.gain_k_per_count,
        offset_k=cfg_row.offset_k,
        emissivity=cfg_row.emissivity,
        alarm_temp_c=cfg_row.alarm_temp_c,
        homography_to_optical=cfg_row.homography_to_optical_json,
    )
    frame = np.full((8, 8), 7329, dtype=np.uint16)
    frame[4, 4] = int(body.peak_raw_count)
    res = _global_thermal_detector.evaluate(camera_id, frame, cfg)
    return {
        "camera_id": res.camera_id,
        "peak_temp_c": res.peak_temp_c,
        "mean_temp_c": res.mean_temp_c,
        "hotspot_confirmed": res.hotspot_confirmed,
        "emit_alert": res.emit_alert,
    }
