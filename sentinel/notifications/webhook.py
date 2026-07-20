"""One bounded, signed webhook delivery attempt."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone

import httpx

from sentinel.models.webhook import Webhook
from sentinel.utils.network import (
    UnsafeURL,
    validate_public_webhook_destination,
)
from sentinel.utils.security import decrypt_value, get_device_key

logger = logging.getLogger("sentinel.notifications.webhook")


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
    try:
        await validate_public_webhook_destination(webhook.url)
    except UnsafeURL:
        return False, None, "destination_rejected"

    stored_secret = webhook.secret
    try:
        secret = (
            decrypt_value(stored_secret, get_device_key())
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
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=3.0),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = await client.post(
                webhook.url, content=body, headers=headers
            )
    except httpx.TimeoutException:
        return False, None, "timeout"
    except httpx.HTTPError:
        return False, None, "network_error"
    if response.status_code >= 400:
        return False, response.status_code, f"http_{response.status_code}"
    return True, response.status_code, None
