"""Process monitor — watches Sentinel services and restarts on failure."""

from __future__ import annotations

import logging
from pathlib import Path
import shutil
import subprocess
import time

logger = logging.getLogger("sentinel.watchdog.monitor")

SERVICES = [
    "sentinel-inference",
    "sentinel-api",
    "sentinel-worker",
]


class ProcessMonitor:
    """Monitors systemd services and restarts them on failure.

    Tracks restart attempts per service with exponential backoff.
    Enters safe mode after max_restarts failures within reset_window_s.
    """

    def __init__(
        self,
        max_restarts: int = 3,
        reset_window_s: float = 600.0,
        backoff_delays: tuple[float, ...] = (5.0, 15.0, 30.0, 60.0),
    ):
        self.max_restarts = max_restarts
        self.reset_window_s = reset_window_s
        self.backoff_delays = backoff_delays
        self._restart_counts: dict[str, list[float]] = {}
        self._next_restart_at: dict[str, float] = {}
        self.safe_mode = False

    @staticmethod
    def _systemd_available() -> bool:
        return (
            Path("/run/systemd/system").is_dir()
            and shutil.which("systemctl") is not None
        )

    def is_service_active(self, service: str) -> bool | None:
        """Check if a systemd service is active."""
        if not self._systemd_available():
            return None
        try:
            result = subprocess.run(
                ["systemctl", "is-active", service],
                capture_output=True,
                text=True,
                timeout=5,
            )
            return result.stdout.strip() == "active"
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False

    def restart_service(self, service: str) -> bool:
        """Restart a systemd service."""
        if not self._systemd_available():
            logger.info("systemd unavailable; service %s is externally managed", service)
            return False
        try:
            result = subprocess.run(
                ["systemctl", "restart", service],
                capture_output=True,
                text=True,
                timeout=30,
            )
            success = result.returncode == 0
            if success:
                logger.info(f"Restarted service: {service}")
            else:
                logger.error(f"Failed to restart {service}: {result.stderr}")
            return success
        except (subprocess.TimeoutExpired, FileNotFoundError) as e:
            logger.error(f"Restart failed for {service}: {e}")
            return False

    def _get_restart_count(self, service: str) -> int:
        """Count recent restarts within the reset window."""
        now = time.monotonic()
        if service not in self._restart_counts:
            self._restart_counts[service] = []

        # Prune old entries
        cutoff = now - self.reset_window_s
        self._restart_counts[service] = [
            t for t in self._restart_counts[service] if t > cutoff
        ]
        return len(self._restart_counts[service])

    def _record_restart(self, service: str) -> None:
        if service not in self._restart_counts:
            self._restart_counts[service] = []
        self._restart_counts[service].append(time.monotonic())

    def check_and_restart(self, service: str) -> str:
        """Check service and restart if needed without blocking the watchdog loop.

        Returns:
            "ok" — service is running.
            "waiting" — service is down and awaiting its backoff interval.
            "restarted" — service was down, restart attempted.
            "safe_mode" — too many restarts, entering safe mode.
        """
        active = self.is_service_active(service)
        if active is None:
            return "unmanaged"
        if active:
            if self._get_restart_count(service) == 0:
                self._next_restart_at.pop(service, None)
            return "ok"

        restart_count = self._get_restart_count(service)

        if restart_count >= self.max_restarts:
            self.safe_mode = True
            logger.critical(
                "Service %s failed %s times in %ss — entering safe mode",
                service,
                restart_count,
                self.reset_window_s,
            )
            return "safe_mode"

        now = time.monotonic()
        next_at = self._next_restart_at.get(service, 0.0)
        if now < next_at:
            return "waiting"

        delay_idx = min(restart_count, len(self.backoff_delays) - 1)
        delay = self.backoff_delays[delay_idx]

        logger.warning(
            "Service %s is down (attempt %s/%s), restarting now (next backoff %ss)...",
            service,
            restart_count + 1,
            self.max_restarts,
            delay,
        )
        self._record_restart(service)
        self._next_restart_at[service] = now + delay
        self.restart_service(service)
        return "restarted"

    def check_all_services(self) -> dict[str, str]:
        """Check all monitored services."""
        results = {}
        for service in SERVICES:
            results[service] = self.check_and_restart(service)
        if self.safe_mode and all(
            status in ("ok", "unmanaged") for status in results.values()
        ) and all(self._get_restart_count(service) < self.max_restarts for service in SERVICES):
            self.safe_mode = False
        return results

    def crash_counts(self) -> dict[str, int]:
        """Return recent crash/restart counts within the reset window per service."""
        services = list(dict.fromkeys([*SERVICES, *self._restart_counts.keys()]))
        return {service: self._get_restart_count(service) for service in services}
