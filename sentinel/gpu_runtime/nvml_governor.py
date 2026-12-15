"""1 Hz NVML Hardware Probe and Anti-Windup PID Thermal Governor.

Fixes the Jetson-only ``/sys/devices/virtual/thermal`` blind spot on discrete
NVIDIA RTX GPUs (RTX 5060, RTX 40-series, L4, A-series) by probing GPU die
temperature (°C), board power draw (W), and VRAM occupancy via ``pynvml`` or
direct ``ctypes.CDLL("libnvidia-ml.so.1")`` C ABI calls, falling back cleanly to
Jetson sysfs or ``None`` when no NVIDIA driver is loaded in CI.

Runs a 1 Hz anti-windup PID controller around ``T_set = 82.0 °C``:

    C_NVML,t = clip(C_max - K_p * e_t - K_i * sum(e_tau) - K_d * dT/dt,
                    C_emergency_floor, C_max),   e_t = max(0, T_t - T_set)

Idle cameras and ``EncodeBudget`` shed smoothly first via the Lagrangian VoI
router while active-alert / emergency cameras remain pinned at full 30 FPS
unless hardware emergency cutoff (``> 93.0 °C``) is reached.
"""

from __future__ import annotations

import ctypes
import json
import logging
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("sentinel.gpu_runtime.nvml_governor")

NVML_PID_REDIS_KEY = "sentinel:control:nvml_pid"
NVML_PID_REDIS_TTL_S = 5

DEFAULT_SETPOINT_C = 82.0
EMERGENCY_CUTOFF_C = 93.0
DEFAULT_C_MAX_MS = 28.0
DEFAULT_C_EMERGENCY_FLOOR_MS = 6.5

_PROBE_SENTINEL = object()


@dataclass(frozen=True)
class GPUMetricsSnapshot:
    """Point-in-time hardware reading from NVML or Jetson sysfs."""

    temp_c: float | None
    power_w: float | None
    vram_used_mb: float | None
    vram_total_mb: float | None
    source: str


@dataclass(frozen=True)
class NVMLControlState:
    """Output of one 1 Hz NVML PID governor step."""

    temp_c: float | None
    power_w: float | None
    vram_used_mb: float | None
    vram_total_mb: float | None
    source: str
    setpoint_c: float
    cutoff_c: float
    error_c: float
    integral_c_s: float
    derivative_c_per_s: float
    budget_ms: float
    max_budget_ms: float
    emergency_floor_ms: float
    encode_fps_scale: float
    tier: str
    emergency_cutoff: bool
    updated_at: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


_NVML_CACHE_LOCK = threading.Lock()
_PYNVML_INITIALIZED = False
_PYNVML_HANDLES: dict[int, Any] = {}
_CTYPES_NVML_LIB: Any = None
_CTYPES_NVML_INITIALIZED = False
_CTYPES_NVML_HANDLES: dict[int, Any] = {}


def reset_nvml_cache() -> None:
    """Reset cached NVML initialization and device handles (for unit tests)."""
    global _PYNVML_INITIALIZED, _CTYPES_NVML_LIB, _CTYPES_NVML_INITIALIZED
    with _NVML_CACHE_LOCK:
        _PYNVML_INITIALIZED = False
        _PYNVML_HANDLES.clear()
        _CTYPES_NVML_LIB = None
        _CTYPES_NVML_INITIALIZED = False
        _CTYPES_NVML_HANDLES.clear()


def _probe_via_pynvml(device_index: int = 0) -> GPUMetricsSnapshot | None:
    global _PYNVML_INITIALIZED
    try:
        import pynvml  # noqa: PLC0415
    except ImportError:
        return None
    idx = int(device_index)
    try:
        with _NVML_CACHE_LOCK:
            if not _PYNVML_INITIALIZED:
                pynvml.nvmlInit()
                _PYNVML_INITIALIZED = True
            handle = _PYNVML_HANDLES.get(idx)
            if handle is None:
                handle = pynvml.nvmlDeviceGetHandleByIndex(idx)
                _PYNVML_HANDLES[idx] = handle
        temp_raw = float(pynvml.nvmlDeviceGetTemperature(handle, pynvml.NVML_TEMPERATURE_GPU))
        temp_c = temp_raw if 0.0 < temp_raw < 130.0 else None
        power_w: float | None = None
        try:
            power_mw = float(pynvml.nvmlDeviceGetPowerUsage(handle))
            if 0.0 <= power_mw <= 1_500_000.0:
                power_w = round(power_mw / 1000.0, 2)
        except Exception:
            power_w = None
        vram_used_mb: float | None = None
        vram_total_mb: float | None = None
        try:
            mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
            vram_used_mb = round(float(mem.used) / (1024.0 * 1024.0), 1)
            vram_total_mb = round(float(mem.total) / (1024.0 * 1024.0), 1)
        except Exception:
            pass
        return GPUMetricsSnapshot(
            temp_c=temp_c,
            power_w=power_w,
            vram_used_mb=vram_used_mb,
            vram_total_mb=vram_total_mb,
            source="pynvml",
        )
    except Exception:
        return None


class _NvmlMemoryStruct(ctypes.Structure):
    _fields_ = [
        ("total", ctypes.c_ulonglong),
        ("free", ctypes.c_ulonglong),
        ("used", ctypes.c_ulonglong),
    ]


def _probe_via_ctypes_nvml(device_index: int = 0) -> GPUMetricsSnapshot | None:
    global _CTYPES_NVML_LIB, _CTYPES_NVML_INITIALIZED
    idx = int(device_index)
    try:
        with _NVML_CACHE_LOCK:
            if _CTYPES_NVML_LIB is None:
                _CTYPES_NVML_LIB = ctypes.CDLL("libnvidia-ml.so.1")
            lib = _CTYPES_NVML_LIB
            if not _CTYPES_NVML_INITIALIZED:
                init_fn = getattr(lib, "nvmlInit_v2", None) or getattr(lib, "nvmlInit")
                if init_fn() != 0:
                    return None
                _CTYPES_NVML_INITIALIZED = True
            handle = _CTYPES_NVML_HANDLES.get(idx)
            if handle is None:
                get_handle = getattr(lib, "nvmlDeviceGetHandleByIndex_v2", None) or getattr(
                    lib, "nvmlDeviceGetHandleByIndex"
                )
                new_handle = ctypes.c_void_p()
                if get_handle(ctypes.c_uint(idx), ctypes.byref(new_handle)) != 0:
                    return None
                _CTYPES_NVML_HANDLES[idx] = new_handle
                handle = new_handle
    except (OSError, Exception):
        return None
    try:
        temp_val = ctypes.c_uint(0)
        temp_c: float | None = None
        if (
            lib.nvmlDeviceGetTemperature(handle, ctypes.c_uint(0), ctypes.byref(temp_val)) == 0
            and 0 < temp_val.value < 130
        ):
            temp_c = float(temp_val.value)

        power_val = ctypes.c_uint(0)
        power_w: float | None = None
        if (
            hasattr(lib, "nvmlDeviceGetPowerUsage")
            and lib.nvmlDeviceGetPowerUsage(handle, ctypes.byref(power_val)) == 0
            and power_val.value <= 1_500_000
        ):
            power_w = round(float(power_val.value) / 1000.0, 2)

        mem = _NvmlMemoryStruct()
        vram_used_mb: float | None = None
        vram_total_mb: float | None = None
        if (
            hasattr(lib, "nvmlDeviceGetMemoryInfo")
            and lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(mem)) == 0
            and mem.total > 0
        ):
            vram_used_mb = round(float(mem.used) / (1024.0 * 1024.0), 1)
            vram_total_mb = round(float(mem.total) / (1024.0 * 1024.0), 1)

        if temp_c is None and power_w is None and vram_total_mb is None:
            return None
        return GPUMetricsSnapshot(
            temp_c=temp_c,
            power_w=power_w,
            vram_used_mb=vram_used_mb,
            vram_total_mb=vram_total_mb,
            source="libnvidia-ml",
        )
    except Exception:
        return None


def _probe_jetson_sysfs(
    thermal_paths: tuple[Path, ...] = (
        Path("/sys/devices/virtual/thermal/thermal_zone1/temp"),
        Path("/sys/devices/virtual/thermal/thermal_zone2/temp"),
    ),
) -> GPUMetricsSnapshot | None:
    for path in thermal_paths:
        try:
            if path.exists():
                raw = path.read_text().strip()
                temp = int(raw) / 1000.0
                if 0.0 < temp < 120.0:
                    return GPUMetricsSnapshot(
                        temp_c=float(temp),
                        power_w=None,
                        vram_used_mb=None,
                        vram_total_mb=None,
                        source="jetson_sysfs",
                    )
        except (ValueError, PermissionError, OSError):
            continue
    return None


def probe_nvidia_gpu(device_index: int = 0) -> GPUMetricsSnapshot:
    """Probe discrete NVIDIA GPU via pynvml / libnvidia-ml.so.1, else Jetson sysfs."""
    snap = _probe_via_pynvml(device_index=device_index)
    if snap is not None and (snap.temp_c is not None or snap.vram_total_mb is not None):
        return snap
    snap = _probe_via_ctypes_nvml(device_index=device_index)
    if snap is not None and (snap.temp_c is not None or snap.vram_total_mb is not None):
        return snap
    snap = _probe_jetson_sysfs()
    if snap is not None:
        return snap
    return GPUMetricsSnapshot(
        temp_c=None,
        power_w=None,
        vram_used_mb=None,
        vram_total_mb=None,
        source="unavailable",
    )


def probe_nvidia_gpu_temperature(device_index: int = 0) -> float | None:
    """Return GPU temperature in °C from discrete NVML or Jetson thermal sysfs."""
    return probe_nvidia_gpu(device_index=device_index).temp_c


class NVMLGovernor:
    """1 Hz anti-windup PID thermal governor producing GPU loop millisecond budgets."""

    def __init__(
        self,
        *,
        device_index: int = 0,
        setpoint_c: float = DEFAULT_SETPOINT_C,
        cutoff_c: float = EMERGENCY_CUTOFF_C,
        max_budget_ms: float = DEFAULT_C_MAX_MS,
        emergency_floor_ms: float = DEFAULT_C_EMERGENCY_FLOOR_MS,
        kp: float = 3.5,
        ki: float = 0.45,
        kd: float = 1.2,
        power_cap_w: float | None = None,
        probe_fn: Callable[[int], GPUMetricsSnapshot] = probe_nvidia_gpu,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if emergency_floor_ms <= 0 or emergency_floor_ms > max_budget_ms:
            raise ValueError("emergency_floor_ms must satisfy 0 < emergency_floor_ms <= max_budget_ms")
        self.device_index = int(device_index)
        self.setpoint_c = float(setpoint_c)
        self.cutoff_c = float(cutoff_c)
        self.max_budget_ms = float(max_budget_ms)
        self.emergency_floor_ms = float(emergency_floor_ms)
        self.kp = float(kp)
        self.ki = float(ki)
        self.kd = float(kd)
        self.power_cap_w = float(power_cap_w) if power_cap_w is not None else None
        self._probe_fn = probe_fn
        self._clock = clock
        self._lock = threading.RLock()

        self._integral = 0.0
        self._prev_temp_c: float | None = None
        self._prev_ts: float | None = None
        self._last_state: NVMLControlState | None = None

    @property
    def last_state(self) -> NVMLControlState | None:
        with self._lock:
            return self._last_state

    def reset(self) -> None:
        with self._lock:
            self._integral = 0.0
            self._prev_temp_c = None
            self._prev_ts = None
            self._last_state = None

    def step(
        self,
        temp_c: float | None | object = _PROBE_SENTINEL,
        *,
        power_w: float | None = None,
        dt_s: float | None = None,
        now: float | None = None,
    ) -> NVMLControlState:
        """Advance the 1 Hz PID thermal governor and compute ``C_NVML`` in GPU ms."""
        with self._lock:
            ts = float(self._clock() if now is None else now)
            if temp_c is _PROBE_SENTINEL:
                snap = self._probe_fn(self.device_index)
                measured_temp = snap.temp_c
                measured_power = snap.power_w if power_w is None else float(power_w)
                vram_used = snap.vram_used_mb
                vram_total = snap.vram_total_mb
                source = snap.source
            else:
                measured_temp = float(temp_c) if temp_c is not None else None
                measured_power = float(power_w) if power_w is not None else None
                vram_used = None
                vram_total = None
                source = "injected"

            if dt_s is None:
                if self._prev_ts is None:
                    step_dt = 1.0
                else:
                    step_dt = max(0.05, min(10.0, ts - self._prev_ts))
            else:
                step_dt = max(0.05, float(dt_s))
            self._prev_ts = ts

            # Headless / CI environment with no GPU sensor: run full nominal budget.
            if measured_temp is None:
                state = NVMLControlState(
                    temp_c=None,
                    power_w=measured_power,
                    vram_used_mb=vram_used,
                    vram_total_mb=vram_total,
                    source=source,
                    setpoint_c=self.setpoint_c,
                    cutoff_c=self.cutoff_c,
                    error_c=0.0,
                    integral_c_s=round(self._integral, 4),
                    derivative_c_per_s=0.0,
                    budget_ms=self.max_budget_ms,
                    max_budget_ms=self.max_budget_ms,
                    emergency_floor_ms=self.emergency_floor_ms,
                    encode_fps_scale=1.0,
                    tier="nominal",
                    emergency_cutoff=False,
                    updated_at=ts,
                )
                self._last_state = state
                return state

            # Hardware emergency cutoff (> 93.0 C): pause all GPU kernels to protect silicon.
            if measured_temp > self.cutoff_c:
                self._prev_temp_c = measured_temp
                error_c = max(0.0, measured_temp - self.setpoint_c)
                state = NVMLControlState(
                    temp_c=round(measured_temp, 2),
                    power_w=measured_power,
                    vram_used_mb=vram_used,
                    vram_total_mb=vram_total,
                    source=source,
                    setpoint_c=self.setpoint_c,
                    cutoff_c=self.cutoff_c,
                    error_c=round(error_c, 3),
                    integral_c_s=round(self._integral, 4),
                    derivative_c_per_s=0.0,
                    budget_ms=0.0,
                    max_budget_ms=self.max_budget_ms,
                    emergency_floor_ms=self.emergency_floor_ms,
                    encode_fps_scale=0.0,
                    tier="emergency_cutoff",
                    emergency_cutoff=True,
                    updated_at=ts,
                )
                self._last_state = state
                return state

            error_c = max(0.0, measured_temp - self.setpoint_c)
            if self._prev_temp_c is None:
                d_temp = 0.0
            else:
                d_temp = (measured_temp - self._prev_temp_c) / step_dt
            self._prev_temp_c = measured_temp

            # Anti-windup integral update:
            # - When below setpoint, unwind accumulated integral smoothly so budget recovers.
            # - When above setpoint, clamp integral so K_i * integral never exceeds max swing.
            max_swing = self.max_budget_ms - self.emergency_floor_ms
            max_integral = (max_swing / max(self.ki, 1e-6)) if self.ki > 0 else 0.0
            if measured_temp <= self.setpoint_c:
                unwind = (self.setpoint_c - measured_temp) * step_dt
                self._integral = max(0.0, self._integral * 0.75 - unwind)
            else:
                candidate_integral = min(max_integral, self._integral + error_c * step_dt)
                raw_without_clamp = (
                    self.max_budget_ms
                    - self.kp * error_c
                    - self.ki * candidate_integral
                    - self.kd * max(0.0, d_temp)
                )
                # Conditional integration anti-windup: stop integrating deeper once saturated.
                if raw_without_clamp >= self.emergency_floor_ms or candidate_integral <= self._integral:
                    self._integral = candidate_integral

            pid_drop = (
                self.kp * error_c
                + self.ki * self._integral
                + self.kd * max(0.0, d_temp)
            )
            if (
                self.power_cap_w is not None
                and measured_power is not None
                and measured_power > self.power_cap_w
            ):
                pid_drop += 0.25 * (measured_power - self.power_cap_w)

            budget_ms = max(
                self.emergency_floor_ms,
                min(self.max_budget_ms, self.max_budget_ms - pid_drop),
            )
            ratio = budget_ms / max(self.max_budget_ms, 1e-6)
            if error_c == 0.0 and ratio >= 0.97:
                tier = "nominal"
                encode_scale = 1.0
            elif ratio >= 0.65:
                tier = "warm_trim"
                encode_scale = 0.75
            else:
                tier = "thermal_shed"
                encode_scale = 0.40

            state = NVMLControlState(
                temp_c=round(measured_temp, 2),
                power_w=measured_power,
                vram_used_mb=vram_used,
                vram_total_mb=vram_total,
                source=source,
                setpoint_c=self.setpoint_c,
                cutoff_c=self.cutoff_c,
                error_c=round(error_c, 3),
                integral_c_s=round(self._integral, 4),
                derivative_c_per_s=round(d_temp, 4),
                budget_ms=round(budget_ms, 3),
                max_budget_ms=self.max_budget_ms,
                emergency_floor_ms=self.emergency_floor_ms,
                encode_fps_scale=round(encode_scale, 3),
                tier=tier,
                emergency_cutoff=False,
                updated_at=ts,
            )
            self._last_state = state
            return state

    def publish(
        self,
        redis_client: Any,
        state: NVMLControlState | None = None,
    ) -> NVMLControlState:
        """Publish PID control state to ``sentinel:control:nvml_pid`` (``EX=5``)."""
        ctrl = state if state is not None else self.step()
        if redis_client is not None:
            try:
                redis_client.set(
                    NVML_PID_REDIS_KEY,
                    json.dumps(ctrl.to_dict()),
                    ex=NVML_PID_REDIS_TTL_S,
                )
            except Exception:
                logger.debug("Could not publish NVML PID control state", exc_info=True)
        return ctrl


_default_governor_lock = threading.Lock()
_default_governor: NVMLGovernor | None = None


def get_default_nvml_governor(device_index: int = 0) -> NVMLGovernor:
    global _default_governor
    with _default_governor_lock:
        if _default_governor is None:
            _default_governor = NVMLGovernor(device_index=device_index)
        return _default_governor


def reset_default_nvml_governor(governor: NVMLGovernor | None = None) -> None:
    global _default_governor
    with _default_governor_lock:
        _default_governor = governor
