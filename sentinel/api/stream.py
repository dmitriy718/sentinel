"""MJPEG live stream endpoint — reads frames published by the inference pipeline."""

from __future__ import annotations

import asyncio

import redis as redis_lib
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from sentinel.config import load_config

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
        await asyncio.sleep(0.066)  # ~15 FPS to browser


@router.get("/{camera_id}")
async def stream_camera(camera_id: int):
    """Stream live MJPEG from a camera.

    The detection pipeline publishes annotated JPEG frames to Redis.
    This endpoint streams them to the browser as multipart MJPEG.
    No auth required for stream (served behind Nginx which handles TLS).
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    # Check if camera has frames available
    if not r.exists(f"sentinel:frame:{camera_id}"):
        raise HTTPException(
            status_code=503,
            detail="Camera stream not available. Is the pipeline running?",
        )

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
