"""WhatsApp notification channel via Twilio."""

from __future__ import annotations

import logging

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
    try:
        from twilio.rest import Client

        client = Client(account_sid, auth_token)
        kwargs = {
            "body": body,
            "from_": f"whatsapp:{from_number}",
            "to": f"whatsapp:{to_number}",
        }
        if media_url:
            kwargs["media_url"] = [media_url]

        message = client.messages.create(**kwargs)
        logger.info(f"WhatsApp sent to {to_number}, SID: {message.sid}")
        return True
    except Exception as e:
        logger.error(f"WhatsApp send failed: {e}")
        return False
