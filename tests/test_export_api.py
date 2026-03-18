"""Tests for alert and incident CSV export endpoints."""

import csv
import io
from datetime import datetime, timezone

import pytest

from sentinel.models.alert import Alert
from sentinel.models.base import get_session
from sentinel.models.zone import Zone


@pytest.mark.asyncio
async def test_export_alerts_csv(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    resp = await client.get("/api/alerts/export?format=csv")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/csv; charset=utf-8"
    assert "attachment" in resp.headers["content-disposition"]
    assert "alerts_export.csv" in resp.headers["content-disposition"]

    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    # Header + data rows
    assert rows[0] == [
        "timestamp", "camera_name", "alert_class", "confidence",
        "severity", "zone_name", "status",
    ]
    assert len(rows) == 1 + len(alerts)


@pytest.mark.asyncio
async def test_export_alerts_csv_empty(authed_client):
    resp = await authed_client.get("/api/alerts/export?format=csv")
    assert resp.status_code == 200
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    # Only header row
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_export_alerts_csv_date_filter(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    # Use a future start date to get no results
    resp = await client.get("/api/alerts/export?format=csv&start=2099-01-01T00:00:00")
    assert resp.status_code == 200
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) == 1  # Only header


@pytest.mark.asyncio
async def test_export_alerts_csv_camera_name(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    resp = await client.get("/api/alerts/export?format=csv")
    assert resp.status_code == 200
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    # Data rows should include the camera name
    for row in rows[1:]:
        assert row[1] == "Cam1"


@pytest.mark.asyncio
async def test_export_incidents_csv(authed_client):
    # Create a couple of incidents
    await authed_client.post("/api/incidents", json={"title": "Inc A"})
    await authed_client.post("/api/incidents", json={"title": "Inc B"})

    resp = await authed_client.get("/api/incidents/export?format=csv")
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    assert "incidents_export.csv" in resp.headers["content-disposition"]

    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert rows[0] == [
        "timestamp", "title", "status", "severity",
        "alert_count", "camera_names", "closed_at",
    ]
    assert len(rows) == 3  # Header + 2 incidents


@pytest.mark.asyncio
async def test_export_incidents_csv_empty(authed_client):
    resp = await authed_client.get("/api/incidents/export?format=csv")
    assert resp.status_code == 200
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_export_incidents_csv_date_filter(authed_client):
    await authed_client.post("/api/incidents", json={"title": "Old Inc"})
    resp = await authed_client.get("/api/incidents/export?format=csv&start=2099-01-01T00:00:00")
    assert resp.status_code == 200
    reader = csv.reader(io.StringIO(resp.text))
    rows = list(reader)
    assert len(rows) == 1  # Only header
