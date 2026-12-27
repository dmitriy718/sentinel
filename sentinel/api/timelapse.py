"""Timelapse API — generate and serve timelapse videos."""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services.timelapse import get_timelapse_dir, list_timelapses

router = APIRouter(prefix="/api/timelapse", tags=["timelapse"])


class TimelapseInfo(BaseModel):
    filename: str
    url: str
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
    cam_result = await session.execute(
        select(Camera.id).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera_ids = {row[0] for row in cam_result}
    if camera_id is not None and camera_id not in camera_ids:
        raise HTTPException(status_code=404, detail="Camera not found")

    config = load_config()
    return await asyncio.to_thread(
        list_timelapses,
        config,
        user.tenant_id,
        camera_ids,
        camera_id,
    )


@router.get("/download/{filename}")
async def download_timelapse(
    filename: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Download a timelapse video file."""
    # Prevent path traversal and enforce .mp4 extension
    if (
        "/" in filename
        or "\\" in filename
        or ".." in filename
        or not filename.lower().endswith(".mp4")
    ):
        raise HTTPException(status_code=400, detail="Invalid filename")

    config = load_config()
    try:
        camera_id = int(Path(filename).stem.split("_", 1)[0].removeprefix("camera"))
    except ValueError:
        raise HTTPException(status_code=404, detail="Timelapse not found")
    camera_result = await session.execute(
        select(Camera.id).where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if camera_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Timelapse not found")

    try:
        root = get_timelapse_dir(config, user.tenant_id, create=False).resolve()
        file_path = root / filename
        if file_path.is_symlink():
            raise HTTPException(status_code=404, detail="Timelapse not found")
        resolved = file_path.resolve(strict=True)
        resolved.relative_to(root)
    except (FileNotFoundError, OSError, ValueError):
        raise HTTPException(status_code=404, detail="Timelapse not found")

    return FileResponse(
        str(resolved),
        media_type="video/mp4",
        filename=filename,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
