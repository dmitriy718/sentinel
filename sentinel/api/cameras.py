"""Camera CRUD endpoints."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

logger = __import__("logging").getLogger(__name__)

# Camera name: alphanumeric, spaces, hyphens, underscores, periods only
_CAMERA_NAME_RE = re.compile(r"^[a-zA-Z0-9 _\-\.]+$")

# RTSP URI: strict format validation
_RTSP_URI_RE = re.compile(
    r"^rtsp://[a-zA-Z0-9._\-]+(:\d{1,5})?(/[a-zA-Z0-9._\-/%&?=]*)?$"
)

# USB device: Linux /dev/video path or a non-negative Windows camera index
_USB_PATH_RE = re.compile(r"^(/dev/video\d+|\d+)$")

# CSI device path: device index (integer string) or /dev/video path
_CSI_PATH_RE = re.compile(r"^(\d+|/dev/video\d+)$")

# Resolution format: WIDTHxHEIGHT
_RESOLUTION_RE = re.compile(r"^\d{1,5}x\d{1,5}$")


class CameraCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    source_type: str  # validated below
    source_uri: str = Field(..., min_length=1, max_length=500)
    resolution: str = "1920x1080"
    fps: int = Field(default=30, ge=1, le=120)

    @classmethod
    def __get_validators__(cls):
        yield cls.validate

    from pydantic import model_validator

    @model_validator(mode="after")
    def validate_fields(self):
        # Validate camera name: no injection-prone special characters
        if not _CAMERA_NAME_RE.match(self.name):
            raise ValueError(
                "Camera name may only contain letters, numbers, spaces, "
                "hyphens, underscores, and periods"
            )

        if self.source_type not in ("usb", "csi", "rtsp"):
            raise ValueError("source_type must be usb, csi, or rtsp")

        # Block SSRF via source_uri: strict format validation per source type
        uri = self.source_uri

        if self.source_type == "usb":
            if not _USB_PATH_RE.match(uri):
                raise ValueError(
                    "USB source_uri must be a camera index (e.g. 0) or "
                    "Linux device path (e.g. /dev/video0)"
                )

        if self.source_type == "csi":
            if not _CSI_PATH_RE.match(uri):
                raise ValueError(
                    "CSI source_uri must be a device index or /dev/video path"
                )

        if self.source_type == "rtsp":
            if not _RTSP_URI_RE.match(uri):
                raise ValueError(
                    "RTSP source_uri must be a valid rtsp:// URL "
                    "(e.g. rtsp://192.168.1.100:554/stream)"
                )
            # Block internal network abuse via RTSP to localhost/metadata endpoints
            lower_uri = uri.lower()
            for blocked in ("localhost", "127.0.0.1", "0.0.0.0", "[::1]", "169.254."):
                if blocked in lower_uri:
                    raise ValueError(
                        "RTSP source_uri must not point to localhost or link-local addresses"
                    )

        # Validate resolution format
        if not _RESOLUTION_RE.match(self.resolution):
            raise ValueError("resolution must be in WIDTHxHEIGHT format (e.g. 1920x1080)")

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

    model_config = ConfigDict(from_attributes=True)


class DetectedDevice(BaseModel):
    path: str
    name: str
    source_type: str = "usb"
    resolution: str = "1920x1080"
    fps: int = 30
    in_use: bool = False


def _capture_details(cap: Any, frame: Any) -> tuple[str, int]:
    """Return safe resolution and FPS values from an OpenCV capture."""
    import cv2

    height, width = frame.shape[:2]
    raw_fps = cap.get(cv2.CAP_PROP_FPS)
    fps = round(raw_fps) if raw_fps and 1 <= raw_fps <= 120 else 30
    return f"{width}x{height}", fps


def _detect_windows_devices(configured_uris: set[str]) -> list[DetectedDevice]:
    """Probe DirectShow camera indices and return devices that produce frames."""
    import cv2

    devices: list[DetectedDevice] = []
    for index in range(10):
        cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        try:
            if not cap.isOpened():
                continue
            ok, frame = cap.read()
            if not ok or frame is None:
                continue

            path = str(index)
            resolution, fps = _capture_details(cap, frame)
            devices.append(DetectedDevice(
                path=path,
                name=f"Camera {index + 1}",
                resolution=resolution,
                fps=fps,
                in_use=path in configured_uris,
            ))
        finally:
            cap.release()
    return devices


def _is_windows() -> bool:
    import os

    return os.name == "nt"


@router.get("/detect", response_model=list[DetectedDevice])
async def detect_devices(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Scan the system for available video capture devices.

    Windows cameras are probed by DirectShow index. Linux devices are
    filtered to V4L2 VIDEO_CAPTURE nodes.
    """
    import glob
    import subprocess

    devices: list[DetectedDevice] = []

    # Find which devices are already configured
    result = await session.execute(
        select(Camera.source_uri).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    configured_uris = {row[0] for row in result.all()}

    if _is_windows():
        return _detect_windows_devices(configured_uris)

    video_paths = sorted(glob.glob("/dev/video*"))
    for path in video_paths:
        name = path
        is_capture_device = False
        resolution = "1920x1080"
        fps = 30

        try:
            out = subprocess.run(
                ["v4l2-ctl", "--device", path, "--info"],
                capture_output=True, text=True, timeout=3,
            )

            # UVC cameras register 2+ /dev/video* nodes per physical device.
            # The "Capabilities" line lists device-wide caps (includes all nodes),
            # while "Device Caps" lists THIS node's specific caps.
            # Only nodes with "Video Capture" in Device Caps can produce frames;
            # the others are metadata-only nodes and must be filtered out.
            in_device_caps = False
            for line in out.stdout.splitlines():
                stripped = line.strip()
                if stripped.startswith("Device Caps"):
                    in_device_caps = True
                elif in_device_caps and stripped.startswith("Video Capture"):
                    is_capture_device = True
                    break
                elif in_device_caps and not stripped.startswith("\t") and ":" in stripped:
                    # Left the Device Caps section
                    break

                if "Card type" in line:
                    name = line.split(":", 1)[1].strip()

            details = subprocess.run(
                ["v4l2-ctl", "--device", path, "--get-fmt-video", "--get-parm"],
                capture_output=True, text=True, timeout=3,
            )
            size_match = re.search(
                r"Width/Height\s*:\s*(\d+)\s*/\s*(\d+)",
                details.stdout,
            )
            fps_match = re.search(
                r"Frames per second\s*:\s*([\d.]+)",
                details.stdout,
            )
            if size_match:
                resolution = f"{size_match.group(1)}x{size_match.group(2)}"
            if fps_match:
                parsed_fps = round(float(fps_match.group(1)))
                if 1 <= parsed_fps <= 120:
                    fps = parsed_fps

        except Exception:
            # If v4l2-ctl fails, include the device anyway as a fallback
            is_capture_device = True

        if not is_capture_device:
            continue

        devices.append(DetectedDevice(
            path=path,
            name=name,
            resolution=resolution,
            fps=fps,
            in_use=path in configured_uris,
        ))

    return devices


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
    await session.flush()
    await log_audit(
        session, user.tenant_id, user.id,
        action="camera.create", resource_type="camera",
        resource_id=str(camera.id),
        details={"name": body.name, "source_type": body.source_type},
    )
    await session.commit()
    await session.refresh(camera)

    # Register camera-to-tenant mapping in Redis for stream auth
    try:
        config = load_config()
        r = redis_lib.Redis.from_url(config.redis.url)
        r.set(f"sentinel:camera_tenant:{camera.id}", str(user.tenant_id))
        r.close()
    except Exception:
        logger.warning("Failed to set camera_tenant Redis key for camera %d", camera.id)

    return camera


@router.get("", response_model=list[CameraResponse])
async def list_cameras(
    include_deleted: bool = Query(False),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = select(Camera).where(Camera.tenant_id == user.tenant_id)
    if not include_deleted:
        query = query.where(Camera.deleted_at.is_(None))
    result = await session.execute(query)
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


@router.delete("/purge/deleted", status_code=status.HTTP_200_OK)
async def purge_deleted_cameras(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Permanently remove all soft-deleted cameras for the tenant."""
    require_write_access(user)
    result = await session.execute(
        select(Camera).where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.isnot(None),
        )
    )
    cameras = result.scalars().all()
    count = len(cameras)

    for camera in cameras:
        await log_audit(
            session, user.tenant_id, user.id,
            action="camera.purge", resource_type="camera",
            resource_id=str(camera.id),
            details={"name": camera.name},
        )
        await session.delete(camera)

    await session.commit()
    return {"purged": count}


@router.get("/{camera_id}", response_model=CameraResponse)
async def get_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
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
    """Soft-delete a camera by setting deleted_at timestamp."""
    require_write_access(user)
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    camera.deleted_at = datetime.now(timezone.utc)
    await log_audit(
        session, user.tenant_id, user.id,
        action="camera.delete", resource_type="camera",
        resource_id=str(camera_id),
        details={"name": camera.name},
    )
    await session.commit()

    # Clean up Redis keys for deleted camera
    try:
        config = load_config()
        r = redis_lib.Redis.from_url(config.redis.url)
        r.delete(
            f"sentinel:camera_tenant:{camera_id}",
            f"sentinel:frame:{camera_id}",
            f"sentinel:heartbeat:{camera_id}",
            f"sentinel:preview:{camera_id}",
        )
        r.close()
    except Exception:
        logger.warning("Failed to clean up Redis keys for camera %d", camera_id)
