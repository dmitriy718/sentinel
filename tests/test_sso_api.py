"""API integration tests for Enterprise SSO endpoints."""

import base64
import secrets
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sentinel.auth.sso import SAMLClient


@pytest.mark.asyncio
async def test_sso_api_oidc_and_saml_flow(authed_client):
    oidc_secret = secrets.token_hex(24)
    saml_secret = secrets.token_hex(32)

    # 1. Register OIDC provider (owner)
    create_oidc_res = await authed_client.post(
        "/api/sso/providers",
        json={
            "provider_type": "oidc",
            "name": "Okta Enterprise",
            "issuer_url": "https://company.okta.com",
            "client_id": "okta_client_123",
            "client_secret": oidc_secret,
            "authorization_endpoint": "https://company.okta.com/oauth2/v1/authorize",
            "token_endpoint": "https://company.okta.com/oauth2/v1/token",
            "userinfo_endpoint": "https://company.okta.com/oauth2/v1/userinfo",
            "allowed_domains": ["enterprise.com"],
            "default_role": "viewer",
            "jit_provisioning_enabled": True,
            "is_enabled": True,
        },
    )
    assert create_oidc_res.status_code == 201
    oidc_prov_id = create_oidc_res.json()["id"]

    # 2. List SSO providers
    list_res = await authed_client.get("/api/sso/providers")
    assert list_res.status_code == 200
    assert any(p["id"] == oidc_prov_id for p in list_res.json()["providers"])

    # 3. Initiate authorize flow with relative redirect_uri
    auth_res = await authed_client.get(
        f"/api/sso/authorize/{oidc_prov_id}?redirect_uri=/sso/callback"
    )
    assert auth_res.status_code == 200
    auth_data = auth_res.json()
    assert "https://company.okta.com/oauth2/v1/authorize" in auth_data["authorization_url"]
    assert "code_verifier" in auth_data
    assert "state" in auth_data

    # 4. Process OIDC callback with mocked IdP 200 responses & valid state
    tok_resp = MagicMock(status_code=200)
    tok_resp.json.return_value = {
        "access_token": secrets.token_urlsafe(24),
        "token_type": "Bearer",
        "expires_in": 3600,
    }
    userinfo_resp = MagicMock(status_code=200)
    userinfo_resp.json.return_value = {
        "sub": f"sub_{secrets.token_hex(8)}",
        "email": "sso.engineer@enterprise.com",
        "email_verified": True,
    }

    with patch("sentinel.auth.sso.httpx.AsyncClient") as mock_http_cls:
        mock_http = AsyncMock()
        mock_http.post.return_value = tok_resp
        mock_http.get.return_value = userinfo_resp
        mock_http.__aenter__ = AsyncMock(return_value=mock_http)
        mock_http.__aexit__ = AsyncMock(return_value=False)
        mock_http_cls.return_value = mock_http

        callback_res = await authed_client.post(
            "/api/sso/callback",
            json={
                "provider_id": oidc_prov_id,
                "state": auth_data["state"],
                "code": secrets.token_urlsafe(16),
                "code_verifier": auth_data["code_verifier"],
                "redirect_uri": "/sso/callback",
            },
        )
    assert callback_res.status_code == 200
    tokens = callback_res.json()
    assert "access_token" in tokens
    assert "user" in tokens
    assert tokens["user"]["email"] == "sso.engineer@enterprise.com"

    # 5. Register SAML provider with signing secret
    create_saml_res = await authed_client.post(
        "/api/sso/providers",
        json={
            "provider_type": "saml",
            "name": "Azure AD SAML",
            "client_secret": saml_secret,
            "saml_entity_id": "https://sentinel.local/sp/azure",
            "saml_acs_url": "/api/sso/callback",
            "allowed_domains": ["enterprise.com"],
            "default_role": "viewer",
            "jit_provisioning_enabled": True,
            "is_enabled": True,
        },
    )
    assert create_saml_res.status_code == 201
    saml_prov_id = create_saml_res.json()["id"]

    # 6. Export SAML metadata
    meta_res = await authed_client.get(f"/api/sso/saml/metadata/{saml_prov_id}")
    assert meta_res.status_code == 200
    assert "<md:EntityDescriptor" in meta_res.text

    # 7. Initiate SAML authorize to obtain HMAC-bound state, then process signed SAML callback
    saml_auth = await authed_client.get(
        f"/api/sso/authorize/{saml_prov_id}?redirect_uri=/sso/callback"
    )
    assert saml_auth.status_code == 200

    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    nb = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    noa = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    saml_xml = f"""<?xml version="1.0"?>
    <samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">
      <saml:Assertion ID="_saml_{secrets.token_hex(8)}">
        <saml:Conditions NotBefore="{nb}" NotOnOrAfter="{noa}">
          <saml:AudienceRestriction>
            <saml:Audience>https://sentinel.local/sp/azure</saml:Audience>
          </saml:AudienceRestriction>
        </saml:Conditions>
        <saml:Subject>
          <saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">saml.user@enterprise.com</saml:NameID>
          <saml:SubjectConfirmation>
            <saml:SubjectConfirmationData Recipient="/api/sso/callback" NotOnOrAfter="{noa}" />
          </saml:SubjectConfirmation>
        </saml:Subject>
      </saml:Assertion>
    </samlp:Response>"""
    signed_saml = SAMLClient.sign_saml_xml(saml_xml, saml_secret)
    saml_b64 = base64.b64encode(signed_saml.encode("utf-8")).decode("ascii")

    saml_callback_res = await authed_client.post(
        "/api/sso/callback",
        json={
            "provider_id": saml_prov_id,
            "state": saml_auth.json()["state"],
            "saml_response": saml_b64,
        },
    )
    assert saml_callback_res.status_code == 200
    saml_tokens = saml_callback_res.json()
    assert "access_token" in saml_tokens
    assert saml_tokens["user"]["email"] == "saml.user@enterprise.com"
