"""Zero-Disk Pre-Roll RAM Circular Buffer API Router."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.storage.circular_buffer import global_preroll_manager

router = APIRouter(prefix="/api/preroll", tags=["preroll"])


async def _require_tenant_camera(db: AsyncSession, user: User, camera_id: int) -> int:
    """Resolve the camera within the caller's tenant before any buffer access.

    Buffers live in a process-wide manager keyed only by camera ID, so this check is
    the tenant boundary. Unknown and foreign cameras both return 404 to avoid
    disclosing which IDs exist in other tenants.
    """
    result = await db.execute(
        select(Camera.id).where(Camera.id == camera_id, Camera.tenant_id == user.tenant_id)
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")
    return camera_id


class PushFrameRequest(BaseModel):
    data_base64: str = Field(..., description="Base64 encoded JPEG / raw frame data")
    timestamp: float | None = Field(None, description="Epoch timestamp in seconds")
    is_keyframe: bool = Field(False, description="Whether frame is an I-frame / keyframe")
    metadata: dict[str, Any] | None = Field(None, description="Detection / zone metadata")


@router.get("/telemetry", summary="Pre-Roll RAM buffer telemetry and flash wear savings")
async def get_preroll_telemetry(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve RAM buffer metrics for the caller's tenant cameras only."""
    result = await db.execute(select(Camera.id).where(Camera.tenant_id == current_user.tenant_id))
    tenant_camera_ids = result.scalars().all()
    return global_preroll_manager.get_telemetry_for_cameras(tenant_camera_ids)


@router.post("/cameras/{camera_id}/push", summary="Push frame into camera RAM buffer")
async def push_frame_to_buffer(
    camera_id: int,
    payload: PushFrameRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Ingest a live video frame into the camera's zero-disk RAM circular ring buffer."""
    await _require_tenant_camera(db, current_user, camera_id)
    try:
        raw_bytes = base64.b64decode(payload.data_base64)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 payload: {str(e)}",
        )

    frame = global_preroll_manager.push_frame(
        camera_id=camera_id,
        frame_bytes=raw_bytes,
        timestamp=payload.timestamp,
        is_keyframe=payload.is_keyframe,
        metadata=payload.metadata,
    )
    return {
        "camera_id": camera_id,
        "frame_index": frame.frame_index,
        "timestamp": frame.timestamp,
        "size_bytes": frame.size_bytes,
    }


@router.get("/cameras/{camera_id}/extract", summary="Extract pre-roll frames from RAM")
async def extract_preroll_frames(
    camera_id: int,
    duration_seconds: float = Query(5.0, ge=0.5, le=30.0, description="Pre-roll duration in seconds"),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Extract recent pre-roll frames from RAM buffer for event context without hitting disk."""
    await _require_tenant_camera(db, current_user, camera_id)
    frames = global_preroll_manager.extract_preroll(
        camera_id=camera_id,
        duration_seconds=duration_seconds,
    )
    return {
        "camera_id": camera_id,
        "duration_seconds_requested": duration_seconds,
        "frames_extracted": len(frames),
        "frames": [
            {
                "frame_index": f.frame_index,
                "timestamp": f.timestamp,
                "is_keyframe": f.is_keyframe,
                "size_bytes": f.size_bytes,
                "data_base64": base64.b64encode(f.data).decode("ascii"),
                "metadata": f.metadata,
            }
            for f in frames
        ],
    }


@router.post("/cameras/{camera_id}/clear", summary="Clear camera RAM buffer")
async def clear_camera_buffer(
    camera_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Flush all frames in camera RAM ring buffer."""
    await _require_tenant_camera(db, current_user, camera_id)
    buf = global_preroll_manager.get_or_create_buffer(camera_id)
    buf.clear()
    return {"camera_id": camera_id, "cleared": True}
