"""Authentication endpoints — login, refresh, me."""

from __future__ import annotations

import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    create_access_token,
    create_refresh_token,
    get_current_user,
    get_db_session,
)
from sentinel.models.user import User
from sentinel.utils.audit import log_audit
from sentinel.utils.security import verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Rate limiting: max 5 login attempts per IP per 60 seconds
_login_attempts: dict[str, list[float]] = defaultdict(list)
_MAX_ATTEMPTS = 5
_WINDOW_S = 60.0
_MAX_TRACKED_IPS = 10000  # cap dict size to prevent unbounded memory growth


def _check_rate_limit(client_ip: str) -> None:
    """Raise 429 if too many login attempts from this IP."""
    now = time.monotonic()
    cutoff = now - _WINDOW_S
    _login_attempts[client_ip] = [t for t in _login_attempts[client_ip] if t > cutoff]

    # Evict stale IPs to prevent unbounded dict growth
    if len(_login_attempts) > _MAX_TRACKED_IPS:
        stale = [ip for ip, times in _login_attempts.items() if not times]
        for ip in stale:
            del _login_attempts[ip]

    if len(_login_attempts[client_ip]) >= _MAX_ATTEMPTS:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again in 60 seconds.",
        )

    _login_attempts[client_ip].append(now)


class LoginRequest(BaseModel):
    email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: int
    email: str
    role: str
    tenant_id: int
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    session: AsyncSession = Depends(get_db_session),
):
    # Rate limit by client IP
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(client_ip)

    result = await session.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()

    if user is None or not verify_password(body.password, user.password_hash):
        # Audit failed login attempt
        if user is not None:
            await log_audit(
                session, user.tenant_id, user.id,
                action="login.failure", resource_type="auth",
                details={"email": body.email, "reason": "invalid_password"},
                ip_address=client_ip,
            )
            await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials"
        )

    # Audit successful login
    await log_audit(
        session, user.tenant_id, user.id,
        action="login.success", resource_type="auth",
        details={"email": body.email},
        ip_address=client_ip,
    )
    await session.commit()

    return TokenResponse(
        access_token=create_access_token(user.id, user.tenant_id, user.role),
        refresh_token=create_refresh_token(user.id),
    )


class RefreshRequest(BaseModel):
    refresh_token: str


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    body: RefreshRequest,
    session: AsyncSession = Depends(get_db_session),
):
    """Exchange a valid refresh token for a new access + refresh token pair."""
    from jose import JWTError, jwt as jose_jwt
    from sentinel.api.deps import _get_jwt_secret, _ALGORITHM

    try:
        payload = jose_jwt.decode(
            body.refresh_token, _get_jwt_secret(), algorithms=[_ALGORITHM]
        )
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    # Must be a refresh token, not an access token
    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is not a refresh token",
        )

    try:
        user_id = int(payload["sub"])
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    return TokenResponse(
        access_token=create_access_token(user.id, user.tenant_id, user.role),
        refresh_token=create_refresh_token(user.id),
    )


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)):
    return user
