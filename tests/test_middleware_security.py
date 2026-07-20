"""Tests for security middleware — request ID, security headers, rate limiting, input validation."""

import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from sentinel.middleware.rate_limit import _get_limit_for_path


# ---------------------------------------------------------------------------
# Unit tests: rate limit path matching
# ---------------------------------------------------------------------------


def test_rate_limit_auth_path():
    group, max_req, window = _get_limit_for_path("/api/auth/login")
    assert group == "/api/auth"
    assert max_req == 5
    assert window == 60


def test_rate_limit_search_path():
    group, max_req, window = _get_limit_for_path("/api/search")
    assert group == "/api/search"
    assert max_req == 30


def test_rate_limit_nl_search_path():
    group, max_req, window = _get_limit_for_path("/api/nl-search")
    assert group == "/api/nl-search"
    assert max_req == 20


def test_rate_limit_general_path():
    group, max_req, window = _get_limit_for_path("/api/cameras")
    assert group == "general"
    assert max_req == 300
    assert window == 60


def test_rate_limit_health_path():
    group, max_req, window = _get_limit_for_path("/api/health")
    assert group == "general"


# ---------------------------------------------------------------------------
# Integration tests: security headers and request ID via actual HTTP requests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_health_returns_security_headers():
    """Health endpoint responses include all security headers."""
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/health")

    assert resp.status_code == 200
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert "max-age=31536000" in resp.headers["Strict-Transport-Security"]
    assert "X-XSS-Protection" not in resp.headers
    assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "camera=(self)" in resp.headers["Permissions-Policy"]


@pytest.mark.asyncio
async def test_health_returns_request_id():
    """Health endpoint responses include X-Request-ID header with valid UUID."""
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get("/api/health")

    assert resp.status_code == 200
    request_id = resp.headers.get("X-Request-ID")
    assert request_id is not None
    # Verify it's a valid UUID
    uuid.UUID(request_id)


@pytest.mark.asyncio
async def test_native_dashboard_and_spa_routes_are_served():
    from sentinel.main import app

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        root = await client.get("/")
        settings = await client.get("/settings")
        missing_api = await client.get("/api/not-a-real-endpoint")

    assert root.status_code == 200
    assert settings.status_code == 200
    assert "text/html" in root.headers["content-type"]
    assert "Sentinel by Horizon" in root.text
    assert missing_api.status_code == 404
    assert missing_api.headers["content-type"].startswith("application/json")


@pytest.mark.asyncio
async def test_client_provided_request_id_is_honored():
    """If client sends X-Request-ID, it should be echoed back."""
    from sentinel.main import app

    custom_id = "custom-trace-id-12345"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        resp = await client.get(
            "/api/health", headers={"X-Request-ID": custom_id}
        )

    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == custom_id


# ---------------------------------------------------------------------------
# Input validation tests: camera name and source_uri
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_camera_name_rejects_script_injection(authed_client):
    """Camera name with script tags is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "<script>alert(1)</script>",
        "source_type": "usb",
        "source_uri": "/dev/video0",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_name_rejects_sql_injection(authed_client):
    """Camera name with SQL injection characters is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "'; DROP TABLE cameras;--",
        "source_type": "usb",
        "source_uri": "/dev/video0",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_name_accepts_valid_names(authed_client):
    """Camera name with letters, numbers, spaces, hyphens, underscores, periods passes."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Front Door Camera 1 - Main_Entrance.v2",
        "source_type": "usb",
        "source_uri": "/dev/video0",
    })
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_camera_name_too_long(authed_client):
    """Camera name exceeding 128 chars is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "A" * 129,
        "source_type": "usb",
        "source_uri": "/dev/video0",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_usb_path_traversal_rejected(authed_client):
    """USB source_uri with path traversal is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Test Cam",
        "source_type": "usb",
        "source_uri": "/dev/video0/../../../etc/passwd",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_rtsp_localhost_rejected(authed_client):
    """RTSP source_uri pointing to localhost is rejected (SSRF prevention)."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Test Cam",
        "source_type": "rtsp",
        "source_uri": "rtsp://localhost:554/stream",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_rtsp_loopback_rejected(authed_client):
    """RTSP source_uri pointing to 127.0.0.1 is rejected (SSRF prevention)."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Test Cam",
        "source_type": "rtsp",
        "source_uri": "rtsp://127.0.0.1:554/stream",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_rtsp_valid_uri_accepted(authed_client):
    """Valid RTSP URI on a real IP is accepted."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Parking Cam",
        "source_type": "rtsp",
        "source_uri": "rtsp://192.168.1.100:554/stream1",
    })
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_camera_invalid_resolution_format(authed_client):
    """Invalid resolution format is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Test Cam",
        "source_type": "usb",
        "source_uri": "/dev/video0",
        "resolution": "not-a-resolution",
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_camera_fps_out_of_range(authed_client):
    """FPS out of valid range is rejected."""
    resp = await authed_client.post("/api/cameras", json={
        "name": "Test Cam",
        "source_type": "usb",
        "source_uri": "/dev/video0",
        "fps": 999,
    })
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Input validation tests: zone polygon coordinates
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_zone_polygon_too_few_points(authed_client_full):
    """Zone creation with less than 3 polygon points (non-entry_line) is rejected."""
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/zones", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "name": "Test Zone",
        "zone_type": "restricted",
        "polygon": [[0.1, 0.1], [0.2, 0.2]],
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zone_entry_line_allows_two_points(authed_client_full):
    """Entry line zones accept exactly 2 points."""
    client, tenant, camera, _profile, _ = authed_client_full
    profile_resp = await client.post(
        f"/api/cameras/{camera.id}/profiles",
        json={"template": "foot_traffic", "name": "Entry Validation"},
    )
    profile_id = profile_resp.json()["id"]
    resp = await client.post("/api/zones", json={
        "profile_id": profile_id,
        "camera_id": camera.id,
        "name": "Entry Line",
        "zone_type": "entry_line",
        "polygon": [[0.1, 0.5], [0.9, 0.5]],
    })
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_zone_polygon_out_of_range(authed_client_full):
    """Polygon coordinates outside 0-1 range are rejected."""
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/zones", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "name": "Bad Zone",
        "zone_type": "restricted",
        "polygon": [[0.1, 0.1], [1.5, 0.5], [0.5, 0.9]],
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zone_polygon_duplicate_consecutive_points(authed_client_full):
    """Polygon with duplicate consecutive points is rejected."""
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/zones", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "name": "Degenerate Zone",
        "zone_type": "restricted",
        "polygon": [[0.1, 0.1], [0.5, 0.5], [0.5, 0.5], [0.9, 0.1]],
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zone_polygon_too_many_points(authed_client_full):
    """Polygon with more than 100 points is rejected."""
    client, tenant, camera, profile, _ = authed_client_full
    # Generate 101 points
    polygon = [[i / 200.0, i / 200.0] for i in range(101)]
    resp = await client.post("/api/zones", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "name": "Huge Zone",
        "zone_type": "restricted",
        "polygon": polygon,
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zone_name_rejects_special_chars(authed_client_full):
    """Zone name with special characters is rejected."""
    client, tenant, camera, profile, _ = authed_client_full
    resp = await client.post("/api/zones", json={
        "profile_id": profile.id,
        "camera_id": camera.id,
        "name": "Zone<script>",
        "zone_type": "restricted",
        "polygon": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
    })
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_zone_valid_polygon_accepted(authed_client_full):
    """Valid 4-point polygon zone is created successfully."""
    client, tenant, camera, _profile, _ = authed_client_full
    profile_resp = await client.post(
        f"/api/cameras/{camera.id}/profiles",
        json={"template": "restricted_area", "name": "Polygon Validation"},
    )
    profile_id = profile_resp.json()["id"]
    resp = await client.post("/api/zones", json={
        "profile_id": profile_id,
        "camera_id": camera.id,
        "name": "Lobby Area",
        "zone_type": "restricted",
        "polygon": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
    })
    assert resp.status_code == 201
