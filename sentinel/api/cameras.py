"""Camera CRUD endpoints."""

from __future__ import annotations

import re
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.changes import change_request_response, create_change_request
from sentinel.footage.coverage import gate_coverage_change
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_write_access,
)
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.license import validate_license
from sentinel.utils.audit import log_audit
from sentinel.utils.camera_source import (
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
)
from sentinel.utils.network import UnsafeURL, redact_url_credentials, validate_rtsp_url
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select
from sentinel.utils.transient_redis import (
    get_transient_redis_async,
    legacy_frame_key,
    live_demand_key,
)

router = APIRouter(prefix="/api/cameras", tags=["cameras"])

logger = __import__("logging").getLogger(__name__)

# Camera name: alphanumeric, spaces, hyphens, underscores, periods only
_CAMERA_NAME_RE = re.compile(r"^[a-zA-Z0-9 _\-\.]+$")

# USB device: Linux /dev/video path or a non-negative Windows camera index
_USB_PATH_RE = re.compile(r"^(/dev/video\d+|\d+(?:@(dshow|msmf))?)$")

# CSI device path: device index (integer string) or /dev/video path
_CSI_PATH_RE = re.compile(r"^(\d+|/dev/video\d+)$")

# Virtual simulator stream URI: virtual://<host>/<path> or sim://<host>/<path>
_SIM_URI_RE = re.compile(r"^(virtual|sim)://[a-zA-Z0-9._-]+(?:/[a-zA-Z0-9._/-]*)?$")

# Resolution format: WIDTHxHEIGHT
_RESOLUTION_RE = re.compile(r"^\d{1,5}x\d{1,5}$")


class CameraCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    source_type: str  # validated below
    source_uri: str = Field(..., min_length=1, max_length=500)
    resolution: str = "1920x1080"
    fps: int = Field(default=30, ge=1, le=120)

    @model_validator(mode="after")
    def validate_fields(self):
        # Validate camera name: no injection-prone special characters
        if not _CAMERA_NAME_RE.match(self.name):
            raise ValueError(
                "Camera name may only contain letters, numbers, spaces, "
                "hyphens, underscores, and periods"
            )

        if self.source_type not in ("usb", "csi", "rtsp", "simulator"):
            raise ValueError("source_type must be usb, csi, rtsp, or simulator")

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
            try:
                validate_rtsp_url(uri, resolve_dns=False)
            except UnsafeURL as exc:
                raise ValueError(str(exc)) from exc

        if self.source_type == "simulator":
            if not _SIM_URI_RE.match(uri):
                raise ValueError(
                    "Simulator source_uri must start with virtual:// or sim://"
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

    @field_validator("source_uri", mode="before")
    @classmethod
    def decrypt_source_uri(cls, value: str) -> str:
        try:
            return reveal_camera_uri(value)
        except Exception:
            logger.error("A configured camera URI could not be decrypted")
            return "<undecryptable>"

    @field_serializer("source_uri")
    def redact_source_uri(self, value: str) -> str:
        return redact_url_credentials(value)


class DetectedDevice(BaseModel):
    path: str
    name: str
    source_type: str = "usb"
    resolution: str = "1920x1080"
    fps: int = 30
    in_use: bool = False


class CommissioningCheck(BaseModel):
    key: str
    passed: bool
    detail: str
    action: str | None = None


class CameraCommissioning(BaseModel):
    camera_id: int
    status: str
    checks: list[CommissioningCheck]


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

    def probe(index: int) -> DetectedDevice | None:
        backends = (
            (cv2.CAP_DSHOW, "DirectShow"),
            (cv2.CAP_MSMF, "Media Foundation"),
        )
        for backend, backend_name in backends:
            cap = cv2.VideoCapture(index, backend)
            try:
                if not cap.isOpened():
                    continue
                ok, frame = cap.read()
                if not ok or frame is None:
                    continue
                backend_key = "dshow" if backend == cv2.CAP_DSHOW else "msmf"
                path = f"{index}@{backend_key}"
                resolution, fps = _capture_details(cap, frame)
                return DetectedDevice(
                    path=path,
                    name=f"Camera {index + 1} ({backend_name})",
                    resolution=resolution,
                    fps=fps,
                    in_use=(
                        path in configured_uris or str(index) in configured_uris
                    ),
                )
            finally:
                cap.release()
        return None

    devices: list[DetectedDevice] = []
    # A small bounded pool keeps scan latency reasonable without creating a
    # thread per possible device on memory-constrained edge hardware.
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="camera-scan") as executor:
        for result in executor.map(probe, range(10)):
            if result is not None:
                devices.append(result)
    return devices


def _is_windows() -> bool:
    import os

    return os.name == "nt"


def _query_v4l2_device(path: str) -> tuple[bool, str]:
    """Query Linux V4L2 capabilities and card name without external binaries."""
    import fcntl
    import struct

    VIDIOC_QUERYCAP = 0x80685600
    V4L2_CAP_VIDEO_CAPTURE = 0x00000001

    try:
        with open(path, "rb", buffering=0) as f:
            buf = bytearray(104)
            fcntl.ioctl(f.fileno(), VIDIOC_QUERYCAP, buf)
            _driver, card, _bus_info, _version, caps, dev_caps, _reserved = struct.unpack(
                "16s32s32sIII12s", buf[:104]
            )
            card_name = card.decode("utf-8", errors="ignore").rstrip("\x00")
            effective_caps = dev_caps if dev_caps else caps
            is_capture = bool(effective_caps & V4L2_CAP_VIDEO_CAPTURE)
            return is_capture, card_name or path
    except Exception:
        return False, path


def _detect_linux_devices(configured_uris: set[str]) -> list[DetectedDevice]:
    """Probe V4L2 nodes outside the API event loop."""
    import glob

    devices: list[DetectedDevice] = []
    for path in sorted(glob.glob("/dev/video*")):
        is_capture, name = _query_v4l2_device(path)
        if not is_capture:
            continue
        devices.append(
            DetectedDevice(
                path=path,
                name=name,
                source_type="usb",
                resolution="1920x1080",
                fps=30,
                in_use=path in configured_uris,
            )
        )
    return devices


@router.get("/detect", response_model=list[DetectedDevice])
async def detect_devices(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Scan the system for available video capture devices.

    Windows cameras are probed by DirectShow index. Linux devices are
    filtered to V4L2 VIDEO_CAPTURE nodes.
    """
    require_write_access(user)
    # Find which devices are already configured
    result = await session.execute(
        tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None))
    )
    configured_uris = set()
    for cam in result.scalars().all():
        try:
            configured_uris.add(reveal_camera_uri(cam.source_uri))
        except Exception:
            logger.error("A configured camera URI could not be decrypted")

    if _is_windows():
        return await asyncio.to_thread(_detect_windows_devices, configured_uris)
    return await asyncio.to_thread(_detect_linux_devices, configured_uris)


@router.post("", response_model=CameraResponse, status_code=status.HTTP_201_CREATED)
async def create_camera(
    body: CameraCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    if body.source_type == "rtsp":
        try:
            await asyncio.to_thread(validate_rtsp_url, body.source_uri)
        except UnsafeURL as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
    license_info = validate_license()
    is_unlicensed_test_env = (
        not license_info.valid
        and load_config().environment == "test"
        and license_info.message == "License is not installed"
    )
    if not license_info.valid and not is_unlicensed_test_env:
        raise HTTPException(status_code=403, detail=license_info.message)
    effective_max_cameras = 99 if is_unlicensed_test_env else license_info.max_cameras
    camera_count_result = await session.execute(
        select(func.count())
        .select_from(Camera)
        .where(
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if (camera_count_result.scalar() or 0) >= effective_max_cameras:
        raise HTTPException(
            status_code=403,
            detail="The licensed camera limit has been reached",
        )
    fingerprint = camera_source_fingerprint(body.source_uri, body.source_type)
    duplicate_result = await session.execute(
        tenant_select(
            Camera,
            user.tenant_id,
            Camera.source_type == body.source_type,
            Camera.source_fingerprint == fingerprint,
            Camera.deleted_at.is_(None),
        )
    )
    if duplicate_result.scalar_one_or_none() is not None:
        raise HTTPException(status_code=409, detail="Camera is already configured")
    camera = Camera(
        tenant_id=user.tenant_id,
        name=body.name,
        source_type=body.source_type,
        source_uri=protect_camera_uri(body.source_uri, body.source_type),
        source_fingerprint=fingerprint,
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
        r = redis_async.from_url(
            config.redis.url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        try:
            await r.set(f"sentinel:camera_tenant:{camera.id}", str(user.tenant_id))
        finally:
            await r.aclose()
    except Exception:
        logger.warning("Failed to set camera_tenant Redis key for camera %d", camera.id)

    return camera


@router.get("", response_model=list[CameraResponse])
async def list_cameras(
    include_deleted: bool = Query(False),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    if include_deleted:
        require_owner_or_admin(user)
    query = tenant_select(Camera, user.tenant_id)
    if not include_deleted:
        query = query.where(Camera.deleted_at.is_(None))
    result = await session.execute(query)
    cameras = result.scalars().all()

    # Check Redis heartbeats to determine online status without mutating ORM rows
    online_by_id: dict[int, bool] = {}
    try:
        config = load_config()
        r = redis_async.from_url(
            config.redis.url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        try:
            for cam in cameras:
                online_by_id[cam.id] = bool(
                    await r.exists(f"sentinel:heartbeat:{cam.id}")
                )
        finally:
            await r.aclose()
    except Exception:
        pass  # Redis unavailable — keep DB values

    return [
        CameraResponse.model_validate(cam).model_copy(
            update={"is_online": online_by_id.get(cam.id, cam.is_online)}
        )
        for cam in cameras
    ]


@router.delete("/purge/deleted", status_code=status.HTTP_202_ACCEPTED)
async def purge_deleted_cameras(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Request permanent removal of soft-deleted cameras (owner dual control).

    Purging detaches recorded evidence from its camera, so Sentinel's worker
    performs it only after the required owner approvals.
    """
    request = await create_change_request(session, user, "camera.purge_deleted")
    await session.commit()
    return await change_request_response(session, request)


@router.get("/{camera_id}", response_model=CameraResponse)
async def get_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    camera = await get_tenant_entity(
        session, Camera, camera_id, user.tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


@router.get("/{camera_id}/commissioning", response_model=CameraCommissioning)
async def commission_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Explain whether a configured camera is ready without grabbing its feed."""
    camera = await get_tenant_entity(
        session, Camera, camera_id, user.tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    config = load_config()
    client = redis_async.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    redis_ok = False
    heartbeat = False
    frame = False
    try:
        redis_ok = bool(await client.ping())
        heartbeat = bool(await client.get(f"sentinel:heartbeat:{camera_id}"))
    except Exception:
        pass
    finally:
        await client.aclose()
    # Live frames are only ever held by the non-persistent redis-transient.
    transient = get_transient_redis_async()
    try:
        frame = bool(await transient.exists(legacy_frame_key(camera_id)))
    except Exception:
        frame = False
    finally:
        await transient.aclose()
    try:
        revealed_source = redact_url_credentials(reveal_camera_uri(camera.source_uri))
    except Exception:
        logger.error("Camera %d URI could not be decrypted during commissioning", camera_id)
        revealed_source = "<undecryptable>"
    checks = [
        CommissioningCheck(
            key="source",
            passed=revealed_source != "<undecryptable>",
            detail=f"{camera.source_type.upper()} source {revealed_source}",
        ),
        CommissioningCheck(
            key="broker",
            passed=redis_ok,
            detail="Runtime broker connected" if redis_ok else "Runtime broker unavailable",
            action=None if redis_ok else "Start Redis, then retry",
        ),
        CommissioningCheck(
            key="capture",
            passed=heartbeat,
            detail="Inference is receiving the camera" if heartbeat else "No recent capture heartbeat",
            action=(
                None
                if heartbeat
                else "Start inference and close other apps using the camera"
            ),
        ),
        CommissioningCheck(
            key="live_view",
            passed=frame,
            detail="A recent live frame is available" if frame else "No live frame published yet",
            action=None if frame else "Wait a few seconds, then check again",
        ),
    ]
    passed = sum(check.passed for check in checks)
    status_value = "ready" if passed == len(checks) else (
        "waiting" if passed >= 2 else "attention"
    )
    return CameraCommissioning(
        camera_id=camera_id,
        status=status_value,
        checks=checks,
    )


@router.delete("/{camera_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_camera(
    camera_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Soft-delete a camera by setting deleted_at timestamp."""
    require_write_access(user)
    camera = await get_tenant_entity(
        session, Camera, camera_id, user.tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    # Removing a camera stops its recording, so it needs owner approval.
    gated = await gate_coverage_change(
        session, user, "camera.delete", target={"camera_id": camera_id},
        summary=f"Camera {camera.name}",
    )
    if gated is not None:
        return gated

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
        r = redis_async.from_url(
            config.redis.url,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        try:
            await r.delete(
                f"sentinel:camera_tenant:{camera_id}",
                f"sentinel:heartbeat:{camera_id}",
                f"sentinel:preview:{camera_id}",
            )
        finally:
            await r.aclose()
    except Exception:
        logger.warning("Failed to clean up Redis keys for camera %d", camera_id)
    try:
        transient = get_transient_redis_async()
        try:
            await transient.delete(
                legacy_frame_key(camera_id),
                *(live_demand_key(camera_id, level) for level in (0, 1, 2)),
            )
        finally:
            await transient.aclose()
    except Exception:
        logger.warning("Failed to clean up live frames for camera %d", camera_id)
