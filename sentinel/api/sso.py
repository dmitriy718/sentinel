"""Enterprise OIDC & SAML 2.0 Single Sign-On (SSO) API Router."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    create_access_token,
    create_refresh_token,
    get_current_user,
    get_db_session,
    token_digest,
)
from sentinel.auth.sso import OIDCClient, global_sso_manager
from sentinel.footage.policy import require_footage_owner
from sentinel.models.auth_session import AuthSession
from sentinel.models.sso import SSOProvider
from sentinel.models.user import User

router = APIRouter(prefix="/api/sso", tags=["sso"])


class ConfigureSSOProviderRequest(BaseModel):
    provider_type: str = Field(..., description="Provider protocol: oidc or saml")
    name: str = Field(..., max_length=100, description="Display name, e.g. Okta SSO")
    issuer_url: str | None = Field(None, max_length=255)
    client_id: str | None = Field(None, max_length=255)
    client_secret: str | None = Field(None, max_length=255)
    authorization_endpoint: str | None = Field(None, max_length=255)
    token_endpoint: str | None = Field(None, max_length=255)
    userinfo_endpoint: str | None = Field(None, max_length=255)
    jwks_uri: str | None = Field(None, max_length=255)
    saml_metadata_url: str | None = Field(None, max_length=255)
    saml_entity_id: str | None = Field(None, max_length=255)
    saml_acs_url: str | None = Field(None, max_length=255)
    allowed_domains: list[str] | None = Field(None, description="Allowed email domains, e.g. ['corp.com']")
    default_role: Literal["viewer", "admin"] = Field(
        "viewer",
        description=(
            "Default role assigned on JIT provisioning. Owners control footage "
            "and are never provisioned through SSO."
        ),
    )
    jit_provisioning_enabled: bool = Field(True, description="Enable Just-In-Time user provisioning")
    is_enabled: bool = Field(True, description="Enable this SSO provider")


class SSOCallbackRequest(BaseModel):
    provider_id: int = Field(..., description="ID of SSO provider")
    code: str | None = Field(None, description="OIDC authorization code")
    code_verifier: str | None = Field(None, description="OIDC PKCE code_verifier")
    redirect_uri: str | None = Field(None, description="OIDC redirect URI matching auth request")
    saml_response: str | None = Field(None, description="Base64 encoded SAMLResponse XML")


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


@router.post("/providers", summary="Configure SSO identity provider", status_code=status.HTTP_201_CREATED)
async def configure_sso_provider(
    payload: ConfigureSSOProviderRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register or update an enterprise OIDC/SAML SSO provider (owner only).

    An identity provider decides who can sign in, so only footage owners may
    configure one. Admins and platform administrators cannot.
    """
    require_footage_owner(current_user)
    provider = SSOProvider(
        tenant_id=current_user.tenant_id,
        provider_type=payload.provider_type.lower(),
        name=payload.name,
        issuer_url=payload.issuer_url,
        client_id=payload.client_id,
        client_secret=payload.client_secret,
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
    await db.commit()
    await db.refresh(provider)

    return {
        "id": provider.id,
        "name": provider.name,
        "provider_type": provider.provider_type,
        "is_enabled": provider.is_enabled,
    }


@router.delete("/providers/{provider_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete SSO identity provider")
async def delete_sso_provider(
    provider_id: int,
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
    await db.delete(provider)
    await db.commit()


@router.get("/authorize/{provider_id}", summary="Initiate SSO authorization flow")
async def initiate_sso_authorize(
    provider_id: int,
    redirect_uri: str,
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Generate the IdP authorization login redirect URL with PKCE challenge and state."""
    res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
    provider = res.scalar_one_or_none()
    if provider is None or not provider.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO Provider {provider_id} not found or disabled",
        )

    state = secrets.token_urlsafe(32)
    code_verifier, code_challenge = OIDCClient.generate_pkce_pair()

    auth_url = OIDCClient.build_authorization_url(
        provider=provider,
        redirect_uri=redirect_uri,
        state=state,
        code_challenge=code_challenge,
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
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Exchange authorization code or SAMLResponse for Sentinel session tokens."""
    res = await db.execute(select(SSOProvider).where(SSOProvider.id == payload.provider_id))
    provider = res.scalar_one_or_none()
    if provider is None or not provider.is_enabled:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO Provider {payload.provider_id} not found or disabled",
        )

    try:
        if provider.provider_type == "oidc":
            if not payload.code:
                raise ValueError("Missing authorization code for OIDC provider")
            user, link = await global_sso_manager.authenticate_oidc(
                db=db,
                provider=provider,
                code=payload.code,
                code_verifier=payload.code_verifier or "",
                redirect_uri=payload.redirect_uri or "",
            )
        elif provider.provider_type == "saml":
            if not payload.saml_response:
                raise ValueError("Missing SAMLResponse payload for SAML provider")
            user, link = await global_sso_manager.authenticate_saml(
                db=db,
                provider=provider,
                saml_response_b64=payload.saml_response,
            )
        else:
            raise ValueError(f"Unsupported provider type: {provider.provider_type}")
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"SSO Authentication failed: {str(e)}",
        )

    client_ip = request.client.host if request.client else "unknown"
    refresh_jti = secrets.token_urlsafe(32)
    auth_session = AuthSession(
        user_id=user.id,
        refresh_token_hash=token_digest(refresh_jti),
        user_agent=request.headers.get("user-agent", "")[:500] or None,
        ip_address=client_ip[:45],
        expires_at=datetime.now(timezone.utc) + timedelta(days=7),
    )
    db.add(auth_session)
    await db.flush()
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
