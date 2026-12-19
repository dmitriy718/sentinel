"""Prometheus & OpenTelemetry Metrics API Router."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_platform_admin,
)
from sentinel.metrics.exporter import global_metrics_registry
from sentinel.models.user import User
from sentinel.services.live_metrics import (
    sample_database_observability_metrics,
    sample_live_metrics,
)

router = APIRouter(tags=["metrics"])


async def _refresh_operational_metrics(db: AsyncSession | None) -> None:
    """Best-effort refresh of live Redis, capability, outbox, and migration metrics."""
    await sample_live_metrics()
    global_metrics_registry.sample_capability_metrics()
    await sample_database_observability_metrics(
        db,
        registry=global_metrics_registry,
        timeout=1.5,
    )


@router.get(
    "/metrics",
    summary="Prometheus metrics exposition endpoint",
    response_class=Response,
)
async def get_prometheus_metrics(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    """Standard Prometheus scrape endpoint formatted in Prometheus text format (version 0.0.4).

    Restricted to platform administrators because the Prometheus registry holds
    process-wide cross-tenant counters and gauges.
    """
    require_platform_admin(current_user)
    await _refresh_operational_metrics(db)
    text_metrics = global_metrics_registry.generate_prometheus_text()
    return Response(content=text_metrics, media_type="text/plain; version=0.0.4; charset=utf-8")


@router.get(
    "/api/metrics/summary",
    summary="Get current metrics summary in JSON format",
)
async def get_metrics_summary(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Retrieve full in-memory metrics registry and health thresholds as JSON (platform admin only)."""
    require_platform_admin(current_user)
    await _refresh_operational_metrics(db)
    return global_metrics_registry.get_summary_dict()


@router.get(
    "/api/metrics/grafana-dashboard",
    summary="Get official pre-built Grafana dashboard JSON",
)
async def get_grafana_dashboard(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve official Sentinel Grafana Dashboard configuration."""
    require_owner_or_admin(current_user)
    dashboard_path = Path(__file__).parent.parent.parent / "grafana" / "sentinel_dashboard.json"
    if dashboard_path.is_file():
        try:
            return json.loads(dashboard_path.read_text(encoding="utf-8"))
        except Exception:
            pass

    return {
        "title": "Sentinel AI - Vision Appliance Overview",
        "uid": "sentinel-overview",
        "panels": [],
    }
