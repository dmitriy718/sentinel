"""Watchdog runner — main loop that monitors health and takes action.

Run as: sentinel-watchdog.service
"""

from __future__ import annotations

import json
import logging
import signal
import threading
from pathlib import Path

import redis

from sentinel.config import load_config
from sentinel.gpu_runtime.nvml_governor import NVML_PID_REDIS_KEY, NVMLGovernor
from sentinel.watchdog.health import (
    check_disk_space,
    check_memory_pressure,
    check_thermal_throttle,
    get_system_health,
)
from sentinel.watchdog.monitor import ProcessMonitor
from sentinel.watchdog.recovery import create_backup

logger = logging.getLogger("sentinel.watchdog")

CHECK_INTERVAL_S = 10
BACKUP_HOUR = 3  # 3 AM UTC
MEMORY_REARM_PERCENT = 85.0


class MemoryRestartGate:
    """Emit one restart request per sustained memory-pressure episode."""

    def __init__(self, rearm_percent: float = MEMORY_REARM_PERCENT) -> None:
        self.rearm_percent = rearm_percent
        self.armed = True

    def should_request(self, memory_percent: float) -> bool:
        if memory_percent <= self.rearm_percent:
            self.armed = True
            return False
        if check_memory_pressure(memory_percent) and self.armed:
            self.armed = False
            return True
        return False


def _resolve_watchdog_data_dir(config) -> str:
    explicit = getattr(config.storage, "data_dir", None)
    if explicit:
        return str(explicit)
    return str(Path(config.storage.clips_dir).parent)


def run_watchdog(
    stop_event: threading.Event | None = None,
    process_monitor: ProcessMonitor | None = None,
) -> None:
    """Main watchdog loop. Monitors system health and service liveness until SIGTERM/SIGINT."""
    config = load_config()
    redis_client = redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=5.0,
        socket_timeout=5.0,
    )
    last_backup_date = ""
    memory_restart_gate = MemoryRestartGate()
    nvml_governor = NVMLGovernor()
    monitor = process_monitor if process_monitor is not None else ProcessMonitor()
    data_dir = _resolve_watchdog_data_dir(config)
    stop = stop_event or threading.Event()

    if threading.current_thread() is threading.main_thread():
        def _handle_stop(signum: int, _frame: object) -> None:
            logger.info("Watchdog received signal %s; stopping cleanly", signum)
            stop.set()

        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)

    logger.info("Watchdog started")

    try:
        while not stop.is_set():
            try:
                # 1. Check system health & coordinate NVML PID state without clobbering inference GPU telemetry
                if data_dir == "/mnt/sentinel-data":
                    health = get_system_health()
                else:
                    try:
                        health = get_system_health(data_dir)
                    except TypeError:
                        health = get_system_health()

                # 1b. Drive ProcessMonitor so safe_mode and crash counters reflect real process health
                service_states = monitor.check_all_services()
                if hasattr(monitor, "crash_counts") and callable(monitor.crash_counts):
                    worker_crash_counts = monitor.crash_counts()
                else:
                    worker_crash_counts = {
                        svc: len(ts)
                        for svc, ts in getattr(monitor, "_restart_counts", {}).items()
                    }
                safe_mode = bool(getattr(monitor, "safe_mode", False))

                effective_gpu_temp = health.gpu_temp_c
                nvml_state = None
                if effective_gpu_temp is not None:
                    nvml_state = nvml_governor.step(effective_gpu_temp)
                    nvml_governor.publish(redis_client, nvml_state)
                else:
                    try:
                        raw_pid = redis_client.get(NVML_PID_REDIS_KEY)
                        if isinstance(raw_pid, (bytes, bytearray)):
                            raw_pid = raw_pid.decode("utf-8", errors="ignore")
                        if raw_pid:
                            pid_payload = json.loads(raw_pid)
                            if (
                                isinstance(pid_payload, dict)
                                and pid_payload.get("temp_c") is not None
                                and pid_payload.get("source") != "injected"
                            ):
                                effective_gpu_temp = float(pid_payload["temp_c"])
                                emergency = bool(pid_payload.get("emergency_cutoff", False))
                            else:
                                emergency = False
                        else:
                            emergency = False
                    except Exception:
                        emergency = False

                mount_missing = bool(getattr(health, "mount_missing", False)) or (
                    health.disk_percent is None
                )
                degraded_reasons = list(getattr(health, "degraded_reasons", []) or [])
                if mount_missing and "storage_mount_missing" not in degraded_reasons:
                    degraded_reasons.append("storage_mount_missing")
                if safe_mode and "watchdog_safe_mode" not in degraded_reasons:
                    degraded_reasons.append("watchdog_safe_mode")
                for svc, state in sorted(service_states.items()):
                    if state == "safe_mode":
                        reason = f"service_safe_mode:{svc}"
                        if reason not in degraded_reasons:
                            degraded_reasons.append(reason)
                    elif state == "restarted":
                        reason = f"service_restarted:{svc}"
                        if reason not in degraded_reasons:
                            degraded_reasons.append(reason)

                watchdog_status = str(getattr(health, "status", "ok") or "ok")
                if mount_missing or safe_mode:
                    watchdog_status = "critical"
                elif degraded_reasons and watchdog_status == "ok":
                    watchdog_status = "degraded"

                # Publish health to Redis for API/dashboard
                health_data = {
                    "cpu_percent": health.cpu_percent,
                    "memory_percent": health.memory_percent,
                    "memory_used_mb": round(health.memory_used_mb),
                    "disk_percent": health.disk_percent,
                    "disk_used_gb": (
                        round(health.disk_used_gb, 1)
                        if health.disk_used_gb is not None
                        else None
                    ),
                    "gpu_temp_c": effective_gpu_temp,
                    "cpu_temp_c": health.cpu_temp_c,
                    "uptime_seconds": round(health.uptime_seconds),
                    "safe_mode": safe_mode,
                    "mount_missing": mount_missing,
                    "status": watchdog_status,
                    "degraded_reasons": degraded_reasons,
                    "service_states": service_states,
                    "worker_crash_counts": worker_crash_counts,
                }
                redis_client.set("sentinel:health", json.dumps(health_data), ex=30)

                # 2. Thermal management (preserve inference NVML PID state when watchdog lacks NVML access)
                if effective_gpu_temp is None:
                    throttle = None
                else:
                    is_emergency = (
                        nvml_state.emergency_cutoff
                        if nvml_state is not None
                        else emergency
                    )
                    throttle = (
                        "pause"
                        if is_emergency
                        else check_thermal_throttle(effective_gpu_temp)
                    )
                    if throttle == "pause" and not is_emergency:
                        # Between 90C and 93C cutoff, let VoI + NVML PID keep pinned emergencies alive
                        throttle = "throttle"
                if throttle == "pause":
                    logger.critical(f"GPU temp {effective_gpu_temp}°C — pausing inference")
                    redis_client.publish("sentinel:control", json.dumps({
                        "action": "throttle", "level": "pause"
                    }))
                    redis_client.set(
                        "sentinel:control:throttle", "pause", ex=30
                    )
                elif throttle:
                    logger.warning(f"GPU temp {effective_gpu_temp}°C — throttle: {throttle}")
                    redis_client.publish("sentinel:control", json.dumps({
                        "action": "throttle", "level": throttle
                    }))
                    redis_client.set(
                        "sentinel:control:throttle", throttle, ex=30
                    )
                elif effective_gpu_temp is not None:
                    redis_client.delete("sentinel:control:throttle")

                # 3. Disk management
                disk_status = (
                    "mount_missing"
                    if mount_missing or health.disk_percent is None
                    else check_disk_space(health.disk_percent)
                )
                if disk_status == "mount_missing":
                    logger.critical(
                        "Storage data_dir mount is missing or unreadable — pausing new clip writes"
                    )
                    redis_client.set(
                        "sentinel:control:disable_clip_writes",
                        "1",
                        ex=60,
                    )
                elif disk_status == "critical":
                    logger.critical(
                        "Disk %.0f%% full — pausing new clip writes; "
                        "retention cleanup will preserve tenant boundaries",
                        health.disk_percent,
                    )
                    redis_client.set(
                        "sentinel:control:disable_clip_writes",
                        "1",
                        ex=60,
                    )
                elif disk_status == "cleanup":
                    logger.warning(
                        "Disk %.0f%% full — tenant retention cleanup is due",
                        health.disk_percent,
                    )
                elif disk_status == "warn":
                    logger.warning(f"Disk usage at {health.disk_percent:.0f}%")

                # 4. Memory management
                if memory_restart_gate.should_request(health.memory_percent):
                    logger.warning(
                        "Memory at %.0f%% — requesting a clean inference restart",
                        health.memory_percent,
                    )
                    redis_client.set(
                        "sentinel:control:restart_inference", "1", ex=30
                    )

                # 5. Nightly backup (once per day)
                from datetime import datetime, timezone
                now = datetime.now(timezone.utc)
                today = now.strftime("%Y-%m-%d")

                if now.hour == BACKUP_HOUR and today != last_backup_date:
                    backup_result = create_backup(
                        str(Path(config.storage.clips_dir).resolve().parent)
                    )
                    if backup_result is not None:
                        last_backup_date = today

            except Exception as e:
                logger.error(f"Watchdog error: {e}", exc_info=True)

            stop.wait(CHECK_INTERVAL_S)
    finally:
        try:
            redis_client.close()
        except Exception:
            pass


if __name__ == "__main__":
    from sentinel.utils.logging import setup_logging

    setup_logging("sentinel.watchdog")
    run_watchdog()
