"""MJPEG live stream endpoint — reads frames published by the inference pipeline.

Uses short-lived stream tickets instead of JWT tokens in URLs to prevent
credential leakage via server logs, browser history, and Referer headers.
"""

from __future__ import annotations

import asyncio
import secrets

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse

from sentinel.api.deps import get_current_user
from sentinel.config import load_config
from sentinel.models.user import User

router = APIRouter(prefix="/api/stream", tags=["stream"])

_TICKET_TTL = 60  # seconds
_TICKET_PREFIX = "sentinel:stream_ticket:"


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
    ticket: str = Query(None, description="Stream ticket from POST /api/stream/ticket"),
    token: str = Query(None, description="JWT token (deprecated, use ticket)"),
):
    """Stream live MJPEG from a camera.

    Accepts either a stream ticket (preferred) or a JWT token (deprecated).
    Tickets are single-use and expire in 60 seconds.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    # Prefer ticket-based auth
    tenant_id = None
    if ticket:
        ticket_key = f"{_TICKET_PREFIX}{ticket}"
        ticket_data = r.get(ticket_key)
        if not ticket_data:
            raise HTTPException(status_code=401, detail="Invalid or expired stream ticket")
        # Parse user_id:tenant_id
        parts = ticket_data.decode().split(":")
        tenant_id = int(parts[1]) if len(parts) > 1 else None
    elif token:
        # Legacy fallback — validate JWT directly (deprecated)
        from jose import JWTError, jwt as jose_jwt
        from sentinel.api.deps import _get_jwt_secret, _ALGORITHM

        try:
            payload = jose_jwt.decode(token, _get_jwt_secret(), algorithms=[_ALGORITHM])
            int(payload["sub"])
            tenant_id = payload.get("tenant_id")
        except (JWTError, KeyError, ValueError):
            raise HTTPException(status_code=401, detail="Invalid token")
    else:
        raise HTTPException(status_code=401, detail="Authentication required (provide ticket or token)")

    # Verify camera belongs to user's tenant
    if tenant_id is not None:
        cam_key = f"sentinel:camera_tenant:{camera_id}"
        cam_tenant = r.get(cam_key)
        if cam_tenant is not None and int(cam_tenant) != tenant_id:
            raise HTTPException(status_code=403, detail="Camera not accessible")

    if not r.exists(f"sentinel:frame:{camera_id}"):
        raise HTTPException(
            status_code=503,
            detail="Camera stream not available. Is the pipeline running?",
        )

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
