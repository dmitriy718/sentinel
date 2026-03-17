"""Tests for hotkey binding API endpoints."""

import pytest


@pytest.mark.asyncio
async def test_create_hotkey(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/hotkeys", json={
        "name": "Lock Office",
        "key_combo": "ctrl+f6",
        "camera_id": camera.id,
        "profile_id": profile.id,
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["name"] == "Lock Office"
    assert data["key_combo"] == "ctrl+f6"
    assert data["is_enabled"] is True


@pytest.mark.asyncio
async def test_create_hotkey_invalid_combo(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/hotkeys", json={
        "name": "Bad", "key_combo": "just-a-key",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_create_hotkey_duplicate_combo(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/hotkeys", json={
        "name": "First", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    resp = await client.post("/api/hotkeys", json={
        "name": "Duplicate", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_create_hotkey_nonexistent_camera(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/hotkeys", json={
        "name": "Bad", "key_combo": "ctrl+f7",
        "camera_id": 999, "profile_id": profile.id,
    })
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_create_hotkey_nonexistent_profile(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/hotkeys", json={
        "name": "Bad", "key_combo": "ctrl+f7",
        "camera_id": camera.id, "profile_id": 999,
    })
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_list_hotkeys_empty(authed_client):
    resp = await authed_client.get("/api/hotkeys")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_hotkeys(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/hotkeys", json={
        "name": "Lock", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    resp = await client.get("/api/hotkeys")
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_update_hotkey(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/hotkeys", json={
        "name": "Lock", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    hid = create.json()["id"]
    resp = await client.patch(f"/api/hotkeys/{hid}", json={"name": "Lockdown Mode"})
    assert resp.json()["name"] == "Lockdown Mode"


@pytest.mark.asyncio
async def test_toggle_hotkey(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/hotkeys", json={
        "name": "Lock", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    hid = create.json()["id"]
    resp = await client.patch(f"/api/hotkeys/{hid}", json={"is_enabled": False})
    assert resp.json()["is_enabled"] is False


@pytest.mark.asyncio
async def test_delete_hotkey(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    create = await client.post("/api/hotkeys", json={
        "name": "Delete Me", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    hid = create.json()["id"]
    resp = await client.delete(f"/api/hotkeys/{hid}")
    assert resp.status_code == 204


@pytest.mark.asyncio
async def test_trigger_hotkey(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/hotkeys", json={
        "name": "Lock Office", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    resp = await client.post("/api/hotkeys/trigger/ctrl+f6")
    assert resp.status_code == 200
    data = resp.json()
    assert data["triggered"] is True
    assert data["hotkey_name"] == "Lock Office"
    assert data["profile_id"] == profile.id


@pytest.mark.asyncio
async def test_trigger_hotkey_not_found(authed_client):
    resp = await authed_client.post("/api/hotkeys/trigger/ctrl+f12")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_trigger_hotkey_activates_profile(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    await client.post("/api/hotkeys", json={
        "name": "Lock", "key_combo": "ctrl+f6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    await client.post("/api/hotkeys/trigger/ctrl+f6")
    # Verify profile is now active
    profiles_resp = await client.get(f"/api/cameras/{camera.id}/profiles")
    profiles = profiles_resp.json()
    active = [p for p in profiles if p["is_active"]]
    assert len(active) == 1
    assert active[0]["id"] == profile.id


@pytest.mark.asyncio
async def test_viewer_cannot_create_hotkey(viewer_client):
    viewer, _ = viewer_client
    resp = await viewer.post("/api/hotkeys", json={
        "name": "Nope", "key_combo": "ctrl+f6",
        "camera_id": 1, "profile_id": 1,
    })
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_key_combo_normalized_lowercase(authed_client_full):
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/hotkeys", json={
        "name": "Test", "key_combo": "CTRL+F6",
        "camera_id": camera.id, "profile_id": profile.id,
    })
    assert resp.status_code == 201
    assert resp.json()["key_combo"] == "ctrl+f6"
