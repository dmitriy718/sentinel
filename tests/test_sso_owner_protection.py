"""SSO must never create, impersonate, or be configured by non-owners."""

from __future__ import annotations

import pytest

from sentinel.auth.sso import global_sso_manager
from sentinel.models.base import get_session
from sentinel.models.sso import SSOProvider
from tests.conftest import _make_client, _setup_db
from tests.footage_helpers import seed_tenant

PROVIDER = {
    "provider_type": "oidc",
    "name": "Rogue IdP",
    "issuer_url": "https://idp.example",
    "client_id": "c",
    "client_secret": "s",
    "authorization_endpoint": "https://idp.example/auth",
    "token_endpoint": "https://idp.example/token",
    "jit_provisioning_enabled": True,
    "is_enabled": True,
}


@pytest.fixture
async def sso_env():
    engine = await _setup_db()
    tenant_id, users, _ = await seed_tenant(
        engine, "sso", [("owner1@s.test", "owner"), ("owner2@s.test", "owner"), ("admin@s.test", "admin")]
    )
    yield engine, tenant_id
    from sentinel.main import app

    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.mark.asyncio
async def test_admin_cannot_configure_sso_and_owner_role_is_rejected(sso_env):
    engine, _ = sso_env
    admin = await _make_client(engine, email="admin@s.test")
    owner = await _make_client(engine, email="owner1@s.test")
    try:
        assert (await admin.post("/api/sso/providers", json={**PROVIDER, "default_role": "viewer"})).status_code == 403
        assert (await owner.post("/api/sso/providers", json={**PROVIDER, "default_role": "owner"})).status_code == 422
        assert (await owner.post("/api/sso/providers", json={**PROVIDER, "default_role": "viewer"})).status_code == 201
    finally:
        await admin.aclose()
        await owner.aclose()


@pytest.mark.asyncio
async def test_sso_cannot_take_over_or_create_owner_accounts(sso_env):
    engine, tenant_id = sso_env
    async for session in get_session(engine):
        provider = SSOProvider(tenant_id=tenant_id, provider_type="oidc", name="x", default_role="owner",
                               jit_provisioning_enabled=True, is_enabled=True)
        session.add(provider)
        await session.commit()
        with pytest.raises(ValueError):
            await global_sso_manager._provision_or_link_user(
                session, provider, "sub-1", "owner2@s.test", {}
            )
        await session.rollback()
        await session.refresh(provider)
        user, _ = await global_sso_manager._provision_or_link_user(
            session, provider, "sub-2", "newcomer@s.test", {}
        )
        assert user.role == "viewer"
