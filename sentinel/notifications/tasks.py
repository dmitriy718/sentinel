"""Celery task definitions for async notification dispatch with retry logic."""

from __future__ import annotations

import asyncio
import logging
import time

from celery import Celery

from sentinel.config import load_config

logger = logging.getLogger("sentinel.notifications.tasks")

config = load_config()
celery_app = Celery("sentinel", broker=config.redis.url)
celery_app.conf.task_serializer = "json"
celery_app.conf.result_serializer = "json"

# Retry configuration: up to 3 retries with exponential backoff (2s, 4s, 8s)
MAX_RETRIES = 3
BASE_RETRY_DELAY = 2.0  # seconds


@celery_app.task(bind=True, max_retries=MAX_RETRIES, default_retry_delay=30)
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

    Retries up to 3 times with exponential backoff (2s, 4s, 8s) on failure.
    Each retry attempt is logged with the attempt number and error details.
    """
    attempt = self.request.retries + 1
    try:
        success = asyncio.run(
            _dispatch(channel, alert_message, channel_config, thumbnail_path, clip_path, html_body)
        )
        if not success:
            raise RuntimeError(f"Channel {channel} returned failure")
        logger.info(f"Notification sent via {channel} (attempt {attempt})")
        return {"channel": channel, "status": "sent", "attempt": attempt}
    except Exception as exc:
        retry_delay = BASE_RETRY_DELAY * (2 ** self.request.retries)
        logger.error(
            f"Notification failed via {channel} (attempt {attempt}/{MAX_RETRIES + 1}): {exc}. "
            f"{'Retrying in ' + str(retry_delay) + 's' if attempt <= MAX_RETRIES else 'No more retries'}"
        )
        if attempt <= MAX_RETRIES:
            raise self.retry(exc=exc, countdown=retry_delay)
        raise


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
    elif channel == "slack":
        from sentinel.notifications.slack import send_slack_alert

        return await send_slack_alert(
            webhook_url=config["webhook_url"],
            text=message,
            severity=config.get("severity"),
            camera_name=config.get("camera_name"),
        )
    else:
        logger.error(f"Unknown channel: {channel}")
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
) -> dict:
    """Dispatch a notification with inline retry logic and delivery tracking.

    This function is used for direct (non-Celery) dispatch, e.g., for test
    notifications. It retries with exponential backoff and returns a result
    dict with delivery status.

    Returns:
        dict with keys: channel, delivery_status, retry_count, last_error
    """
    last_error: str | None = None
    for attempt in range(1, max_retries + 2):  # +2 because range is exclusive and we start at 1
        try:
            success = await _dispatch(
                channel, message, channel_config, thumbnail_path, clip_path, html_body
            )
            if success:
                logger.info(f"Notification delivered via {channel} (attempt {attempt})")
                return {
                    "channel": channel,
                    "delivery_status": "delivered",
                    "retry_count": attempt - 1,
                    "last_error": None,
                }
            else:
                last_error = f"Channel {channel} returned failure"
                raise RuntimeError(last_error)
        except Exception as exc:
            last_error = str(exc)
            if attempt <= max_retries:
                delay = base_delay * (2 ** (attempt - 1))
                logger.warning(
                    f"Notification retry {attempt}/{max_retries} for {channel}: {exc}. "
                    f"Retrying in {delay}s"
                )
                await asyncio.sleep(delay)
            else:
                logger.error(
                    f"Notification permanently failed for {channel} after "
                    f"{max_retries + 1} attempts: {exc}"
                )

    return {
        "channel": channel,
        "delivery_status": "failed",
        "retry_count": max_retries,
        "last_error": last_error,
    }
