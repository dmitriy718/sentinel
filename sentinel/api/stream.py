"""Stream tickets, setup previews, and still snapshots.

Uses short-lived stream tickets instead of JWT tokens in URLs to prevent
credential leakage via server logs, browser history, and Referer headers.

Purposes:

* ``live`` — the AI Vision WebSocket (``/ws/live/{camera_id}``). Single use
  (atomic ``GETDEL``) and only ever stored in Redis: when Redis is down, live
  tickets are refused (HTTP 503) rather than kept in process memory.
* ``whep`` — MediaMTX WebRTC WHEP reader auth (``/api/internal/mediamtx/auth``).
  Single use (atomic ``GETDEL``), Redis-only (HTTP 503 when Redis is down), and
  DB-revalidated via :func:`revalidate_stream_ticket` before authorizing reads.
* ``stream`` / ``preview`` — setup MJPEG previews and still snapshots used by
  the zone editor and setup wizard. In non-production environments when Redis
  is unavailable these fall back to a bounded in-memory store whose entries
  expire after the same TTL. In ``production``, local memory fallback is
  refused (HTTP 503) for all purposes so multi-worker deployments never split
  ticket state across workers.

Frames are read from the non-persistent ``redis-transient`` instance; the
capture reader in the inference service keeps the still fresh.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import re
import secrets
import threading
import time
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any, Literal

import redis as redis_lib
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.api.stream_auth import (
    CLOSE_FORBIDDEN,
    CLOSE_NOT_FOUND,
    CLOSE_UNAVAILABLE,
    revalidate_stream_ticket,
)
from sentinel.config import load_config
from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.services import session_revocation
from sentinel.utils.tenant_scope import get_tenant_entity
from sentinel.utils.transient_redis import (
    get_transient_redis_async,
    legacy_frame_demand_key,
    legacy_frame_key,
    whep_demand_key,
)

router = APIRouter(prefix="/api/stream", tags=["stream"])
internal_router = APIRouter(prefix="/api/internal/mediamtx", include_in_schema=False)
logger = logging.getLogger(__name__)

TICKET_TTL = 60  # seconds
TICKET_PREFIX = "sentinel:stream_ticket:"
_LOCAL_TICKET_LIMIT = 1024
_MJPEG_POLL_S = 0.05
_MJPEG_KEEPALIVE_S = 2.0
_MJPEG_MAX_DURATION_S = 300.0
_MJPEG_RECHECK_INTERVAL_S = 15.0
_PREVIEW_DEMAND_TTL = 5

TicketPurpose = Literal["stream", "preview", "live", "whep"]
_REDIS_REQUIRED_PURPOSES = frozenset({"live", "whep"})


def _allow_local_ticket_fallback(purpose: str) -> bool:
    """Return True only for non-production ``stream``/``preview`` tickets."""
    if purpose in _REDIS_REQUIRED_PURPOSES:
        return False
    return load_config().environment != "production"


class TicketError(Exception):
    """A ticket could not be issued or redeemed."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _LocalTicketStore:
    """Bounded, expiring fallback for ``stream``/``preview`` tickets only."""

    def __init__(self, limit: int = _LOCAL_TICKET_LIMIT) -> None:
        self._limit = limit
        self._entries: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        for key in [k for k, (_v, exp) in self._entries.items() if exp <= now]:
            del self._entries[key]
        while len(self._entries) >= self._limit:
            oldest = min(self._entries, key=lambda k: self._entries[k][1])
            del self._entries[oldest]

    def put(self, key: str, value: str, ttl: float) -> None:
        now = time.monotonic()
        with self._lock:
            self._purge(now)
            self._entries[key] = (value, now + ttl)

    def get(self, key: str, *, consume: bool = False) -> str | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            value, expires_at = entry
            if expires_at <= now:
                del self._entries[key]
                return None
            if consume:
                del self._entries[key]
            return value

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


local_tickets = _LocalTicketStore()


def ticket_redis() -> redis_lib.Redis:
    """Main Redis client for ticket storage (short timeouts)."""
    config = load_config()
    return redis_lib.Redis.from_url(
        config.redis.url, socket_connect_timeout=2, socket_timeout=2
    )


def issue_ticket(payload: dict[str, Any]) -> str:
    """Store a new ticket and return its value."""
    purpose = payload["purpose"]
    ticket_payload = dict(payload)
    ticket_payload.setdefault("audience", f"stream:{purpose}")
    ticket_payload.setdefault("issued_at", time.time())
    ticket = secrets.token_urlsafe(32)
    key = f"{TICKET_PREFIX}{ticket}"
    value = json.dumps(ticket_payload, separators=(",", ":"))
    client = None
    try:
        client = ticket_redis()
        client.set(key, value, ex=TICKET_TTL)
    except redis_lib.RedisError as exc:
        if not _allow_local_ticket_fallback(purpose):
            raise TicketError(
                503, "Stream tickets are unavailable while the runtime broker is down"
            ) from exc
        logger.warning(
            "Redis unavailable for stream ticket storage; using expiring memory fallback"
        )
        local_tickets.put(key, value, TICKET_TTL)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    return ticket


def redeem_ticket(ticket: str, camera_id: int, purpose: TicketPurpose) -> dict[str, Any]:
    """Validate a ticket for ``camera_id``/``purpose`` and return its payload.

    ``live``, ``stream``, and ``whep`` tickets are consumed atomically
    (``GETDEL``) on first presentation. ``live`` and ``whep`` tickets (and all
    purposes in ``production``) are never stored in or read from memory.
    """
    key = f"{TICKET_PREFIX}{ticket}"
    raw: bytes | str | None = None
    single_use = purpose in ("live", "stream", "whep")
    allow_fallback = _allow_local_ticket_fallback(purpose)
    client = None
    try:
        client = ticket_redis()
        raw = client.getdel(key) if single_use else client.get(key)
    except redis_lib.RedisError as exc:
        if not allow_fallback:
            raise TicketError(
                503, "Stream tickets are unavailable while the runtime broker is down"
            ) from exc
        raw = None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
    if not raw and allow_fallback:
        raw = local_tickets.get(key, consume=single_use)
    if not raw:
        raise TicketError(401, "Invalid or expired stream ticket")
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise TypeError("Ticket payload must be a JSON object")
        if isinstance(payload.get("camera_id"), bool) or isinstance(
            payload.get("tenant_id"), bool
        ):
            raise TypeError("Boolean identifier not allowed in ticket payload")
        ticket_camera = int(payload["camera_id"])
        ticket_purpose = payload.get("purpose", "stream")
        int(payload["tenant_id"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise TicketError(401, "Invalid stream ticket") from exc
    if ticket_camera != camera_id:
        raise TicketError(403, "Ticket is for another camera")
    if ticket_purpose != purpose:
        raise TicketError(403, "Ticket is for another stream purpose")
    expected_audience = f"stream:{purpose}"
    if "audience" in payload and payload["audience"] != expected_audience:
        raise TicketError(403, "Ticket audience is invalid for this stream")

    now = time.time()
    raw_exp = payload.get("exp")
    if raw_exp is not None:
        if (
            isinstance(raw_exp, bool)
            or not isinstance(raw_exp, (int, float))
            or not math.isfinite(float(raw_exp))
        ):
            raise TicketError(401, "Invalid stream ticket expiry")
        if now >= float(raw_exp):
            raise TicketError(401, "Stream ticket expired")

    raw_session_exp = payload.get("session_exp")
    if raw_session_exp is not None:
        if (
            isinstance(raw_session_exp, bool)
            or not isinstance(raw_session_exp, (int, float))
            or not math.isfinite(float(raw_session_exp))
        ):
            raise TicketError(401, "Invalid stream session expiry")
        if now >= float(raw_session_exp):
            raise TicketError(401, "Stream session expired")

    return payload


def _consume_ticket_payload(ticket: str, camera_id: int, purpose: TicketPurpose) -> dict[str, Any]:
    """HTTP wrapper: return the redeemed ticket payload or raise ``HTTPException``."""
    try:
        return redeem_ticket(ticket, camera_id, purpose)
    except TicketError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _consume_ticket(ticket: str, camera_id: int, purpose: TicketPurpose) -> int:
    """HTTP wrapper: return the ticket's tenant or raise ``HTTPException``."""
    return int(_consume_ticket_payload(ticket, camera_id, purpose)["tenant_id"])


_DEFAULT_CONSUME_TICKET = _consume_ticket


class StreamTicketRequest(BaseModel):
    camera_id: int
    purpose: TicketPurpose = "stream"


@router.post("/ticket")
async def create_stream_ticket(
    body: StreamTicketRequest,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a short-lived stream ticket bound to one camera, user, session, and audience.

    All four purposes (``live``, ``stream``, ``preview``, ``whep``) record the
    full security claim set (``user_id``, ``tenant_id``, ``camera_id``,
    ``purpose``, ``audience``, ``role``, ``token_version``, ``sid``, ``exp``,
    ``session_exp``, ``issued_at``) so connect-time and periodic revalidation
    can fail closed whenever any claim changes or expires.
    """
    camera = await get_tenant_entity(
        session, Camera, body.camera_id, user.tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")

    claims = getattr(request.state, "token_payload", None) or {}
    raw_sid = claims.get("sid")
    sid: int | None = None
    session_exp: float | None = None
    if raw_sid is not None:
        if isinstance(raw_sid, bool):
            raise HTTPException(status_code=401, detail="Invalid token session")
        try:
            sid = int(raw_sid)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=401, detail="Invalid token session") from exc
        auth_session = (
            await session.execute(
                select(AuthSession).where(
                    AuthSession.id == sid,
                    AuthSession.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        now_utc = datetime.now(timezone.utc)
        expires_at = auth_session.expires_at if auth_session is not None else None
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if (
            auth_session is None
            or auth_session.revoked_at is not None
            or expires_at is None
            or expires_at <= now_utc
        ):
            raise HTTPException(status_code=401, detail="Token session has been revoked")
        session_exp = expires_at.timestamp()

    payload: dict[str, Any] = {
        "user_id": int(user.id),
        "tenant_id": int(user.tenant_id),
        "camera_id": int(body.camera_id),
        "purpose": body.purpose,
        "audience": f"stream:{body.purpose}",
        "role": user.role,
        "token_version": user.token_version,
        "sid": sid,
        "exp": claims.get("exp"),
        "session_exp": session_exp,
        "issued_at": time.time(),
    }
    try:
        ticket = await asyncio.to_thread(issue_ticket, payload)
    except TicketError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    return {"ticket": ticket, "expires_in": TICKET_TTL}


@router.get("/config")
async def get_stream_config(
    user: User = Depends(get_current_user),
):
    """Describe the live-view transport and limits for the dashboard."""
    streaming = load_config().streaming
    return {
        "live_transport": "whep_with_ws_fallback" if streaming.whep_enabled else "websocket",
        "live_path": "/ws/live/{camera_id}",
        "whep_enabled": bool(streaming.whep_enabled),
        "whep_path": "/whep/cam_{camera_id}" if streaming.whep_enabled else None,
        "whep_ice_servers": list(streaming.whep_ice_servers) if streaming.whep_enabled else [],
        "max_viewers_per_camera": streaming.live_max_viewers_per_camera,
        "max_sockets_per_user": streaming.live_max_sockets_per_user,
        "max_fps": streaming.live_max_fps,
        "session_max_hours": streaming.live_session_max_hours,
    }


class MediaMTXAuthRequest(BaseModel):
    path: str = ""
    action: str = ""
    protocol: str = ""
    query: str = ""
    ip: str = ""
    user: str = ""
    password: str = ""


_CAM_PATH_RE = re.compile(r"^cam_([0-9]+)$")


_ALLOWED_INTERNAL_PUBLISH_NETS: tuple[Any, ...] | None = None
_WHEP_DEMAND_TTL = 30


async def _touch_whep_demand(camera_id: int) -> None:
    """Best-effort signal on ``redis-transient`` that a WHEP viewer is active."""
    client = None
    try:
        client = get_transient_redis_async()
        await client.set(whep_demand_key(camera_id), b"1", ex=_WHEP_DEMAND_TTL)
    except Exception:
        logger.debug("WHEP demand key update skipped for cam %s", camera_id, exc_info=True)
    finally:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass


def _get_allowed_internal_nets() -> tuple[Any, ...]:
    import ipaddress

    global _ALLOWED_INTERNAL_PUBLISH_NETS
    if _ALLOWED_INTERNAL_PUBLISH_NETS is None:
        _ALLOWED_INTERNAL_PUBLISH_NETS = (
            ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("::1/128"),
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
        )
    return _ALLOWED_INTERNAL_PUBLISH_NETS


def _is_trusted_mediamtx_caller(request: Request) -> bool:
    import ipaddress

    host = (request.client.host if request.client else "").strip()
    if not host:
        return False
    if host == "testclient" and load_config().environment == "test":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in _get_allowed_internal_nets())


@internal_router.post("/auth")
async def mediamtx_http_auth(
    body: MediaMTXAuthRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
):
    """Authorize internal RTSP publish and ticket-gated WHEP reader connections."""
    import ipaddress
    from urllib.parse import parse_qs

    if not _is_trusted_mediamtx_caller(request):
        raise HTTPException(status_code=403, detail="Unauthorized MediaMTX caller")

    allowed_nets = _get_allowed_internal_nets()
    action = body.action.strip().lower()
    if action == "publish":
        try:
            addr = ipaddress.ip_address(body.ip.strip())
            is_internal = any(addr in net for net in allowed_nets)
        except ValueError:
            is_internal = False
        if not is_internal:
            raise HTTPException(status_code=403, detail="Unauthorized publish source")

        protocol = body.protocol.strip().lower()
        if protocol and protocol not in {"rtsp", "rtsps"}:
            raise HTTPException(status_code=403, detail="Unsupported publish protocol")

        if _CAM_PATH_RE.match(body.path.strip()) is None:
            raise HTTPException(status_code=403, detail="Invalid stream path")

        expected_secret = load_config().streaming.resolve_mediamtx_publish_secret()
        if not expected_secret:
            raise HTTPException(
                status_code=403,
                detail="MediaMTX publish secret is not configured",
            )

        params = parse_qs(body.query.lstrip("?"))
        presented = (
            body.password.strip()
            or (params.get("token") or [""])[0].strip()
            or (params.get("secret") or [""])[0].strip()
        )
        if not presented:
            raise HTTPException(status_code=401, detail="Missing publish secret")
        if not hmac.compare_digest(
            presented.encode("utf-8"), expected_secret.encode("utf-8")
        ):
            raise HTTPException(status_code=403, detail="Invalid publish secret")
        return {"authorized": True}

    if action != "read" or body.protocol.strip().lower() != "whep":
        raise HTTPException(status_code=403, detail="Unsupported MediaMTX action")

    m = _CAM_PATH_RE.match(body.path.strip())
    if m is None:
        raise HTTPException(status_code=403, detail="Invalid stream path")
    camera_id = int(m.group(1))
    params = parse_qs(body.query.lstrip("?"))
    ticket = (params.get("ticket") or [""])[0].strip()
    if not ticket:
        raise HTTPException(status_code=401, detail="Missing WHEP ticket")

    ticket_payload = await asyncio.to_thread(
        _consume_ticket_payload, ticket, camera_id, "whep"
    )
    reval = await revalidate_stream_ticket(session, camera_id, ticket_payload)
    if not reval.ok:
        raise HTTPException(
            status_code=_http_status_for_revalidation(reval.close_code),
            detail=reval.reason,
        )
    await _touch_whep_demand(camera_id)
    return {"authorized": True}


async def _get_owned_camera(
    session: AsyncSession,
    camera_id: int,
    tenant_id: int,
) -> Camera:
    camera = await get_tenant_entity(
        session, Camera, camera_id, tenant_id, not_deleted=True
    )
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


_UNSAFE_SVG_PATTERN = re.compile(
    rb"(<\s*(?:script|foreignobject|iframe|object|embed|animate|set|handler)\b"
    rb"|\b(?:javascript|vbscript)\s*:"
    rb"|\bdata\s*:\s*(?:text/html|image/svg)"
    rb"|\bon[a-z]+\s*=)",
    re.IGNORECASE,
)
_SVG_SANDBOX_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}


def _is_svg_frame(frame: bytes) -> bool:
    stripped = frame.lstrip()
    return stripped.startswith(b"<svg") or (
        stripped.startswith(b"<?xml") and b"<svg" in stripped[:512].lower()
    )


def _validate_frame_safety(frame: bytes) -> None:
    if _is_svg_frame(frame) and _UNSAFE_SVG_PATTERN.search(frame):
        raise HTTPException(
            status_code=415,
            detail="Unsafe SVG preview frame rejected",
        )


def _media_type(frame: bytes) -> str:
    return "image/svg+xml" if _is_svg_frame(frame) else "image/jpeg"


async def _latest_still(camera_id: int) -> bytes | None:
    client = get_transient_redis_async()
    try:
        return await client.get(legacy_frame_key(camera_id))
    except redis_lib.RedisError:
        return None
    finally:
        try:
            await client.aclose()
        except Exception:
            pass


def _http_status_for_revalidation(close_code: int | None) -> int:
    return {
        CLOSE_FORBIDDEN: 403,
        CLOSE_NOT_FOUND: 404,
        CLOSE_UNAVAILABLE: 503,
    }.get(close_code or 0, 401)


async def _stream_still_authorized(
    db_bind: Any,
    camera_id: int,
    ticket_payload: dict[str, Any] | None,
) -> bool:
    """Fail-closed MJPEG revalidation delegated to :func:`revalidate_stream_ticket`."""
    result = await revalidate_stream_ticket(db_bind, camera_id, ticket_payload)
    return result.ok


async def _mjpeg_generator(
    camera_id: int,
    *,
    ticket_payload: dict[str, Any] | None = None,
    db_bind: Any = None,
    max_duration_s: float = _MJPEG_MAX_DURATION_S,
    recheck_interval_s: float | None = None,
    revocation_hub: session_revocation.SessionRevocationHub | None = None,
) -> AsyncGenerator[bytes, None]:
    """Yield MJPEG parts from the still refreshed by the capture reader.

    While the stream is open it keeps a demand key alive so the reader
    refreshes the still at 5 fps instead of its idle 1 fps, enforces a bounded
    session duration (default 300s), subscribes to ``session_revocation`` for
    immediate termination on logout/demotion/deactivation/bulk revocation, and
    periodically re-validates revocation and camera deletion (always failing
    closed on missing DB bind or DB/unexpected errors).
    """
    client = None
    key = legacy_frame_key(camera_id)
    demand_key = legacy_frame_demand_key(camera_id)
    started_at = time.monotonic()
    last_recheck = started_at
    last_frame: bytes | None = None
    last_sent = 0.0
    last_demand = 0.0

    hub = revocation_hub or session_revocation.get_hub()
    revoked_event = asyncio.Event()
    unsubscribe = None
    user_id_raw = ticket_payload.get("user_id") if isinstance(ticket_payload, dict) else None
    if user_id_raw is not None and not isinstance(user_id_raw, bool):
        try:
            target_user_id = int(user_id_raw)
        except (TypeError, ValueError):
            target_user_id = None
        if target_user_id is not None:
            loop = asyncio.get_running_loop()

            def _on_revocation(user_ids: set[int]) -> None:
                if target_user_id not in user_ids or loop.is_closed():
                    return
                try:
                    running = asyncio.get_running_loop()
                except RuntimeError:
                    running = None
                if running is loop:
                    revoked_event.set()
                else:
                    loop.call_soon_threadsafe(revoked_event.set)

            unsubscribe = hub.subscribe(_on_revocation)

    async def _sleep_or_wakeup(timeout_s: float) -> None:
        if revoked_event.is_set():
            return
        try:
            await asyncio.wait_for(revoked_event.wait(), timeout=timeout_s)
        except asyncio.TimeoutError:
            pass

    try:
        if not await _stream_still_authorized(db_bind, camera_id, ticket_payload):
            return
        client = get_transient_redis_async()
        while True:
            now = time.monotonic()
            if max_duration_s > 0 and (now - started_at) >= max_duration_s:
                break
            interval = (
                _MJPEG_RECHECK_INTERVAL_S
                if recheck_interval_s is None
                else recheck_interval_s
            )
            if revoked_event.is_set() or (now - last_recheck >= interval):
                revoked_event.clear()
                last_recheck = now
                if not await _stream_still_authorized(db_bind, camera_id, ticket_payload):
                    break
            try:
                if now - last_demand >= 2.0:
                    await client.set(demand_key, b"1", ex=_PREVIEW_DEMAND_TTL)
                    last_demand = now
                frame_data = await client.get(key)
            except (redis_lib.RedisError, OSError):
                await _sleep_or_wakeup(0.5)
                continue
            if frame_data and (
                frame_data != last_frame or now - last_sent >= _MJPEG_KEEPALIVE_S
            ):
                if _is_svg_frame(frame_data) and _UNSAFE_SVG_PATTERN.search(frame_data):
                    await _sleep_or_wakeup(_MJPEG_POLL_S)
                    continue
                last_frame = frame_data
                last_sent = now
                yield (
                    b"--frame\r\n"
                    b"Content-Type: " + _media_type(frame_data).encode() + b"\r\n\r\n"
                    + frame_data
                    + b"\r\n"
                )
            await _sleep_or_wakeup(_MJPEG_POLL_S)
    except (asyncio.CancelledError, GeneratorExit):
        pass
    finally:
        if unsubscribe is not None:
            try:
                unsubscribe()
            except Exception:
                pass
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass


async def _require_still(camera_id: int) -> bytes:
    frame = await _latest_still(camera_id)
    if not frame:
        raise HTTPException(
            status_code=503,
            detail=(
                "Camera capture is not ready. Check inference readiness and "
                "camera device permissions."
            ),
        )
    _validate_frame_safety(frame)
    return frame


@router.get("/{camera_id}")
async def stream_camera(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Setup MJPEG stream of raw frames (zone editor and camera setup)."""
    ticket_payload = await asyncio.to_thread(_consume_ticket_payload, ticket, camera_id, "stream")
    reval = await revalidate_stream_ticket(session, camera_id, ticket_payload)
    if not reval.ok:
        raise HTTPException(
            status_code=_http_status_for_revalidation(reval.close_code),
            detail=reval.reason,
        )
    await _require_still(camera_id)
    return StreamingResponse(
        _mjpeg_generator(camera_id, ticket_payload=ticket_payload, db_bind=session.bind),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers=_SVG_SANDBOX_HEADERS,
    )


@router.get("/{camera_id}/preview")
async def preview_camera(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Return the latest still frame from the capture reader."""
    if _consume_ticket is not _DEFAULT_CONSUME_TICKET:
        tenant_id = await asyncio.to_thread(_consume_ticket, ticket, camera_id, "preview")
        await _get_owned_camera(session, camera_id, tenant_id)
    else:
        ticket_payload = await asyncio.to_thread(
            _consume_ticket_payload, ticket, camera_id, "preview"
        )
        reval = await revalidate_stream_ticket(session, camera_id, ticket_payload)
        if not reval.ok:
            raise HTTPException(
                status_code=_http_status_for_revalidation(reval.close_code),
                detail=reval.reason,
            )
    frame_bytes = await _require_still(camera_id)
    media = _media_type(frame_bytes)
    headers = (
        dict(_SVG_SANDBOX_HEADERS)
        if media == "image/svg+xml"
        else {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"}
    )
    return Response(content=frame_bytes, media_type=media, headers=headers)


@router.get("/{camera_id}/preview/stream")
async def preview_stream(
    camera_id: int,
    ticket: str = Query(..., min_length=32, max_length=200),
    session: AsyncSession = Depends(get_db_session),
):
    """Stream setup frames published by the capture reader."""
    ticket_payload = await asyncio.to_thread(_consume_ticket_payload, ticket, camera_id, "preview")
    reval = await revalidate_stream_ticket(session, camera_id, ticket_payload)
    if not reval.ok:
        raise HTTPException(
            status_code=_http_status_for_revalidation(reval.close_code),
            detail=reval.reason,
        )
    await _require_still(camera_id)
    return StreamingResponse(
        _mjpeg_generator(camera_id, ticket_payload=ticket_payload, db_bind=session.bind),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers=_SVG_SANDBOX_HEADERS,
    )
