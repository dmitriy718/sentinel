"""One bounded, signed webhook delivery attempt."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

from sentinel.models.webhook import Webhook
from sentinel.utils.network import (
    UnsafeURL,
    create_safe_public_async_client,
    pop_validated_ips,
    validate_public_webhook_destination,
    validate_webhook_url_syntax,
)
from sentinel.utils.security import decrypt_with_device_keys

logger = logging.getLogger("sentinel.notifications.webhook")


def allow_http_webhooks() -> bool:
    """Reject plaintext HTTP webhook destinations in production."""
    env = (
        os.getenv("SENTINEL_ENVIRONMENT")
        or os.getenv("SENTINEL_ENV")
        or "development"
    ).strip().lower()
    return env != "production"


def sign_payload(payload: bytes, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"), payload, hashlib.sha256
    ).hexdigest()


async def deliver_webhook_attempt(
    webhook: Webhook,
    *,
    event: str,
    data: dict,
    delivery_id: str,
) -> tuple[bool, int | None, str | None]:
    """Return success, HTTP status, and a sanitized failure category."""
    body = json.dumps(
        {
            "event": event,
            "delivery_id": delivery_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    allow_http = allow_http_webhooks()
    try:
        validate_webhook_url_syntax(webhook.url, allow_http=allow_http)
        await validate_public_webhook_destination(webhook.url)
    except UnsafeURL:
        return False, None, "destination_rejected"
    pinned_ips = pop_validated_ips(webhook.url)

    stored_secret = webhook.secret
    try:
        secret = (
            decrypt_with_device_keys(stored_secret)
            if stored_secret.startswith("gAAAA")
            else stored_secret
        )
    except Exception:
        logger.exception("Webhook %s secret is unreadable", webhook.id)
        return False, None, "secret_unavailable"

    headers = {
        "Content-Type": "application/json",
        "X-Sentinel-Signature": sign_payload(body, secret),
        "X-Sentinel-Event": event,
        "X-Sentinel-Delivery": delivery_id,
    }
    try:
        async with create_safe_public_async_client(
            timeout=httpx.Timeout(10.0, connect=3.0),
            allow_http=allow_http and (urlsplit(webhook.url).scheme.lower() == "http"),
            reject_redirects=True,
            pinned_ips=pinned_ips,
            client_cls=httpx.AsyncClient,
        ) as client:
            response = await client.post(
                webhook.url, content=body, headers=headers
            )
    except UnsafeURL:
        return False, None, "destination_rejected"
    except httpx.TimeoutException:
        return False, None, "timeout"
    except httpx.HTTPError:
        return False, None, "network_error"
    if not (200 <= response.status_code < 300):
        return False, response.status_code, f"http_{response.status_code}"
    return True, response.status_code, None
