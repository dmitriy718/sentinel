"""Remote management — optional heartbeat to admin server.

Sends periodic health and status reports to a configured admin endpoint.
Toggleable by customer. Disabled by default.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timezone

import httpx
import redis as redis_lib

from sentinel.config import load_config
from sentinel.license import get_device_id, validate_license

logger = logging.getLogger("sentinel.remote")

DEFAULT_HEARTBEAT_INTERVAL = 300  # 5 minutes


class HeartbeatClient:
    """Sends periodic heartbeat to the admin server.

    Reports: device ID, online status, system health, alert count,
    software version, license status.

    Disabled by default. Enable by setting remote.admin_url in config.
    """

    def __init__(
        self,
        admin_url: str | None = None,
        api_key: str | None = None,
        interval_s: float = DEFAULT_HEARTBEAT_INTERVAL,
    ):
        self.admin_url = admin_url
        self.api_key = api_key
        self.interval_s = interval_s
        self._running = False
        self._thread: threading.Thread | None = None

    @property
    def enabled(self) -> bool:
        return self.admin_url is not None

    def start(self) -> None:
        """Start the heartbeat thread."""
        if not self.enabled:
            logger.info("Heartbeat disabled — no admin_url configured")
            return

        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info(f"Heartbeat started — reporting to {self.admin_url} every {self.interval_s}s")

    def stop(self) -> None:
        self._running = False
        if self._thread:
            self._thread.join(timeout=5)

    def _build_payload(self) -> dict:
        """Build the heartbeat payload."""
        config = load_config()
        device_id = get_device_id()
        license_info = validate_license()

        # Get health from Redis (published by watchdog)
        health = {}
        try:
            r = redis_lib.Redis.from_url(config.redis.url)
            health_raw = r.get("sentinel:health")
            if health_raw:
                health = json.loads(health_raw)
        except Exception:
            pass

        # Get alert count from Redis
        alert_count = 0
        try:
            r = redis_lib.Redis.from_url(config.redis.url)
            count_raw = r.get("sentinel:alert_count")
            if count_raw:
                alert_count = int(count_raw)
        except Exception:
            pass

        return {
            "device_id": device_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": "0.1.0",
            "online": True,
            "customer_name": license_info.customer_name,
            "license_valid": license_info.valid,
            "license_expiry": license_info.expiry_date,
            "license_days_remaining": license_info.days_until_expiry,
            "health": {
                "cpu_percent": health.get("cpu_percent"),
                "memory_percent": health.get("memory_percent"),
                "disk_percent": health.get("disk_percent"),
                "gpu_temp_c": health.get("gpu_temp_c"),
                "safe_mode": health.get("safe_mode", False),
            },
            "alert_count_today": alert_count,
        }

    def _send_heartbeat(self) -> bool:
        """Send a single heartbeat to the admin server."""
        try:
            payload = self._build_payload()
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["X-API-Key"] = self.api_key

            response = httpx.post(
                f"{self.admin_url}/api/heartbeat",
                json=payload,
                headers=headers,
                timeout=10,
            )

            if response.status_code == 200:
                # Check for config push from admin
                data = response.json()
                if data.get("config_update"):
                    self._apply_config_update(data["config_update"])
                return True
            else:
                logger.warning(f"Heartbeat failed: HTTP {response.status_code}")
                return False

        except Exception as e:
            logger.debug(f"Heartbeat send failed (admin may be offline): {e}")
            return False

    def _apply_config_update(self, update: dict) -> None:
        """Apply a configuration update pushed by the admin server."""
        logger.info(f"Received config update from admin: {list(update.keys())}")
        # Write to a pending-updates file for the watchdog to pick up
        from pathlib import Path
        updates_path = Path("/mnt/sentinel-data/pending_config_update.json")
        updates_path.write_text(json.dumps(update, indent=2))
        logger.info(f"Config update saved to {updates_path}")

    def _loop(self) -> None:
        """Main heartbeat loop."""
        while self._running:
            self._send_heartbeat()
            time.sleep(self.interval_s)
