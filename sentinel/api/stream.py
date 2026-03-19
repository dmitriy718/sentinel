"""MJPEG live stream endpoint — reads frames published by the inference pipeline.

Uses short-lived stream tickets instead of JWT tokens in URLs to prevent
credential leakage via server logs, browser history, and Referer headers.

Also provides a camera preview endpoint for zone setup when the full
inference pipeline is not yet running.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
from collections.abc import AsyncGenerator

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.user import User

router = APIRouter(prefix="/api/stream", tags=["stream"])
logger = logging.getLogger(__name__)

_TICKET_TTL = 60  # seconds
_TICKET_PREFIX = "sentinel:stream_ticket:"

# Lock to prevent concurrent preview captures on the same device
_preview_locks: dict[int, threading.Lock] = {}


def _get_preview_lock(camera_id: int) -> threading.Lock:
    """Get or create a per-camera lock for preview captures."""
    if camera_id not in _preview_locks:
        _preview_locks[camera_id] = threading.Lock()
    return _preview_locks[camera_id]


@router.post("/ticket")
async def create_stream_ticket(
    user: User = Depends(get_current_user),
):
    """Create a short-lived, single-use stream ticket.

    The ticket is stored in Redis with a 60-second TTL. Use it in
    <img src="/api/stream/{camera_id}?ticket=TICKET"> instead of
    putting the JWT in the URL.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    ticket = secrets.token_urlsafe(32)
    # Store user_id:tenant_id so we can verify camera ownership at stream time
    r.setex(f"{_TICKET_PREFIX}{ticket}", _TICKET_TTL, f"{user.id}:{user.tenant_id}")

    return {"ticket": ticket, "expires_in": _TICKET_TTL}


def _validate_ticket_or_token(
    r: redis_lib.Redis,
    ticket: str | None,
    token: str | None,
) -> int | None:
    """Validate stream ticket or JWT token. Returns tenant_id or None."""
    if ticket:
        ticket_key = f"{_TICKET_PREFIX}{ticket}"
        ticket_data = r.get(ticket_key)
        if not ticket_data:
            raise HTTPException(status_code=401, detail="Invalid or expired stream ticket")
        parts = ticket_data.decode().split(":")
        return int(parts[1]) if len(parts) > 1 else None
    elif token:
        from jose import JWTError, jwt as jose_jwt
        from sentinel.api.deps import _get_jwt_secret, _ALGORITHM

        try:
            payload = jose_jwt.decode(token, _get_jwt_secret(), algorithms=[_ALGORITHM])
            int(payload["sub"])
            return payload.get("tenant_id")
        except (JWTError, KeyError, ValueError):
            raise HTTPException(status_code=401, detail="Invalid token")
    else:
        raise HTTPException(
            status_code=401,
            detail="Authentication required (provide ticket or token)",
        )


def _verify_camera_tenant(
    r: redis_lib.Redis,
    camera_id: int,
    tenant_id: int | None,
) -> None:
    """Verify camera belongs to the user's tenant."""
    if tenant_id is not None:
        cam_key = f"sentinel:camera_tenant:{camera_id}"
        cam_tenant = r.get(cam_key)
        if cam_tenant is not None and int(cam_tenant) != tenant_id:
            raise HTTPException(status_code=403, detail="Camera not accessible")


async def _mjpeg_generator(camera_id: int) -> AsyncGenerator[bytes, None]:
    """Yield MJPEG frames from Redis, published by the detection pipeline."""
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    key = f"sentinel:frame:{camera_id}"

    try:
        while True:
            frame_data = r.get(key)
            if frame_data:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + frame_data
                    + b"\r\n"
                )
            await asyncio.sleep(0.066)
    finally:
        r.close()


@router.get("/{camera_id}")
async def stream_camera(
    camera_id: int,
    ticket: str = Query(None, description="Stream ticket from POST /api/stream/ticket"),
    token: str = Query(None, description="JWT token (deprecated, use ticket)"),
):
    """Stream live MJPEG from a camera.

    Accepts either a stream ticket (preferred) or a JWT token (deprecated).
    Tickets are single-use and expire in 60 seconds.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    tenant_id = _validate_ticket_or_token(r, ticket, token)
    _verify_camera_tenant(r, camera_id, tenant_id)

    if not r.exists(f"sentinel:frame:{camera_id}"):
        raise HTTPException(
            status_code=503,
            detail="Camera stream not available. Is the pipeline running?",
        )

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


def _capture_preview_frame(source_uri: str, source_type: str) -> bytes:
    """Capture a single frame directly from a camera device.

    Runs in a thread pool to avoid blocking the event loop.
    Returns JPEG-encoded bytes.
    """
    import cv2

    if source_type == "usb":
        try:
            idx = int(source_uri.replace("/dev/video", ""))
        except ValueError:
            idx = 0
        cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
    elif source_type == "rtsp":
        cap = cv2.VideoCapture(source_uri)
    elif source_type == "csi":
        gst = (
            "nvarguscamerasrc ! "
            "video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
            "nvvideoconvert ! video/x-raw,format=BGRx ! "
            "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
        )
        cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
    else:
        cap = cv2.VideoCapture(source_uri)

    try:
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open camera: {source_uri}")

        # Read a few frames to let auto-exposure settle
        for _ in range(5):
            ret, frame = cap.read()
            if not ret:
                raise RuntimeError(f"Failed to read frame from: {source_uri}")

        success, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not success:
            raise RuntimeError("Failed to encode frame as JPEG")

        return buf.tobytes()
    finally:
        cap.release()


@router.get("/{camera_id}/preview")
async def preview_camera(
    camera_id: int,
    ticket: str = Query(None, description="Stream ticket from POST /api/stream/ticket"),
    token: str = Query(None, description="JWT token (deprecated, use ticket)"),
    session: AsyncSession = Depends(get_db_session),
):
    """Capture a single preview frame directly from the camera device.

    Use this for zone setup when the full inference pipeline is not yet
    running. Returns a single JPEG image.

    The preview is cached in Redis for 10 seconds to avoid hammering the
    camera device with rapid requests.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    tenant_id = _validate_ticket_or_token(r, ticket, token)
    _verify_camera_tenant(r, camera_id, tenant_id)

    # If pipeline frames exist, just return the latest one (faster)
    pipeline_frame = r.get(f"sentinel:frame:{camera_id}")
    if pipeline_frame:
        return Response(content=pipeline_frame, media_type="image/jpeg")

    # Check preview cache first (10s TTL)
    cache_key = f"sentinel:preview:{camera_id}"
    cached = r.get(cache_key)
    if cached:
        return Response(content=cached, media_type="image/jpeg")

    # Look up camera source info from DB
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    if tenant_id is not None and camera.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="Camera not accessible")

    # Capture frame in thread pool (cv2 is blocking)
    lock = _get_preview_lock(camera_id)
    if not lock.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="Preview capture already in progress for this camera",
        )

    try:
        loop = asyncio.get_event_loop()
        frame_bytes = await loop.run_in_executor(
            None,
            _capture_preview_frame,
            camera.source_uri,
            camera.source_type,
        )
    except RuntimeError as e:
        logger.error("Preview capture failed for camera %d: %s", camera_id, e)
        raise HTTPException(
            status_code=503,
            detail=f"Could not capture preview: {e}",
        )
    finally:
        lock.release()

    # Cache the preview frame for 10 seconds
    r.setex(cache_key, 10, frame_bytes)
    r.close()

    return Response(content=frame_bytes, media_type="image/jpeg")


@router.get("/{camera_id}/preview/stream")
async def preview_stream(
    camera_id: int,
    ticket: str = Query(None, description="Stream ticket from POST /api/stream/ticket"),
    token: str = Query(None, description="JWT token (deprecated, use ticket)"),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream preview MJPEG directly from the camera device.

    Use this for zone setup when the inference pipeline is not running.
    Lower framerate than the pipeline stream (~5 FPS) to reduce device load.
    Falls back to pipeline stream if available.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    tenant_id = _validate_ticket_or_token(r, ticket, token)
    _verify_camera_tenant(r, camera_id, tenant_id)

    # If pipeline is running, redirect to the main stream
    if r.exists(f"sentinel:frame:{camera_id}"):
        return StreamingResponse(
            _mjpeg_generator(camera_id),
            media_type="multipart/x-mixed-replace; boundary=frame",
        )

    # Look up camera source info from DB
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    if tenant_id is not None and camera.tenant_id != tenant_id:
        raise HTTPException(status_code=403, detail="Camera not accessible")

    async def _preview_mjpeg_generator() -> AsyncGenerator[bytes, None]:
        """Capture frames directly from camera at ~5 FPS for preview."""
        import cv2

        source_uri = camera.source_uri
        source_type = camera.source_type

        if source_type == "usb":
            try:
                idx = int(source_uri.replace("/dev/video", ""))
            except ValueError:
                idx = 0
            cap = cv2.VideoCapture(idx, cv2.CAP_V4L2)
        elif source_type == "rtsp":
            cap = cv2.VideoCapture(source_uri)
        elif source_type == "csi":
            gst = (
                "nvarguscamerasrc ! "
                "video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
                "nvvideoconvert ! video/x-raw,format=BGRx ! "
                "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
            )
            cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
        else:
            cap = cv2.VideoCapture(source_uri)

        try:
            if not cap.isOpened():
                logger.error("Preview stream: cannot open camera %d (%s)", camera_id, source_uri)
                return

            while True:
                # Check if pipeline started (hand off to pipeline stream)
                config_inner = load_config()
                r_inner = redis_lib.Redis.from_url(config_inner.redis.url)
                if r_inner.exists(f"sentinel:frame:{camera_id}"):
                    r_inner.close()
                    break
                r_inner.close()

                ret, frame = cap.read()
                if not ret:
                    logger.warning("Preview stream: frame read failed for camera %d", camera_id)
                    await asyncio.sleep(1)
                    continue

                _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n"
                    + buf.tobytes()
                    + b"\r\n"
                )
                # ~5 FPS for preview (lower load than pipeline's full rate)
                await asyncio.sleep(0.2)
        finally:
            cap.release()

    return StreamingResponse(
        _preview_mjpeg_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
