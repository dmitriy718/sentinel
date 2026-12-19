"""Shared fail-closed stream authorization revalidator for MJPEG and WebSocket live streams.

Both ``sentinel/api/stream.py`` (MJPEG/preview/WHEP) and ``sentinel/api/live.py``
(WebSocket live relay) delegate connect-time and periodic/revocation-triggered
revalidation here so that security policy is enforced uniformly and EVERY
database or unexpected failure fails closed.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.models.auth_session import AuthSession
from sentinel.models.camera import Camera
from sentinel.models.user import User
from sentinel.utils.tenant_scope import get_tenant_entity

logger = logging.getLogger(__name__)

# Application-level close codes aligned with sentinel.services.live_relay.
CLOSE_REVOKED = 4401
CLOSE_FORBIDDEN = 4403
CLOSE_NOT_FOUND = 4404
CLOSE_UNAVAILABLE = 4503


@dataclass(frozen=True, slots=True)
class StreamRevalidationResult:
    """Outcome of a fail-closed stream ticket revalidation check."""

    ok: bool
    close_code: int | None
    reason: str
    role: str | None = None
    user_id: int | None = None
    tenant_id: int | None = None


def _as_utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _parse_int(value: Any, *, min_value: int = 1) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= min_value else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped or not stripped.isdigit():
            return None
        parsed = int(stripped)
        return parsed if parsed >= min_value else None
    return None


def _parse_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    parsed = float(value)
    if not math.isfinite(parsed):
        return None
    return parsed


async def revalidate_stream_ticket(
    db_bind_or_session: Any,
    camera_id: int,
    ticket_payload: dict[str, Any] | None,
    *,
    now_ts: float | None = None,
    require_role: bool = False,
) -> StreamRevalidationResult:
    """Fail-closed revalidation of a stream ticket against current DB state.

    Accepts either an open :class:`AsyncSession`, an :class:`async_sessionmaker`,
    or an async SQLAlchemy engine/connection bind.

    NEVER fails open:
    * ``db_bind_or_session is None`` -> ``ok=False, close_code=CLOSE_UNAVAILABLE``
    * Any database, SQLAlchemy, or unexpected exception -> logs warning with
      traceback and returns ``ok=False, close_code=CLOSE_UNAVAILABLE``.
    """
    if db_bind_or_session is None:
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_UNAVAILABLE,
            reason="Authorization database unavailable",
        )

    if not isinstance(ticket_payload, dict) or not ticket_payload:
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_REVOKED,
            reason="Invalid stream ticket",
        )

    cam_id = _parse_int(camera_id, min_value=1)
    user_id = _parse_int(ticket_payload.get("user_id"), min_value=1)
    tenant_id = _parse_int(ticket_payload.get("tenant_id"), min_value=1)
    ticket_token_version = _parse_int(ticket_payload.get("token_version"), min_value=0)
    if (
        cam_id is None
        or user_id is None
        or tenant_id is None
        or ticket_token_version is None
    ):
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_REVOKED,
            reason="Invalid stream ticket",
        )

    if "camera_id" in ticket_payload and ticket_payload["camera_id"] is not None:
        payload_cam_id = _parse_int(ticket_payload["camera_id"], min_value=1)
        if payload_cam_id is None:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Invalid stream ticket",
            )
        if payload_cam_id != cam_id:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_FORBIDDEN,
                reason="Ticket is for another camera",
            )

    raw_role = ticket_payload.get("role")
    if raw_role is None:
        if require_role:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Invalid stream ticket",
            )
        ticket_role: str | None = None
    elif isinstance(raw_role, str) and raw_role.strip():
        ticket_role = raw_role
    else:
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_REVOKED,
            reason="Invalid stream ticket",
        )

    now = time.time() if now_ts is None else _parse_finite_float(now_ts)
    if now is None:
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_UNAVAILABLE,
            reason="Authorization clock invalid",
        )
    now_utc = datetime.fromtimestamp(now, tz=timezone.utc)

    raw_exp = ticket_payload.get("exp")
    if raw_exp is not None:
        exp_ts = _parse_finite_float(raw_exp)
        if exp_ts is None:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Invalid stream ticket",
            )
        if exp_ts <= now:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Stream ticket expired",
            )

    raw_session_exp = ticket_payload.get("session_exp")
    if raw_session_exp is not None:
        session_exp_ts = _parse_finite_float(raw_session_exp)
        if session_exp_ts is None:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Invalid stream ticket",
            )
        if session_exp_ts <= now:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Session expired",
            )

    raw_sid = ticket_payload.get("sid")
    sid_int: int | None = None
    if raw_sid is not None:
        sid_int = _parse_int(raw_sid, min_value=1)
        if sid_int is None:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Invalid stream ticket",
            )

    async def _check_db(db: AsyncSession) -> StreamRevalidationResult:
        user = (
            await db.execute(select(User).where(User.id == user_id))
        ).scalar_one_or_none()
        if user is None or not user.is_active:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Account is not active",
            )
        if user.tenant_id != tenant_id:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_FORBIDDEN,
                reason="Camera belongs to another organization",
            )
        if user.password_change_required:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Password change required",
            )
        if user.token_version != ticket_token_version:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Session was signed out",
            )
        if ticket_role is not None and user.role != ticket_role:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_REVOKED,
                reason="Role changed; reconnecting",
                role=user.role,
                user_id=user.id,
                tenant_id=user.tenant_id,
            )
        if sid_int is not None:
            auth_session = (
                await db.execute(
                    select(AuthSession).where(
                        AuthSession.id == sid_int,
                        AuthSession.user_id == user.id,
                    )
                )
            ).scalar_one_or_none()
            expires_at = (
                _as_utc(auth_session.expires_at) if auth_session is not None else None
            )
            if (
                auth_session is None
                or auth_session.revoked_at is not None
                or expires_at is None
                or expires_at <= now_utc
            ):
                return StreamRevalidationResult(
                    ok=False,
                    close_code=CLOSE_REVOKED,
                    reason="Session was signed out",
                )

        camera = await get_tenant_entity(
            db, Camera, cam_id, tenant_id, not_deleted=True
        )
        if camera is None:
            return StreamRevalidationResult(
                ok=False,
                close_code=CLOSE_NOT_FOUND,
                reason="Camera not found",
            )

        return StreamRevalidationResult(
            ok=True,
            close_code=None,
            reason="",
            role=user.role,
            user_id=user.id,
            tenant_id=user.tenant_id,
        )

    try:
        if isinstance(db_bind_or_session, AsyncSession):
            try:
                db_bind_or_session.expire_all()
                return await _check_db(db_bind_or_session)
            finally:
                try:
                    await db_bind_or_session.rollback()
                except Exception:
                    logger.debug(
                        "Rollback failed after stream revalidation for camera %s",
                        cam_id,
                        exc_info=True,
                    )
        maker = (
            db_bind_or_session
            if isinstance(db_bind_or_session, async_sessionmaker)
            else async_sessionmaker(bind=db_bind_or_session, expire_on_commit=False)
        )
        async with maker() as db:
            return await _check_db(db)
    except Exception:
        logger.warning(
            "Stream authorization revalidation failed for camera %s; failing closed",
            cam_id,
            exc_info=True,
        )
        return StreamRevalidationResult(
            ok=False,
            close_code=CLOSE_UNAVAILABLE,
            reason="Authorization service unavailable",
        )
