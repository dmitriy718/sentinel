"""WhatsApp notification channel via Twilio."""

from __future__ import annotations

import asyncio
import logging

from sentinel.utils.network import UnsafeURL, resolve_and_validate_public_ips

logger = logging.getLogger("sentinel.notifications.whatsapp")


async def send_whatsapp_alert(
    to_number: str,
    body: str,
    account_sid: str,
    auth_token: str,
    from_number: str,
    media_url: str | None = None,
) -> bool:
    """Send a WhatsApp message via Twilio."""
    if media_url:
        try:
            await resolve_and_validate_public_ips(media_url, allow_http=False)
        except UnsafeURL:
            logger.error("WhatsApp media_url rejected: must be a public HTTPS URL")
            return False

    try:
        from twilio.rest import Client

        kwargs = {
            "body": body,
            "from_": f"whatsapp:{from_number}",
            "to": f"whatsapp:{to_number}",
        }
        if media_url:
            kwargs["media_url"] = [media_url]

        def send():
            client = Client(account_sid, auth_token)
            return client.messages.create(**kwargs)

        message = await asyncio.to_thread(send)
        logger.info("WhatsApp sent (SID=%s)", message.sid)
        return True
    except Exception as exc:
        logger.error("WhatsApp send failed: %s", type(exc).__name__)
        return False
