"""Central notification routing — maps severity to channels with rate limiting."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from html import escape
from urllib.parse import urlsplit


class NotificationDispatcher:
    """Routes alerts to notification channels based on severity and user prefs.

    Includes per-channel rate limiting and medium-severity delayed dispatch.
    """

    IMMEDIATE_SEVERITIES = {"critical", "high"}
    DELAYED_SEVERITIES = {"medium"}  # dispatched after delay_seconds

    def __init__(
        self,
        delay_seconds: float = 30.0,
        sms_cooldown_s: float = 300.0,
    ):
        self.delay_seconds = delay_seconds
        self.sms_cooldown_s = sms_cooldown_s
        # Track last send time per (user_id, channel, alert_type)
        self._last_send: dict[tuple, float] = {}

    def get_channels(self, severity: str, user_prefs: dict) -> list[str]:
        """Determine which channels to send to immediately.

        Returns empty list for low/info (batched/scheduled).
        For critical, sends to ALL enabled channels.
        For high, sends to enabled channels.
        For medium, returns channels (caller should delay dispatch).
        """
        if severity not in self.IMMEDIATE_SEVERITIES and severity not in self.DELAYED_SEVERITIES:
            return []

        channels = []
        for channel_name, config in user_prefs.items():
            if isinstance(config, dict) and config.get("enabled", False):
                channels.append(channel_name)

        return channels

    def is_delayed(self, severity: str) -> bool:
        """Check if this severity level requires delayed dispatch."""
        return severity in self.DELAYED_SEVERITIES

    def should_rate_limit(
        self,
        user_id: int,
        channel: str,
        alert_type: str,
    ) -> bool:
        """Check if this notification should be rate-limited.

        SMS: max 1 per alert type per 5 minutes.
        Other channels: no additional rate limiting beyond alert dedup.
        """
        if channel != "sms":
            return False

        key = (user_id, channel, alert_type)
        now = time.monotonic()
        cutoff = now - self.sms_cooldown_s
        self._last_send = {
            existing_key: ts
            for existing_key, ts in self._last_send.items()
            if ts > cutoff
        }
        last = self._last_send.get(key)

        if last is not None and (now - last) < self.sms_cooldown_s:
            return True

        self._last_send[key] = now
        return False

    def get_extra_recipients(self, profile_config: dict) -> list[dict]:
        """Extract extra notification recipients from profile config."""
        return profile_config.get("extra_recipients", [])

    def format_message(
        self,
        alert_type: str,
        severity: str,
        camera_name: str,
        confidence: float,
        timestamp: datetime | None = None,
        clip_url: str | None = None,
    ) -> str:
        """Format a human-readable alert message for SMS/Telegram/WhatsApp."""
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)

        severity_emoji = {
            "critical": "\U0001f6a8",
            "high": "\u26a0\ufe0f",
            "medium": "\U0001f4cb",
            "low": "\u2139\ufe0f",
            "info": "\U0001f4ca",
        }
        emoji = severity_emoji.get(severity, "\U0001f4cb")

        msg = (
            f"{emoji} Sentinel AI Alert\n"
            f"Type: {alert_type.replace('_', ' ').title()}\n"
            f"Severity: {severity.upper()}\n"
            f"Camera: {camera_name}\n"
            f"Confidence: {confidence:.0%}\n"
            f"Time: {timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )

        if clip_url:
            msg += f"\nView clip: {clip_url}"

        return msg

    def format_html_email(
        self,
        alert_type: str,
        severity: str,
        camera_name: str,
        confidence: float,
        timestamp: datetime | None = None,
        clip_url: str | None = None,
        thumbnail_cid: str | None = None,
    ) -> str:
        """Format an HTML email body for alert notifications."""
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)

        severity_colors = {
            "critical": "#dc2626",
            "high": "#ea580c",
            "medium": "#ca8a04",
            "low": "#2563eb",
            "info": "#6b7280",
        }
        color = severity_colors.get(severity, "#6b7280")
        safe_alert_type = escape(alert_type.replace("_", " ").title())
        safe_severity = escape(severity.upper())
        safe_camera_name = escape(camera_name)
        safe_clip_url = ""
        if clip_url:
            scheme = urlsplit(clip_url).scheme.lower()
            if scheme in {"http", "https"}:
                safe_clip_url = escape(clip_url, quote=True)
        safe_thumbnail_cid = escape(thumbnail_cid or "", quote=True)

        thumbnail_html = ""
        if thumbnail_cid:
            thumbnail_html = f'<img src="cid:{safe_thumbnail_cid}" alt="Alert thumbnail" style="max-width:100%;border-radius:8px;margin-top:16px;">'

        clip_html = ""
        if safe_clip_url:
            clip_html = f'<a href="{safe_clip_url}" style="display:inline-block;padding:10px 24px;background:{color};color:white;text-decoration:none;border-radius:6px;margin-top:16px;font-weight:bold;">View Clip</a>'

        return f"""<!DOCTYPE html>
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;margin:0;padding:20px;background:#f3f4f6;">
<div style="max-width:480px;margin:0 auto;background:white;border-radius:12px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,0.1);">
<div style="background:{color};color:white;padding:16px 24px;">
<h2 style="margin:0;font-size:18px;">Sentinel AI Alert</h2>
</div>
<div style="padding:24px;">
<table style="width:100%;border-collapse:collapse;font-size:14px;">
<tr><td style="padding:8px 0;color:#6b7280;width:100px;">Type</td><td style="padding:8px 0;font-weight:600;">{safe_alert_type}</td></tr>
<tr><td style="padding:8px 0;color:#6b7280;">Severity</td><td style="padding:8px 0;"><span style="background:{color};color:white;padding:2px 10px;border-radius:12px;font-size:12px;font-weight:600;">{safe_severity}</span></td></tr>
<tr><td style="padding:8px 0;color:#6b7280;">Camera</td><td style="padding:8px 0;font-weight:600;">{safe_camera_name}</td></tr>
<tr><td style="padding:8px 0;color:#6b7280;">Confidence</td><td style="padding:8px 0;">{confidence:.0%}</td></tr>
<tr><td style="padding:8px 0;color:#6b7280;">Time</td><td style="padding:8px 0;">{timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}</td></tr>
</table>
{thumbnail_html}
<div style="text-align:center;margin-top:16px;">
{clip_html}
</div>
</div>
<div style="padding:12px 24px;background:#f9fafb;text-align:center;font-size:12px;color:#9ca3af;">
Sentinel AI &mdash; Edge Surveillance &amp; Analytics
</div>
</div>
</body>
</html>"""
