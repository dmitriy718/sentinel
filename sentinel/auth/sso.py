"""Enterprise OIDC & SAML 2.0 Single Sign-On (SSO) Service."""

from __future__ import annotations

import base64
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import html
import logging
import secrets
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa
import httpx
import redis as redis_lib
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.models.sso import SSOIdentityLink, SSOProvider
from sentinel.models.user import User
from sentinel.utils.network import (
    UnsafeURL,
    create_safe_public_async_client,
    pop_validated_ips,
    validate_public_webhook_destination,
    validate_webhook_url_syntax,
)
from sentinel.utils.security import decrypt_with_device_keys, hash_password

logger = logging.getLogger("sentinel.auth.sso")

MAX_SAML_RESPONSE_LEN = 131_072
SAML_CLOCK_SKEW_SECONDS = 60
_MAX_REPLAY_CACHE = 10_000
_REPLAY_REDIS_COOLDOWN_SEC = 2.0
_last_replay_redis_failure = 0.0
_replay_lock = threading.Lock()
_seen_saml_assertions: dict[str, float] = {}


class SSOAuthenticationError(ValueError):
    """Raised when OIDC or SAML 2.0 IdP verification fails."""


_SAML_EMAIL_ATTRIBUTES = frozenset(
    {
        "email",
        "mail",
        "emailaddress",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "urn:oid:0.9.2342.19200300.100.1.3",
    }
)


async def validate_sso_endpoint_url(url: str) -> str:
    """Validate OIDC/SAML remote endpoint URLs against SSRF and plaintext transport in production."""
    cleaned = validate_webhook_url_syntax(url)
    parsed = urllib.parse.urlsplit(cleaned)
    cfg = load_config()
    if cfg.environment == "production" and parsed.scheme.lower() != "https":
        raise UnsafeURL("SSO endpoints must use HTTPS in production")
    try:
        await validate_public_webhook_destination(cleaned)
    except UnsafeURL as exc:
        host = (parsed.hostname or "").lower()
        if (
            str(exc) == "Webhook hostname could not be resolved"
            and cfg.environment != "production"
            and parsed.scheme.lower() == "https"
        ):
            return cleaned
        if (
            host.endswith((".internal", ".local", ".test"))
            and cfg.environment != "production"
            and parsed.scheme.lower() == "https"
        ):
            return cleaned
        raise
    return cleaned


def resolve_provider_secret(provider: SSOProvider) -> str:
    """Decrypt ``SSOProvider.client_secret`` with controlled legacy plaintext fallback."""
    raw = provider.client_secret
    if not raw:
        return ""
    if raw.startswith("gAAAA"):
        try:
            return decrypt_with_device_keys(raw)
        except Exception as exc:
            raise SSOAuthenticationError("Failed to decrypt SSO provider secret") from exc
    if load_config().environment == "production":
        raise SSOAuthenticationError("Unencrypted SSO provider secret is forbidden in production")
    return raw


def consume_sso_replay_id(
    namespace: str,
    token_id: str,
    ttl_seconds: int,
    *,
    local_cache: dict[str, float],
    local_lock: threading.Lock,
    max_entries: int = _MAX_REPLAY_CACHE,
    error_message: str = "SSO token replay detected",
) -> None:
    """Atomically record a one-time SSO/SAML token via Redis ``SET NX EX``.

    In production, Redis outages fail closed. In non-production/test environments
    when Redis is unreachable, falls back to the bounded in-memory cache.
    """
    global _last_replay_redis_failure
    cfg = load_config()
    is_prod = cfg.environment == "production"
    ttl = max(60, int(ttl_seconds))
    digest = hashlib.sha256(token_id.encode("utf-8")).hexdigest()
    redis_key = f"sentinel:sso:replay:{namespace}:{digest}"

    now_mono = time.monotonic()
    try_redis = is_prod or (now_mono - _last_replay_redis_failure >= _REPLAY_REDIS_COOLDOWN_SEC)
    if try_redis:
        client = None
        try:
            client = redis_lib.Redis.from_url(
                cfg.redis.url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
            )
            stored = client.set(redis_key, "1", nx=True, ex=ttl)
            if not stored:
                raise SSOAuthenticationError(error_message)
            return
        except SSOAuthenticationError:
            raise
        except (redis_lib.RedisError, OSError) as exc:
            _last_replay_redis_failure = time.monotonic()
            if is_prod:
                raise SSOAuthenticationError(
                    "SSO replay protection broker is unavailable"
                ) from exc
            logger.warning(
                "Redis unavailable for SSO replay protection (%s); using local fallback",
                namespace,
            )
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    expiry_epoch = now_mono + float(ttl)
    with local_lock:
        expired_ids = [aid for aid, exp in local_cache.items() if exp <= now_mono]
        for aid in expired_ids:
            local_cache.pop(aid, None)
        if digest in local_cache:
            raise SSOAuthenticationError(error_message)
        if len(local_cache) >= max_entries:
            oldest_id = min(local_cache, key=local_cache.get)
            local_cache.pop(oldest_id, None)
        local_cache[digest] = expiry_epoch


def clear_saml_replay_cache() -> None:
    """Clear the in-memory SAML assertion ID replay cache (test helper)."""
    global _last_replay_redis_failure
    _last_replay_redis_failure = 0.0
    with _replay_lock:
        _seen_saml_assertions.clear()


def _parse_saml_timestamp(value: str) -> datetime:
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _canonical_assertion_without_signature(assertion_elem: ET.Element) -> bytes:
    cloned = copy.deepcopy(assertion_elem)
    for child in list(cloned):
        if _local_tag(child.tag) == "Signature":
            cloned.remove(child)
    raw_xml = ET.tostring(cloned, encoding="unicode")
    canonical = ET.canonicalize(raw_xml, strip_text=False)
    return canonical.encode("utf-8")


def _verify_asymmetric_or_hmac_signature(
    payload_bytes: bytes,
    sig_bytes: bytes,
    idp_secret_or_pem: str,
) -> bool:
    key_material = idp_secret_or_pem.strip()
    if not key_material:
        return False

    if key_material.startswith("-----BEGIN"):
        pem_bytes = key_material.encode("utf-8")
        if b"BEGIN CERTIFICATE" in pem_bytes:
            pub_key = x509.load_pem_x509_certificate(pem_bytes).public_key()
        else:
            pub_key = serialization.load_pem_public_key(pem_bytes)
        try:
            if isinstance(pub_key, ed25519.Ed25519PublicKey):
                pub_key.verify(sig_bytes, payload_bytes)
                return True
            if isinstance(pub_key, rsa.RSAPublicKey):
                pub_key.verify(
                    sig_bytes,
                    payload_bytes,
                    padding.PKCS1v15(),
                    hashes.SHA256(),
                )
                return True
            if isinstance(pub_key, ec.EllipticCurvePublicKey):
                pub_key.verify(sig_bytes, payload_bytes, ec.ECDSA(hashes.SHA256()))
                return True
        except InvalidSignature:
            return False
        return False

    expected = hmac.new(
        key_material.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).digest()
    return hmac.compare_digest(sig_bytes, expected)


class OIDCClient:
    """Handles OpenID Connect (OIDC) Authorization Code Flow with PKCE."""

    @staticmethod
    def generate_pkce_pair() -> tuple[str, str]:
        """Generate PKCE (code_verifier, code_challenge)."""
        code_verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return code_verifier, code_challenge

    @staticmethod
    def build_authorization_url(
        provider: SSOProvider,
        redirect_uri: str,
        state: str,
        code_challenge: str,
    ) -> str:
        """Construct IdP authorization URL."""
        endpoint = provider.authorization_endpoint or f"{provider.issuer_url}/v1/authorize"
        params = {
            "client_id": provider.client_id or "",
            "response_type": "code",
            "scope": "openid email profile",
            "redirect_uri": redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        return f"{endpoint}?{urllib.parse.urlencode(params)}"

    @staticmethod
    async def exchange_code_for_tokens(
        provider: SSOProvider,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        """Exchange authorization code for access_token and id_token (fails closed)."""
        endpoint = provider.token_endpoint or (
            f"{provider.issuer_url}/v1/token" if provider.issuer_url else ""
        )
        if not endpoint:
            raise SSOAuthenticationError("OIDC token endpoint is not configured")
        try:
            endpoint = await validate_sso_endpoint_url(endpoint)
        except UnsafeURL as exc:
            raise SSOAuthenticationError(f"Unsafe OIDC token endpoint: {exc}") from exc
        pinned_ips = pop_validated_ips(endpoint)

        data = {
            "grant_type": "authorization_code",
            "client_id": provider.client_id or "",
            "client_secret": resolve_provider_secret(provider),
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": code_verifier,
        }
        try:
            async with create_safe_public_async_client(
                timeout=10.0,
                allow_http=urllib.parse.urlsplit(endpoint).scheme.lower() == "http",
                pinned_ips=pinned_ips,
                client_cls=httpx.AsyncClient,
            ) as client:
                res = await client.post(endpoint, data=data)
        except Exception as exc:
            logger.warning("OIDC token exchange transport error for provider %s", provider.id)
            raise SSOAuthenticationError("OIDC token exchange failed") from exc

        if res.status_code != 200:
            logger.warning(
                "OIDC token endpoint returned HTTP %d for provider %s",
                res.status_code,
                provider.id,
            )
            raise SSOAuthenticationError("OIDC token exchange rejected by identity provider")

        try:
            payload = res.json()
        except ValueError as exc:
            raise SSOAuthenticationError("OIDC token response was not valid JSON") from exc

        if not isinstance(payload, dict) or not str(payload.get("access_token") or "").strip():
            raise SSOAuthenticationError("OIDC token response did not include an access_token")
        return payload

    @staticmethod
    async def fetch_userinfo(
        provider: SSOProvider,
        access_token: str,
    ) -> dict[str, Any]:
        """Fetch claims from OIDC userinfo endpoint (fails closed)."""
        if not provider.userinfo_endpoint:
            raise SSOAuthenticationError("OIDC userinfo endpoint is not configured")
        try:
            userinfo_url = await validate_sso_endpoint_url(provider.userinfo_endpoint)
        except UnsafeURL as exc:
            raise SSOAuthenticationError(f"Unsafe OIDC userinfo endpoint: {exc}") from exc
        pinned_ips = pop_validated_ips(userinfo_url)
        if not access_token:
            raise SSOAuthenticationError("Missing OIDC access token")

        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            async with create_safe_public_async_client(
                timeout=10.0,
                allow_http=urllib.parse.urlsplit(userinfo_url).scheme.lower() == "http",
                pinned_ips=pinned_ips,
                client_cls=httpx.AsyncClient,
            ) as client:
                res = await client.get(userinfo_url, headers=headers)
        except Exception as exc:
            logger.warning("OIDC userinfo transport error for provider %s", provider.id)
            raise SSOAuthenticationError("OIDC userinfo request failed") from exc

        if res.status_code != 200:
            logger.warning(
                "OIDC userinfo endpoint returned HTTP %d for provider %s",
                res.status_code,
                provider.id,
            )
            raise SSOAuthenticationError("OIDC userinfo rejected by identity provider")

        try:
            claims = res.json()
        except ValueError as exc:
            raise SSOAuthenticationError("OIDC userinfo response was not valid JSON") from exc

        if not isinstance(claims, dict):
            raise SSOAuthenticationError("OIDC userinfo payload must be a JSON object")
        return claims


class SAMLClient:
    """Handles SAML 2.0 Service Provider (SP) metadata and signed assertion verification."""

    @staticmethod
    def generate_sp_metadata(entity_id: str, acs_url: str) -> str:
        """Produce standard SAML 2.0 SP EntityDescriptor XML."""
        safe_entity = html.escape(entity_id, quote=True)
        safe_acs = html.escape(acs_url, quote=True)
        return f"""<?xml version="1.0" encoding="UTF-8"?>
<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID="{safe_entity}">
  <md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">
    <md:NameIDFormat>urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress</md:NameIDFormat>
    <md:AssertionConsumerService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" Location="{safe_acs}" index="1"/>
  </md:SPSSODescriptor>
</md:EntityDescriptor>"""

    @staticmethod
    def sign_saml_xml(
        xml_str: str,
        secret_or_private_key: str
        | ed25519.Ed25519PrivateKey
        | rsa.RSAPrivateKey
        | ec.EllipticCurvePrivateKey,
    ) -> str:
        """Sign a SAML 2.0 Response/Assertion XML document for federation or testing."""
        root = ET.fromstring(xml_str)
        assertion = next(
            (el for el in root.iter() if _local_tag(el.tag) == "Assertion"),
            None,
        )
        if assertion is None:
            raise ValueError("SAML XML has no Assertion element")
        if not assertion.attrib.get("ID"):
            assertion.set("ID", f"_assert_{secrets.token_hex(16)}")

        canonical_bytes = _canonical_assertion_without_signature(assertion)
        digest_b64 = base64.b64encode(hashlib.sha256(canonical_bytes).digest()).decode("ascii")

        if isinstance(secret_or_private_key, str):
            raw_sig = hmac.new(
                secret_or_private_key.strip().encode("utf-8"),
                canonical_bytes,
                hashlib.sha256,
            ).digest()
        elif isinstance(secret_or_private_key, ed25519.Ed25519PrivateKey):
            raw_sig = secret_or_private_key.sign(canonical_bytes)
        elif isinstance(secret_or_private_key, rsa.RSAPrivateKey):
            raw_sig = secret_or_private_key.sign(
                canonical_bytes,
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        elif isinstance(secret_or_private_key, ec.EllipticCurvePrivateKey):
            raw_sig = secret_or_private_key.sign(canonical_bytes, ec.ECDSA(hashes.SHA256()))
        else:
            raise TypeError("Unsupported SAML signing key")

        sig_b64 = base64.b64encode(raw_sig).decode("ascii")
        ds_ns = "http://www.w3.org/2000/09/xmldsig#"
        sig_elem = ET.Element(f"{{{ds_ns}}}Signature")
        signed_info = ET.SubElement(sig_elem, f"{{{ds_ns}}}SignedInfo")
        ref_elem = ET.SubElement(
            signed_info,
            f"{{{ds_ns}}}Reference",
            {"URI": f"#{assertion.attrib['ID']}"},
        )
        dig_val = ET.SubElement(ref_elem, f"{{{ds_ns}}}DigestValue")
        dig_val.text = digest_b64
        sig_val = ET.SubElement(sig_elem, f"{{{ds_ns}}}SignatureValue")
        sig_val.text = sig_b64
        assertion.insert(0, sig_elem)
        return ET.tostring(root, encoding="unicode")

    @staticmethod
    def parse_saml_response(
        saml_response_b64: str,
        *,
        idp_secret_or_pem: str | None = None,
        check_replay: bool = True,
        expected_issuer: str | None = None,
        expected_audience: str | None = None,
        expected_recipient: str | None = None,
    ) -> dict[str, Any]:
        """Verify and extract subject and attributes from a signed SAMLResponse XML payload."""
        if not saml_response_b64 or len(saml_response_b64) > MAX_SAML_RESPONSE_LEN:
            raise SSOAuthenticationError("SAML response exceeds maximum allowed size")

        try:
            xml_bytes = base64.b64decode(saml_response_b64, validate=True)
        except Exception as exc:
            raise SSOAuthenticationError("Invalid base64 SAML response") from exc

        if not xml_bytes or len(xml_bytes) > MAX_SAML_RESPONSE_LEN:
            raise SSOAuthenticationError("Decoded SAML XML exceeds maximum allowed size")

        try:
            xml_str = xml_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SSOAuthenticationError("SAML XML must be valid UTF-8") from exc

        lowered = xml_str.lower()
        if "<!doctype" in lowered or "<!entity" in lowered:
            raise SSOAuthenticationError("SAML XML DTD and ENTITY declarations are forbidden")

        try:
            root = ET.fromstring(xml_str)
        except ET.ParseError as exc:
            raise SSOAuthenticationError("Malformed SAML XML") from exc

        assertion = next(
            (el for el in root.iter() if _local_tag(el.tag) == "Assertion"),
            None,
        )
        if assertion is None:
            raise SSOAuthenticationError("SAML response does not contain an Assertion")

        sig_elem = next(
            (el for el in assertion if _local_tag(el.tag) == "Signature"),
            None,
        )
        if sig_elem is None:
            sig_elem = next(
                (el for el in root if _local_tag(el.tag) == "Signature"),
                None,
            )
        if sig_elem is None:
            raise SSOAuthenticationError("Unsigned SAML assertion rejected")
        if not idp_secret_or_pem or not idp_secret_or_pem.strip():
            raise SSOAuthenticationError("SAML provider verification certificate/secret is not configured")

        sig_value_elem = next(
            (el for el in sig_elem.iter() if _local_tag(el.tag) == "SignatureValue"),
            None,
        )
        if sig_value_elem is None or not (sig_value_elem.text or "").strip():
            raise SSOAuthenticationError("SAML Signature element has no SignatureValue")

        try:
            sig_bytes = base64.b64decode("".join(sig_value_elem.text.split()), validate=True)
        except Exception as exc:
            raise SSOAuthenticationError("Malformed SAML SignatureValue") from exc

        assertion_id = (assertion.attrib.get("ID") or "").strip()
        if not assertion_id:
            raise SSOAuthenticationError("SAML assertion is missing required ID attribute")

        ref_elem = next(
            (el for el in sig_elem.iter() if _local_tag(el.tag) == "Reference"),
            None,
        )
        if ref_elem is None or (ref_elem.attrib.get("URI") or "").strip() != f"#{assertion_id}":
            raise SSOAuthenticationError(
                "SAML signature Reference URI does not match assertion ID"
            )

        canonical_bytes = _canonical_assertion_without_signature(assertion)

        digest_elem = next(
            (el for el in sig_elem.iter() if _local_tag(el.tag) == "DigestValue"),
            None,
        )
        if digest_elem is None or not (digest_elem.text or "").strip():
            raise SSOAuthenticationError("SAML Signature element has no DigestValue")
        try:
            expected_digest = base64.b64decode(
                "".join(digest_elem.text.split()), validate=True
            )
        except Exception as exc:
            raise SSOAuthenticationError("Malformed SAML DigestValue") from exc
        actual_digest = hashlib.sha256(canonical_bytes).digest()
        if not hmac.compare_digest(expected_digest, actual_digest):
            raise SSOAuthenticationError("SAML XML reference digest mismatch")

        if not _verify_asymmetric_or_hmac_signature(
            canonical_bytes, sig_bytes, idp_secret_or_pem
        ):
            raise SSOAuthenticationError("SAML XML signature verification failed")

        now_utc = datetime.now(timezone.utc)
        skew = timedelta(seconds=SAML_CLOCK_SKEW_SECONDS)
        ttl_seconds = 3600
        saw_conditions_noa = False
        saw_issuer = False
        saw_audience = False
        saw_recipient = False

        if expected_issuer:
            for elem in root.iter():
                if _local_tag(elem.tag) == "Issuer":
                    issuer_text = (elem.text or "").strip()
                    if not issuer_text or issuer_text.rstrip("/") != expected_issuer.rstrip("/"):
                        raise SSOAuthenticationError("SAML Issuer mismatch")
                    if elem in list(assertion) or elem is assertion:
                        saw_issuer = True

        for elem in assertion.iter():
            tag = _local_tag(elem.tag)
            if tag in ("Conditions", "SubjectConfirmationData"):
                not_before = elem.attrib.get("NotBefore")
                not_on_or_after = elem.attrib.get("NotOnOrAfter")
                if not_before:
                    try:
                        nb_dt = _parse_saml_timestamp(not_before)
                    except ValueError as exc:
                        raise SSOAuthenticationError("Invalid SAML NotBefore timestamp") from exc
                    if now_utc + skew < nb_dt:
                        raise SSOAuthenticationError("SAML assertion is not yet valid (NotBefore)")
                if not_on_or_after:
                    try:
                        noa_dt = _parse_saml_timestamp(not_on_or_after)
                    except ValueError as exc:
                        raise SSOAuthenticationError("Invalid SAML NotOnOrAfter timestamp") from exc
                    if now_utc - skew >= noa_dt:
                        raise SSOAuthenticationError("SAML assertion has expired (NotOnOrAfter)")
                    ttl = max(60, int((noa_dt - now_utc).total_seconds() + SAML_CLOCK_SKEW_SECONDS))
                    ttl_seconds = min(ttl_seconds, ttl)
                    if tag == "Conditions":
                        saw_conditions_noa = True
                if tag == "SubjectConfirmationData" and expected_recipient:
                    rec = (elem.attrib.get("Recipient") or "").strip()
                    if not rec or rec.rstrip("/") != expected_recipient.rstrip("/"):
                        raise SSOAuthenticationError("SAML SubjectConfirmationData Recipient mismatch")
                    saw_recipient = True
            elif tag == "Issuer" and expected_issuer:
                issuer_text = (elem.text or "").strip()
                if not issuer_text or issuer_text.rstrip("/") != expected_issuer.rstrip("/"):
                    raise SSOAuthenticationError("SAML Issuer mismatch")
                saw_issuer = True
            elif tag == "Audience" and expected_audience:
                aud_text = (elem.text or "").strip()
                if not aud_text or aud_text.rstrip("/") != expected_audience.rstrip("/"):
                    raise SSOAuthenticationError("SAML Audience mismatch")
                saw_audience = True

        if not saw_conditions_noa:
            raise SSOAuthenticationError("SAML assertion is missing required Conditions NotOnOrAfter")
        if expected_issuer and not saw_issuer:
            raise SSOAuthenticationError("SAML assertion is missing required Issuer")
        if expected_audience and not saw_audience:
            raise SSOAuthenticationError("SAML assertion is missing required Audience")
        if expected_recipient and not saw_recipient:
            raise SSOAuthenticationError("SAML assertion is missing required SubjectConfirmationData Recipient")

        if check_replay:
            consume_sso_replay_id(
                "saml_assertion",
                assertion_id,
                ttl_seconds,
                local_cache=_seen_saml_assertions,
                local_lock=_replay_lock,
                error_message="SAML assertion replay detected",
            )

        email: str | None = None
        subject: str | None = None
        attributes: dict[str, str] = {}

        for elem in assertion.iter():
            tag = _local_tag(elem.tag)
            if tag == "NameID" and elem.text:
                subject = elem.text.strip()
                if "@" in subject:
                    email = subject
            elif tag == "Attribute":
                name = elem.attrib.get("Name", "")
                val_elem = elem.find("{*}AttributeValue")
                if val_elem is not None and val_elem.text:
                    attributes[name] = val_elem.text.strip()
                    if name.strip().lower() in _SAML_EMAIL_ATTRIBUTES and "@" in val_elem.text:
                        email = val_elem.text.strip()

        if not email or "@" not in email:
            raise SSOAuthenticationError("SAML assertion did not include a valid email address")
        if not subject:
            subject = email

        return {
            "assertion_id": assertion_id,
            "subject": subject,
            "email": email,
            "attributes": attributes,
        }


class SSOManager:
    """Manages SSO authentication, JIT provisioning, and account linking."""

    def __init__(self) -> None:
        self.oidc = OIDCClient()
        self.saml = SAMLClient()

    async def authenticate_oidc(
        self,
        db: AsyncSession,
        provider: SSOProvider,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> tuple[User, SSOIdentityLink]:
        """Authenticate or JIT provision user via OIDC."""
        tokens = await self.oidc.exchange_code_for_tokens(
            provider, code, redirect_uri, code_verifier
        )
        userinfo = await self.oidc.fetch_userinfo(provider, str(tokens["access_token"]))

        external_sub = str(userinfo.get("sub") or "").strip()
        if not external_sub:
            raise SSOAuthenticationError("OIDC identity provider did not return a subject identifier")
        email = str(userinfo.get("email") or "").lower().strip()
        if not email or "@" not in email:
            raise SSOAuthenticationError("OIDC identity provider did not return a valid email address")
        if userinfo.get("email_verified") is not True:
            raise SSOAuthenticationError("OIDC identity provider did not verify user email")

        return await self._provision_or_link_user(db, provider, external_sub, email, userinfo)

    async def authenticate_saml(
        self,
        db: AsyncSession,
        provider: SSOProvider,
        saml_response_b64: str,
    ) -> tuple[User, SSOIdentityLink]:
        """Authenticate or JIT provision user via SAML 2.0."""
        idp_key = resolve_provider_secret(provider)
        parsed = self.saml.parse_saml_response(
            saml_response_b64,
            idp_secret_or_pem=idp_key,
            expected_issuer=provider.issuer_url,
            expected_audience=provider.saml_entity_id,
            expected_recipient=provider.saml_acs_url,
        )
        external_sub = parsed["subject"]
        email = parsed["email"].lower().strip()

        return await self._provision_or_link_user(
            db, provider, external_sub, email, parsed["attributes"]
        )

    async def _provision_or_link_user(
        self,
        db: AsyncSession,
        provider: SSOProvider,
        external_sub: str,
        email: str,
        idp_attributes: dict[str, Any],
    ) -> tuple[User, SSOIdentityLink]:
        """Verify allowed domain, link existing user, or JIT provision new user."""
        if provider.allowed_domains:
            domain = email.split("@")[-1].lower()
            if domain not in [d.lower() for d in provider.allowed_domains]:
                raise SSOAuthenticationError(
                    f"Domain '{domain}' is not authorized for this SSO provider"
                )

        link_res = await db.execute(
            select(SSOIdentityLink).where(
                SSOIdentityLink.provider_id == provider.id,
                SSOIdentityLink.tenant_id == provider.tenant_id,
                SSOIdentityLink.external_sub == external_sub,
            )
        )
        link = link_res.scalar_one_or_none()

        if link:
            user_res = await db.execute(
                select(User).where(
                    User.id == link.user_id,
                    User.tenant_id == provider.tenant_id,
                )
            )
            user = user_res.scalar_one_or_none()
            if user:
                if not user.is_active:
                    raise SSOAuthenticationError("User account is inactive")
                if user.role == "owner" or user.is_platform_admin:
                    raise SSOAuthenticationError(
                        "SSO cannot sign in to owner or platform administrator accounts"
                    )
                return user, link

        user_res = await db.execute(
            select(User).where(
                User.tenant_id == provider.tenant_id,
                User.email == email,
            )
        )
        user = user_res.scalar_one_or_none()

        if user is not None:
            if not user.is_active:
                raise SSOAuthenticationError("User account is inactive")
            if user.role in {"owner", "admin"} or user.is_platform_admin:
                raise SSOAuthenticationError(
                    "SSO cannot auto-link unlinked administrator, owner, or platform admin accounts"
                )

        if user is None:
            if not provider.jit_provisioning_enabled:
                raise SSOAuthenticationError(
                    "User not found and JIT provisioning is disabled for this SSO provider"
                )

            valid_role = (
                provider.default_role
                if provider.default_role in {"admin", "viewer"}
                else "viewer"
            )

            random_pw = secrets.token_urlsafe(32)
            user = User(
                tenant_id=provider.tenant_id,
                email=email,
                password_hash=hash_password(random_pw),
                role=valid_role,
                is_active=True,
            )
            db.add(user)
            await db.flush()

        if link is None:
            link = SSOIdentityLink(
                tenant_id=provider.tenant_id,
                user_id=user.id,
                provider_id=provider.id,
                external_sub=external_sub,
                email=email,
                idp_attributes=idp_attributes,
            )
            db.add(link)

        await db.commit()
        await db.refresh(user)
        await db.refresh(link)
        return user, link


global_sso_manager = SSOManager()
