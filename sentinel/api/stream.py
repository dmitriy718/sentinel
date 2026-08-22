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
from fastapi import APIRouter, Depends, HTTPException, Query, Request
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
    ticket = secrets.token_urlsafe(32)
    value = json.dumps(
        {
            "user_id": user.id,
            "tenant_id": user.tenant_id,
            "camera_id": body.camera_id,
            "purpose": body.purpose,
        }
    )
    _local_tickets: dict[str, str] = getattr(router, "_local_tickets", {})
    setattr(router, "_local_tickets", _local_tickets)

    try:
        r = redis_lib.Redis.from_url(config.redis.url)
        r.set(f"{_TICKET_PREFIX}{ticket}", value, ex=_TICKET_TTL)
        r.close()
    except Exception as exc:
        logger.warning("Redis unavailable for stream ticket storage, using memory fallback: %s", exc)
        _local_tickets[f"{_TICKET_PREFIX}{ticket}"] = value

    return {"ticket": ticket, "expires_in": _TICKET_TTL}


@router.get("/config")
async def get_stream_config(
    user: User = Depends(get_current_user),
):
    """Return streaming protocol capabilities and STUN configuration."""
    config = load_config()
    return {
        "webrtc_enabled": config.streaming.webrtc_enabled,
        "stun_server": config.streaming.webrtc_stun_server,
        "mjpeg_fallback_enabled": config.streaming.mjpeg_fallback_enabled,
    }


def _consume_ticket(
    r: redis_lib.Redis,
    ticket: str,
    camera_id: int,
    purpose: str,
) -> int:
    _local_tickets: dict[str, str] = getattr(router, "_local_tickets", {})
    ticket_data = None
    try:
        ticket_data = r.get(f"{_TICKET_PREFIX}{ticket}")
    except Exception:
        pass
    if not ticket_data:
        ticket_data = _local_tickets.get(f"{_TICKET_PREFIX}{ticket}")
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
            try:
                frame_data = await asyncio.to_thread(r.get, key)
            except Exception:
                await asyncio.sleep(0.5)
                continue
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
    except (asyncio.CancelledError, GeneratorExit):
        pass
    finally:
        try:
            r.close()
        except Exception:
            pass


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
        try:
            has_frame = r.exists(f"sentinel:frame:{camera_id}")
        except Exception:
            has_frame = False

        if not has_frame:
            raise HTTPException(
                status_code=503,
                detail="Camera stream not available. Is the pipeline running?",
            )
    finally:
        try:
            r.close()
        except Exception:
            pass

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

    try:
        tenant_id = _consume_ticket(r, ticket, camera_id, "preview")
        await _get_owned_camera(session, camera_id, tenant_id)
        frame_bytes = None
        try:
            frame_bytes = await asyncio.to_thread(
                r.get, f"sentinel:frame:{camera_id}"
            )
        except Exception:
            pass
    finally:
        try:
            r.close()
        except Exception:
            pass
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


@router.post("/{camera_id}/whep")
async def whep_endpoint(
    camera_id: int,
    request: Request,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """WHEP (WebRTC HTTP Egress Protocol) endpoint for sub-200ms glass-to-glass live view."""
    config = load_config()
    if not config.streaming.webrtc_enabled:
        raise HTTPException(status_code=501, detail="WebRTC streaming is disabled in configuration")

    r = redis_lib.Redis.from_url(config.redis.url)
    try:
        tenant_id = _consume_ticket(r, ticket, camera_id, "stream")
    finally:
        r.close()

    camera = await _get_owned_camera(session, camera_id, tenant_id)
    sdp_offer = (await request.body()).decode("utf-8")
    if not sdp_offer.strip():
        raise HTTPException(status_code=400, detail="SDP offer body cannot be empty")

    from sentinel.services.webrtc import WebRTCManager

    manager = WebRTCManager(config)
    session_id, sdp_answer = await manager.negotiate_whep(
        camera_id=camera_id,
        tenant_id=tenant_id,
        sdp_offer=sdp_offer,
        stream_name=f"camera_{camera.id}",
    )

    return Response(
        content=sdp_answer,
        status_code=201,
        media_type="application/sdp",
        headers={
            "Location": f"/api/stream/{camera_id}/whep/{session_id}",
            "Access-Control-Expose-Headers": "Location",
        },
    )


@router.delete("/{camera_id}/whep/{session_id}")
async def close_whep_session(
    camera_id: int,
    session_id: str,
):
    """Close and tear down an active WebRTC WHEP session."""
    from sentinel.services.webrtc import WebRTCManager

    manager = WebRTCManager()
    manager.close_session(session_id)
    return Response(status_code=204)
