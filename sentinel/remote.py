"""Remote management — optional heartbeat to admin server.

Sends periodic health and status reports to a configured admin endpoint.
Toggleable by customer. Disabled by default.
"""

from __future__ import annotations

import json
import logging
import threading
import asyncio
from urllib.parse import urlsplit
from datetime import datetime, timezone

import httpx
import redis as redis_lib

from sentinel.config import load_config
from sentinel.license import get_device_id, validate_license
from sentinel.utils.network import (
    create_safe_public_async_client,
    pop_validated_ips,
    validate_public_webhook_destination,
    validate_webhook_url_syntax,
)
from sentinel.version import __version__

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
        self._stop_event = threading.Event()
        self._needs_initial_dns_check = False

    @property
    def enabled(self) -> bool:
        return self.admin_url is not None

    def start(self) -> None:
        """Start the heartbeat thread (safe inside or outside a running asyncio loop)."""
        if not self.enabled:
            logger.info("Heartbeat disabled — no admin_url configured")
            return

        try:
            if urlsplit(self.admin_url or "").scheme.lower() != "https":
                raise ValueError("HTTPS is required")
            validate_webhook_url_syntax(self.admin_url or "")
            try:
                asyncio.get_running_loop()
                has_running_loop = True
            except RuntimeError:
                has_running_loop = False

            if has_running_loop:
                self._needs_initial_dns_check = True
            else:
                self._needs_initial_dns_check = False
                asyncio.run(validate_public_webhook_destination(self.admin_url or ""))
        except Exception:
            logger.error("Heartbeat URL is not a safe public destination")
            return
        self._running = True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        logger.info(f"Heartbeat started — reporting to {self.admin_url} every {self.interval_s}s")

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _build_payload(self) -> dict:
        """Build the heartbeat payload."""
        config = load_config()
        device_id = get_device_id()
        license_info = validate_license()

        health = {}
        alert_count = 0
        r = None
        try:
            r = redis_lib.Redis.from_url(
                config.redis.url,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
            )
            health_raw = r.get("sentinel:health")
            if health_raw:
                health = json.loads(health_raw)
            count_raw = r.get("sentinel:alert_count")
            if count_raw:
                alert_count = int(count_raw)
        except Exception:
            logger.debug("Heartbeat could not read local health state")
        finally:
            if r is not None:
                r.close()

        return {
            "device_id": device_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "version": __version__,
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

    async def _post_heartbeat_async(
        self, target: str, payload: dict, headers: dict[str, str]
    ) -> httpx.Response:
        await validate_public_webhook_destination(target)
        pinned_ips = pop_validated_ips(target)
        async with create_safe_public_async_client(
            timeout=10.0,
            allow_http=False,
            pinned_ips=pinned_ips,
            client_cls=httpx.AsyncClient,
        ) as client:
            return await client.post(target, json=payload, headers=headers)

    def _send_heartbeat(self) -> bool:
        """Send a single heartbeat to the admin server."""
        try:
            payload = self._build_payload()
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["X-API-Key"] = self.api_key

            target = f"{self.admin_url.rstrip('/')}/api/heartbeat"
            if urlsplit(target).scheme.lower() != "https":
                raise ValueError("HTTPS is required")
            response = asyncio.run(self._post_heartbeat_async(target, payload, headers))

            if response.status_code == 200:
                return True
            else:
                logger.warning(f"Heartbeat failed: HTTP {response.status_code}")
                return False

        except Exception as e:
            logger.debug(f"Heartbeat send failed (admin may be offline): {e}")
            return False

    def _loop(self) -> None:
        """Main heartbeat loop."""
        if self._needs_initial_dns_check:
            try:
                asyncio.run(validate_public_webhook_destination(self.admin_url or ""))
                self._needs_initial_dns_check = False
            except Exception:
                logger.error("Heartbeat URL is not a safe public destination")
                self._running = False
                return
        while self._running and not self._stop_event.is_set():
            self._send_heartbeat()
            self._stop_event.wait(self.interval_s)
