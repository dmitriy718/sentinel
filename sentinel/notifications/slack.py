"""Slack notification channel via Incoming Webhooks."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import httpx

logger = logging.getLogger("sentinel.notifications.slack")

# Severity-to-color mapping for Slack attachment sidebar
_SEVERITY_COLORS = {
    "critical": "#dc2626",
    "high": "#ea580c",
    "medium": "#ca8a04",
    "low": "#2563eb",
    "info": "#6b7280",
}


def _build_slack_payload(
    text: str,
    severity: str | None = None,
    camera_name: str | None = None,
    timestamp: datetime | None = None,
) -> dict:
    """Build a Slack Block Kit payload with rich formatting.

    Uses a combination of sections and an attachment for severity color.
    Falls back to a simple text message if no structured data is provided.
    """
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    color = _SEVERITY_COLORS.get(severity or "", "#6b7280")

    blocks: list[dict] = [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": text,
            },
        },
    ]

    # Add context block with camera and timestamp if available
    context_elements: list[dict] = []
    if camera_name:
        context_elements.append({
            "type": "mrkdwn",
            "text": f"*Camera:* {camera_name}",
        })
    context_elements.append({
        "type": "mrkdwn",
        "text": f"*Time:* {timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}",
    })
    if context_elements:
        blocks.append({
            "type": "context",
            "elements": context_elements,
        })

    return {
        "text": text,  # Fallback for notifications
        "attachments": [
            {
                "color": color,
                "blocks": blocks,
            },
        ],
    }


async def send_slack_alert(
    webhook_url: str,
    text: str,
    severity: str | None = None,
    camera_name: str | None = None,
    timestamp: datetime | None = None,
) -> bool:
    """Send an alert to Slack via Incoming Webhook.

    Args:
        webhook_url: Slack Incoming Webhook URL.
        text: Alert message text (supports Slack mrkdwn formatting).
        severity: Alert severity for color coding (critical/high/medium/low/info).
        camera_name: Camera name to display in context.
        timestamp: Alert timestamp (defaults to now UTC).

    Returns:
        True if sent successfully, False otherwise.
    """
    payload = _build_slack_payload(
        text=text,
        severity=severity,
        camera_name=camera_name,
        timestamp=timestamp,
    )

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                webhook_url,
                content=json.dumps(payload),
                headers={"Content-Type": "application/json"},
            )
            if response.status_code == 200 and response.text == "ok":
                logger.info("Slack notification sent successfully")
                return True
            else:
                logger.error(
                    f"Slack webhook returned {response.status_code}: {response.text}"
                )
                return False
    except Exception as e:
        logger.error(f"Slack send failed: {e}")
        return False
