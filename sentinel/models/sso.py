"""Enterprise OIDC and SAML 2.0 SSO database models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class SSOProvider(Base):
    """Configuration for an enterprise Identity Provider (Okta, Azure AD, Keycloak, SAML 2.0)."""

    __tablename__ = "sso_providers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    provider_type: Mapped[str] = mapped_column(String(32), nullable=False)  # "oidc", "saml"
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    issuer_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    client_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    client_secret: Mapped[str | None] = mapped_column(Text, nullable=True)
    authorization_endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    token_endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    userinfo_endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    jwks_uri: Mapped[str | None] = mapped_column(String(255), nullable=True)
    saml_metadata_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    saml_entity_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    saml_acs_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    allowed_domains: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    default_role: Mapped[str] = mapped_column(String(32), default="viewer", nullable=False)
    jit_provisioning_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc), nullable=False
    )


class SSOIdentityLink(Base):
    """Federated identity link binding an external IdP user subject to an internal Sentinel User."""

    __tablename__ = "sso_identity_links"
    __table_args__ = (
        UniqueConstraint(
            "provider_id", "external_sub", name="uq_sso_identity_links_provider_sub"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sso_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    external_sub: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    idp_attributes: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
