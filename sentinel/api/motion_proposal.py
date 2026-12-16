"""Adaptive Frame Sampling and Low-Res Motion Proposal API Router."""

from __future__ import annotations

import asyncio
import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_write_access,
)
from sentinel.inference.motion_proposal import global_motion_proposal_engine
from sentinel.models.camera import Camera
from sentinel.models.motion_proposal import MotionProposalConfig
from sentinel.models.user import User

router = APIRouter(prefix="/api/motion-proposal", tags=["motion-proposal"])


class UpdateMotionProposalRequest(BaseModel):
    is_enabled: bool = True
    grid_width: int = Field(64, ge=16, le=256)
    grid_height: int = Field(36, ge=9, le=144)
    motion_energy_threshold: float = Field(0.015, ge=0.001, le=0.5)
    min_motion_area_pixels: int = Field(4, ge=1, le=100)
    force_keyframe_interval_sec: float = Field(5.0, ge=0.5, le=60.0)


class EvaluateFramePayload(BaseModel):
    camera_id: int = Field(..., ge=1)
    image_base64: str | None = Field(
        None, max_length=24_000_000
    )  # If none, synthetic frame is evaluated
    timestamp: float | None = None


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


@router.get("/config/{camera_id}", summary="Get camera adaptive frame sampling configuration")
async def get_motion_config(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve adaptive motion proposal settings for a camera."""
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)

    cfg_res = await db.execute(
        select(MotionProposalConfig).where(
            MotionProposalConfig.tenant_id == current_user.tenant_id,
            MotionProposalConfig.camera_id == camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if not cfg:
        cfg = MotionProposalConfig(tenant_id=current_user.tenant_id, camera_id=camera_id)
        db.add(cfg)
        await db.commit()
        await db.refresh(cfg)

    return cfg.to_dict()


@router.put("/config/{camera_id}", summary="Update camera adaptive frame sampling configuration")
async def update_motion_config(
    camera_id: int,
    payload: UpdateMotionProposalRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Update adaptive sampling grid and motion energy sensitivity."""
    require_owner(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, camera_id)

    # Frame sampling decides which frames are analyzed; reducing it can blind
    # a camera, so changes need owner approval.
    gated = await gate_coverage_change(
        db, current_user, "motion.update_config",
        target={"camera_id": camera_id}, body=payload, summary=f"Camera {camera_id}",
    )
    if gated is not None:
        return gated

    cfg_res = await db.execute(
        select(MotionProposalConfig).where(
            MotionProposalConfig.tenant_id == current_user.tenant_id,
            MotionProposalConfig.camera_id == camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()
    if not cfg:
        cfg = MotionProposalConfig(tenant_id=current_user.tenant_id, camera_id=camera_id)
        db.add(cfg)

    cfg.is_enabled = payload.is_enabled
    cfg.grid_width = payload.grid_width
    cfg.grid_height = payload.grid_height
    cfg.motion_energy_threshold = payload.motion_energy_threshold
    cfg.min_motion_area_pixels = payload.min_motion_area_pixels
    cfg.force_keyframe_interval_sec = payload.force_keyframe_interval_sec

    await db.commit()
    await db.refresh(cfg)
    return cfg.to_dict()


@router.post("/evaluate", summary="Evaluate frame for adaptive motion skip & proposal boxes")
async def evaluate_frame(
    payload: EvaluateFramePayload,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Process a single frame and determine if deep YOLO/SigLIP inference should be skipped."""
    require_write_access(current_user)
    await _require_tenant_camera(db, current_user.tenant_id, payload.camera_id)

    cfg_res = await db.execute(
        select(MotionProposalConfig).where(
            MotionProposalConfig.tenant_id == current_user.tenant_id,
            MotionProposalConfig.camera_id == payload.camera_id,
        )
    )
    cfg = cfg_res.scalar_one_or_none()

    try:
        import cv2
        import numpy as np
    except ImportError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="OpenCV and NumPy are required for frame evaluation",
        )

    def _eval_sync() -> Any:
        if payload.image_base64:
            img_bytes = base64.b64decode(payload.image_base64)
            nparr = np.frombuffer(img_bytes, np.uint8)
            frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            if frame is None:
                raise ValueError("Failed to decode image")
        else:
            frame = np.zeros((360, 640, 3), dtype=np.uint8)
        return global_motion_proposal_engine.process_frame(
            camera_id=payload.camera_id,
            frame=frame,
            config=cfg,
            timestamp=payload.timestamp,
        )

    try:
        res = await asyncio.to_thread(_eval_sync)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid image base64")

    return {
        "camera_id": payload.camera_id,
        "result": res.to_dict(),
        "camera_metrics": global_motion_proposal_engine.get_camera_metrics(payload.camera_id),
    }


@router.get("/metrics", summary="Get compute savings metrics across all cameras")
async def get_metrics(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve aggregate compute reduction and frame skip statistics."""
    return global_motion_proposal_engine.get_aggregate_metrics()
