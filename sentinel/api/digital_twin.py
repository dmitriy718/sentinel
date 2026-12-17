"""3D Digital Twin & Floor Plan Calibration API Router."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_write_access,
)
from sentinel.models.camera import Camera
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.sensor import DigitalTwinAsset
from sentinel.models.user import User
from sentinel.services.digital_twin import HomographyCalibrator, global_digital_twin_service
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/digital-twin", tags=["digital-twin"])


class CreateFloorPlanRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    image_url: str = Field(..., min_length=1, max_length=512)
    width_meters: float = Field(50.0, gt=0.0)
    height_meters: float = Field(30.0, gt=0.0)

    @field_validator("image_url")
    @classmethod
    def validate_safe_image_url(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ord(c) < 32 for c in cleaned):
            raise ValueError("image_url must be a valid https:// URL or relative /... path")
        if cleaned.startswith("/"):
            if cleaned.startswith("//") or cleaned.startswith("/\\") or ".." in cleaned.split("/"):
                raise ValueError("Relative image_url must not use //, /\\, or .. traversal")
            return cleaned
        parsed = urlsplit(cleaned)
        if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("image_url must use https:// or a safe relative /... path")
        return cleaned


class PointCorrespondence(BaseModel):
    src: list[float] = Field(..., min_length=2, max_length=2, description="[u, v] camera coordinate")
    dst: list[float] = Field(..., min_length=2, max_length=2, description="[X, Y] floor plan coordinate (meters)")


class CalibrateCameraRequest(BaseModel):
    camera_id: int
    floor_plan_id: int
    points_mapping: list[PointCorrespondence] = Field(..., min_length=4, max_length=64)
    camera_position_xyz: list[float] | None = Field(None, min_length=3, max_length=3)


class ProjectPointsRequest(BaseModel):
    camera_id: int
    floor_plan_id: int
    points: list[list[float]] | None = Field(None, max_length=256)
    bboxes: list[list[float]] | None = Field(None, max_length=256)


@router.get("/floor-plans", summary="List all floor plans")
async def list_floor_plans(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List facility floor plans / blueprints for tenant."""
    res = await db.execute(
        select(FloorPlan).where(FloorPlan.tenant_id == current_user.tenant_id)
    )
    fps = res.scalars().all()
    return {
        "total_floor_plans": len(fps),
        "floor_plans": [fp.to_dict() for fp in fps],
    }


@router.post("/floor-plans", status_code=status.HTTP_201_CREATED, summary="Create a floor plan")
async def create_floor_plan(
    payload: CreateFloorPlanRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Create a new facility floor plan / blueprint."""
    require_write_access(current_user)
    require_owner(current_user)
    fp = FloorPlan(
        tenant_id=current_user.tenant_id,
        name=payload.name,
        image_url=payload.image_url,
        width_meters=payload.width_meters,
        height_meters=payload.height_meters,
    )
    db.add(fp)
    await db.flush()
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="digital_twin.create_floor_plan",
        resource_type="floor_plan",
        resource_id=str(fp.id),
        details={"name": payload.name},
    )
    await db.commit()
    await db.refresh(fp)
    return fp.to_dict()


@router.get("/floor-plans/{floor_plan_id}", summary="Get floor plan with calibrations")
async def get_floor_plan(
    floor_plan_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Get floor plan details and all calibrated cameras bound to it."""
    res = await db.execute(
        select(FloorPlan).where(
            FloorPlan.tenant_id == current_user.tenant_id, FloorPlan.id == floor_plan_id
        )
    )
    fp = res.scalar_one_or_none()
    if not fp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Floor plan not found")

    calibrations = await global_digital_twin_service.get_calibrations_for_floor_plan(
        db, current_user.tenant_id, floor_plan_id
    )

    return {
        "floor_plan": fp.to_dict(),
        "calibrations": [c.to_dict() for c in calibrations],
    }


@router.delete("/floor-plans/{floor_plan_id}", summary="Delete floor plan")
async def delete_floor_plan(
    floor_plan_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Delete a floor plan and its associated camera calibrations."""
    require_write_access(current_user)
    require_owner(current_user)
    res = await db.execute(
        select(FloorPlan).where(
            FloorPlan.tenant_id == current_user.tenant_id, FloorPlan.id == floor_plan_id
        )
    )
    fp = res.scalar_one_or_none()
    if not fp:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Floor plan not found")

    await db.execute(
        delete(CameraCalibration).where(
            CameraCalibration.tenant_id == current_user.tenant_id,
            CameraCalibration.floor_plan_id == floor_plan_id,
        )
    )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="digital_twin.delete_floor_plan",
        resource_type="floor_plan",
        resource_id=str(floor_plan_id),
        details={"name": fp.name},
    )
    await db.delete(fp)
    await db.commit()
    return {"message": f"Floor plan {floor_plan_id} deleted successfully"}


@router.post("/calibrate", summary="Calibrate camera homography mapping")
async def calibrate_camera(
    payload: CalibrateCameraRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Compute and store 3x3 homography matrix from camera to floor plan coordinates."""
    require_write_access(current_user)
    require_owner(current_user)

    # Verify non-deleted camera exists in caller's tenant
    cam_res = await db.execute(
        select(Camera).where(
            Camera.tenant_id == current_user.tenant_id,
            Camera.id == payload.camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    if not cam_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    # Verify floor plan exists
    fp_res = await db.execute(
        select(FloorPlan).where(
            FloorPlan.tenant_id == current_user.tenant_id, FloorPlan.id == payload.floor_plan_id
        )
    )
    if not fp_res.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Floor plan not found")

    raw_mapping = [{"src": p.src, "dst": p.dst} for p in payload.points_mapping]

    try:
        calib = await global_digital_twin_service.calibrate_camera(
            db=db,
            tenant_id=current_user.tenant_id,
            camera_id=payload.camera_id,
            floor_plan_id=payload.floor_plan_id,
            points_mapping=raw_mapping,
            camera_position_xyz=payload.camera_position_xyz,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="digital_twin.calibrate_camera",
        resource_type="camera",
        resource_id=str(payload.camera_id),
        details={"floor_plan_id": payload.floor_plan_id},
    )
    await db.commit()
    return calib.to_dict()


@router.post("/project", summary="Project camera detections onto floor plan")
async def project_points(
    payload: ProjectPointsRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Project camera points or bounding boxes onto floor plan coordinates."""
    cam_res = await db.execute(
        select(Camera.id).where(
            Camera.tenant_id == current_user.tenant_id,
            Camera.id == payload.camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    if cam_res.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")

    res = await db.execute(
        select(CameraCalibration).where(
            CameraCalibration.tenant_id == current_user.tenant_id,
            CameraCalibration.camera_id == payload.camera_id,
            CameraCalibration.floor_plan_id == payload.floor_plan_id,
        )
    )
    calib = res.scalar_one_or_none()
    if not calib:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Camera is not calibrated for this floor plan",
        )

    import json

    h_matrix = json.loads(calib.homography_matrix_json)

    projected_points: list[dict[str, Any]] = []
    if payload.points:
        for pt in payload.points:
            proj_x, proj_y = HomographyCalibrator.project_point(h_matrix, (pt[0], pt[1]))
            projected_points.append({"src": pt, "projected_floor_plan": [proj_x, proj_y]})

    projected_bboxes: list[dict[str, Any]] = []
    if payload.bboxes:
        for bbox in payload.bboxes:
            proj_x, proj_y = HomographyCalibrator.project_bbox_feet(h_matrix, bbox)
            projected_bboxes.append({"bbox": bbox, "projected_feet_floor_plan": [proj_x, proj_y]})

    return {
        "camera_id": payload.camera_id,
        "floor_plan_id": payload.floor_plan_id,
        "projected_points": projected_points,
        "projected_bboxes": projected_bboxes,
    }


class CalibrateDepthRequest(BaseModel):
    camera_id: int
    floor_plan_id: int
    fx: float = Field(..., gt=10.0)
    fy: float = Field(..., gt=10.0)
    cx: float = Field(..., ge=0.0)
    cy: float = Field(..., ge=0.0)
    relative_depths: list[float] = Field(..., min_length=2)
    metric_ground_truths_m: list[float] = Field(..., min_length=2)


@router.post("/calibrate-depth", summary="Calibrate affine metric depth & intrinsics (F4.06)")
async def calibrate_depth(
    payload: CalibrateDepthRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Fit metric depth affine scale ``(a, b)`` + intrinsics onto ``CameraCalibration``."""
    import json
    import numpy as np
    from sentinel.inference.depth_stage import fit_affine_metric_scale

    require_write_access(current_user)
    require_owner(current_user)

    res = await db.execute(
        select(CameraCalibration).where(
            CameraCalibration.tenant_id == current_user.tenant_id,
            CameraCalibration.camera_id == payload.camera_id,
            CameraCalibration.floor_plan_id == payload.floor_plan_id,
        )
    )
    calib = res.scalar_one_or_none()
    if calib is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera calibration not found")

    if len(payload.relative_depths) != len(payload.metric_ground_truths_m):
        raise HTTPException(status_code=422, detail="Depth sample lengths must match")
    scale_a, scale_b, rmse_m = fit_affine_metric_scale(
        np.asarray(payload.relative_depths, dtype=np.float64),
        np.asarray(payload.metric_ground_truths_m, dtype=np.float64),
    )
    calib.intrinsics_json = json.dumps(
        {"fx": payload.fx, "fy": payload.fy, "cx": payload.cx, "cy": payload.cy}
    )
    calib.depth_scale_a = scale_a
    calib.depth_scale_b = scale_b
    calib.residual_rmse_m = rmse_m
    await db.commit()
    return {
        "camera_id": payload.camera_id,
        "floor_plan_id": payload.floor_plan_id,
        "depth_scale_a": round(scale_a, 6),
        "depth_scale_b": round(scale_b, 6),
        "residual_rmse_m": round(rmse_m, 6),
        "calibration_valid": rmse_m <= 0.5,
    }


def _detect_safe_twin_media_type(raw: bytes) -> str | None:
    if raw.startswith(b"glTF\x02\x00\x00\x00"):
        return "model/gltf-binary"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


class TwinAssetUploadRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=128)
    payload_base64: str = Field(..., min_length=8, max_length=16_000_000)


@router.post("/assets", status_code=status.HTTP_201_CREATED, summary="Upload verified 3D GLB or PNG floor plan asset")
async def upload_twin_asset(
    body: TwinAssetUploadRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    import base64
    import hashlib
    from pathlib import PurePosixPath

    require_write_access(current_user)
    require_owner(current_user)
    try:
        raw = base64.b64decode(body.payload_base64, validate=True)
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Invalid base64 payload") from exc

    media_type = _detect_safe_twin_media_type(raw)
    if media_type is None:
        raise HTTPException(
            status_code=415,
            detail="Only verified binary GLB (glTF v2), PNG, or JPEG assets are permitted",
        )
    safe_name = PurePosixPath(body.filename).name[:120] or "asset.bin"
    row = DigitalTwinAsset(
        tenant_id=current_user.tenant_id,
        media_type=media_type,
        sha256=hashlib.sha256(raw).hexdigest(),
        payload=raw,
        filename=safe_name,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return {
        "id": row.id,
        "filename": row.filename,
        "media_type": row.media_type,
        "sha256": row.sha256,
        "size_bytes": len(raw),
    }


@router.get("/assets/{asset_id}", summary="Download Digital Twin asset with nosniff CSP headers")
async def download_twin_asset(
    asset_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> Response:
    row = (
        await db.execute(
            select(DigitalTwinAsset).where(
                DigitalTwinAsset.id == asset_id,
                DigitalTwinAsset.tenant_id == current_user.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Digital twin asset not found")
    return Response(
        content=bytes(row.payload),
        media_type=row.media_type,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, max-age=3600",
        },
    )
