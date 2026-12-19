"""Prometheus & OpenTelemetry Metrics Exporter."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from typing import Any

import psutil

logger = logging.getLogger("sentinel.metrics.exporter")

_METRIC_NAME_RE = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_MAX_LABEL_VALUE_LEN = 256
_MAX_VRAM_OWNERS_PER_SLOT = 32

# Tenant-safe label policy: high-cardinality or PII keys must never enter Prometheus.
FORBIDDEN_LABEL_KEYS: frozenset[str] = frozenset(
    {
        "face_name",
        "identity_name",
        "person_name",
        "user_name",
        "username",
        "email",
        "user_email",
        "ip",
        "ip_address",
        "client_ip",
        "source_uri",
        "rtsp_url",
        "password",
        "secret",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "authorization",
        "cookie",
        "embedding",
        "face_embedding",
    }
)

# Risk drift monitor states (wired via RiskDriftMonitor in sentinel.risk.drift).
RISK_DRIFT_NOMINAL = 0
RISK_DRIFT_WARNING = 1
RISK_DRIFT_RECALIBRATION_RECOMMENDED = 2

# Actionable operational health thresholds.
HEALTH_GPU_TEMP_WARN_C = 83.0
HEALTH_DISK_PERCENT_WARN = 90.0

_BYTES_PER_MIB = 1024.0 * 1024.0


def is_valid_metric_name(name: str) -> bool:
    """Return True if ``name`` is a valid Prometheus 0.0.4 metric identifier."""
    return isinstance(name, str) and bool(_METRIC_NAME_RE.match(name))


def is_valid_label_name(name: str) -> bool:
    """Return True if ``name`` is a valid Prometheus 0.0.4 label identifier."""
    return isinstance(name, str) and bool(_LABEL_NAME_RE.match(name))


def is_forbidden_label_key(name: str) -> bool:
    """Return True if ``name`` violates the tenant-safe PII/cardinality label policy."""
    return isinstance(name, str) and name.strip().lower() in FORBIDDEN_LABEL_KEYS


def escape_prometheus_label_value(value: Any) -> str:
    """Escape a label value per Prometheus text exposition format 0.0.4."""
    raw = str(value)
    if len(raw) > _MAX_LABEL_VALUE_LEN:
        raw = raw[:_MAX_LABEL_VALUE_LEN]
    return (
        raw.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", "")
        .replace("\n", "\\n")
    )


def escape_prometheus_help(text: str) -> str:
    """Escape HELP text per Prometheus text exposition format 0.0.4."""
    return str(text).replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n")


def sanitize_labels(labels: dict[str, Any] | None) -> dict[str, str]:
    """Strip forbidden PII/unbounded keys and invalid label names."""
    if not labels:
        return {}
    clean: dict[str, str] = {}
    for raw_key, raw_val in labels.items():
        if not isinstance(raw_key, str):
            continue
        if is_forbidden_label_key(raw_key):
            logger.debug("Stripping forbidden Prometheus label key: %r", raw_key)
            continue
        if not is_valid_label_name(raw_key):
            logger.debug("Stripping invalid Prometheus label name: %r", raw_key)
            continue
        clean[raw_key] = escape_prometheus_label_value(raw_val)
    return clean


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _probe_pynvml_utilization_percent(device_index: int = 0) -> float | None:
    """Best-effort NVML GPU core utilization lookup when pynvml is already active."""
    try:
        from sentinel.gpu_runtime import nvml_governor  # noqa: PLC0415

        if not getattr(nvml_governor, "_PYNVML_INITIALIZED", False):
            return None
        handle = getattr(nvml_governor, "_PYNVML_HANDLES", {}).get(int(device_index))
        if handle is None:
            return None
        import pynvml  # noqa: PLC0415

        rates = pynvml.nvmlDeviceGetUtilizationRates(handle)
        util = _finite_float(getattr(rates, "gpu", None))
        if util is not None and 0.0 <= util <= 100.0:
            return round(util, 2)
    except Exception:
        return None
    return None


class PrometheusMetricsRegistry:
    """In-memory Prometheus metrics registry supporting standard 0.0.4 text format exposition."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._counters: dict[str, dict[str, Any]] = {}
        self._gauges: dict[str, dict[str, Any]] = {}
        self._histograms: dict[str, dict[str, Any]] = {}
        self._gpu_fallback_values: dict[str, float] = {}
        self._remote_vram_ledger_snapshot: dict[str, Any] | None = None
        self._init_core_metrics()

    def reset(self) -> None:
        """Reset all metric series and fallback caches to a clean initial state."""
        with self._lock:
            self._counters.clear()
            self._gauges.clear()
            self._histograms.clear()
            self._gpu_fallback_values.clear()
            self._remote_vram_ledger_snapshot = None
            self._init_core_metrics()

    def _init_core_metrics(self) -> None:
        # Counters
        self.register_counter(
            "sentinel_frames_processed_total",
            "Total video frames processed by inference engine",
        )
        self.register_counter(
            "sentinel_alerts_triggered_total",
            "Total security alerts triggered by rules or detectors",
        )
        self.register_counter(
            "sentinel_merkle_blocks_sealed_total",
            "Total cryptographic Merkle audit blocks sealed",
        )
        self.register_counter(
            "sentinel_api_requests_total",
            "Total HTTP API requests processed",
        )
        self.register_counter(
            "sentinel_pad_attempts_total",
            "Total face presentation-attack detection (PAD) attempts by tenant and outcome",
        )

        # Core host & GPU gauges
        self.register_gauge(
            "sentinel_fps",
            "Current processing frames per second across camera pipelines",
        )
        self.register_gauge(
            "sentinel_active_cameras",
            "Total cameras currently online and streaming",
        )
        self.register_gauge(
            "sentinel_gpu_utilization_percent",
            "NVIDIA Jetson / GPU utilization percentage",
        )
        self.register_gauge(
            "sentinel_gpu_memory_used_bytes",
            "NVIDIA GPU VRAM consumed in bytes",
        )
        self.register_gauge(
            "sentinel_gpu_memory_total_bytes",
            "NVIDIA GPU total VRAM capacity in bytes",
        )
        self.register_gauge(
            "sentinel_gpu_temperature_celsius",
            "NVIDIA GPU die temperature in degrees Celsius",
        )
        self.register_gauge(
            "sentinel_cpu_utilization_percent",
            "System CPU utilization percentage",
        )
        self.register_gauge(
            "sentinel_memory_used_bytes",
            "Host physical memory used in bytes",
        )
        self.register_gauge(
            "sentinel_disk_utilization_percent",
            "Host storage disk utilization percentage",
        )
        self.register_gauge(
            "sentinel_mesh_nodes_healthy",
            "Count of healthy nodes in Sentinel mesh cluster",
        )

        # VRAM ledger & process ownership gauges
        self.register_gauge(
            "sentinel_vram_slot_used_mb",
            "Deterministic VRAM ledger slot usage in MiB by slot and owner",
        )
        self.register_gauge(
            "sentinel_vram_drift_mb",
            "Difference between NVML physical VRAM used and ledger-tracked VRAM in MiB",
        )
        self.register_gauge(
            "sentinel_vram_untracked_warning",
            "1 if untracked GPU VRAM drift exceeds warning threshold, 0 otherwise",
        )

        # Capability, cleanup outbox, migration & drift observability gauges
        self.register_gauge(
            "sentinel_capability_ready",
            "Runtime capability readiness state (1=ready, 0=not ready)",
        )
        self.register_gauge(
            "sentinel_cleanup_outbox_pending",
            "Count of pending deletion/cleanup outbox items",
        )
        self.register_gauge(
            "sentinel_cleanup_outbox_failed",
            "Count of failed deletion/cleanup outbox items awaiting retry",
        )
        self.register_gauge(
            "sentinel_cleanup_outbox_dead_letter",
            "Count of dead-lettered deletion/cleanup outbox items requiring operator intervention",
        )
        self.register_gauge(
            "sentinel_migration_unresolved_rows",
            "Count of unresolved post-migration rows per invariant check",
        )
        self.register_gauge(
            "sentinel_risk_drift_state",
            "Risk drift monitor state per camera and pattern (0=nominal, 1=warning, 2=recalibration_recommended)",
        )
        self.register_gauge(
            "sentinel_health_threshold_breached",
            "Actionable operational health threshold breach indicator (1=breached, 0=ok)",
        )

    def register_counter(self, name: str, help_text: str) -> None:
        if not is_valid_metric_name(name):
            raise ValueError(f"Invalid Prometheus metric name: {name!r}")
        with self._lock:
            self._counters[name] = {"help": escape_prometheus_help(help_text), "values": {}}

    def register_gauge(self, name: str, help_text: str) -> None:
        if not is_valid_metric_name(name):
            raise ValueError(f"Invalid Prometheus metric name: {name!r}")
        with self._lock:
            self._gauges[name] = {"help": escape_prometheus_help(help_text), "values": {}}

    def increment_counter(
        self,
        name: str,
        value: float = 1.0,
        labels: dict[str, Any] | None = None,
    ) -> None:
        fval = _finite_float(value)
        if fval is None:
            return
        with self._lock:
            if name not in self._counters:
                self.register_counter(name, name)
            key = self._format_label_key(labels)
            current = self._counters[name]["values"].get(key, 0.0)
            self._counters[name]["values"][key] = current + fval

    def set_gauge(
        self,
        name: str,
        value: float,
        labels: dict[str, Any] | None = None,
    ) -> None:
        fval = _finite_float(value)
        if fval is None:
            return
        with self._lock:
            if name not in self._gauges:
                self.register_gauge(name, name)
            key = self._format_label_key(labels)
            self._gauges[name]["values"][key] = fval

    def clear_gauge_series(self, name: str) -> None:
        """Clear all label series for a registered gauge before repopulating."""
        with self._lock:
            if name in self._gauges:
                self._gauges[name]["values"].clear()

    def record_pad_attempt(
        self,
        tenant_id: int | str,
        outcome: str,
        count: float = 1.0,
    ) -> None:
        """Record a face PAD attempt with bounded tenant_id and outcome labels."""
        self.increment_counter(
            "sentinel_pad_attempts_total",
            value=count,
            labels={
                "tenant_id": str(tenant_id),
                "outcome": str(outcome),
            },
        )

    def set_risk_drift_state(
        self,
        camera_id: int | str,
        pattern: str,
        state_code: int,
    ) -> None:
        """Set risk drift state (0=nominal, 1=warning, 2=recalibration_recommended)."""
        bounded_state = max(
            RISK_DRIFT_NOMINAL,
            min(RISK_DRIFT_RECALIBRATION_RECOMMENDED, int(state_code)),
        )
        self.set_gauge(
            "sentinel_risk_drift_state",
            float(bounded_state),
            labels={
                "camera_id": str(camera_id),
                "pattern": str(pattern),
            },
        )

    def apply_risk_drift_summary(self, summary: dict[str, Any] | None) -> None:
        """Populate ``sentinel_risk_drift_state`` gauges from a :meth:`RiskDriftMonitor.summary` dict."""
        if not isinstance(summary, dict):
            return
        cameras = summary.get("cameras")
        if not isinstance(cameras, dict):
            return
        with self._lock:
            for cam_id, cam_entry in sorted(cameras.items()):
                if not isinstance(cam_entry, dict):
                    continue
                patterns = cam_entry.get("patterns")
                if not isinstance(patterns, dict):
                    continue
                for pat_name, pat_entry in sorted(patterns.items()):
                    if not isinstance(pat_entry, dict):
                        continue
                    raw_code = pat_entry.get("state_code")
                    if isinstance(raw_code, bool) or not isinstance(raw_code, (int, float)):
                        continue
                    self.set_risk_drift_state(str(cam_id), str(pat_name), int(raw_code))

    @staticmethod
    def _format_label_key(labels: dict[str, Any] | None) -> str:
        clean = sanitize_labels(labels)
        if not clean:
            return ""
        items = [f'{k}="{v}"' for k, v in sorted(clean.items())]
        return "{" + ",".join(items) + "}"

    def apply_gpu_fallback(
        self,
        *,
        utilization_percent: float | None = None,
        memory_used_bytes: float | None = None,
        memory_total_bytes: float | None = None,
        temperature_celsius: float | None = None,
    ) -> None:
        """Cache Redis-published GPU metrics for hosts without direct NVML access."""
        updates: dict[str, float] = {}
        for metric_name, raw_val in (
            ("sentinel_gpu_utilization_percent", utilization_percent),
            ("sentinel_gpu_memory_used_bytes", memory_used_bytes),
            ("sentinel_gpu_memory_total_bytes", memory_total_bytes),
            ("sentinel_gpu_temperature_celsius", temperature_celsius),
        ):
            fval = _finite_float(raw_val)
            if fval is not None:
                updates[metric_name] = fval
        with self._lock:
            self._gpu_fallback_values = updates
            for metric_name, fval in updates.items():
                self.set_gauge(metric_name, fval)

    def clear_gpu_fallback(self) -> None:
        """Clear cached Redis GPU fallback metrics when inference status is absent."""
        with self._lock:
            self._gpu_fallback_values.clear()

    def apply_remote_vram_ledger_snapshot(self, snapshot: dict[str, Any] | None) -> None:
        """Cache a Redis-published VRAM ledger snapshot for API containers without local GPU."""
        with self._lock:
            self._remote_vram_ledger_snapshot = dict(snapshot) if isinstance(snapshot, dict) else None
            if self._remote_vram_ledger_snapshot is not None:
                self.apply_vram_ledger_snapshot(self._remote_vram_ledger_snapshot)

    def apply_vram_ledger_snapshot(self, snapshot: dict[str, Any]) -> None:
        """Populate VRAM slot ownership, drift, and untracked warning gauges from a snapshot."""
        if not isinstance(snapshot, dict):
            return
        with self._lock:
            self.clear_gauge_series("sentinel_vram_slot_used_mb")
            default_owner = str(snapshot.get("owner_id") or "unassigned")[:64]
            slots = snapshot.get("slots")
            if isinstance(slots, dict):
                for slot_name, slot_data in sorted(slots.items()):
                    if not isinstance(slot_data, dict):
                        continue
                    allocations = slot_data.get("allocations")
                    if isinstance(allocations, dict) and allocations:
                        for owner_name, mb in sorted(allocations.items())[:_MAX_VRAM_OWNERS_PER_SLOT]:
                            mb_val = _finite_float(mb)
                            if mb_val is not None:
                                self.set_gauge(
                                    "sentinel_vram_slot_used_mb",
                                    mb_val,
                                    labels={
                                        "slot": str(slot_name),
                                        "owner": str(owner_name)[:64],
                                    },
                                )
                    else:
                        allocated = _finite_float(slot_data.get("allocated_mb"))
                        self.set_gauge(
                            "sentinel_vram_slot_used_mb",
                            allocated if allocated is not None else 0.0,
                            labels={
                                "slot": str(slot_name),
                                "owner": default_owner,
                            },
                        )

            recon = snapshot.get("nvml_reconciliation")
            if isinstance(recon, dict):
                drift_mb = _finite_float(recon.get("drift_mb"))
                self.set_gauge("sentinel_vram_drift_mb", drift_mb if drift_mb is not None else 0.0)
                untracked = bool(recon.get("untracked_vram_warning", False))
                self.set_gauge("sentinel_vram_untracked_warning", 1.0 if untracked else 0.0)
            else:
                self.set_gauge("sentinel_vram_drift_mb", 0.0)
                self.set_gauge("sentinel_vram_untracked_warning", 0.0)

    def sample_capability_metrics(self, config: Any | None = None) -> None:
        """Populate ``sentinel_capability_ready{capability=...}`` from capability_manifest."""
        try:
            from sentinel.capabilities import capability_manifest  # noqa: PLC0415
            from sentinel.config import load_config  # noqa: PLC0415

            cfg = config if config is not None else load_config()
            manifest = capability_manifest(cfg)
            caps = manifest.get("capabilities") or []
            with self._lock:
                self.clear_gauge_series("sentinel_capability_ready")
                for cap in caps:
                    if not isinstance(cap, dict):
                        continue
                    key = cap.get("key")
                    if not key:
                        continue
                    self.set_gauge(
                        "sentinel_capability_ready",
                        1.0 if cap.get("ready") else 0.0,
                        labels={"capability": str(key)},
                    )
        except Exception as exc:
            logger.debug("Failed to sample capability readiness metrics: %s", exc)

    def apply_outbox_health_counts(self, counts: dict[str, int] | None) -> None:
        """Update cleanup outbox pending/failed/dead_letter gauges."""
        if not isinstance(counts, dict):
            return
        with self._lock:
            self.set_gauge("sentinel_cleanup_outbox_pending", float(counts.get("pending", 0)))
            self.set_gauge("sentinel_cleanup_outbox_failed", float(counts.get("failed", 0)))
            self.set_gauge(
                "sentinel_cleanup_outbox_dead_letter",
                float(counts.get("dead_letter", 0)),
            )

    def apply_migration_postconditions(self, report: Any) -> None:
        """Update ``sentinel_migration_unresolved_rows{check=...}`` from a postconditions report."""
        if report is None:
            return
        checks = getattr(report, "checks", None)
        if checks is None and isinstance(report, dict):
            checks = report.get("checks")
        if not isinstance(checks, (list, tuple)):
            return
        with self._lock:
            self.clear_gauge_series("sentinel_migration_unresolved_rows")
            for check in checks:
                if isinstance(check, dict):
                    name = check.get("name")
                    unresolved = check.get("unresolved_count", 0)
                else:
                    name = getattr(check, "name", None)
                    unresolved = getattr(check, "unresolved_count", 0)
                if not name:
                    continue
                self.set_gauge(
                    "sentinel_migration_unresolved_rows",
                    float(int(unresolved or 0)),
                    labels={"check": str(name)},
                )

    def _sample_gpu_metrics(self) -> None:
        """Populate GPU gauges from local NVML probe or Redis fallback."""
        nvml_populated = False
        try:
            from sentinel.gpu_runtime.nvml_governor import probe_nvidia_gpu  # noqa: PLC0415

            snap = probe_nvidia_gpu(0)
            source = str(getattr(snap, "source", "unavailable") or "unavailable")
            temp_c = _finite_float(getattr(snap, "temp_c", None))
            vram_used_mb = _finite_float(getattr(snap, "vram_used_mb", None))
            vram_total_mb = _finite_float(getattr(snap, "vram_total_mb", None))
            explicit_util = None
            for attr in (
                "utilization_percent",
                "gpu_utilization_percent",
                "utilization_pct",
                "gpu_util_pct",
            ):
                explicit_util = _finite_float(getattr(snap, attr, None))
                if explicit_util is not None:
                    break

            has_real_reading = source != "unavailable" and any(
                v is not None for v in (temp_c, vram_used_mb, vram_total_mb, explicit_util)
            )
            if has_real_reading:
                nvml_populated = True
                if vram_used_mb is not None:
                    self.set_gauge("sentinel_gpu_memory_used_bytes", vram_used_mb * _BYTES_PER_MIB)
                elif "sentinel_gpu_memory_used_bytes" in self._gpu_fallback_values:
                    self.set_gauge(
                        "sentinel_gpu_memory_used_bytes",
                        self._gpu_fallback_values["sentinel_gpu_memory_used_bytes"],
                    )
                else:
                    self.set_gauge("sentinel_gpu_memory_used_bytes", 0.0)

                if vram_total_mb is not None:
                    self.set_gauge(
                        "sentinel_gpu_memory_total_bytes",
                        vram_total_mb * _BYTES_PER_MIB,
                    )
                elif "sentinel_gpu_memory_total_bytes" in self._gpu_fallback_values:
                    self.set_gauge(
                        "sentinel_gpu_memory_total_bytes",
                        self._gpu_fallback_values["sentinel_gpu_memory_total_bytes"],
                    )
                else:
                    self.set_gauge("sentinel_gpu_memory_total_bytes", 0.0)

                if temp_c is not None:
                    self.set_gauge("sentinel_gpu_temperature_celsius", temp_c)
                elif "sentinel_gpu_temperature_celsius" in self._gpu_fallback_values:
                    self.set_gauge(
                        "sentinel_gpu_temperature_celsius",
                        self._gpu_fallback_values["sentinel_gpu_temperature_celsius"],
                    )
                else:
                    self.set_gauge("sentinel_gpu_temperature_celsius", 0.0)

                util_pct = explicit_util
                if util_pct is None and source == "pynvml":
                    util_pct = _probe_pynvml_utilization_percent(0)
                if util_pct is None and vram_used_mb is not None and vram_total_mb and vram_total_mb > 0.0:
                    util_pct = round((vram_used_mb / vram_total_mb) * 100.0, 2)
                if util_pct is None and "sentinel_gpu_utilization_percent" in self._gpu_fallback_values:
                    util_pct = self._gpu_fallback_values["sentinel_gpu_utilization_percent"]
                self.set_gauge(
                    "sentinel_gpu_utilization_percent",
                    util_pct if util_pct is not None else 0.0,
                )
        except Exception as exc:
            logger.debug("Failed to probe NVIDIA GPU metrics: %s", exc)

        if not nvml_populated:
            with self._lock:
                for metric_name in (
                    "sentinel_gpu_utilization_percent",
                    "sentinel_gpu_memory_used_bytes",
                    "sentinel_gpu_memory_total_bytes",
                    "sentinel_gpu_temperature_celsius",
                ):
                    if metric_name in self._gpu_fallback_values:
                        self.set_gauge(metric_name, self._gpu_fallback_values[metric_name])
                    elif not self._gauges[metric_name]["values"]:
                        self.set_gauge(metric_name, 0.0)

    def _sample_vram_ledger_metrics(self) -> None:
        """Populate VRAM ledger slot ownership and drift gauges."""
        try:
            from sentinel.gpu_runtime.vram_ledger import get_default_vram_ledger  # noqa: PLC0415

            local_snap = get_default_vram_ledger().snapshot()
            local_has_data = (
                int(local_snap.get("allocated_mb") or 0) > 0
                or local_snap.get("nvml_reconciliation") is not None
            )
            with self._lock:
                if local_has_data or self._remote_vram_ledger_snapshot is None:
                    self.apply_vram_ledger_snapshot(local_snap)
                else:
                    self.apply_vram_ledger_snapshot(self._remote_vram_ledger_snapshot)
        except Exception as exc:
            logger.debug("Failed to sample VRAM ledger metrics: %s", exc)

    def sample_hardware_metrics(self) -> None:
        """Sample host CPU, memory, disk, GPU (NVML/fallback), and VRAM ledger state."""
        try:
            cpu_pct = psutil.cpu_percent(interval=None)
            self.set_gauge("sentinel_cpu_utilization_percent", float(cpu_pct))

            mem = psutil.virtual_memory()
            self.set_gauge("sentinel_memory_used_bytes", float(mem.used))
        except Exception as exc:
            logger.debug("Failed to sample CPU/memory metrics: %s", exc)

        try:
            disk = psutil.disk_usage("/")
            self.set_gauge("sentinel_disk_utilization_percent", float(disk.percent))
        except Exception as exc:
            logger.debug("Failed to sample disk utilization metrics: %s", exc)

        self._sample_gpu_metrics()
        self._sample_vram_ledger_metrics()

    def _get_scalar_gauge(self, name: str) -> float:
        meta = self._gauges.get(name)
        if not meta or not meta["values"]:
            return 0.0
        if "" in meta["values"]:
            return float(meta["values"][""])
        return float(next(iter(meta["values"].values())))

    def evaluate_health_thresholds(self) -> dict[str, Any]:
        """Evaluate actionable health thresholds and update breach gauges."""
        with self._lock:
            dead_letter = self._get_scalar_gauge("sentinel_cleanup_outbox_dead_letter")
            mig_values = self._gauges.get("sentinel_migration_unresolved_rows", {}).get("values", {})
            migration_unresolved = float(sum(mig_values.values())) if mig_values else 0.0
            vram_untracked = self._get_scalar_gauge("sentinel_vram_untracked_warning")
            gpu_temp = self._get_scalar_gauge("sentinel_gpu_temperature_celsius")
            disk_percent = self._get_scalar_gauge("sentinel_disk_utilization_percent")

            checks: dict[str, dict[str, Any]] = {
                "outbox_dead_letter": {
                    "breached": dead_letter > 0.0,
                    "value": dead_letter,
                    "threshold": 0.0,
                    "comparator": ">",
                    "severity": "critical",
                },
                "migration_unresolved": {
                    "breached": migration_unresolved > 0.0,
                    "value": migration_unresolved,
                    "threshold": 0.0,
                    "comparator": ">",
                    "severity": "critical",
                },
                "vram_untracked_warning": {
                    "breached": vram_untracked >= 1.0,
                    "value": vram_untracked,
                    "threshold": 1.0,
                    "comparator": ">=",
                    "severity": "warning",
                },
                "gpu_temp": {
                    "breached": gpu_temp >= HEALTH_GPU_TEMP_WARN_C,
                    "value": gpu_temp,
                    "threshold": HEALTH_GPU_TEMP_WARN_C,
                    "comparator": ">=",
                    "severity": "warning",
                },
                "disk_percent": {
                    "breached": disk_percent >= HEALTH_DISK_PERCENT_WARN,
                    "value": disk_percent,
                    "threshold": HEALTH_DISK_PERCENT_WARN,
                    "comparator": ">=",
                    "severity": "warning",
                },
            }

            for check_name, info in checks.items():
                self.set_gauge(
                    "sentinel_health_threshold_breached",
                    1.0 if info["breached"] else 0.0,
                    labels={"check": check_name},
                )

            breached_checks = [name for name, info in checks.items() if info["breached"]]
            return {
                "overall_healthy": len(breached_checks) == 0,
                "breached_checks": breached_checks,
                "checks": checks,
            }

    def generate_prometheus_text(self) -> str:
        """Render metrics in Prometheus text exposition format (version 0.0.4)."""
        self.sample_hardware_metrics()
        self.evaluate_health_thresholds()
        lines: list[str] = []

        with self._lock:
            # Render Counters
            for name, meta in sorted(self._counters.items()):
                lines.append(f"# HELP {name} {meta['help']}")
                lines.append(f"# TYPE {name} counter")
                if not meta["values"]:
                    lines.append(f"{name} 0")
                else:
                    for label_str, val in sorted(meta["values"].items()):
                        lines.append(f"{name}{label_str} {val}")

            # Render Gauges
            for name, meta in sorted(self._gauges.items()):
                lines.append(f"# HELP {name} {meta['help']}")
                lines.append(f"# TYPE {name} gauge")
                if not meta["values"]:
                    lines.append(f"{name} 0.0")
                else:
                    for label_str, val in sorted(meta["values"].items()):
                        lines.append(f"{name}{label_str} {val}")

        lines.append("")
        return "\n".join(lines)

    def get_summary_dict(self) -> dict[str, Any]:
        """Return all current metrics and actionable health thresholds as JSON."""
        self.sample_hardware_metrics()
        health_thresholds = self.evaluate_health_thresholds()
        with self._lock:
            return {
                "timestamp": time.time(),
                "counters": {k: dict(v["values"]) for k, v in self._counters.items()},
                "gauges": {k: dict(v["values"]) for k, v in self._gauges.items()},
                "health_thresholds": health_thresholds,
            }


# Global Exporter Singleton
global_metrics_registry = PrometheusMetricsRegistry()


def record_pad_attempt(
    tenant_id: int | str,
    outcome: str,
    count: float = 1.0,
) -> None:
    """Convenience helper to increment ``sentinel_pad_attempts_total`` on the global registry."""
    global_metrics_registry.record_pad_attempt(tenant_id, outcome, count=count)


def set_risk_drift_state(
    camera_id: int | str,
    pattern: str,
    state_code: int,
) -> None:
    """Convenience helper to set ``sentinel_risk_drift_state`` on the global registry."""
    global_metrics_registry.set_risk_drift_state(camera_id, pattern, state_code)
