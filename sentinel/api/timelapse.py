"""Timelapse API — generate and serve timelapse videos."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services.timelapse import list_timelapses

router = APIRouter(prefix="/api/timelapse", tags=["timelapse"])


class TimelapseInfo(BaseModel):
    filename: str
    path: str
    camera_id: int | None
    size_bytes: int
    created_at: str


@router.get("", response_model=list[TimelapseInfo])
async def get_timelapses(
    camera_id: int | None = Query(None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List available timelapse videos."""
    if camera_id is not None:
        cam_result = await session.execute(
            select(Camera).where(
                Camera.id == camera_id, Camera.tenant_id == user.tenant_id
            )
        )
        if cam_result.scalar_one_or_none() is None:
            raise HTTPException(status_code=404, detail="Camera not found")

    config = load_config()
    return list_timelapses(config, camera_id=camera_id)


@router.get("/download/{filename}")
async def download_timelapse(
    filename: str,
    user: User = Depends(get_current_user),
):
    """Download a timelapse video file."""
    # Prevent path traversal
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    config = load_config()
    from pathlib import Path
    file_path = Path(config.storage.clips_dir).parent / "timelapses" / filename

    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Timelapse not found")

    return FileResponse(
        str(file_path),
        media_type="video/mp4",
        filename=filename,
    )
