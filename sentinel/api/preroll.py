"""Zero-Disk Pre-Roll RAM Circular Buffer API Router."""

from __future__ import annotations

import base64
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from sentinel.api.deps import get_current_user
from sentinel.models.user import User
from sentinel.storage.circular_buffer import global_preroll_manager

router = APIRouter(prefix="/api/preroll", tags=["preroll"])


class PushFrameRequest(BaseModel):
    data_base64: str = Field(..., description="Base64 encoded JPEG / raw frame data")
    timestamp: float | None = Field(None, description="Epoch timestamp in seconds")
    is_keyframe: bool = Field(False, description="Whether frame is an I-frame / keyframe")
    metadata: dict[str, Any] | None = Field(None, description="Detection / zone metadata")


@router.get("/telemetry", summary="Pre-Roll RAM buffer telemetry and flash wear savings")
async def get_preroll_telemetry(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve system-wide RAM buffer metrics, frame count, memory footprint, and saved flash writes."""
    return global_preroll_manager.get_global_telemetry()


@router.post("/cameras/{camera_id}/push", summary="Push frame into camera RAM buffer")
async def push_frame_to_buffer(
    camera_id: int,
    payload: PushFrameRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Ingest a live video frame into the camera's zero-disk RAM circular ring buffer."""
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
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Extract recent pre-roll frames from RAM buffer for event context without hitting disk."""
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
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Flush all frames in camera RAM ring buffer."""
    buf = global_preroll_manager.get_or_create_buffer(camera_id)
    buf.clear()
    return {"camera_id": camera_id, "cleared": True}
