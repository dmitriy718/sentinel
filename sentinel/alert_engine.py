"""Alert classification, deduplication, and rate limiting."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable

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
    "camera_tamper": "high",
    "face_recognized": "info",
    "queue_long": "medium",
    "loiter": "medium",
    "parking": "medium",
    "plate_read": "info",
    "occupancy": "low",
    "system": "info",
    "multiple_incidents": "high",
}

# Severity-aware dedup windows: critical alerts stay short so they're never
# missed, but persistent-presence alerts (intrusion, detection, loiter) use a
# longer window to prevent flooding when a person sits in a zone continuously.
_DEDUP_WINDOW_BY_SEVERITY: dict[str, float] = {
    "critical": 30.0,
    "high": 300.0,     # 5 minutes
    "medium": 300.0,
    "low": 600.0,      # 10 minutes
    "info": 600.0,
}


class AlertEngine:
    """Classifies alerts, suppresses duplicates, and detects flood conditions."""

    def __init__(
        self,
        dedup_window_s: float = 30.0,
        flood_threshold: int = 5,
        flood_window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.dedup_window_s = dedup_window_s
        self.flood_threshold = flood_threshold
        self.flood_window_s = flood_window_s
        self._clock = clock
        self._last_alert: dict[tuple, float] = {}
        self._alert_times: dict[int, list[float]] = defaultdict(list)

    def classify_severity(self, alert_type: str) -> str:
        """Map alert type to severity level."""
        return SEVERITY_MAP.get(alert_type, "medium")

    def _get_dedup_window(self, alert_type: str) -> float:
        """Return the dedup window for this alert type based on its severity."""
        severity = self.classify_severity(alert_type)
        return _DEDUP_WINDOW_BY_SEVERITY.get(severity, self.dedup_window_s)

    def should_suppress(
        self, camera_id: int, alert_type: str, zone_id: int | None
    ) -> bool:
        """Check if this alert should be suppressed (duplicate within window).

        Uses severity-aware windows: critical alerts have a short 30s window
        so they're never missed, while high/medium alerts use 5 minutes to
        prevent flooding from persistent detections (e.g., person sitting
        in an exit zone).
        """
        key = (camera_id, alert_type, zone_id)
        now = self._clock()
        oldest_relevant = now - max(_DEDUP_WINDOW_BY_SEVERITY.values())
        self._last_alert = {
            existing_key: timestamp
            for existing_key, timestamp in self._last_alert.items()
            if timestamp >= oldest_relevant
        }
        last = self._last_alert.get(key)
        window = self._get_dedup_window(alert_type)

        if last is not None and (now - last) < window:
            return True

        self._last_alert[key] = now
        return False

    def record_alert(self, camera_id: int) -> None:
        """Record an alert timestamp for flood detection."""
        now = self._clock()
        cutoff = now - self.flood_window_s
        self._alert_times[camera_id].append(now)
        for existing_camera_id in list(self._alert_times.keys()):
            recent = [
                t for t in self._alert_times[existing_camera_id] if t > cutoff
            ]
            if recent:
                self._alert_times[existing_camera_id] = recent
            else:
                self._alert_times.pop(existing_camera_id, None)

    def is_flooding(self, camera_id: int) -> bool:
        """Check if camera is producing too many alerts (flood condition)."""
        now = self._clock()
        cutoff = now - self.flood_window_s
        recent = [t for t in self._alert_times.get(camera_id, []) if t > cutoff]
        if recent:
            self._alert_times[camera_id] = recent
        else:
            self._alert_times.pop(camera_id, None)
        return len(recent) >= self.flood_threshold
