"""Prometheus & OpenTelemetry Metrics Exporter."""

from __future__ import annotations

import logging
import psutil
import time
from typing import Any

logger = logging.getLogger("sentinel.metrics.exporter")


class PrometheusMetricsRegistry:
    """In-memory Prometheus metrics registry supporting standard 0.0.4 text format exposition."""

    def __init__(self) -> None:
        self._counters: dict[str, dict[str, Any]] = {}
        self._gauges: dict[str, dict[str, Any]] = {}
        self._histograms: dict[str, dict[str, Any]] = {}
        self._init_core_metrics()

    def _init_core_metrics(self) -> None:
        # Counters
        self.register_counter("sentinel_frames_processed_total", "Total video frames processed by inference engine")
        self.register_counter("sentinel_alerts_triggered_total", "Total security alerts triggered by rules or detectors")
        self.register_counter("sentinel_merkle_blocks_sealed_total", "Total cryptographic Merkle audit blocks sealed")
        self.register_counter("sentinel_api_requests_total", "Total HTTP API requests processed")

        # Gauges
        self.register_gauge("sentinel_fps", "Current processing frames per second across camera pipelines")
        self.register_gauge("sentinel_active_cameras", "Total cameras currently online and streaming")
        self.register_gauge("sentinel_gpu_utilization_percent", "NVIDIA Jetson / GPU utilization percentage")
        self.register_gauge("sentinel_gpu_memory_used_bytes", "NVIDIA GPU VRAM consumed in bytes")
        self.register_gauge("sentinel_cpu_utilization_percent", "System CPU utilization percentage")
        self.register_gauge("sentinel_memory_used_bytes", "Process resident set memory in bytes")
        self.register_gauge("sentinel_mesh_nodes_healthy", "Count of healthy nodes in Sentinel mesh cluster")

    def register_counter(self, name: str, help_text: str) -> None:
        self._counters[name] = {"help": help_text, "values": {}}

    def register_gauge(self, name: str, help_text: str) -> None:
        self._gauges[name] = {"help": help_text, "values": {}}

    def increment_counter(self, name: str, value: float = 1.0, labels: dict[str, str] | None = None) -> None:
        if name not in self._counters:
            self.register_counter(name, name)
        key = self._format_label_key(labels)
        current = self._counters[name]["values"].get(key, 0.0)
        self._counters[name]["values"][key] = current + value

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        if name not in self._gauges:
            self.register_gauge(name, name)
        key = self._format_label_key(labels)
        self._gauges[name]["values"][key] = float(value)

    @staticmethod
    def _format_label_key(labels: dict[str, str] | None) -> str:
        if not labels:
            return ""
        items = [f'{k}="{v}"' for k, v in sorted(labels.items())]
        return "{" + ",".join(items) + "}"

    def sample_hardware_metrics(self) -> None:
        """Sample host CPU, memory, and disk usage."""
        try:
            cpu_pct = psutil.cpu_percent(interval=None)
            self.set_gauge("sentinel_cpu_utilization_percent", cpu_pct)

            mem = psutil.virtual_memory()
            self.set_gauge("sentinel_memory_used_bytes", float(mem.used))

            # Default baseline GPU gauge for edge devices
            self.set_gauge("sentinel_gpu_utilization_percent", 0.0)
            self.set_gauge("sentinel_gpu_memory_used_bytes", 0.0)
        except Exception as exc:
            logger.debug("Failed to sample system metrics: %s", exc)

    def generate_prometheus_text(self) -> str:
        """Render metrics in Prometheus text exposition format (version 0.0.4)."""
        self.sample_hardware_metrics()
        lines: list[str] = []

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
        """Return all current metrics as a JSON-serializable dictionary."""
        self.sample_hardware_metrics()
        return {
            "timestamp": time.time(),
            "counters": {k: v["values"] for k, v in self._counters.items()},
            "gauges": {k: v["values"] for k, v in self._gauges.items()},
        }


# Global Exporter Singleton
global_metrics_registry = PrometheusMetricsRegistry()
