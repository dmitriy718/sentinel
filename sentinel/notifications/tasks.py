"""Celery task definitions for async notification dispatch."""

from __future__ import annotations

import asyncio
import logging

from celery import Celery

from sentinel.config import load_config

logger = logging.getLogger("sentinel.notifications.tasks")

config = load_config()
celery_app = Celery("sentinel", broker=config.redis.url)
celery_app.conf.task_serializer = "json"
celery_app.conf.result_serializer = "json"


@celery_app.task(bind=True, max_retries=3, default_retry_delay=30)
def send_notification(
    self,
    channel: str,
    alert_message: str,
    channel_config: dict,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
    html_body: str | None = None,
):
    """Dispatch a notification via the specified channel.

    Retries up to 3 times with 30s delay on failure.
    """
    try:
        success = asyncio.run(
            _dispatch(channel, alert_message, channel_config, thumbnail_path, clip_path, html_body)
        )
        if not success:
            raise RuntimeError(f"Channel {channel} returned failure")
        return {"channel": channel, "status": "sent"}
    except Exception as exc:
        logger.error(f"Notification failed ({channel}): {exc}")
        raise self.retry(exc=exc)


async def _dispatch(
    channel: str,
    message: str,
    config: dict,
    thumbnail_path: str | None,
    clip_path: str | None,
    html_body: str | None = None,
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
        )
    elif channel == "sms":
        from sentinel.notifications.sms import send_sms_alert

        return await send_sms_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    elif channel == "whatsapp":
        from sentinel.notifications.whatsapp import send_whatsapp_alert

        return await send_whatsapp_alert(
            to_number=config["to_number"],
            body=message,
            account_sid=config["account_sid"],
            auth_token=config["auth_token"],
            from_number=config["from_number"],
        )
    elif channel == "telegram":
        from sentinel.notifications.telegram import send_telegram_alert

        return await send_telegram_alert(
            chat_id=config["chat_id"],
            text=message,
            bot_token=config["bot_token"],
            thumbnail_path=thumbnail_path,
            clip_path=clip_path,
        )
    else:
        logger.error(f"Unknown channel: {channel}")
        return False
