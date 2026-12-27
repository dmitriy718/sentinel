"""Shared API dependencies — database session, current user, JWT."""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Coroutine

from starlette.requests import HTTPConnection
from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.capabilities import capability_manifest
from sentinel.models.base import get_engine, get_session
from sentinel.models.auth_session import AuthSession
from sentinel.models.user import User
from sentinel.utils.security import get_or_create_secret

_engine = None
_security = HTTPBearer(auto_error=False)
_ALGORITHM = "HS256"

# JWT secret: derived from device machine-id (unique per device, stable across reboots)
# NOT a hardcoded string — each device gets a different key
_jwt_secret_cache: str | None = None


def require_ready_capability(
    key: str,
) -> Callable[[], Coroutine[Any, Any, None]]:
    """Fail closed when an optional product capability is not ready."""

    async def dependency() -> None:
        manifest = capability_manifest(load_config())
        capability = next(
            (
                item
                for item in manifest["capabilities"]
                if item["key"] == key
            ),
            None,
        )
        if capability is None or not capability["ready"]:
            reason = (
                capability.get("reason")
                if capability is not None
                else "Capability is not recognized by this runtime"
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=reason or f"{key} is not ready on this installation",
            )

    return dependency


def reset_jwt_cache() -> None:
    """Reset JWT secret cache (used in tests)."""
    global _jwt_secret_cache
    _jwt_secret_cache = None


def _get_jwt_secret() -> str:
    """Load the installation-specific persistent JWT signing secret."""
    global _jwt_secret_cache
    if _jwt_secret_cache is not None:
        return _jwt_secret_cache

    _jwt_secret_cache = get_or_create_secret("jwt-signing.key").decode("ascii")
    return _jwt_secret_cache


def _get_engine():
    global _engine
    if _engine is None:
        config = load_config()
        _engine = get_engine(config.database.url, echo=config.database.echo)
    return _engine


async def get_db_session(request: HTTPConnection) -> AsyncGenerator[AsyncSession, None]:
    """Dependency: yields an async database session (HTTP requests and WebSockets)."""
    engine = getattr(request.app.state, "engine", None) or _get_engine()
    async for session in get_session(engine):
        yield session


def create_access_token(
    user_id: int,
    tenant_id: int,
    role: str,
    *,
    token_version: int = 1,
    is_platform_admin: bool = False,
    session_id: int | None = None,
) -> str:
    """Create a short-lived access token."""
    config = load_config()
    payload = {
        "sub": str(user_id),
        "tenant_id": tenant_id,
        "role": role,
        "type": "access",
        "token_version": token_version,
        "platform_admin": is_platform_admin,
        "jti": secrets.token_urlsafe(24),
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc)
        + timedelta(minutes=config.security.access_token_expire_minutes),
    }
    if session_id is not None:
        payload["sid"] = session_id
    return jwt.encode(payload, _get_jwt_secret(), algorithm=_ALGORITHM)


def create_refresh_token(user_id: int, session_id: int, jti: str) -> str:
    """Create a refresh token bound to a persisted revocable session."""
    config = load_config()
    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "sid": session_id,
        "jti": jti,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc)
        + timedelta(days=config.security.refresh_token_expire_days),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=_ALGORITHM)


def decode_token(token: str, *, expected_type: str | None = None) -> dict[str, Any]:
    """Decode a JWT and optionally enforce its token type."""
    try:
        payload = jwt.decode(
            token,
            _get_jwt_secret(),
            algorithms=[_ALGORITHM],
            options={"require": ["exp", "sub", "type"]},
        )
    except jwt.InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token"
        ) from exc
    if expected_type is not None and payload.get("type") != expected_type:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Token is not a {expected_type} token",
        )
    return payload


async def get_authenticated_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_security),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Validate a session without granting access beyond password recovery."""
    token = (
        credentials.credentials
        if credentials is not None
        else request.cookies.get("sentinel_access")
    )
    if token is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        payload = decode_token(token, expected_type="access")
        user_id = int(payload["sub"])
    except (KeyError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
    if payload.get("token_version") != user.token_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked"
        )
    session_id = payload.get("sid")
    if session_id is not None:
        try:
            parsed_session_id = int(session_id)
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid token session",
            )
        auth_result = await session.execute(
            select(AuthSession).where(
                AuthSession.id == parsed_session_id,
                AuthSession.user_id == user.id,
            )
        )
        auth_session = auth_result.scalar_one_or_none()
        expires_at = (
            auth_session.expires_at if auth_session is not None else None
        )
        if expires_at is not None and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if (
            auth_session is None
            or auth_session.revoked_at is not None
            or expires_at is None
            or expires_at <= datetime.now(timezone.utc)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token session has been revoked",
            )

    # Live-view tickets bind the socket to this token's version, session and
    # expiry, so keep the validated claims for the request.
    request.state.token_payload = payload
    return user


async def get_current_user(
    user: User = Depends(get_authenticated_user),
) -> User:
    """Return a fully activated user or enforce the initial password change."""
    if user.password_change_required:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "password_change_required",
                "message": "Change the temporary password before using Sentinel",
            },
        )
    return user


def require_write_access(user: User) -> User:
    """Raise 403 if user is a viewer (read-only role)."""
    if user.role == "viewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Viewer role has read-only access",
        )
    return user


def require_owner(user: User) -> User:
    """Reserve destructive tenant operations for owners and platform admins."""
    if not user.is_active or (user.role != "owner" and not user.is_platform_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Owner access required"
        )
    return user


def require_owner_or_admin(user: User) -> User:
    """Require an active tenant owner, tenant admin, or platform administrator."""
    if not user.is_active or (
        user.role not in {"owner", "admin"} and not user.is_platform_admin
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner or administrator access required",
        )
    return user


def require_strict_owner(user: User) -> User:
    """Require an active tenant owner (explicitly excludes tenant/platform admins)."""
    if user.role != "owner" or not user.is_active or user.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Strict tenant owner access required",
        )
    return user


def require_platform_admin(user: User) -> User:
    """Enforce the installation-wide administration boundary."""
    if not user.is_active or not user.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform administrator access required",
        )
    return user


def token_digest(value: str) -> str:
    """Return a non-reversible digest suitable for refresh-token storage."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def set_auth_cookies(
    response: Response,
    request: Request,
    access_token: str,
    refresh_token: str,
) -> None:
    """Set same-site HttpOnly cookies for browser clients."""
    config = load_config()
    secure = (config.environment == "production") or (request.url.scheme == "https")
    response.set_cookie(
        "sentinel_access",
        access_token,
        max_age=config.security.access_token_expire_minutes * 60,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/api",
    )
    response.set_cookie(
        "sentinel_refresh",
        refresh_token,
        max_age=config.security.refresh_token_expire_days * 86400,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/api/auth",
    )
