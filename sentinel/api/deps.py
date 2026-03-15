"""Shared API dependencies — database session, current user."""

from __future__ import annotations

from collections.abc import AsyncGenerator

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
_SECRET_KEY = "sentinel-dev-secret-change-in-production"
_ALGORITHM = "HS256"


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
    """Create a JWT access token."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "tenant_id": tenant_id,
        "role": role,
        "exp": datetime.now(timezone.utc) + timedelta(minutes=15),
    }
    return jwt.encode(payload, _SECRET_KEY, algorithm=_ALGORITHM)


def create_refresh_token(user_id: int) -> str:
    """Create a JWT refresh token."""
    from datetime import datetime, timedelta, timezone

    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
    }
    return jwt.encode(payload, _SECRET_KEY, algorithm=_ALGORITHM)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_security),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    """Dependency: extract and validate JWT, return current user."""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        payload = jwt.decode(credentials.credentials, _SECRET_KEY, algorithms=[_ALGORITHM])
        user_id = int(payload["sub"])
    except (JWTError, KeyError, ValueError):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")

    return user
