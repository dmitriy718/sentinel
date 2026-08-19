"""Unit tests for Prometheus Metrics Exporter."""

from sentinel.metrics.exporter import PrometheusMetricsRegistry


def test_prometheus_metrics_registry():
    registry = PrometheusMetricsRegistry()

    # Increment custom counter
    registry.increment_counter("sentinel_frames_processed_total", 10.0, labels={"camera_id": "1", "model": "yolo11s"})
    registry.set_gauge("sentinel_fps", 29.8, labels={"camera_id": "1"})

    prom_text = registry.generate_prometheus_text()

    assert "# HELP sentinel_frames_processed_total" in prom_text
    assert "# TYPE sentinel_frames_processed_total counter" in prom_text
    assert 'sentinel_frames_processed_total{camera_id="1",model="yolo11s"} 10.0' in prom_text
    assert 'sentinel_fps{camera_id="1"} 29.8' in prom_text
    assert "sentinel_cpu_utilization_percent" in prom_text


def test_metrics_summary_dict():
    registry = PrometheusMetricsRegistry()
    registry.increment_counter("sentinel_alerts_triggered_total", 3.0, labels={"severity": "critical"})

    summary = registry.get_summary_dict()
    assert "counters" in summary
    assert "gauges" in summary
    assert '{severity="critical"}' in summary["counters"]["sentinel_alerts_triggered_total"]
    assert summary["counters"]["sentinel_alerts_triggered_total"]['{severity="critical"}'] == 3.0
