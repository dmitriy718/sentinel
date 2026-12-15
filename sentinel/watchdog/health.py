"""System health monitoring — CPU, GPU, memory, disk, temperatures."""

from __future__ import annotations

import logging
from dataclasses import dataclass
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
    disk_used_gb: float
    disk_total_gb: float
    disk_percent: float
    gpu_temp_c: float | None
    cpu_temp_c: float | None
    uptime_seconds: float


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
        except (ValueError, PermissionError):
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
    """Collect current system health metrics."""
    import time as time_mod

    cpu = psutil.cpu_percent(interval=0.5)

    mem = psutil.virtual_memory()
    memory_used = mem.used / (1024 * 1024)
    memory_total = mem.total / (1024 * 1024)

    try:
        disk = psutil.disk_usage(data_dir)
        disk_used = disk.used / (1024 * 1024 * 1024)
        disk_total = disk.total / (1024 * 1024 * 1024)
        disk_percent = disk.percent
    except (FileNotFoundError, OSError):
        disk_used = 0.0
        disk_total = 0.0
        disk_percent = 0.0

    uptime_seconds = time_mod.time() - psutil.boot_time()

    return SystemHealth(
        cpu_percent=cpu,
        memory_used_mb=memory_used,
        memory_total_mb=memory_total,
        memory_percent=mem.percent,
        disk_used_gb=disk_used,
        disk_total_gb=disk_total,
        disk_percent=disk_percent,
        gpu_temp_c=get_gpu_temperature(),
        cpu_temp_c=get_cpu_temperature(),
        uptime_seconds=uptime_seconds,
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


def check_disk_space(disk_percent: float) -> str | None:
    """Check disk space status.

    Returns:
        None if OK.
        "warn" if >80% used.
        "cleanup" if >90% used.
        "critical" if >95% used.
    """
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
