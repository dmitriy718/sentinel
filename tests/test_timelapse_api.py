"""Tests for timelapse API endpoints."""

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_list_empty(authed_client):
    with patch("sentinel.api.timelapse.list_timelapses", return_value=[]):
        resp = await authed_client.get("/api/timelapse")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_with_data(authed_client):
    mock_data = [
        {"filename": "camera1_test.mp4",
         "url": "/api/timelapse/download/camera1_test.mp4",
         "camera_id": 1, "size_bytes": 1024, "created_at": "2026-03-16T00:00:00"},
    ]
    with patch("sentinel.api.timelapse.list_timelapses", return_value=mock_data):
        resp = await authed_client.get("/api/timelapse")
    assert resp.status_code == 200
    assert len(resp.json()) == 1


@pytest.mark.asyncio
async def test_list_camera_filter(authed_client_full):
    client, tenant, camera, *_ = authed_client_full
    mock_data = [
        {"filename": f"camera{camera.id}_test.mp4",
         "url": f"/api/timelapse/download/camera{camera.id}_test.mp4",
         "camera_id": camera.id, "size_bytes": 512, "created_at": "2026-03-16T00:00:00"},
    ]
    with patch("sentinel.api.timelapse.list_timelapses", return_value=mock_data):
        resp = await client.get(f"/api/timelapse?camera_id={camera.id}")
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_list_camera_not_found(authed_client):
    resp = await authed_client.get("/api/timelapse?camera_id=999")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_download_path_traversal(authed_client):
    # Filename containing ".." should be rejected
    resp = await authed_client.get("/api/timelapse/download/..evil.mp4")
    assert resp.status_code == 400
    assert "Invalid" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_download_file_not_found(authed_client):
    resp = await authed_client.get("/api/timelapse/download/camera1_nonexistent.mp4")
    assert resp.status_code == 404
