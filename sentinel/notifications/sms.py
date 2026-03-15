"""SMS notification channel via Twilio."""

from __future__ import annotations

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

        client = Client(account_sid, auth_token)
        message = client.messages.create(
            body=body[:1600],
            from_=from_number,
            to=to_number,
        )
        logger.info(f"SMS sent to {to_number}, SID: {message.sid}")
        return True
    except Exception as e:
        logger.error(f"SMS send failed: {e}")
        return False
