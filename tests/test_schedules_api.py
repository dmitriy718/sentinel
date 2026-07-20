"""Tests for schedule API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_create_schedule(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "start_time": "08:00",
        "end_time": "18:00",
        "days_of_week": "0,1,2,3,4",
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["start_time"] == "08:00"
    assert data["is_enabled"] is True


@pytest.mark.asyncio
async def test_list_schedules_empty(authed_client):
    resp = await authed_client.get("/api/schedules")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_schedules(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "09:00", "end_time": "17:00",
    })
    resp = await client.get("/api/schedules")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_list_schedules_camera_filter(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "09:00", "end_time": "17:00",
    })
    resp = await client.get(f"/api/schedules?camera_id={camera.id}")
    assert len(resp.json()) == 1
    resp2 = await client.get("/api/schedules?camera_id=999")
    assert len(resp2.json()) == 0


@pytest.mark.asyncio
async def test_update_schedule(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "08:00", "end_time": "18:00",
    })
    sid = create.json()["id"]
    resp = await client.patch(f"/api/schedules/{sid}", json={"start_time": "07:00"})
    assert resp.status_code == 200
    assert resp.json()["start_time"] == "07:00"


@pytest.mark.asyncio
async def test_toggle_schedule_enabled(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "08:00", "end_time": "18:00",
    })
    sid = create.json()["id"]
    resp = await client.patch(f"/api/schedules/{sid}", json={"is_enabled": False})
    assert resp.json()["is_enabled"] is False


@pytest.mark.asyncio
async def test_delete_schedule(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "08:00", "end_time": "18:00",
    })
    sid = create.json()["id"]
    resp = await client.delete(f"/api/schedules/{sid}")
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_invalid_time_format(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "25:00", "end_time": "18:00",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_invalid_days(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": camera.id,
        "start_time": "08:00", "end_time": "18:00",
        "days_of_week": "0,1,9",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_duplicate_days_rejected(authed_client_full):
    client, _, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "start_time": "08:00",
        "end_time": "18:00",
        "days_of_week": "0,0,1",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zero_length_schedule_rejected(authed_client_full):
    client, _, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "start_time": "08:00",
        "end_time": "08:00",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_nonexistent_camera(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": profile.id, "camera_id": 999,
        "start_time": "08:00", "end_time": "18:00",
    })
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_nonexistent_profile(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/schedules", json={
        "profile_id": 999, "camera_id": camera.id,
        "start_time": "08:00", "end_time": "18:00",
    })
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_schedule_not_found(authed_client):
    resp = await authed_client.patch("/api/schedules/999", json={"is_enabled": False})
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_viewer_cannot_create(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.post("/api/schedules", json={
        "profile_id": 1, "camera_id": 1,
        "start_time": "08:00", "end_time": "18:00",
    })
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_viewer_can_list(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.get("/api/schedules")
    assert resp.status_code == 200
