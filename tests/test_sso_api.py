"""API integration tests for Enterprise SSO endpoints."""

import base64
import pytest


@pytest.mark.asyncio
async def test_sso_api_oidc_and_saml_flow(authed_client):
    # 1. Register OIDC provider (admin)
    create_oidc_res = await authed_client.post(
        "/api/sso/providers",
        json={
            "provider_type": "oidc",
            "name": "Okta Enterprise",
            "issuer_url": "https://company.okta.com",
            "client_id": "okta_client_123",
            "client_secret": "okta_sec_secret",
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

    # 3. Initiate authorize flow
    auth_res = await authed_client.get(
        f"/api/sso/authorize/{oidc_prov_id}?redirect_uri=https://sentinel.local/callback"
    )
    assert auth_res.status_code == 200
    auth_data = auth_res.json()
    assert "https://company.okta.com/oauth2/v1/authorize" in auth_data["authorization_url"]
    assert "code_verifier" in auth_data

    # 4. Process OIDC callback
    callback_res = await authed_client.post(
        "/api/sso/callback",
        json={
            "provider_id": oidc_prov_id,
            "code": "auth_code_from_okta",
            "code_verifier": auth_data["code_verifier"],
            "redirect_uri": "https://sentinel.local/callback",
        },
    )
    assert callback_res.status_code == 200
    tokens = callback_res.json()
    assert "access_token" in tokens
    assert "user" in tokens
    assert tokens["user"]["email"] == "corp.user@enterprise.com"

    # 5. Register SAML provider
    create_saml_res = await authed_client.post(
        "/api/sso/providers",
        json={
            "provider_type": "saml",
            "name": "Azure AD SAML",
            "saml_entity_id": "https://sentinel.local/sp/azure",
            "saml_acs_url": "https://sentinel.local/api/sso/callback",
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

    # 7. Process SAML callback
    saml_xml = """<?xml version="1.0"?>
    <samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">
      <saml:Assertion>
        <saml:Subject>
          <saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">saml.user@enterprise.com</saml:NameID>
        </saml:Subject>
      </saml:Assertion>
    </samlp:Response>"""
    saml_b64 = base64.b64encode(saml_xml.encode("utf-8")).decode("ascii")

    saml_callback_res = await authed_client.post(
        "/api/sso/callback",
        json={
            "provider_id": saml_prov_id,
            "saml_response": saml_b64,
        },
    )
    assert saml_callback_res.status_code == 200
    saml_tokens = saml_callback_res.json()
    assert "access_token" in saml_tokens
    assert saml_tokens["user"]["email"] == "saml.user@enterprise.com"
