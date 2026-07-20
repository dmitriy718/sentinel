"""MJPEG live stream endpoint — reads frames published by the inference pipeline.

Uses short-lived stream tickets instead of JWT tokens in URLs to prevent
credential leakage via server logs, browser history, and Referer headers.

Also provides a camera preview endpoint for zone setup when the full
inference pipeline is not yet running.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import AsyncGenerator
from typing import Literal

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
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

class StreamTicketRequest(BaseModel):
    camera_id: int
    purpose: Literal["stream", "preview"] = "stream"


@router.post("/ticket")
async def create_stream_ticket(
    body: StreamTicketRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a short-lived, single-use stream ticket.

    The ticket is stored in Redis with a 60-second TTL. Use it in
    <img src="/api/stream/{camera_id}?ticket=TICKET"> instead of
    putting the JWT in the URL.
    """
    camera_result = await session.execute(
        select(Camera.id).where(
            Camera.id == body.camera_id,
            Camera.tenant_id == user.tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    if camera_result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    ticket = secrets.token_urlsafe(32)
    value = json.dumps(
        {
            "user_id": user.id,
            "tenant_id": user.tenant_id,
            "camera_id": body.camera_id,
            "purpose": body.purpose,
        }
    )
    try:
        r.setex(f"{_TICKET_PREFIX}{ticket}", _TICKET_TTL, value)
    finally:
        r.close()

    return {"ticket": ticket, "expires_in": _TICKET_TTL}


def _consume_ticket(
    r: redis_lib.Redis,
    ticket: str,
    camera_id: int,
    purpose: str,
) -> int:
    """Atomically consume a camera-bound stream ticket."""
    ticket_data = r.getdel(f"{_TICKET_PREFIX}{ticket}")
    if not ticket_data:
        raise HTTPException(status_code=401, detail="Invalid or expired stream ticket")
    try:
        payload = json.loads(ticket_data)
        if int(payload["camera_id"]) != camera_id:
            raise HTTPException(status_code=403, detail="Ticket is for another camera")
        if payload.get("purpose", "stream") != purpose:
            raise HTTPException(
                status_code=403,
                detail="Ticket is for another stream purpose",
            )
        return int(payload["tenant_id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=401, detail="Invalid stream ticket") from exc


async def _get_owned_camera(
    session: AsyncSession,
    camera_id: int,
    tenant_id: int,
) -> Camera:
    result = await session.execute(
        select(Camera).where(
            Camera.id == camera_id,
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
        )
    )
    camera = result.scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


async def _mjpeg_generator(camera_id: int) -> AsyncGenerator[bytes, None]:
    """Yield MJPEG frames from Redis, published by the detection pipeline."""
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)
    key = f"sentinel:frame:{camera_id}"

    try:
        while True:
            frame_data = await asyncio.to_thread(r.get, key)
            if frame_data:
                content_type = (
                    b"image/svg+xml"
                    if frame_data.lstrip().startswith(b"<svg")
                    else b"image/jpeg"
                )
                yield (
                    b"--frame\r\n"
                    b"Content-Type: " + content_type + b"\r\n\r\n"
                    + frame_data
                    + b"\r\n"
                )
            await asyncio.sleep(0.066)
    finally:
        r.close()


@router.get("/{camera_id}")
async def stream_camera(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream live MJPEG from a camera.

    Accepts either a stream ticket (preferred) or a JWT token (deprecated).
    Tickets are single-use and expire in 60 seconds.
    """
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    try:
        tenant_id = _consume_ticket(r, ticket, camera_id, "stream")
        await _get_owned_camera(session, camera_id, tenant_id)
        if not r.exists(f"sentinel:frame:{camera_id}"):
            raise HTTPException(
                status_code=503,
                detail="Camera stream not available. Is the pipeline running?",
            )
    finally:
        r.close()

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@router.get("/{camera_id}/preview")
async def preview_camera(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Return the latest frame from the inference capture boundary."""
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    tenant_id = _consume_ticket(r, ticket, camera_id, "preview")
    await _get_owned_camera(session, camera_id, tenant_id)
    try:
        frame_bytes = await asyncio.to_thread(
            r.get, f"sentinel:frame:{camera_id}"
        )
    finally:
        r.close()
    if not frame_bytes:
        raise HTTPException(
            status_code=503,
            detail=(
                "Camera capture is not ready. Check inference readiness and "
                "camera device permissions."
            ),
        )
    media_type = (
        "image/svg+xml"
        if frame_bytes.lstrip().startswith(b"<svg")
        else "image/jpeg"
    )
    return Response(content=frame_bytes, media_type=media_type)


@router.get("/{camera_id}/preview/stream")
async def preview_stream(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream setup frames published by the inference capture boundary."""
    config = load_config()
    r = redis_lib.Redis.from_url(config.redis.url)

    tenant_id = _consume_ticket(r, ticket, camera_id, "preview")
    await _get_owned_camera(session, camera_id, tenant_id)
    available = await asyncio.to_thread(
        r.exists, f"sentinel:frame:{camera_id}"
    )
    r.close()
    if not available:
        raise HTTPException(
            status_code=503,
            detail=(
                "Camera capture is not ready. Check inference readiness and "
                "camera device permissions."
            ),
        )

    return StreamingResponse(
        _mjpeg_generator(camera_id),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )
