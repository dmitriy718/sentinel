"""Tests for incidents API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_create_incident_no_alerts(authed_client):
    resp = await authed_client.post("/api/incidents", json={
        "title": "Test Incident",
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["title"] == "Test Incident"
    assert data["status"] == "open"
    assert data["severity"] == "low"
    assert data["alert_ids"] == []


@pytest.mark.asyncio
async def test_create_incident_with_alerts(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    alert_ids = [alerts[0].id, alerts[1].id]
    resp = await client.post("/api/incidents", json={
        "title": "Security Breach",
        "description": "Multiple intrusion alerts",
        "alert_ids": alert_ids,
    })
    assert resp.status_code == 201
    data = resp.json()
    assert set(data["alert_ids"]) == set(alert_ids)
    assert camera.id in data["camera_ids"]


@pytest.mark.asyncio
async def test_create_incident_invalid_alert_ids(authed_client):
    resp = await authed_client.post("/api/incidents", json={
        "title": "Bad Incident",
        "alert_ids": [9999],
    })
    assert resp.status_code == 400
    assert "not found" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_create_incident_severity_escalation(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    # alerts[0] is "critical" severity
    resp = await client.post("/api/incidents", json={
        "title": "Critical Incident",
        "alert_ids": [alerts[0].id],
    })
    assert resp.json()["severity"] == "critical"


@pytest.mark.asyncio
async def test_list_incidents_empty(authed_client):
    resp = await authed_client.get("/api/incidents")
    assert resp.status_code == 200
    data = resp.json()
    assert data["items"] == []
    assert data["total"] == 0
    assert data["limit"] == 50
    assert data["offset"] == 0


@pytest.mark.asyncio
async def test_list_incidents(authed_client):
    await authed_client.post("/api/incidents", json={"title": "Inc 1"})
    await authed_client.post("/api/incidents", json={"title": "Inc 2"})
    resp = await authed_client.get("/api/incidents")
    data = resp.json()
    assert len(data["items"]) == 2
    assert data["total"] == 2


@pytest.mark.asyncio
async def test_list_incidents_status_filter(authed_client):
    await authed_client.post("/api/incidents", json={"title": "Open"})
    resp = await authed_client.get("/api/incidents?status=closed")
    data = resp.json()
    assert len(data["items"]) == 0
    assert data["total"] == 0


@pytest.mark.asyncio
async def test_list_incidents_pagination(authed_client):
    for i in range(5):
        await authed_client.post("/api/incidents", json={"title": f"Inc {i}"})
    resp = await authed_client.get("/api/incidents?limit=2&offset=0")
    data = resp.json()
    assert len(data["items"]) == 2
    assert data["total"] == 5
    resp2 = await authed_client.get("/api/incidents?limit=2&offset=3")
    data2 = resp2.json()
    assert len(data2["items"]) == 2
    assert data2["total"] == 5


@pytest.mark.asyncio
async def test_get_incident_detail(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    create = await client.post("/api/incidents", json={
        "title": "Detailed",
        "alert_ids": [alerts[0].id],
    })
    iid = create.json()["id"]
    resp = await client.get(f"/api/incidents/{iid}")
    assert resp.status_code == 200
    data = resp.json()
    assert "alerts" in data
    assert len(data["alerts"]) == 1
    assert data["alerts"][0]["alert_type"] == alerts[0].alert_type


@pytest.mark.asyncio
async def test_update_incident_title(authed_client):
    create = await authed_client.post("/api/incidents", json={"title": "Original"})
    iid = create.json()["id"]
    resp = await authed_client.patch(f"/api/incidents/{iid}", json={"title": "Updated"})
    assert resp.json()["title"] == "Updated"


@pytest.mark.asyncio
async def test_update_incident_status_closed(authed_client):
    create = await authed_client.post("/api/incidents", json={"title": "To Close"})
    iid = create.json()["id"]
    resp = await authed_client.patch(f"/api/incidents/{iid}", json={"status": "closed"})
    data = resp.json()
    assert data["status"] == "closed"
    assert data["closed_at"] is not None


@pytest.mark.asyncio
async def test_update_incident_invalid_status(authed_client):
    create = await authed_client.post("/api/incidents", json={"title": "Test"})
    iid = create.json()["id"]
    resp = await authed_client.patch(f"/api/incidents/{iid}", json={"status": "invalid"})
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_add_alerts_to_incident(authed_client_full):
    client, tenant, camera, profile, alerts = authed_client_full
    create = await client.post("/api/incidents", json={
        "title": "Growing",
        "alert_ids": [alerts[0].id],
    })
    iid = create.json()["id"]
    resp = await client.post(f"/api/incidents/{iid}/alerts", json={
        "alert_ids": [alerts[1].id, alerts[2].id],
    })
    assert resp.status_code == 200
    assert len(resp.json()["alert_ids"]) == 3


@pytest.mark.asyncio
async def test_delete_incident(authed_client):
    create = await authed_client.post("/api/incidents", json={"title": "Delete Me"})
    iid = create.json()["id"]
    resp = await authed_client.delete(f"/api/incidents/{iid}")
    # Deleting an incident removes evidence protection: it becomes an owner
    # change request executed by the worker, so the incident still exists.
    assert resp.status_code == 202
    assert resp.json()["change_request"]["action"] == "incident.delete"
    get_resp = await authed_client.get(f"/api/incidents/{iid}")
    assert get_resp.status_code == 200


@pytest.mark.asyncio
async def test_viewer_cannot_create_incident(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.post("/api/incidents", json={"title": "Nope"})
    assert resp.status_code == 403
