"""AI Vision live view: WebSocket relay and per-user live preferences.

``/ws/live/{camera_id}?ticket=…`` carries binary video frames (16-byte header
``seq u64 | capture_ts f64`` + JPEG) and JSON packets (perception, face,
event, status). Security controls:

* browser Origin must be same-origin or allowlisted (checked before accept);
* single-use ``live`` ticket (GETDEL); refused while Redis is down;
* the ticket's user must be active, unchanged (role, token version, session)
  and in the camera's tenant; re-checked every 60 s and immediately on
  logout/password/role changes in this or another API process;
* caps per camera, per process and per user (close code 4429);
* a session ends at the access-token expiry or after 12 h at most, with a
  warning so the browser can roll over to a fresh ticket without a gap;
* connect and disconnect are audited.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, WebSocket
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect, WebSocketState

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.api.stream import TicketError, redeem_ticket
from sentinel.config import load_config
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services import live_relay
from sentinel.services.live_relay import (
    CLOSE_FORBIDDEN,
    CLOSE_LIMIT,
    CLOSE_NOT_FOUND,
    CLOSE_SESSION_ENDED,
    CLOSE_UNAUTHORIZED,
    CLOSE_UNAVAILABLE,
    HEARTBEAT_S,
    LimitExceeded,
    LiveLimits,
    LiveViewer,
    QUALITY_STEPS,
    allowed_modes,
    coerce_mode,
    origin_allowed,
)
from sentinel.utils.audit import log_audit

router = APIRouter(tags=["live"])
logger = logging.getLogger("sentinel.api.live")

_EXPIRY_WARNING_S = 30.0
_MAX_CLIENT_MESSAGE_BYTES = 1024
_MAX_CLIENT_MESSAGES_PER_S = 20


def _mode_key(tenant_id: int, user_id: int) -> str:
    # Under the tenant prefix so a tenant wipe removes it.
    return f"sentinel:tenant:{int(tenant_id)}:user:{int(user_id)}:live_mode"


def _main_redis() -> redis_lib.Redis:
    return redis_lib.Redis.from_url(
        load_config().redis.url, socket_connect_timeout=1, socket_timeout=1
    )


def read_mode_preference(tenant_id: int, user_id: int) -> str | None:
    client = _main_redis()
    try:
        value = client.get(_mode_key(tenant_id, user_id))
    except redis_lib.RedisError:
        return None
    finally:
        client.close()
    return value.decode() if isinstance(value, bytes) else value


def write_mode_preference(tenant_id: int, user_id: int, mode: str) -> None:
    client = _main_redis()
    try:
        client.set(_mode_key(tenant_id, user_id), mode)
    finally:
        client.close()


def _preferences(user: User, mode: str | None) -> dict[str, Any]:
    return {
        "mode": coerce_mode(user.role, mode),
        "allowed_modes": list(allowed_modes(user.role)),
        "role": user.role,
        "names_visible": user.role in {"owner", "admin"},
    }


class LivePreferencesUpdate(BaseModel):
    mode: Literal["guard", "analyst", "cinematic"]


@router.get("/api/live/preferences")
async def get_live_preferences(user: User = Depends(get_current_user)):
    """Return the caller's live overlay mode (Guard by default) and allowed modes."""
    mode = await asyncio.to_thread(read_mode_preference, user.tenant_id, user.id)
    return _preferences(user, mode)


@router.put("/api/live/preferences")
async def update_live_preferences(
    body: LivePreferencesUpdate,
    user: User = Depends(get_current_user),
):
    """Persist the caller's live overlay mode. Analyst is owner/admin only."""
    if body.mode not in allowed_modes(user.role):
        raise HTTPException(status_code=403, detail="Analyst mode is limited to owners and administrators")
    try:
        await asyncio.to_thread(write_mode_preference, user.tenant_id, user.id, body.mode)
    except redis_lib.RedisError as exc:
        raise HTTPException(status_code=503, detail="Preferences are unavailable right now") from exc
    return _preferences(user, body.mode)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@dataclass(frozen=True)
class LiveIdentity:
    """Detached snapshot of the validated user (safe after the DB session ends)."""

    user_id: int
    tenant_id: int
    role: str


async def validate_live_session(
    session: AsyncSession,
    payload: dict[str, Any],
    camera_id: int,
) -> tuple[LiveIdentity | None, int | None, str]:
    """Re-check the ticket's user and camera. Returns ``(identity, close_code, reason)``."""
    session.expire_all()
    try:
        user = (
            await session.execute(select(User).where(User.id == int(payload["user_id"])))
        ).scalar_one_or_none()
        if user is None or not user.is_active:
            return None, CLOSE_UNAUTHORIZED, "Account is not active"
        if user.tenant_id != int(payload["tenant_id"]):
            return None, CLOSE_FORBIDDEN, "Camera belongs to another organization"
        if user.password_change_required:
            return None, CLOSE_UNAUTHORIZED, "Password change required"
        if user.token_version != payload.get("token_version"):
            return None, CLOSE_UNAUTHORIZED, "Session was signed out"
        if user.role != payload.get("role"):
            return None, CLOSE_UNAUTHORIZED, "Role changed; reconnecting"
        sid = payload.get("sid")
        if sid is not None:
            auth_session = (
                await session.execute(
                    select(AuthSession).where(
                        AuthSession.id == int(sid), AuthSession.user_id == user.id
                    )
                )
            ).scalar_one_or_none()
            expires_at = _as_utc(auth_session.expires_at) if auth_session is not None else None
            if (
                auth_session is None
                or auth_session.revoked_at is not None
                or expires_at is None
                or expires_at <= datetime.now(timezone.utc)
            ):
                return None, CLOSE_UNAUTHORIZED, "Session was signed out"
        camera = (
            await session.execute(
                select(Camera.id).where(
                    Camera.id == camera_id,
                    Camera.tenant_id == user.tenant_id,
                    Camera.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if camera is None:
            return None, CLOSE_NOT_FOUND, "Camera not found"
        return LiveIdentity(user.id, user.tenant_id, user.role), None, ""
    except (KeyError, TypeError, ValueError):
        return None, CLOSE_UNAUTHORIZED, "Invalid stream ticket"
    finally:
        await session.rollback()


async def _audit(
    session: AsyncSession,
    *,
    tenant_id: int,
    user_id: int,
    action: str,
    camera_id: int,
    details: dict[str, Any],
    ip: str | None,
) -> None:
    try:
        await log_audit(
            session,
            tenant_id,
            user_id,
            action=action,
            resource_type="camera",
            resource_id=str(camera_id),
            details=details,
            ip_address=ip,
        )
        await session.commit()
    except Exception:
        logger.exception("Could not audit %s for camera %s", action, camera_id)
        await session.rollback()


def _deadline(payload: dict[str, Any], max_hours: float) -> float:
    """Monotonic deadline: access-token expiry, capped at ``max_hours``."""
    now_wall = time.time()
    issued = payload.get("issued_at")
    issued = float(issued) if isinstance(issued, (int, float)) else now_wall
    deadline_wall = min(issued, now_wall) + max_hours * 3600.0
    exp = payload.get("exp")
    if isinstance(exp, (int, float)) and not isinstance(exp, bool):
        deadline_wall = min(deadline_wall, float(exp))
    return time.monotonic() + max(0.0, deadline_wall - now_wall)


async def _receive(websocket: WebSocket, viewer: LiveViewer) -> None:
    """Handle client control messages: mode changes and receive-rate reports."""
    window_start = time.monotonic()
    window_count = 0
    while not viewer.closed.is_set():
        message = await websocket.receive()
        if message["type"] == "websocket.disconnect":
            viewer.request_close(int(message.get("code") or 1000), "Client disconnected")
            return
        text = message.get("text")
        if text is None:
            continue
        now = time.monotonic()
        if now - window_start >= 1.0:
            window_start, window_count = now, 0
        window_count += 1
        if window_count > _MAX_CLIENT_MESSAGES_PER_S or len(text) > _MAX_CLIENT_MESSAGE_BYTES:
            viewer.request_close(1008, "Too many control messages")
            return
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        kind = data.get("t")
        if kind == "mode":
            viewer.mode = coerce_mode(viewer.role, data.get("mode"))
            viewer.send_json({"t": "mode", "mode": viewer.mode, "names": viewer.names})
        elif kind == "rx":
            fps = data.get("fps")
            rx = float(fps) if isinstance(fps, (int, float)) and not isinstance(fps, bool) else None
            if viewer.report_receive_rate(rx):
                live_relay.hub.quality_changed(viewer)
                level, cap = QUALITY_STEPS[viewer.step]
                viewer.send_json({"t": "q", "level": level, "fps": cap or None})


async def _supervise(
    session: AsyncSession,
    viewer: LiveViewer,
    payload: dict[str, Any],
    camera_id: int,
    revalidate_s: float,
) -> None:
    """Periodic and event-driven re-validation, heartbeat and session expiry."""
    now = time.monotonic()
    next_check = now + revalidate_s
    next_heartbeat = now + HEARTBEAT_S
    warned = False
    while not viewer.closed.is_set():
        now = time.monotonic()
        wake_at = min(next_check, next_heartbeat, viewer.deadline)
        if not warned:
            wake_at = min(wake_at, viewer.deadline - _EXPIRY_WARNING_S)
        forced = False
        try:
            await asyncio.wait_for(viewer.recheck.wait(), max(0.05, wake_at - now))
            viewer.recheck.clear()
            forced = True
        except asyncio.TimeoutError:
            pass
        now = time.monotonic()
        if forced or now >= next_check:
            _user, code, reason = await validate_live_session(session, payload, camera_id)
            if code is not None:
                viewer.request_close(code, reason)
                return
            next_check = now + revalidate_s
        if now >= viewer.deadline:
            viewer.request_close(CLOSE_SESSION_ENDED, "Session ended; reconnecting")
            return
        if not warned and now >= viewer.deadline - _EXPIRY_WARNING_S:
            warned = True
            viewer.expiring = True
            viewer.send_json({"t": "s", "expires_in": round(max(0.0, viewer.deadline - now), 1)})
        if now >= next_heartbeat:
            next_heartbeat = now + HEARTBEAT_S
            viewer.send_json({"t": "hb", "ts": round(time.time(), 3)})


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    if websocket.application_state == WebSocketState.DISCONNECTED:
        return
    try:
        await websocket.close(code=code, reason=reason[:120])
    except Exception:
        pass


@router.websocket("/ws/live/{camera_id}")
async def live_socket(
    websocket: WebSocket,
    camera_id: int,
    session: AsyncSession = Depends(get_db_session),
):
    streaming = load_config().streaming
    origin = websocket.headers.get("origin")
    if not origin_allowed(origin, websocket.headers.get("host"), streaming.live_allowed_origins):
        logger.warning("Rejected live socket for camera %s from a disallowed origin", camera_id)
        await websocket.close(code=CLOSE_FORBIDDEN)  # before accept: HTTP 403
        return

    await websocket.accept()
    ticket = websocket.query_params.get("ticket", "")
    if not 32 <= len(ticket) <= 200:
        await _close(websocket, CLOSE_UNAUTHORIZED, "Stream ticket required")
        return
    try:
        payload = await asyncio.to_thread(redeem_ticket, ticket, camera_id, "live")
    except TicketError as exc:
        code = {503: CLOSE_UNAVAILABLE, 403: CLOSE_FORBIDDEN}.get(exc.status_code, CLOSE_UNAUTHORIZED)
        await _close(websocket, code, exc.detail)
        return

    user, code, reason = await validate_live_session(session, payload, camera_id)
    if user is None:
        await _close(websocket, code or CLOSE_UNAUTHORIZED, reason)
        return

    user_id, tenant_id, role = user.user_id, user.tenant_id, user.role
    ip = websocket.client.host if websocket.client else None
    stored_mode = await asyncio.to_thread(read_mode_preference, tenant_id, user_id)
    viewer = LiveViewer(
        websocket=websocket,
        user_id=user_id,
        tenant_id=tenant_id,
        camera_id=camera_id,
        role=role,
        mode=coerce_mode(role, stored_mode),
        deadline=_deadline(payload, streaming.live_session_max_hours),
    )
    # Queued first so the hello always precedes relay packets.
    viewer.send_json(
        {
            "t": "hello",
            "cam": camera_id,
            "role": role,
            "mode": viewer.mode,
            "modes": list(allowed_modes(role)),
            "names": viewer.names,
            "expires_in": round(max(0.0, viewer.deadline - time.monotonic()), 1),
            "max_fps": streaming.live_max_fps,
        }
    )
    limits = LiveLimits(
        per_camera=streaming.live_max_viewers_per_camera,
        per_process=streaming.live_max_viewers_per_process,
        per_user=streaming.live_max_sockets_per_user,
    )
    try:
        live_relay.hub.admit(viewer, limits)
    except LimitExceeded as exc:
        logger.info("Live viewer limit reached for camera %s: %s", camera_id, exc)
        await _close(websocket, CLOSE_LIMIT, str(exc))
        return

    await _audit(
        session, tenant_id=tenant_id, user_id=user_id, action="live.connect",
        camera_id=camera_id, details={"mode": viewer.mode, "origin": origin}, ip=ip,
    )
    tasks = [
        asyncio.create_task(viewer.run_sender(), name=f"live-send-{camera_id}"),
        asyncio.create_task(_receive(websocket, viewer), name=f"live-recv-{camera_id}"),
        asyncio.create_task(
            _supervise(session, viewer, payload, camera_id, float(streaming.live_revalidate_seconds)),
            name=f"live-supervise-{camera_id}",
        ),
    ]
    closed_wait = asyncio.create_task(viewer.closed.wait())
    try:
        await asyncio.wait([*tasks, closed_wait], return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        viewer.request_close(1000, "Client disconnected")
    finally:
        for task in [*tasks, closed_wait]:
            task.cancel()
        for task in [*tasks, closed_wait]:
            try:
                await task
            except (asyncio.CancelledError, WebSocketDisconnect, Exception):
                pass
        if viewer.close_code is None:
            viewer.request_close(1011, "Live relay stopped")
        await live_relay.hub.release(viewer)
        # Audit before sending a server-initiated close so the record is
        # written even if the peer tears the connection down immediately.
        audit_task = asyncio.create_task(
            _audit(
                session,
                tenant_id=tenant_id,
                user_id=user_id,
                action="live.disconnect",
                camera_id=camera_id,
                details={
                    "duration_s": round(time.monotonic() - viewer.connected_at, 1),
                    "code": viewer.close_code,
                    "reason": viewer.close_reason,
                    "frames_sent": viewer.sent_frames,
                    "frames_dropped": viewer.dropped_video,
                    "bytes": viewer.bytes_sent,
                },
                ip=ip,
            )
        )
        try:
            await asyncio.shield(audit_task)
        except asyncio.CancelledError:
            try:
                await audit_task
            except Exception:
                pass
            raise
        if viewer.close_code not in {1000, 1001, 1005, 1006}:
            await _close(websocket, viewer.close_code or 1000, viewer.close_reason)
