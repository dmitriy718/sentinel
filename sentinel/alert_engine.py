"""Alert classification, deduplication, and rate limiting."""

from __future__ import annotations

import time
from collections import defaultdict

SEVERITY_MAP: dict[str, str] = {
    "weapon": "critical",
    "fight": "critical",
    "smoke": "critical",
    "fire": "critical",
    "smoke_fire": "critical",
    "face_banned": "critical",
    "intrusion": "high",
    "face_unknown": "high",
    "theft": "high",
    "vandalism": "high",
    "trespass": "high",
    "face_recognized": "info",
    "queue_long": "medium",
    "loiter": "medium",
    "parking": "medium",
    "plate_read": "info",
    "occupancy": "low",
    "system": "info",
}


class AlertEngine:
    """Classifies alerts, suppresses duplicates, and detects flood conditions."""

    def __init__(
        self,
        dedup_window_s: float = 30.0,
        flood_threshold: int = 5,
        flood_window_s: float = 60.0,
    ):
        self.dedup_window_s = dedup_window_s
        self.flood_threshold = flood_threshold
        self.flood_window_s = flood_window_s
        self._last_alert: dict[tuple, float] = {}
        self._alert_times: dict[int, list[float]] = defaultdict(list)

    def classify_severity(self, alert_type: str) -> str:
        """Map alert type to severity level."""
        return SEVERITY_MAP.get(alert_type, "medium")

    def should_suppress(
        self, camera_id: int, alert_type: str, zone_id: int | None
    ) -> bool:
        """Check if this alert should be suppressed (duplicate within window)."""
        key = (camera_id, alert_type, zone_id)
        now = time.monotonic()
        last = self._last_alert.get(key)

        if last is not None and (now - last) < self.dedup_window_s:
            return True

        self._last_alert[key] = now
        return False

    def record_alert(self, camera_id: int) -> None:
        """Record an alert timestamp for flood detection."""
        now = time.monotonic()
        self._alert_times[camera_id].append(now)
        cutoff = now - self.flood_window_s
        self._alert_times[camera_id] = [
            t for t in self._alert_times[camera_id] if t > cutoff
        ]

    def is_flooding(self, camera_id: int) -> bool:
        """Check if camera is producing too many alerts (flood condition)."""
        now = time.monotonic()
        cutoff = now - self.flood_window_s
        recent = [t for t in self._alert_times.get(camera_id, []) if t > cutoff]
        return len(recent) >= self.flood_threshold
