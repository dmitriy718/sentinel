"""Unit tests for OIDC and SAML SSO service."""

import base64
import secrets

import pytest

from sentinel.auth.sso import OIDCClient, SAMLClient, SSOAuthenticationError
from sentinel.models.sso import SSOProvider


def test_oidc_pkce_and_auth_url():
    verifier, challenge = OIDCClient.generate_pkce_pair()
    assert len(verifier) >= 43
    assert len(challenge) >= 43

    provider = SSOProvider(
        id=1,
        tenant_id=1,
        provider_type="oidc",
        name="Corporate Okta",
        issuer_url="https://auth.company.com",
        client_id="client_xyz123",
        authorization_endpoint="https://auth.company.com/oauth2/v1/authorize",
        token_endpoint="https://auth.company.com/oauth2/v1/token",
        allowed_domains=["company.com"],
        default_role="operator",
        is_enabled=True,
    )

    url = OIDCClient.build_authorization_url(
        provider=provider,
        redirect_uri="/sso/callback",
        state="state_abc",
        code_challenge=challenge,
    )

    assert "https://auth.company.com/oauth2/v1/authorize" in url
    assert "client_id=client_xyz123" in url
    assert "code_challenge=" in url
    assert "code_challenge_method=S256" in url


def test_saml_metadata_and_signed_response_parsing():
    sp_xml = SAMLClient.generate_sp_metadata(
        entity_id="https://sentinel.local/sp",
        acs_url="https://sentinel.local/api/sso/callback",
    )
    assert "<md:EntityDescriptor" in sp_xml
    assert 'Location="https://sentinel.local/api/sso/callback"' in sp_xml

    from datetime import datetime, timedelta, timezone

    now = datetime.now(timezone.utc)
    nb = (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    noa = (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    saml_xml = f"""<?xml version="1.0"?>
    <samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion">
      <saml:Assertion ID="_id_{secrets.token_hex(8)}">
        <saml:Conditions NotBefore="{nb}" NotOnOrAfter="{noa}" />
        <saml:Subject>
          <saml:NameID Format="urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress">auditor@enterprise.com</saml:NameID>
        </saml:Subject>
        <saml:AttributeStatement>
          <saml:Attribute Name="displayName">
            <saml:AttributeValue>Security Auditor</saml:AttributeValue>
          </saml:Attribute>
          <saml:Attribute Name="department">
            <saml:AttributeValue>Compliance</saml:AttributeValue>
          </saml:Attribute>
        </saml:AttributeStatement>
      </saml:Assertion>
    </samlp:Response>"""

    # Unsigned SAML assertions must fail closed
    unsigned_b64 = base64.b64encode(saml_xml.encode("utf-8")).decode("ascii")
    with pytest.raises(SSOAuthenticationError):
        SAMLClient.parse_saml_response(unsigned_b64)

    idp_key = secrets.token_hex(32)
    signed_xml = SAMLClient.sign_saml_xml(saml_xml, idp_key)
    b64_payload = base64.b64encode(signed_xml.encode("utf-8")).decode("ascii")
    parsed = SAMLClient.parse_saml_response(b64_payload, idp_secret_or_pem=idp_key)

    assert parsed["email"] == "auditor@enterprise.com"
    assert parsed["subject"] == "auditor@enterprise.com"
    assert parsed["attributes"]["displayName"] == "Security Auditor"
    assert parsed["attributes"]["department"] == "Compliance"
