"""Sensor registration, calibration, health, and multi-modal fusion API endpoints (F4.09, F4.10, Rank 31)."""

from __future__ import annotations

import asyncio
import math
import threading
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
import numpy as np
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.camera import Camera
from sentinel.models.floor_plan import FloorPlan
from sentinel.models.sensor import RadarSensor, ThermalConfig
from sentinel.models.user import User
from sentinel.models.zone import Zone
from sentinel.sensors.fusion import MultiModalFusionEngine, SensorObservation
from sentinel.sensors.radar_mmwave import RadarSensorAdapter, RadarTarget, validate_radar_endpoint
from sentinel.sensors.thermal_lwir import RadiometricConfig, ThermalHotspotDetector

router = APIRouter(prefix="/api/sensors", tags=["sensors"])

_adapter_lock = threading.Lock()
_radar_adapters: dict[tuple[int, int], RadarSensorAdapter] = {}
_radar_camera_map: dict[tuple[int, int], int] = {}
_thermal_detectors: dict[tuple[int, int], ThermalHotspotDetector] = {}
_fusion_engine = MultiModalFusionEngine()


def get_fusion_engine() -> MultiModalFusionEngine:
    """Return the process-wide tenant-partitioned multi-modal fusion engine."""
    return _fusion_engine


def _get_radar_adapter(tenant_id: int, sensor_id: int) -> RadarSensorAdapter:
    key = (int(tenant_id), int(sensor_id))
    with _adapter_lock:
        adapter = _radar_adapters.get(key)
        if adapter is None:
            adapter = RadarSensorAdapter()
            _radar_adapters[key] = adapter
        return adapter


def _get_thermal_detector(tenant_id: int, camera_id: int) -> ThermalHotspotDetector:
    key = (int(tenant_id), int(camera_id))
    with _adapter_lock:
        detector = _thermal_detectors.get(key)
        if detector is None:
            detector = ThermalHotspotDetector(hold_s=0.0)
            _thermal_detectors[key] = detector
        return detector


def reset_sensor_runtime_state() -> None:
    """Clear all tenant-scoped in-memory sensor adapters and fusion engine state."""
    with _adapter_lock:
        _radar_adapters.clear()
        _radar_camera_map.clear()
        _thermal_detectors.clear()
    _fusion_engine.reset()


def _validate_homography_matrix(value: Any) -> list[list[float]]:
    """Validate that a homography matrix is 3x3, finite, and invertible."""
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("homography_to_optical must be a 3x3 matrix")
    rows: list[list[float]] = []
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise ValueError("homography_to_optical must be a 3x3 matrix")
        clean_row: list[float] = []
        for elem in row:
            if isinstance(elem, bool) or not isinstance(elem, (int, float)):
                raise ValueError("homography_to_optical entries must be numeric")
            fval = float(elem)
            if not math.isfinite(fval):
                raise ValueError("homography_to_optical entries must be finite")
            clean_row.append(fval)
        rows.append(clean_row)
    mat = np.asarray(rows, dtype=np.float64)
    det = float(np.linalg.det(mat))
    if not math.isfinite(det) or abs(det) <= 1e-6:
        raise ValueError("homography_to_optical matrix must be invertible (abs(det) > 1e-6)")
    return rows


def _points_are_degenerate(pts: np.ndarray) -> bool:
    """Return True if 2D point set is collinear or has collinear 3-point subsets (for N==4)."""
    if pts.ndim != 2 or pts.shape[1] != 2 or pts.shape[0] < 4:
        return True
    if not np.all(np.isfinite(pts)):
        return True
    homog = np.column_stack([pts, np.ones(pts.shape[0], dtype=np.float64)])
    if int(np.linalg.matrix_rank(homog, tol=1e-7)) < 3:
        return True
    # For minimal 4-point correspondences, any 3 collinear points yield a degenerate homography.
    if pts.shape[0] == 4:
        for i in range(4):
            for j in range(i + 1, 4):
                for k in range(j + 1, 4):
                    v1 = pts[j] - pts[i]
                    v2 = pts[k] - pts[i]
                    area2 = abs(float(v1[0] * v2[1] - v1[1] * v2[0]))
                    if area2 <= 1e-8:
                        return True
    return False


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


_MAX_THERMAL_DIM = 256
_MAX_THERMAL_PIXELS = 65_536


async def _require_tenant_camera(
    session: AsyncSession, tenant_id: int, camera_id: int
) -> Camera:
    cam = (
        await session.execute(
            select(Camera).where(
                Camera.id == camera_id,
                Camera.tenant_id == tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if cam is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return cam


@router.post("/radar", status_code=status.HTTP_201_CREATED)
async def create_radar_sensor(
    body: RadarSensorCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    if body.camera_id is not None:
        await _require_tenant_camera(session, user.tenant_id, body.camera_id)
    if body.floor_plan_id is not None:
        fp = (
            await session.execute(
                select(FloorPlan.id).where(
                    FloorPlan.id == body.floor_plan_id,
                    FloorPlan.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if fp is None:
            raise HTTPException(status_code=404, detail="Floor plan not found")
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

    cam_id = int(body.camera_id) if body.camera_id is not None else 0
    with _adapter_lock:
        _radar_camera_map[(user.tenant_id, row.id)] = cam_id
    _fusion_engine.register_sensor(
        tenant_id=user.tenant_id,
        camera_id=cam_id,
        sensor_id=f"radar:{row.id}",
        modality="radar",
        calibrated=True,
    )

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
    adapter = _get_radar_adapter(user.tenant_id, sensor.id)
    res = adapter.ingest_points(
        sensor.id, targets, privacy_only=bool(sensor.privacy_only)
    )
    with _adapter_lock:
        cam_id = _radar_camera_map.get((user.tenant_id, sensor.id), 0)
    radar_conf = 0.95 if res.fall_confirmed else (0.55 if res.target_count > 0 else 0.0)
    _fusion_engine.ingest(
        SensorObservation(
            tenant_id=user.tenant_id,
            camera_id=cam_id,
            sensor_id=f"radar:{sensor.id}",
            modality="radar",
            monotonic_ts=_fusion_engine.now(),
            confidence=radar_conf,
            event_type="radar_fall" if res.fall_confirmed else "radar_presence",
            payload={
                "target_count": res.target_count,
                "min_range_m": res.min_range_m,
                "fall_confirmed": res.fall_confirmed,
            },
        )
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
    homography_to_optical: list[list[float]] | None = None

    @field_validator("homography_to_optical")
    @classmethod
    def _check_homography(cls, value: list[list[float]] | None) -> list[list[float]] | None:
        if value is None:
            return None
        return _validate_homography_matrix(value)


class ThermalCalibrationPointPair(BaseModel):
    thermal_xy: tuple[float, float]
    optical_xy: tuple[float, float]

    @field_validator("thermal_xy", "optical_xy")
    @classmethod
    def _check_finite_pair(cls, value: tuple[float, float]) -> tuple[float, float]:
        x, y = float(value[0]), float(value[1])
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("Calibration coordinates must be finite")
        return (x, y)


class ThermalCalibrationRequest(BaseModel):
    point_pairs: list[ThermalCalibrationPointPair] = Field(..., min_length=4, max_length=64)


class ThermalEvaluateRequest(BaseModel):
    peak_raw_count: int | None = Field(default=None, ge=0, le=65535)
    raw_frame: list[list[int]] | None = None

    @model_validator(mode="after")
    def _check_input_source(self) -> ThermalEvaluateRequest:
        if self.peak_raw_count is None and self.raw_frame is None:
            raise ValueError("Provide either raw_frame (2D radiometric array) or peak_raw_count")
        if self.raw_frame is not None:
            if len(self.raw_frame) < 2 or len(self.raw_frame) > _MAX_THERMAL_DIM:
                raise ValueError(
                    f"raw_frame height must be between 2 and {_MAX_THERMAL_DIM}"
                )
            row_len = len(self.raw_frame[0])
            if row_len < 2 or row_len > _MAX_THERMAL_DIM:
                raise ValueError(
                    f"raw_frame width must be between 2 and {_MAX_THERMAL_DIM}"
                )
            if len(self.raw_frame) * row_len > _MAX_THERMAL_PIXELS:
                raise ValueError(
                    f"raw_frame must not exceed {_MAX_THERMAL_PIXELS} pixels"
                )
            for row in self.raw_frame:
                if len(row) != row_len:
                    raise ValueError("raw_frame rows must all have equal length")
                for pixel in row:
                    if isinstance(pixel, bool) or not isinstance(pixel, int) or not (0 <= pixel <= 65535):
                        raise ValueError("raw_frame values must be integers in [0, 65535]")
        return self


@router.post("/thermal", status_code=status.HTTP_201_CREATED)
async def upsert_thermal_config(
    body: ThermalConfigCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    await _require_tenant_camera(session, user.tenant_id, body.camera_id)
    if body.coupled_ptz_camera_id is not None:
        await _require_tenant_camera(session, user.tenant_id, body.coupled_ptz_camera_id)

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
            homography_to_optical_json=body.homography_to_optical,
        )
        session.add(cfg)
    else:
        cfg.radiometric_format = body.radiometric_format
        cfg.gain_k_per_count = body.gain_k_per_count
        cfg.offset_k = body.offset_k
        cfg.emissivity = body.emissivity
        cfg.alarm_temp_c = body.alarm_temp_c
        cfg.coupled_ptz_camera_id = body.coupled_ptz_camera_id
        if body.homography_to_optical is not None:
            cfg.homography_to_optical_json = body.homography_to_optical
    await session.commit()
    await session.refresh(cfg)

    is_calibrated = cfg.homography_to_optical_json is not None
    _fusion_engine.register_sensor(
        tenant_id=user.tenant_id,
        camera_id=cfg.camera_id,
        sensor_id=f"thermal:{cfg.camera_id}",
        modality="thermal",
        calibrated=is_calibrated,
        last_seen_ts=_fusion_engine.now() if is_calibrated else None,
    )

    return {
        "id": cfg.id,
        "camera_id": cfg.camera_id,
        "alarm_temp_c": cfg.alarm_temp_c,
        "calibrated": is_calibrated,
        "homography_to_optical": cfg.homography_to_optical_json,
    }


@router.post("/thermal/{camera_id}/calibrate")
async def calibrate_thermal_camera(
    camera_id: int,
    body: ThermalCalibrationRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    await _require_tenant_camera(session, user.tenant_id, camera_id)

    try:
        import cv2
    except (ModuleNotFoundError, ImportError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OpenCV (cv2) is not available for thermal calibration",
        ) from exc

    src_pts = np.asarray([p.thermal_xy for p in body.point_pairs], dtype=np.float64)
    dst_pts = np.asarray([p.optical_xy for p in body.point_pairs], dtype=np.float64)
    if _points_are_degenerate(src_pts) or _points_are_degenerate(dst_pts):
        raise HTTPException(
            status_code=422,
            detail="Calibration point pairs are collinear or degenerate",
        )

    def _solve_homography() -> tuple[Any, float]:
        h_mat, _mask = cv2.findHomography(src_pts, dst_pts, method=0)
        if h_mat is None or h_mat.shape != (3, 3) or not np.all(np.isfinite(h_mat)):
            raise ValueError("Failed to solve valid 3x3 homography from calibration point pairs")
        det = float(np.linalg.det(h_mat))
        cond = float(np.linalg.cond(h_mat))
        if not math.isfinite(det) or abs(det) <= 1e-6 or not math.isfinite(cond) or cond > 1e8:
            raise ValueError("Solved homography matrix is singular or ill-conditioned")
        src_h = np.column_stack([src_pts, np.ones(src_pts.shape[0], dtype=np.float64)])
        proj_h = (h_mat @ src_h.T).T
        if np.any(np.abs(proj_h[:, 2]) <= 1e-9):
            raise ValueError("Homography produces projective singularity on calibration points")
        proj_xy = proj_h[:, :2] / proj_h[:, 2:3]
        rmse_val = float(np.sqrt(np.mean(np.sum((proj_xy - dst_pts) ** 2, axis=1))))
        return h_mat, rmse_val

    try:
        h_mat, rmse = await asyncio.to_thread(_solve_homography)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    homography_list = [[float(v) for v in row] for row in h_mat.tolist()]

    cfg = (
        await session.execute(
            select(ThermalConfig).where(
                ThermalConfig.tenant_id == user.tenant_id,
                ThermalConfig.camera_id == camera_id,
            )
        )
    ).scalar_one_or_none()
    if cfg is None:
        cfg = ThermalConfig(
            tenant_id=user.tenant_id,
            camera_id=camera_id,
            homography_to_optical_json=homography_list,
        )
        session.add(cfg)
    else:
        cfg.homography_to_optical_json = homography_list
    await session.commit()
    await session.refresh(cfg)

    sensor_key = f"thermal:{camera_id}"
    _fusion_engine.set_calibrated(
        tenant_id=user.tenant_id,
        sensor_id=sensor_key,
        calibrated=True,
        rmse=rmse,
        camera_id=camera_id,
        modality="thermal",
    )
    _fusion_engine.record_heartbeat(
        tenant_id=user.tenant_id,
        sensor_id=sensor_key,
        camera_id=camera_id,
        modality="thermal",
    )

    return {
        "camera_id": camera_id,
        "calibrated": True,
        "reprojection_rmse": round(rmse, 6),
        "point_count": len(body.point_pairs),
        "homography_to_optical": homography_list,
    }


@router.post("/thermal/{camera_id}/evaluate")
async def evaluate_thermal_hotspot(
    camera_id: int,
    body: ThermalEvaluateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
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
    if body.raw_frame is not None:
        frame = np.asarray(body.raw_frame, dtype=np.uint16)
        synthetic_probe = False
    else:
        frame = np.full((8, 8), 7329, dtype=np.uint16)
        frame[4, 4] = int(body.peak_raw_count or 0)
        synthetic_probe = True

    detector = _get_thermal_detector(user.tenant_id, camera_id)
    res = detector.evaluate(camera_id, frame, cfg)

    sensor_key = f"thermal:{camera_id}"
    _fusion_engine.ensure_sensor_registered(
        tenant_id=user.tenant_id,
        camera_id=camera_id,
        sensor_id=sensor_key,
        modality="thermal",
        calibrated=cfg_row.homography_to_optical_json is not None,
    )
    thermal_conf = (
        min(1.0, max(0.0, (res.peak_temp_c - cfg.alarm_temp_c) / 40.0 + 0.6))
        if res.peak_temp_c >= cfg.alarm_temp_c
        else 0.0
    )
    _fusion_engine.ingest(
        SensorObservation(
            tenant_id=user.tenant_id,
            camera_id=camera_id,
            sensor_id=sensor_key,
            modality="thermal",
            monotonic_ts=_fusion_engine.now(),
            confidence=thermal_conf,
            event_type="thermal_hotspot",
            payload={
                "peak_temp_c": res.peak_temp_c,
                "mean_temp_c": res.mean_temp_c,
                "synthetic_probe": synthetic_probe,
            },
        )
    )

    return {
        "camera_id": res.camera_id,
        "peak_temp_c": res.peak_temp_c,
        "mean_temp_c": res.mean_temp_c,
        "peak_xy_norm": list(res.peak_xy_norm),
        "hotspot_confirmed": res.hotspot_confirmed,
        "emit_alert": res.emit_alert,
        "synthetic_probe": synthetic_probe,
    }


@router.get("/health")
async def get_sensors_health(
    camera_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return tenant-scoped per-sensor freshness and calibration health."""
    radar_rows = (
        await session.execute(select(RadarSensor).where(RadarSensor.tenant_id == user.tenant_id))
    ).scalars().all()
    for r in radar_rows:
        with _adapter_lock:
            cam_id = _radar_camera_map.get((user.tenant_id, r.id), 0)
        _fusion_engine.ensure_sensor_registered(
            tenant_id=user.tenant_id,
            camera_id=cam_id,
            sensor_id=f"radar:{r.id}",
            modality="radar",
            calibrated=True,
        )

    thermal_rows = (
        await session.execute(select(ThermalConfig).where(ThermalConfig.tenant_id == user.tenant_id))
    ).scalars().all()
    for t in thermal_rows:
        _fusion_engine.ensure_sensor_registered(
            tenant_id=user.tenant_id,
            camera_id=t.camera_id,
            sensor_id=f"thermal:{t.camera_id}",
            modality="thermal",
            calibrated=t.homography_to_optical_json is not None,
        )

    records = _fusion_engine.get_sensor_health(user.tenant_id, camera_id=camera_id)
    return {
        "tenant_id": user.tenant_id,
        "sensors": [
            {
                "tenant_id": rec.tenant_id,
                "camera_id": rec.camera_id,
                "sensor_id": rec.sensor_id,
                "modality": rec.modality,
                "state": rec.state,
                "last_seen_ts": rec.last_seen_ts,
                "calibrated": rec.calibrated,
                "calibration_rmse": rec.calibration_rmse,
                "reason": rec.reason,
            }
            for rec in records
        ],
    }


class SensorObservationIn(BaseModel):
    sensor_id: str = Field(..., min_length=1, max_length=128)
    modality: Literal["optical", "radar", "thermal", "acoustic"]
    monotonic_ts: float
    confidence: float = Field(..., ge=0.0, le=1.0)
    event_type: str = Field("anomaly", min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("monotonic_ts")
    @classmethod
    def _check_ts_finite(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("monotonic_ts must be finite")
        return float(value)


class SensorFuseRequest(BaseModel):
    camera_id: int
    observations: list[SensorObservationIn] = Field(default_factory=list, max_length=64)
    reference_ts: float | None = None
    radar_only_privacy: bool | None = None
    event_type: str | None = None


@router.post("/fuse")
async def fuse_sensor_observations(
    body: SensorFuseRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Ingest and correlate multi-modal observations for a tenant camera."""
    require_write_access(user)
    await _require_tenant_camera(session, user.tenant_id, body.camera_id)

    privacy_active = body.radar_only_privacy
    if privacy_active is None:
        priv_zone = (
            await session.execute(
                select(Zone.id).where(
                    Zone.camera_id == body.camera_id,
                    Zone.zone_type == "radar_only_privacy",
                    Zone.is_enabled.is_(True),
                )
            )
        ).first()
        privacy_active = priv_zone is not None

    obs_list = [
        SensorObservation(
            tenant_id=user.tenant_id,
            camera_id=body.camera_id,
            sensor_id=o.sensor_id,
            modality=o.modality,
            monotonic_ts=o.monotonic_ts,
            confidence=o.confidence,
            event_type=o.event_type,
            payload=o.payload,
        )
        for o in body.observations
    ]

    fused = _fusion_engine.fuse(
        tenant_id=user.tenant_id,
        camera_id=body.camera_id,
        observations=obs_list if body.observations else None,
        reference_ts=body.reference_ts,
        radar_only_privacy=privacy_active,
        event_type=body.event_type,
    )
    return {
        "tenant_id": fused.tenant_id,
        "camera_id": fused.camera_id,
        "fused_confidence": fused.fused_confidence,
        "active_modalities": list(fused.active_modalities),
        "degraded_modalities": list(fused.degraded_modalities),
        "rejected_stale_modalities": list(fused.rejected_stale_modalities),
        "radar_only_privacy": fused.radar_only_privacy,
        "triggered": fused.triggered,
        "event_type": fused.event_type,
        "details": fused.details,
    }
