"""Shared API dependencies — database session, current user, JWT."""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncGenerator
from pathlib import Path

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.models.base import get_engine, get_session
from sentinel.models.user import User

_engine = None
_security = HTTPBearer(auto_error=False)
_ALGORITHM = "HS256"

# JWT secret: derived from device machine-id (unique per device, stable across reboots)
# NOT a hardcoded string — each device gets a different key
_jwt_secret_cache: str | None = None


def reset_jwt_cache() -> None:
    """Reset JWT secret cache (used in tests)."""
    global _jwt_secret_cache
    _jwt_secret_cache = None


def _get_jwt_secret() -> str:
    """Derive a JWT signing secret from the device's machine-id.

    This ensures each device has a unique JWT secret without requiring
    manual configuration. Tokens from one device are not valid on another.
    """
    global _jwt_secret_cache
    if _jwt_secret_cache is not None:
        return _jwt_secret_cache

    try:
        machine_id = Path("/etc/machine-id").read_text().strip()
    except FileNotFoundError:
        machine_id = "sentinel-fallback-dev"

    _jwt_secret_cache = hashlib.sha256(
        f"sentinel-jwt-v1:{machine_id}".encode()
    ).hexdigest()
    return _jwt_secret_cache


def _get_engine():
    global _engine
    if _engine is None:
        config = load_config()
        _engine = get_engine(config.database.url, echo=config.database.echo)
    return _engine


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    """Dependency: yields an async database session."""
    engine = _get_engine()
    async for session in get_session(engine):
        yield session


def create_access_token(user_id: int, tenant_id: int, role: str) -> str:
    """Create a JWT access token (15 minute expiry)."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "tenant_id": tenant_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=_ALGORITHM)


def create_refresh_token(user_id: int) -> str:
    """Create a JWT refresh token (7 day expiry)."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, _get_jwt_secret(), algorithm=_ALGORITHM)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_security),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Dependency: extract and validate JWT, return current user."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        payload = jwt.decode(credentials.credentials, _get_jwt_secret(), algorithms=[_ALGORITHM])
        # Reject refresh tokens used as access tokens
        if payload.get("type") == "refresh":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Refresh tokens cannot be used for API access",
            )
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    return user


def require_write_access(user: User) -> User:
    """Raise 403 if user is a viewer (read-only role)."""
    if user.role == "viewer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Viewer role has read-only access",
        )
    return user
