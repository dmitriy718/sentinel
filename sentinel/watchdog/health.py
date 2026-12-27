"""System health monitoring — CPU, GPU, memory, disk, temperatures."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import psutil

logger = logging.getLogger("sentinel.watchdog.health")


@dataclass
class SystemHealth:
    """Snapshot of system health metrics."""

    cpu_percent: float
    memory_used_mb: float
    memory_total_mb: float
    memory_percent: float
    disk_used_gb: float | None
    disk_total_gb: float | None
    disk_percent: float | None
    gpu_temp_c: float | None
    cpu_temp_c: float | None
    uptime_seconds: float
    mount_missing: bool = False
    status: str = "ok"
    degraded_reasons: list[str] = field(default_factory=list)


def get_gpu_temperature() -> float | None:
    """Read GPU temperature via discrete NVIDIA NVML (pynvml/libnvidia-ml) or Jetson sysfs."""
    try:
        from sentinel.gpu_runtime.nvml_governor import probe_nvidia_gpu  # noqa: PLC0415

        snap = probe_nvidia_gpu(0)
        if snap.temp_c is not None and 0 < snap.temp_c < 130:
            return float(snap.temp_c)
    except Exception:
        pass

    thermal_paths = [
        Path("/sys/devices/virtual/thermal/thermal_zone1/temp"),
        Path("/sys/devices/virtual/thermal/thermal_zone2/temp"),
    ]
    for path in thermal_paths:
        try:
            if path.exists():
                raw = path.read_text().strip()
                temp = int(raw) / 1000.0
                if 0 < temp < 120:
                    return temp
        except (ValueError, PermissionError, OSError):
            continue
    return None


def get_cpu_temperature() -> float | None:
    """Read CPU temperature."""
    # Read directly from sysfs (more reliable on Jetson than psutil)
    try:
        path = Path("/sys/devices/virtual/thermal/thermal_zone0/temp")
        if path.exists():
            raw = path.read_text().strip()
            if raw:
                temp = int(raw) / 1000.0
                if 0 < temp < 120:
                    return temp
    except (ValueError, PermissionError, OSError):
        pass

    # Fallback to psutil (may fail on some Jetson configs)
    try:
        temps = psutil.sensors_temperatures()
        for name, entries in temps.items():
            for entry in entries:
                if entry.current > 0:
                    return entry.current
    except (AttributeError, RuntimeError, TypeError):
        pass

    return None


def get_system_health(data_dir: str = "/mnt/sentinel-data") -> SystemHealth:
    """Collect current system health metrics without masking missing storage mounts."""
    import time as time_mod

    cpu = psutil.cpu_percent(interval=0.5)

    mem = psutil.virtual_memory()
    memory_used = mem.used / (1024 * 1024)
    memory_total = mem.total / (1024 * 1024)

    mount_missing = False
    degraded_reasons: list[str] = []
    status = "ok"
    disk_used: float | None
    disk_total: float | None
    disk_percent: float | None

    try:
        data_path = Path(data_dir)
        if not data_path.exists():
            raise FileNotFoundError(f"Storage mount path does not exist: {data_dir}")
        if data_dir == "/mnt/sentinel-data" and not os.path.ismount(data_path):
            raise OSError(f"Expected storage mount is not mounted: {data_dir}")
        disk = psutil.disk_usage(str(data_path))
        disk_used = disk.used / (1024 * 1024 * 1024)
        disk_total = disk.total / (1024 * 1024 * 1024)
        disk_percent = float(disk.percent)
    except (FileNotFoundError, OSError):
        mount_missing = True
        disk_used = None
        disk_total = None
        disk_percent = None
        degraded_reasons.append("storage_mount_missing")
        status = "critical"

    if not mount_missing and disk_percent is not None:
        disk_state = check_disk_space(disk_percent)
        if disk_state == "critical":
            degraded_reasons.append("storage_disk_critical")
            status = "critical"
        elif disk_state == "cleanup":
            degraded_reasons.append("storage_disk_high")
            if status == "ok":
                status = "degraded"

    if check_memory_pressure(mem.percent):
        degraded_reasons.append("memory_pressure")
        if status == "ok":
            status = "degraded"

    gpu_temp = get_gpu_temperature()
    thermal = check_thermal_throttle(gpu_temp)
    if thermal == "pause":
        degraded_reasons.append("gpu_thermal_critical")
        status = "critical"
    elif thermal in ("throttle", "reduce"):
        degraded_reasons.append(f"gpu_thermal_{thermal}")
        if status == "ok":
            status = "degraded"

    uptime_seconds = time_mod.time() - psutil.boot_time()

    return SystemHealth(
        cpu_percent=cpu,
        memory_used_mb=memory_used,
        memory_total_mb=memory_total,
        memory_percent=mem.percent,
        disk_used_gb=disk_used,
        disk_total_gb=disk_total,
        disk_percent=disk_percent,
        gpu_temp_c=gpu_temp,
        cpu_temp_c=get_cpu_temperature(),
        uptime_seconds=uptime_seconds,
        mount_missing=mount_missing,
        status=status,
        degraded_reasons=degraded_reasons,
    )


def check_thermal_throttle(gpu_temp: float | None) -> str | None:
    """Check if thermal throttling should be applied.

    Returns:
        None if temperature is OK.
        "reduce" if GPU >80C (skip every other frame).
        "throttle" if GPU >85C (50% FPS).
        "pause" if GPU >90C (stop inference).
    """
    if gpu_temp is None:
        return None
    if gpu_temp > 90:
        return "pause"
    if gpu_temp > 85:
        return "throttle"
    if gpu_temp > 80:
        return "reduce"
    return None


def check_disk_space(disk_percent: float | None) -> str | None:
    """Check disk space status.

    Returns:
        "mount_missing" if disk_percent is None (mount unreadable/missing).
        None if OK.
        "warn" if >80% used.
        "cleanup" if >90% used.
        "critical" if >95% used.
    """
    if disk_percent is None:
        return "mount_missing"
    if disk_percent > 95:
        return "critical"
    if disk_percent > 90:
        return "cleanup"
    if disk_percent > 80:
        return "warn"
    return None


def check_memory_pressure(memory_percent: float) -> str | None:
    """Check memory pressure.

    Returns:
        None if OK.
        "restart_inference" if >90% used.
    """
    if memory_percent > 90:
        return "restart_inference"
    return None
