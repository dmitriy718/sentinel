"""API integration tests for Prometheus & OpenTelemetry Metrics endpoints."""

import pytest


@pytest.mark.asyncio
async def test_metrics_endpoints(platform_admin_clients):
    plat_client, owner_client, viewer_client = platform_admin_clients

    # 1. Global /metrics and /api/metrics/summary are restricted to platform admins
    assert (await owner_client.get("/metrics")).status_code == 403
    assert (await viewer_client.get("/metrics")).status_code == 403
    assert (await owner_client.get("/api/metrics/summary")).status_code == 403
    assert (await viewer_client.get("/api/metrics/summary")).status_code == 403

    # Platform admin can read global Prometheus metrics and JSON summary
    prom_res = await plat_client.get("/metrics")
    assert prom_res.status_code == 200
    assert "text/plain" in prom_res.headers["content-type"]
    assert "sentinel_frames_processed_total" in prom_res.text

    summary_res = await plat_client.get("/api/metrics/summary")
    assert summary_res.status_code == 200
    summary_data = summary_res.json()
    assert "counters" in summary_data
    assert "gauges" in summary_data

    # 2. Static Grafana dashboard template remains readable by tenant owner/admin, denied to viewer
    assert (await viewer_client.get("/api/metrics/grafana-dashboard")).status_code == 403
    grafana_res = await owner_client.get("/api/metrics/grafana-dashboard")
    assert grafana_res.status_code == 200
    grafana_data = grafana_res.json()
    assert "panels" in grafana_data
    assert "title" in grafana_data
