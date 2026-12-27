"""Lightweight asynchronous notification dispatch with bounded retries."""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("sentinel.notifications.tasks")

MAX_RETRIES = 3
BASE_RETRY_DELAY = 2.0


def _safe_error(exc: Exception) -> str:
    """Classify provider failures without persisting URLs or credentials."""
    if isinstance(exc, KeyError):
        return "missing_channel_configuration"
    if isinstance(exc, (ValueError, TypeError)):
        return "invalid_channel_configuration"
    if isinstance(exc, asyncio.TimeoutError):
        return "provider_timeout"
    return f"provider_error:{type(exc).__name__}"


async def _dispatch(
    channel: str,
    message: str,
    config: dict,
    thumbnail_path: str | None,
    clip_path: str | None,
    html_body: str | None = None,
    tenant_id: int | None = None,
) -> bool:
    if channel == "email":
        from sentinel.notifications.email import send_email_alert

        return await send_email_alert(
            to_email=config["to_email"],
            subject="Sentinel AI Alert",
            body_text=message,
            smtp_host=config["smtp_host"],
            smtp_port=config.get("smtp_port", 587),
            smtp_user=config["smtp_user"],
            smtp_password=config["smtp_password"],
            thumbnail_path=thumbnail_path,
            body_html=html_body,
            tenant_id=tenant_id,
        )
    if channel == "sms":
        from sentinel.notifications.sms import send_sms_alert

        return await send_sms_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    if channel == "whatsapp":
        from sentinel.notifications.whatsapp import send_whatsapp_alert

        return await send_whatsapp_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    if channel == "telegram":
        from sentinel.notifications.telegram import send_telegram_alert

        return await send_telegram_alert(
            chat_id=config["chat_id"],
            text=message,
            bot_token=config["bot_token"],
            thumbnail_path=thumbnail_path,
            clip_path=clip_path,
            tenant_id=tenant_id,
        )
    if channel == "slack":
        from sentinel.notifications.slack import send_slack_alert

        return await send_slack_alert(
            webhook_url=config["webhook_url"],
            text=message,
            severity=config.get("severity"),
            camera_name=config.get("camera_name"),
        )
    logger.error("Unknown channel: %s", channel)
    return False


async def dispatch_with_tracking(
    channel: str,
    message: str,
    channel_config: dict,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
    html_body: str | None = None,
    max_retries: int = MAX_RETRIES,
    base_delay: float = BASE_RETRY_DELAY,
    tenant_id: int | None = None,
) -> dict:
    """Dispatch with exponential backoff and return a durable status payload."""
    last_error: str | None = None
    for attempt in range(1, max_retries + 2):
        try:
            success = await _dispatch(
                channel,
                message,
                channel_config,
                thumbnail_path,
                clip_path,
                html_body,
                tenant_id=tenant_id,
            )
            if success:
                logger.info(
                    "Notification delivered via %s (attempt %d)",
                    channel,
                    attempt,
                )
                return {
                    "channel": channel,
                    "delivery_status": "delivered",
                    "retry_count": attempt - 1,
                    "last_error": None,
                }
            raise RuntimeError(f"Channel {channel} returned failure")
        except Exception as exc:
            last_error = _safe_error(exc)
            if attempt <= max_retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    "Notification retry %d/%d for %s in %.1fs: %s",
                    attempt,
                    max_retries,
                    channel,
                    delay,
                    last_error,
                )
                await asyncio.sleep(delay)

    logger.error(
        "Notification permanently failed via %s after %d attempts: %s",
        channel,
        max_retries + 1,
        last_error,
    )
    return {
        "channel": channel,
        "delivery_status": "failed",
        "retry_count": max_retries,
        "last_error": last_error,
    }
