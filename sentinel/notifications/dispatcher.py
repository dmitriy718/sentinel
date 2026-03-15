"""Central notification routing — maps severity to channels."""

from __future__ import annotations

from datetime import datetime, timezone


class NotificationDispatcher:
    """Routes alerts to notification channels based on severity and user prefs."""

    IMMEDIATE_SEVERITIES = {"critical", "high", "medium"}

    def get_channels(self, severity: str, user_prefs: dict) -> list[str]:
        """Determine which channels to send to immediately.

        Returns empty list for low/info (batched/scheduled).
        """
        if severity not in self.IMMEDIATE_SEVERITIES:
            return []

        channels = []
        for channel_name, config in user_prefs.items():
            if isinstance(config, dict) and config.get("enabled", False):
                channels.append(channel_name)

        return channels

    def format_message(
        self,
        alert_type: str,
        severity: str,
        camera_name: str,
        confidence: float,
        timestamp: datetime | None = None,
    ) -> str:
        """Format a human-readable alert message."""
        if timestamp is None:
            timestamp = datetime.now(timezone.utc)

        severity_emoji = {
            "critical": "🚨",
            "high": "⚠️",
            "medium": "📋",
            "low": "ℹ️",
            "info": "📊",
        }
        emoji = severity_emoji.get(severity, "📋")

        return (
            f"{emoji} Sentinel AI Alert\n"
            f"Type: {alert_type.replace('_', ' ').title()}\n"
            f"Severity: {severity.upper()}\n"
            f"Camera: {camera_name}\n"
            f"Confidence: {confidence:.0%}\n"
            f"Time: {timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')}"
        )
