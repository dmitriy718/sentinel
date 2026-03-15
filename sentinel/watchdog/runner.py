"""Watchdog runner — main loop that monitors health and takes action.

Run as: sentinel-watchdog.service
"""

from __future__ import annotations

import json
import logging
import time

import redis

from sentinel.config import load_config
from sentinel.watchdog.health import (
    check_disk_space,
    check_memory_pressure,
    check_thermal_throttle,
    get_system_health,
)
from sentinel.watchdog.monitor import ProcessMonitor
from sentinel.watchdog.recovery import cleanup_old_clips, create_backup, emergency_cleanup

logger = logging.getLogger("sentinel.watchdog")

CHECK_INTERVAL_S = 10
BACKUP_HOUR = 3  # 3 AM UTC
CLEANUP_HOUR = 4  # 4 AM UTC


def run_watchdog() -> None:
    """Main watchdog loop. Runs forever, checking system health."""
    config = load_config()
    monitor = ProcessMonitor()
    redis_client = redis.Redis.from_url(config.redis.url)
    last_backup_date = ""
    last_cleanup_date = ""

    logger.info("Watchdog started")

    while True:
        try:
            # 1. Check system health
            health = get_system_health()

            # Publish health to Redis for API/dashboard
            health_data = {
                "cpu_percent": health.cpu_percent,
                "memory_percent": health.memory_percent,
                "memory_used_mb": round(health.memory_used_mb),
                "disk_percent": health.disk_percent,
                "disk_used_gb": round(health.disk_used_gb, 1),
                "gpu_temp_c": health.gpu_temp_c,
                "cpu_temp_c": health.cpu_temp_c,
                "uptime_seconds": round(health.uptime_seconds),
                "safe_mode": monitor.safe_mode,
            }
            redis_client.set("sentinel:health", json.dumps(health_data), ex=30)

            # 2. Thermal management
            throttle = check_thermal_throttle(health.gpu_temp_c)
            if throttle == "pause":
                logger.critical(f"GPU temp {health.gpu_temp_c}°C — pausing inference")
                redis_client.publish("sentinel:control", json.dumps({
                    "action": "throttle", "level": "pause"
                }))
            elif throttle:
                logger.warning(f"GPU temp {health.gpu_temp_c}°C — throttle: {throttle}")
                redis_client.publish("sentinel:control", json.dumps({
                    "action": "throttle", "level": throttle
                }))

            # 3. Disk management
            disk_status = check_disk_space(health.disk_percent)
            if disk_status == "critical":
                logger.critical(f"Disk {health.disk_percent:.0f}% full — emergency cleanup")
                emergency_cleanup(config.storage.clips_dir)
            elif disk_status == "cleanup":
                logger.warning(f"Disk {health.disk_percent:.0f}% full — running cleanup")
                cleanup_old_clips(config.storage.clips_dir, config.storage.retention_days)
            elif disk_status == "warn":
                logger.warning(f"Disk usage at {health.disk_percent:.0f}%")

            # 4. Memory management
            mem_status = check_memory_pressure(health.memory_percent)
            if mem_status == "restart_inference":
                logger.warning(f"Memory at {health.memory_percent:.0f}% — restarting inference")
                monitor.restart_service("sentinel-inference")

            # 5. Check services (only if not in safe mode)
            if not monitor.safe_mode:
                service_status = monitor.check_all_services()
                if any(s == "safe_mode" for s in service_status.values()):
                    # Send critical alert
                    redis_client.publish("sentinel:alerts", json.dumps({
                        "tenant_id": 1,
                        "camera_id": 0,
                        "alert_type": "system",
                        "severity": "critical",
                        "confidence": 1.0,
                        "class_name": "system_failure",
                        "bbox": None,
                        "clip_path": None,
                        "thumbnail_path": None,
                    }))

            # 6. Nightly backup (once per day)
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc)
            today = now.strftime("%Y-%m-%d")

            if now.hour == BACKUP_HOUR and today != last_backup_date:
                create_backup(config.storage.clips_dir.rsplit("/", 1)[0])
                last_backup_date = today

            if now.hour == CLEANUP_HOUR and today != last_cleanup_date:
                cleanup_old_clips(config.storage.clips_dir, config.storage.retention_days)
                last_cleanup_date = today

        except Exception as e:
            logger.error(f"Watchdog error: {e}", exc_info=True)

        time.sleep(CHECK_INTERVAL_S)


if __name__ == "__main__":
    from sentinel.utils.logging import setup_logging

    setup_logging("sentinel.watchdog")
    run_watchdog()
