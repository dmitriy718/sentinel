"""SMS notification channel via Twilio."""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("sentinel.notifications.sms")


async def send_sms_alert(
    to_number: str,
    body: str,
    account_sid: str,
    auth_token: str,
    from_number: str,
) -> bool:
    """Send an SMS alert via Twilio."""
    try:
        from twilio.rest import Client

        def send():
            client = Client(account_sid, auth_token)
            return client.messages.create(
                body=body[:1600],
                from_=from_number,
                to=to_number,
            )

        message = await asyncio.to_thread(send)
        logger.info("SMS sent (SID=%s)", message.sid)
        return True
    except Exception as exc:
        logger.error("SMS send failed: %s", type(exc).__name__)
        return False
