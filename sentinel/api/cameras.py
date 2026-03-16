"""Camera CRUD endpoints."""

from __future__ import annotations

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User

router = APIRouter(prefix="/api/cameras", tags=["cameras"])


class CameraCreate(BaseModel):
    name: str
    source_type: str  # validated below
    source_uri: str
    resolution: str = "1920x1080"
    fps: int = 30

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    from pydantic import model_validator

    @model_validator(mode="after")
    def validate_fields(self):
        if self.source_type not in ("usb", "csi", "rtsp"):
            raise ValueError("source_type must be usb, csi, or rtsp")
        # Block SSRF via source_uri: only allow device paths and rtsp://
        uri = self.source_uri
        if self.source_type == "usb" and not uri.startswith("/dev/video"):
            raise ValueError("USB source_uri must start with /dev/video")
        if self.source_type == "rtsp" and not uri.startswith("rtsp://"):
            raise ValueError("RTSP source_uri must start with rtsp://")
        return self


class CameraResponse(BaseModel):
    id: int
    name: str
    source_type: str
    source_uri: str
    resolution: str
    fps: int
    is_enabled: bool
    is_online: bool

    class Config:
        from_attributes = True


@router.post("", response_model=CameraResponse, status_code=status.HTTP_201_CREATED)
async def create_camera(
    body: CameraCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    camera = Camera(
        tenant_id=user.tenant_id,
        name=body.name,
        source_type=body.source_type,
        source_uri=body.source_uri,
        resolution=body.resolution,
        fps=body.fps,
    )
    session.add(camera)
    await session.commit()
    await session.refresh(camera)
    return camera


@router.get("", response_model=list[CameraResponse])
async def list_cameras(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Camera).where(Camera.tenant_id == user.tenant_id)
    )
    cameras = result.scalars().all()

    # Check Redis heartbeats to determine online status
    try:
        config = load_config()
        r = redis_lib.Redis.from_url(config.redis.url)
        for cam in cameras:
            cam.is_online = bool(r.exists(f"sentinel:heartbeat:{cam.id}"))
        r.close()
    except Exception:
        pass  # Redis unavailable — keep DB values

    return cameras


@router.get("/{camera_id}", response_model=CameraResponse)
async def get_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == user.tenant_id)
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


@router.delete("/{camera_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    result = await session.execute(
        select(Camera).where(Camera.id == camera_id, Camera.tenant_id == user.tenant_id)
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    await session.delete(camera)
    await session.commit()
