"""Redis subscriber that persists alerts to database and dispatches notifications."""

from __future__ import annotations

import asyncio
import json
import logging

import redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from sentinel.config import load_config
from sentinel.models.base import get_engine, get_session
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.user import User
from sentinel.notifications.dispatcher import NotificationDispatcher
from sentinel.notifications.tasks import send_notification

logger = logging.getLogger("sentinel.alert_worker")


async def persist_alert(engine: AsyncEngine, alert_data: dict) -> int | None:
    """Save alert and clip to database. Returns alert ID."""
    async for session in get_session(engine):
        alert = Alert(
            tenant_id=alert_data["tenant_id"],
            camera_id=alert_data["camera_id"],
            zone_id=alert_data.get("zone_id"),
            alert_type=alert_data["alert_type"],
            severity=alert_data["severity"],
            confidence=alert_data["confidence"],
            bbox=alert_data.get("bbox"),
            metadata_={"class_name": alert_data.get("class_name")},
        )
        session.add(alert)
        await session.flush()

        if alert_data.get("clip_path"):
            clip = AlertClip(
                alert_id=alert.id,
                file_path=alert_data["clip_path"],
                thumbnail_path=alert_data.get("thumbnail_path"),
                duration_s=30.0,
                size_bytes=0,
            )
            session.add(clip)

        await session.commit()
        logger.info(f"Alert persisted: id={alert.id}, type={alert.alert_type}")
        return alert.id

    return None


async def dispatch_notifications(
    engine: AsyncEngine, alert_data: dict, dispatcher: NotificationDispatcher
) -> None:
    """Send notifications for an alert to all relevant users."""
    severity = alert_data["severity"]

    # Medium severity: delayed dispatch
    if dispatcher.is_delayed(severity):
        import asyncio
        await asyncio.sleep(dispatcher.delay_seconds)

    async for session in get_session(engine):
        result = await session.execute(
            select(User).where(
                User.tenant_id == alert_data["tenant_id"],
                User.is_active.is_(True),
            )
        )
        users = result.scalars().all()

        text_message = dispatcher.format_message(
            alert_type=alert_data["alert_type"],
            severity=severity,
            camera_name=f"Camera {alert_data['camera_id']}",
            confidence=alert_data["confidence"],
        )

        html_message = dispatcher.format_html_email(
            alert_type=alert_data["alert_type"],
            severity=severity,
            camera_name=f"Camera {alert_data['camera_id']}",
            confidence=alert_data["confidence"],
            thumbnail_cid="alert-thumbnail" if alert_data.get("thumbnail_path") else None,
        )

        for user in users:
            prefs = user.notification_prefs or {}
            channels = dispatcher.get_channels(severity, prefs)

            for channel in channels:
                # Per-channel rate limiting
                if dispatcher.should_rate_limit(user.id, channel, alert_data["alert_type"]):
                    logger.info(f"Rate-limited {channel} for user {user.id}")
                    continue

                channel_config = prefs.get(channel, {})
                send_notification.delay(
                    channel=channel,
                    alert_message=text_message,
                    channel_config=channel_config,
                    thumbnail_path=alert_data.get("thumbnail_path"),
                    clip_path=alert_data.get("clip_path"),
                    html_body=html_message if channel == "email" else None,
                )

        # Dispatch to extra recipients from profile config (e.g., weapons scan -> support@horizonsvc.com)
        profile_config = alert_data.get("profile_config", {})
        for recipient in dispatcher.get_extra_recipients(profile_config):
            if recipient.get("channel") == "email" and recipient.get("address"):
                send_notification.delay(
                    channel="email",
                    alert_message=text_message,
                    channel_config={"enabled": True, "to_email": recipient["address"]},
                    thumbnail_path=alert_data.get("thumbnail_path"),
                    clip_path=alert_data.get("clip_path"),
                    html_body=html_message,
                )

        # Deliver to webhooks
        try:
            from sentinel.api.webhooks import deliver_webhook

            await deliver_webhook(
                session=session,
                tenant_id=alert_data["tenant_id"],
                event="alert.created",
                data={
                    "alert_type": alert_data["alert_type"],
                    "severity": severity,
                    "camera_id": alert_data["camera_id"],
                    "confidence": alert_data["confidence"],
                    "zone_id": alert_data.get("zone_id"),
                },
            )
        except Exception as exc:
            logger.error(f"Webhook delivery failed: {exc}", exc_info=True)


async def _process_alert(
    engine: AsyncEngine, alert_data: dict, dispatcher: NotificationDispatcher
) -> None:
    """Process a single alert: persist + dispatch."""
    alert_id = await persist_alert(engine, alert_data)
    if alert_id:
        await dispatch_notifications(engine, alert_data, dispatcher)


def run_alert_subscriber() -> None:
    """Subscribe to Redis alert channel and process alerts."""
    config = load_config()
    engine = get_engine(config.database.url)
    dispatcher = NotificationDispatcher()
    r = redis.Redis.from_url(config.redis.url)
    pubsub = r.pubsub()
    pubsub.subscribe("sentinel:alerts")

    loop = asyncio.new_event_loop()
    logger.info("Alert subscriber started, listening on sentinel:alerts")

    try:
        for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                alert_data = json.loads(message["data"])
                loop.run_until_complete(_process_alert(engine, alert_data, dispatcher))
            except Exception as e:
                logger.error(f"Alert processing error: {e}", exc_info=True)
    finally:
        loop.run_until_complete(engine.dispose())
        loop.close()


if __name__ == "__main__":
    from sentinel.utils.logging import setup_logging

    setup_logging("sentinel.alert_worker")
    run_alert_subscriber()
