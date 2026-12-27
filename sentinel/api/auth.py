"""Authentication endpoints — login, refresh, me."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from hmac import compare_digest

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_authenticated_user,
    get_db_session,
    token_digest,
)
from sentinel.config import load_config
from sentinel.models.auth_session import AuthSession
from sentinel.models.user import User
from sentinel.middleware.rate_limit import (
    _local_attempts,
    auth_limiter,
    clear_rate_limit,
    enforce_rate_limit,
)
from sentinel.services import session_revocation
from sentinel.utils.audit import log_audit
from sentinel.utils.security import verify_password_or_dummy

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Compatibility alias for older test fixtures; the limiter itself is shared.
_login_attempts = _local_attempts
_LOGIN_IP_LIMIT: tuple[int, int] = (20, 60)


class LoginRequest(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if (
            len(normalized) > 254
            or normalized.count("@") != 1
            or not all(normalized.split("@"))
        ):
            raise ValueError("Enter a valid email address")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password_size(cls, value: str) -> str:
        if not value or len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be between 1 and 72 UTF-8 bytes")
        return value


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    password_change_required: bool
    token_type: str = "bearer"


class UserResponse(BaseModel):
    id: int
    email: str
    role: str
    tenant_id: int
    is_active: bool
    is_platform_admin: bool
    password_change_required: bool

    model_config = ConfigDict(from_attributes=True)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db_session),
):
    client_ip = request.client.host if request.client else "unknown"
    await enforce_rate_limit(request, identity=body.email, ip_limit=_LOGIN_IP_LIMIT)

    result = await session.execute(select(User).where(User.email == body.email))
    user = result.scalar_one_or_none()

    if not verify_password_or_dummy(
        body.password, user.password_hash if user is not None else None
    ):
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
    if not user.is_active:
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
    config = load_config()
    now = datetime.now(timezone.utc)
    refresh_jti = secrets.token_urlsafe(32)
    auth_session = AuthSession(
        user_id=user.id,
        refresh_token_hash=token_digest(refresh_jti),
        user_agent=request.headers.get("user-agent", "")[:500] or None,
        ip_address=client_ip[:45],
        expires_at=now + timedelta(days=config.security.refresh_token_expire_days),
    )
    session.add(auth_session)
    await session.flush()
    await session.commit()
    await clear_rate_limit(request, identity=body.email)

    access_token = create_access_token(
            user.id,
            user.tenant_id,
            user.role,
            token_version=user.token_version,
            is_platform_admin=user.is_platform_admin,
            session_id=auth_session.id,
        )
    refresh_token_value = create_refresh_token(
        user.id, auth_session.id, refresh_jti
    )
    _set_auth_cookies(
        response, request, access_token, refresh_token_value
    )
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token_value,
        password_change_required=user.password_change_required,
    )


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


def _set_auth_cookies(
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


@router.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    request: Request,
    response: Response,
    body: RefreshRequest | None = Body(default=None),
    session: AsyncSession = Depends(get_db_session),
):
    """Rotate a valid refresh token and revoke the old value."""
    presented_token = (
        (body.refresh_token if body is not None else None)
        or request.cookies.get("sentinel_refresh")
    )
    payload = None
    decode_exc: HTTPException | None = None
    if presented_token:
        try:
            payload = decode_token(presented_token, expected_type="refresh")
        except HTTPException as exc:
            decode_exc = exc
    if presented_token and payload is not None:
        await auth_limiter(
            request,
            identity=token_digest(presented_token)[:12],
            limit_override=(15, 60),
        )
    else:
        await auth_limiter(request)
    if not presented_token:
        raise HTTPException(status_code=401, detail="Refresh token is required")
    if payload is None:
        raise decode_exc or HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    try:
        user_id = int(payload["sub"])
        session_id = int(payload["sid"])
        refresh_jti = str(payload["jti"])
    except (KeyError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
        )

    result = await session.execute(
        select(User, AuthSession)
        .join(AuthSession, AuthSession.user_id == User.id)
        .where(User.id == user_id, AuthSession.id == session_id)
    )
    row = result.one_or_none()
    user, auth_session = row if row is not None else (None, None)

    now = datetime.now(timezone.utc)
    expires_at = auth_session.expires_at if auth_session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if (
        user is None
        or not user.is_active
        or auth_session is None
        or auth_session.revoked_at is not None
        or expires_at is None
        or expires_at <= now
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )
    old_hash = token_digest(refresh_jti)
    if not compare_digest(auth_session.refresh_token_hash, old_hash):
        # Rotation replay detected: a previously rotated refresh token was reused
        # against a still-active session. Revoke the entire session immediately.
        auth_session.revoked_at = now
        await log_audit(
            session,
            user.tenant_id,
            user.id,
            action="auth.refresh_replay_detected",
            resource_type="auth_session",
            resource_id=str(auth_session.id),
            details={"session_id": auth_session.id},
            ip_address=request.client.host if request.client else None,
        )
        await session.commit()
        await session_revocation.publish_revocations_async([user.id])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )

    new_jti = secrets.token_urlsafe(32)
    new_hash = token_digest(new_jti)
    rotate_result = await session.execute(
        update(AuthSession)
        .where(
            AuthSession.id == auth_session.id,
            AuthSession.user_id == user.id,
            AuthSession.refresh_token_hash == old_hash,
            AuthSession.revoked_at.is_(None),
        )
        .values(refresh_token_hash=new_hash, last_used_at=now)
    )
    if rotate_result.rowcount != 1:
        await session.execute(
            update(AuthSession)
            .where(
                AuthSession.id == auth_session.id,
                AuthSession.user_id == user.id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await log_audit(
            session,
            user.tenant_id,
            user.id,
            action="auth.refresh_replay_detected",
            resource_type="auth_session",
            resource_id=str(auth_session.id),
            details={"session_id": auth_session.id, "reason": "concurrent_rotation"},
            ip_address=request.client.host if request.client else None,
        )
        await session.commit()
        await session_revocation.publish_revocations_async([user.id])
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired refresh token",
        )
    await session.commit()
    access_token = create_access_token(
            user.id,
            user.tenant_id,
            user.role,
            token_version=user.token_version,
            is_platform_admin=user.is_platform_admin,
            session_id=auth_session.id,
        )
    refresh_token_value = create_refresh_token(user.id, auth_session.id, new_jti)
    _set_auth_cookies(
        response, request, access_token, refresh_token_value
    )
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token_value,
        password_change_required=user.password_change_required,
    )


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    response: Response,
    body: RefreshRequest | None = Body(default=None),
    user: User = Depends(get_authenticated_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Revoke the active session (via refresh token/cookie or access token ``sid``)."""
    body_token = body.refresh_token if body is not None else None
    cookie_token = request.cookies.get("sentinel_refresh")
    presented_token = body_token or cookie_token
    from_cookie = body_token is None and cookie_token is not None
    session_ids_to_revoke: set[int] = set()
    claims = getattr(request.state, "token_payload", None) or {}
    access_sid = claims.get("sid")
    if access_sid is not None:
        try:
            session_ids_to_revoke.add(int(access_sid))
        except (TypeError, ValueError):
            pass

    if presented_token:
        payload = None
        try:
            payload = decode_token(presented_token, expected_type="refresh")
        except HTTPException:
            if not from_cookie:
                raise
        if payload is not None:
            try:
                session_id = int(payload["sid"])
                token_user_id = int(payload["sub"])
            except (KeyError, TypeError, ValueError):
                if not from_cookie:
                    raise HTTPException(status_code=401, detail="Invalid token payload")
            else:
                if token_user_id != user.id:
                    if not from_cookie:
                        raise HTTPException(status_code=401, detail="Invalid token subject")
                else:
                    session_ids_to_revoke.add(session_id)

    now = datetime.now(timezone.utc)
    if session_ids_to_revoke:
        result = await session.execute(
            select(AuthSession).where(
                AuthSession.id.in_(session_ids_to_revoke),
                AuthSession.user_id == user.id,
            )
        )
        changed = False
        for auth_session in result.scalars().all():
            if auth_session.revoked_at is None:
                auth_session.revoked_at = now
                changed = True
        if changed:
            await session.commit()
    else:
        user.token_version += 1
        await session.execute(
            update(AuthSession)
            .where(
                AuthSession.user_id == user.id,
                AuthSession.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await session.commit()

    await session_revocation.publish_revocations_async([user.id])
    response.delete_cookie("sentinel_access", path="/api")
    response.delete_cookie("sentinel_refresh", path="/api/auth")


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_authenticated_user)):
    return user


class AuthChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


@router.post("/change-password")
async def auth_change_password(
    body: AuthChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_authenticated_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Rate-limited password change endpoint under /api/auth/change-password."""
    from sentinel.api.settings import PasswordChangeRequest, change_password

    result = await change_password(
        body=PasswordChangeRequest(
            current_password=body.current_password,
            new_password=body.new_password,
        ),
        request=request,
        response=response,
        user=user,
        session=session,
    )
    await session_revocation.publish_revocations_async([user.id])
    return result
