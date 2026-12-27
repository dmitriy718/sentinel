"""Enterprise OIDC & SAML 2.0 Single Sign-On (SSO) API Router."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import secrets
import threading
import time
from typing import Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    create_access_token,
    create_refresh_token,
    get_current_user,
    get_db_session,
    set_auth_cookies,
    token_digest,
)
from sentinel.auth.sso import (
    OIDCClient,
    SSOAuthenticationError,
    consume_sso_replay_id,
    global_sso_manager,
    validate_sso_endpoint_url,
)
from sentinel.config import load_config
from sentinel.footage.policy import require_footage_owner
from sentinel.middleware.rate_limit import auth_limiter
from sentinel.models.auth_session import AuthSession
from sentinel.models.sso import SSOProvider
from sentinel.models.user import User
from sentinel.utils.audit import log_audit
from sentinel.utils.network import UnsafeURL
from sentinel.utils.security import encrypt_value, get_device_key

logger = logging.getLogger("sentinel.api.sso")

router = APIRouter(prefix="/api/sso", tags=["sso"])

SSO_STATE_TTL_SECONDS = 300
SSO_STATE_COOKIE_NAME = "sentinel_sso_state"
_MAX_CONSUMED_STATES = 10_000
_state_lock = threading.Lock()
_consumed_sso_states: dict[str, float] = {}


def _state_digest(state: str) -> str:
    return hashlib.sha256(state.encode("ascii")).hexdigest()


def _redirect_digest(redirect_uri: str) -> str:
    return hashlib.sha256(redirect_uri.encode("utf-8")).hexdigest()[:16]


def validate_sso_redirect_uri(redirect_uri: str, request: Request) -> str:
    """Restrict SSO redirect_uri to relative ``/...`` paths or same-origin URLs."""
    cleaned = (redirect_uri or "").strip()
    if not cleaned or len(cleaned) > 512 or any(ord(c) < 32 for c in cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid redirect_uri",
        )
    if cleaned.startswith("/"):
        if cleaned.startswith("//") or cleaned.startswith("/\\"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Protocol-relative redirect_uri is not allowed",
            )
        return cleaned

    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_uri must be a relative path or same-origin URL",
        )
    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_uri cannot contain credentials",
        )

    req_host = (request.headers.get("host") or request.url.netloc or "").strip().lower()
    target_netloc = parsed.netloc.lower()
    allowed_origins = {
        o.strip().rstrip("/").lower()
        for o in load_config().streaming.live_allowed_origins
        if o and o.strip()
    }
    target_origin = f"{parsed.scheme.lower()}://{target_netloc}"
    if target_netloc == req_host or target_origin in allowed_origins:
        return cleaned

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Cross-origin redirect_uri is not permitted",
    )


def issue_sso_state(
    provider_id: int,
    redirect_uri: str = "",
    *,
    now_ts: int | None = None,
) -> str:
    """Create an HMAC-signed SSO CSRF state bound to provider_id, timestamp, and redirect_uri."""
    ts = int(time.time()) if now_ts is None else int(now_ts)
    nonce = secrets.token_urlsafe(18)
    redir_hash = _redirect_digest(redirect_uri)
    payload = f"{int(provider_id)}:{ts}:{nonce}:{redir_hash}"
    sig = hmac.new(get_device_key(), payload.encode("ascii"), hashlib.sha256).hexdigest()
    token_raw = f"{payload}:{sig}".encode("ascii")
    return base64.urlsafe_b64encode(token_raw).decode("ascii").rstrip("=")


def verify_and_consume_sso_state(
    state_token: str | None,
    expected_provider_id: int,
    redirect_uri: str = "",
    *,
    require_redirect_match: bool = True,
) -> None:
    """Validate HMAC signature, 300s TTL, provider_id binding, and single-use replay protection."""
    if not state_token or not (16 <= len(state_token) <= 512):
        raise SSOAuthenticationError("Invalid or missing SSO state parameter")
    padded = state_token + ("=" * ((-len(state_token)) % 4))
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
        prov_s, ts_s, nonce, redir_hash, sig = decoded.split(":", 4)
        prov_id = int(prov_s)
        issued_ts = int(ts_s)
    except Exception as exc:
        raise SSOAuthenticationError("Malformed SSO state token") from exc

    payload = f"{prov_id}:{issued_ts}:{nonce}:{redir_hash}"
    expected_sig = hmac.new(
        get_device_key(), payload.encode("ascii"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        raise SSOAuthenticationError("SSO state HMAC verification failed")

    if prov_id != int(expected_provider_id):
        raise SSOAuthenticationError("SSO state provider mismatch")

    age = time.time() - float(issued_ts)
    if age < -30 or age > SSO_STATE_TTL_SECONDS:
        raise SSOAuthenticationError("SSO state token expired")

    if (require_redirect_match or redirect_uri) and not hmac.compare_digest(
        redir_hash, _redirect_digest(redirect_uri or "")
    ):
        raise SSOAuthenticationError("SSO state redirect_uri mismatch")

    consume_sso_replay_id(
        "sso_state",
        nonce,
        SSO_STATE_TTL_SECONDS + 60,
        local_cache=_consumed_sso_states,
        local_lock=_state_lock,
        max_entries=_MAX_CONSUMED_STATES,
        error_message="SSO state token already used",
    )


class ConfigureSSOProviderRequest(BaseModel):
    provider_type: Literal["oidc", "saml"] = Field(
        ..., description="Provider protocol: oidc or saml"
    )
    name: str = Field(..., min_length=1, max_length=100, description="Display name, e.g. Okta SSO")
    issuer_url: str | None = Field(None, max_length=255)
    client_id: str | None = Field(None, max_length=255)
    client_secret: str | None = Field(None, max_length=2048)
    authorization_endpoint: str | None = Field(None, max_length=255)
    token_endpoint: str | None = Field(None, max_length=255)
    userinfo_endpoint: str | None = Field(None, max_length=255)
    jwks_uri: str | None = Field(None, max_length=255)
    saml_metadata_url: str | None = Field(None, max_length=255)
    saml_entity_id: str | None = Field(None, max_length=255)
    saml_acs_url: str | None = Field(None, max_length=255)
    allowed_domains: list[str] | None = Field(
        None, description="Allowed email domains, e.g. ['corp.com']"
    )
    default_role: Literal["viewer", "admin"] = Field(
        "viewer",
        description=(
            "Default role assigned on JIT provisioning. Owners control footage "
            "and are never provisioned through SSO."
        ),
    )
    jit_provisioning_enabled: bool = Field(
        True, description="Enable Just-In-Time user provisioning"
    )
    is_enabled: bool = Field(True, description="Enable this SSO provider")


class SSOCallbackRequest(BaseModel):
    provider_id: int = Field(..., description="ID of SSO provider")
    state: str | None = Field(None, max_length=512, description="HMAC-bound SSO state")
    code: str | None = Field(None, max_length=2048, description="OIDC authorization code")
    code_verifier: str | None = Field(None, max_length=512, description="OIDC PKCE code_verifier")
    redirect_uri: str | None = Field(
        None, max_length=512, description="OIDC redirect URI matching auth request"
    )
    saml_response: str | None = Field(
        None, max_length=131072, description="Base64 encoded SAMLResponse XML"
    )


@router.get("/providers", summary="List SSO identity providers")
async def list_sso_providers(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List configured enterprise SSO identity providers for the current tenant."""
    res = await db.execute(
        select(SSOProvider).where(SSOProvider.tenant_id == current_user.tenant_id)
    )
    providers = res.scalars().all()

    return {
        "total": len(providers),
        "providers": [
            {
                "id": p.id,
                "provider_type": p.provider_type,
                "name": p.name,
                "issuer_url": p.issuer_url,
                "client_id": p.client_id,
                "allowed_domains": p.allowed_domains or [],
                "default_role": p.default_role,
                "jit_provisioning_enabled": p.jit_provisioning_enabled,
                "is_enabled": p.is_enabled,
            }
            for p in providers
        ],
    }


@router.post(
    "/providers",
    summary="Configure SSO identity provider",
    status_code=status.HTTP_201_CREATED,
)
async def configure_sso_provider(
    payload: ConfigureSSOProviderRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register an enterprise OIDC/SAML SSO provider (owner only)."""
    require_footage_owner(current_user)
    for field_name, raw_url in (
        ("issuer_url", payload.issuer_url),
        ("authorization_endpoint", payload.authorization_endpoint),
        ("token_endpoint", payload.token_endpoint),
        ("userinfo_endpoint", payload.userinfo_endpoint),
        ("jwks_uri", payload.jwks_uri),
        ("saml_metadata_url", payload.saml_metadata_url),
    ):
        if raw_url:
            try:
                await validate_sso_endpoint_url(raw_url)
            except UnsafeURL as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid {field_name}: {exc}",
                ) from exc
    if payload.saml_acs_url:
        acs_url = payload.saml_acs_url.strip()
        if acs_url.startswith("/"):
            if (
                acs_url.startswith("//")
                or acs_url.startswith("/\\")
                or any(ord(c) < 32 for c in acs_url)
            ):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid saml_acs_url: protocol-relative path is not allowed",
                )
        else:
            try:
                await validate_sso_endpoint_url(acs_url)
            except UnsafeURL as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid saml_acs_url: {exc}",
                ) from exc
    encrypted_secret = (
        encrypt_value(payload.client_secret, get_device_key())
        if payload.client_secret
        else None
    )
    provider = SSOProvider(
        tenant_id=current_user.tenant_id,
        provider_type=payload.provider_type.lower(),
        name=payload.name,
        issuer_url=payload.issuer_url,
        client_id=payload.client_id,
        client_secret=encrypted_secret,
        authorization_endpoint=payload.authorization_endpoint,
        token_endpoint=payload.token_endpoint,
        userinfo_endpoint=payload.userinfo_endpoint,
        jwks_uri=payload.jwks_uri,
        saml_metadata_url=payload.saml_metadata_url,
        saml_entity_id=payload.saml_entity_id,
        saml_acs_url=payload.saml_acs_url,
        allowed_domains=payload.allowed_domains,
        default_role=payload.default_role,
        jit_provisioning_enabled=payload.jit_provisioning_enabled,
        is_enabled=payload.is_enabled,
    )
    db.add(provider)
    await db.flush()
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="sso.provider_created",
        resource_type="sso_provider",
        resource_id=str(provider.id),
        details={"name": provider.name, "provider_type": provider.provider_type},
        ip_address=request.client.host if request.client else None,
    )
    await db.commit()
    await db.refresh(provider)

    return {
        "id": provider.id,
        "name": provider.name,
        "provider_type": provider.provider_type,
        "is_enabled": provider.is_enabled,
    }


@router.delete(
    "/providers/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete SSO identity provider",
)
async def delete_sso_provider(
    provider_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> None:
    """Delete an SSO identity provider (owner only)."""
    require_footage_owner(current_user)
    res = await db.execute(
        select(SSOProvider).where(
            SSOProvider.id == provider_id,
            SSOProvider.tenant_id == current_user.tenant_id,
        )
    )
    provider = res.scalar_one_or_none()
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO Provider {provider_id} not found",
        )
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="sso.provider_deleted",
        resource_type="sso_provider",
        resource_id=str(provider.id),
        details={"name": provider.name},
        ip_address=request.client.host if request.client else None,
    )
    await db.delete(provider)
    await db.commit()


@router.get("/authorize/{provider_id}", summary="Initiate SSO authorization flow")
async def initiate_sso_authorize(
    provider_id: int,
    request: Request,
    response: Response,
    redirect_uri: str = "/sso/callback",
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Generate the IdP authorization login redirect URL with PKCE challenge and HMAC-bound state."""
    await auth_limiter(request)
    validated_redirect = validate_sso_redirect_uri(redirect_uri, request)

    res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
    provider = res.scalar_one_or_none()
    if provider is None or not provider.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO Provider {provider_id} not found or disabled",
        )

    state = issue_sso_state(provider.id, validated_redirect)
    code_verifier, code_challenge = OIDCClient.generate_pkce_pair()

    if provider.provider_type == "saml":
        auth_url = provider.saml_acs_url or validated_redirect
    else:
        auth_url = OIDCClient.build_authorization_url(
            provider=provider,
            redirect_uri=validated_redirect,
            state=state,
            code_challenge=code_challenge,
        )

    config = load_config()
    secure = (config.environment == "production") or (request.url.scheme == "https")
    response.set_cookie(
        SSO_STATE_COOKIE_NAME,
        _state_digest(state),
        max_age=SSO_STATE_TTL_SECONDS,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/api/sso",
    )

    return {
        "provider_id": provider.id,
        "provider_name": provider.name,
        "authorization_url": auth_url,
        "state": state,
        "code_verifier": code_verifier,
    }


@router.post("/callback", summary="Process SSO callback and issue session token")
async def sso_callback(
    payload: SSOCallbackRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Exchange authorization code or signed SAMLResponse for Sentinel session tokens."""
    await auth_limiter(request)
    client_ip = request.client.host if request.client else "unknown"

    res = await db.execute(select(SSOProvider).where(SSOProvider.id == payload.provider_id))
    provider = res.scalar_one_or_none()
    if provider is None or not provider.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="SSO Provider not found or disabled",
        )

    validated_redirect = ""
    if payload.redirect_uri:
        validated_redirect = validate_sso_redirect_uri(payload.redirect_uri, request)

    try:
        cookie_state_digest = request.cookies.get(SSO_STATE_COOKIE_NAME) or ""
        if not payload.state or not cookie_state_digest:
            raise SSOAuthenticationError("Missing SSO state binding cookie")
        if not hmac.compare_digest(cookie_state_digest, _state_digest(payload.state)):
            raise SSOAuthenticationError("SSO state cookie mismatch")
        response.delete_cookie(SSO_STATE_COOKIE_NAME, path="/api/sso")
        verify_and_consume_sso_state(
            payload.state,
            provider.id,
            validated_redirect,
            require_redirect_match=(provider.provider_type == "oidc"),
        )
        if provider.provider_type == "oidc":
            if not payload.code:
                raise SSOAuthenticationError("Missing authorization code for OIDC provider")
            user, _link = await global_sso_manager.authenticate_oidc(
                db=db,
                provider=provider,
                code=payload.code,
                code_verifier=payload.code_verifier or "",
                redirect_uri=validated_redirect,
            )
        elif provider.provider_type == "saml":
            if not payload.saml_response:
                raise SSOAuthenticationError("Missing SAMLResponse payload for SAML provider")
            user, _link = await global_sso_manager.authenticate_saml(
                db=db,
                provider=provider,
                saml_response_b64=payload.saml_response,
            )
        else:
            raise SSOAuthenticationError("Unsupported SSO provider protocol")
    except Exception as exc:
        logger.warning(
            "SSO authentication failed for provider %s from %s: %s",
            provider.id,
            client_ip,
            type(exc).__name__,
        )
        await db.rollback()
        try:
            await log_audit(
                db,
                provider.tenant_id,
                None,
                action="sso.login.failure",
                resource_type="sso_provider",
                resource_id=str(provider.id),
                details={"provider_type": provider.provider_type},
                ip_address=client_ip,
            )
            await db.commit()
        except Exception:
            await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="SSO authentication failed",
        ) from None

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
    db.add(auth_session)
    await db.flush()
    await log_audit(
        db,
        user.tenant_id,
        user.id,
        action="sso.login.success",
        resource_type="sso_provider",
        resource_id=str(provider.id),
        details={"email": user.email, "provider_type": provider.provider_type},
        ip_address=client_ip,
    )
    await db.commit()

    access_token = create_access_token(
        user_id=user.id,
        tenant_id=user.tenant_id,
        role=user.role,
        token_version=user.token_version,
        is_platform_admin=user.is_platform_admin,
        session_id=auth_session.id,
    )
    refresh_token = create_refresh_token(
        user_id=user.id,
        session_id=auth_session.id,
        jti=refresh_jti,
    )
    set_auth_cookies(response, request, access_token, refresh_token)

    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "user": {
            "id": user.id,
            "email": user.email,
            "role": user.role,
            "tenant_id": user.tenant_id,
        },
    }


@router.get("/saml/metadata/{provider_id}", summary="Export SAML SP metadata XML")
async def get_saml_metadata(
    provider_id: int,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    """Download standard SAML 2.0 SP EntityDescriptor XML for IdP federation."""
    res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
    provider = res.scalar_one_or_none()
    if provider is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO Provider {provider_id} not found",
        )

    base_url = str(request.base_url).rstrip("/")
    entity_id = provider.saml_entity_id or f"{base_url}/api/sso/saml/metadata/{provider.id}"
    acs_url = provider.saml_acs_url or f"{base_url}/api/sso/callback"

    xml_metadata = global_sso_manager.saml.generate_sp_metadata(
        entity_id=entity_id,
        acs_url=acs_url,
    )
    return Response(content=xml_metadata, media_type="application/xml")
