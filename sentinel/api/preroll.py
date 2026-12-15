"""Zero-Disk Pre-Roll RAM Circular Buffer API Router.

Pre-roll frames are footage. Users can only read them: only Sentinel's own
in-process code may write frames, and there is no API to inject, alter, or
clear them.
"""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.storage.circular_buffer import global_preroll_manager
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/preroll", tags=["preroll"])


async def _require_tenant_camera(db: AsyncSession, user: User, camera_id: int) -> int:
    """Resolve the camera within the caller's tenant before any buffer access.

    Buffers live in a process-wide manager keyed only by camera ID, so this check is
    the tenant boundary. Unknown, soft-deleted, and foreign cameras all return 404
    to avoid disclosing which IDs exist in other tenants.
    """
    result = await db.execute(
        select(Camera.id).where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Camera not found")
    return camera_id


@router.get("/telemetry", summary="Pre-Roll RAM buffer telemetry and flash wear savings")
async def get_preroll_telemetry(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve RAM buffer metrics for the caller's active tenant cameras only."""
    result = await db.execute(
        select(Camera.id).where(
            Camera.tenant_id == current_user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    tenant_camera_ids = result.scalars().all()
    return global_preroll_manager.get_telemetry_for_cameras(tenant_camera_ids)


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
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="preroll.extract",
        resource_type="camera",
        resource_id=str(camera_id),
        details={
            "duration_seconds": duration_seconds,
            "frames_extracted": len(frames),
        },
    )
    await db.commit()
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
