"""MJPEG live stream endpoint — reads frames published by the inference pipeline."""

from __future__ import annotations

import asyncio

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from sentinel.api.deps import get_current_user
from sentinel.config import load_config
from sentinel.models.user import User

router = APIRouter(prefix="/api/stream", tags=["stream"])


async def _mjpeg_generator(camera_id: int):
    """Yield MJPEG frames from Redis, published by the detection pipeline."""
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    key = f"sentinel:frame:{camera_id}"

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


@router.get("/{camera_id}")
async def stream_camera(
    camera_id: int,
    token: str = Query(..., description="JWT token for authentication"),
):
    """Stream live MJPEG from a camera.

    Requires JWT token as query parameter (since img tags can't set headers).
    Usage: <img src="/api/stream/1?token=YOUR_JWT_TOKEN" />
    """
    # Validate token manually (can't use Depends with streaming + img tags)
    from jose import JWTError, jwt as jose_jwt
    from sentinel.api.deps import _get_jwt_secret, _ALGORITHM

    try:
        payload = jose_jwt.decode(token, _get_jwt_secret(), algorithms=[_ALGORITHM])
        int(payload["sub"])  # verify it has a user ID
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid or missing token")

    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    if not r.exists(f"sentinel:frame:{camera_id}"):
        raise HTTPException(
            status_code=503,
            detail="Camera stream not available. Is the pipeline running?",
        )

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
