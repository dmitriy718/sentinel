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


# ---------------------------------------------------------------------------
# F-23 & F-24: Middleware LIFO order, 403/429 headers, IP spray cap & Redis cleanup
# ---------------------------------------------------------------------------


def test_middleware_stack_execution_order_matches_contract():
    """Starlette user_middleware[0] is outermost; SecurityHeaders wraps APIVersion -> RequestID -> GlobalError -> CORS -> CSRF -> RateLimit."""
    from fastapi.middleware.cors import CORSMiddleware
    from sentinel.main import APIVersionMiddleware, CSRFOriginMiddleware, app
    from sentinel.middleware.error_handler import GlobalErrorHandler
    from sentinel.middleware.rate_limit import RateLimitMiddleware
    from sentinel.middleware.request_id import RequestIDMiddleware
    from sentinel.middleware.security_headers import SecurityHeadersMiddleware

    order = [m.cls for m in app.user_middleware]
    expected = [
        SecurityHeadersMiddleware,
        APIVersionMiddleware,
        RequestIDMiddleware,
        GlobalErrorHandler,
        CORSMiddleware,
        CSRFOriginMiddleware,
        RateLimitMiddleware,
    ]
    assert order == expected


@pytest.mark.asyncio
async def test_csrf_403_includes_request_id_api_version_and_security_headers():
    """CSRF 403 rejections flow back out through RequestID, APIVersion, and SecurityHeaders."""
    from sentinel.main import app
    from sentinel.version import API_VERSION

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        cookies={"sentinel_access": "fake-cookie-token"},
    ) as client:
        resp = await client.post(
            "/api/cameras",
            json={"name": "Cam"},
            headers={"Origin": "https://evil.example.com"},
        )

    assert resp.status_code == 403
    assert resp.headers["X-API-Version"] == API_VERSION
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    request_id = resp.headers.get("X-Request-ID")
    assert request_id is not None
    uuid.UUID(request_id)


@pytest.mark.asyncio
async def test_rate_limit_429_includes_observability_security_and_ratelimit_headers(
    monkeypatch: pytest.MonkeyPatch,
):
    """RateLimitMiddleware 429 responses include X-Request-ID, X-API-Version, security headers, Retry-After, X-RateLimit-Limit, and X-RateLimit-Remaining: 0."""
    from sentinel.main import app
    from sentinel.middleware import rate_limit as rl
    from sentinel.version import API_VERSION

    rl._local_attempts.clear()
    monkeypatch.setenv("SENTINEL_ENV", "development")
    monkeypatch.setattr(rl, "_last_redis_failure", rl.time.monotonic())
    monkeypatch.setattr(rl, "_RATE_LIMITS", {**rl._RATE_LIMITS, "/api/cameras": (1, 60)})

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            first = await client.get("/api/cameras")
            assert first.status_code != 429
            assert first.headers["X-RateLimit-Limit"] == "1"
            assert first.headers["X-RateLimit-Remaining"] == "0"

            second = await client.get("/api/cameras")
    finally:
        rl._local_attempts.clear()

    assert second.status_code == 429
    assert second.headers["X-API-Version"] == API_VERSION
    assert second.headers["X-Content-Type-Options"] == "nosniff"
    assert second.headers["X-Frame-Options"] == "DENY"
    assert int(second.headers["Retry-After"]) >= 1
    assert second.headers["X-RateLimit-Limit"] == "1"
    assert second.headers["X-RateLimit-Remaining"] == "0"
    request_id = second.headers.get("X-Request-ID")
    assert request_id is not None
    uuid.UUID(request_id)


@pytest.mark.asyncio
async def test_login_cross_email_password_spraying_hits_ip_only_429(
    monkeypatch: pytest.MonkeyPatch,
):
    """Cross-email password spraying from one IP hits 429 via the IP-only bucket even with unique emails."""
    from starlette.requests import Request as StarletteRequest
    from fastapi import HTTPException
    from sentinel.middleware import rate_limit as rl

    rl._local_attempts.clear()
    monkeypatch.setattr(rl, "_last_redis_failure", rl.time.monotonic())

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "headers": [],
        "client": ("198.51.100.42", 54321),
    }
    req = StarletteRequest(scope)

    try:
        for idx in range(20):
            await rl.enforce_rate_limit(req, identity=f"victim{idx}@example.com")

        with pytest.raises(HTTPException) as exc_info:
            await rl.enforce_rate_limit(req, identity="victim20@example.com")
    finally:
        rl._local_attempts.clear()

    assert exc_info.value.status_code == 429
    assert exc_info.value.headers["X-RateLimit-Limit"] == "20"
    assert exc_info.value.headers["X-RateLimit-Remaining"] == "0"
    assert int(exc_info.value.headers["Retry-After"]) >= 1


@pytest.mark.asyncio
async def test_clear_rate_limit_deletes_both_group_and_auth_path_keys_in_redis(
    monkeypatch: pytest.MonkeyPatch,
):
    """clear_rate_limit deletes BOTH group='/api/auth' and group='auth:{path}' keys in Redis."""
    from starlette.requests import Request as StarletteRequest
    from sentinel.middleware import rate_limit as rl

    deleted_keys: list[str] = []

    class _FakeRedis:
        async def delete(self, *keys):
            deleted_keys.extend(keys)
            return len(keys)

        async def aclose(self):
            return None

    fake_redis = _FakeRedis()
    monkeypatch.setattr(rl, "_last_redis_failure", 0.0)
    monkeypatch.setattr(rl, "_get_rate_limit_redis", lambda _url: fake_redis)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "headers": [],
        "client": ("203.0.113.10", 12345),
    }
    req = StarletteRequest(scope)
    await rl.clear_rate_limit(req, identity="alice@example.com")

    assert len(deleted_keys) == 2
    assert any(":/api/auth:" in k for k in deleted_keys), deleted_keys
    assert any(":auth:/api/auth/login:" in k for k in deleted_keys), deleted_keys


@pytest.mark.asyncio
async def test_shared_redis_client_eviction_and_clear_error_close_clients(
    monkeypatch: pytest.MonkeyPatch,
):
    """Evicting clients from _shared_redis_clients or popping on clear_rate_limit error calls aclose()."""
    import asyncio
    from starlette.requests import Request as StarletteRequest
    from sentinel.middleware import rate_limit as rl

    closed: list[str] = []

    class _TrackingRedis:
        def __init__(self, label: str, *, fail_delete: bool = False):
            self.label = label
            self.fail_delete = fail_delete

        async def delete(self, *_keys):
            if self.fail_delete:
                raise ConnectionError("redis down")
            return 1

        async def aclose(self):
            closed.append(self.label)

    saved = dict(rl._shared_redis_clients)
    rl._shared_redis_clients.clear()
    monkeypatch.setattr(rl, "_last_redis_failure", 0.0)
    try:
        # Fill cache past the 16-entry eviction threshold
        for idx in range(17):
            rl._shared_redis_clients[(f"redis://old-{idx}:6379/0", 999000 + idx)] = _TrackingRedis(
                f"evicted-{idx}"
            )

        monkeypatch.setattr(
            rl.redis_async,
            "from_url",
            lambda url, **_kw: _TrackingRedis(f"fresh-{url}", fail_delete=True),
        )
        fresh = rl._get_rate_limit_redis("redis://fresh:6379/0")
        await asyncio.sleep(0)  # let scheduled aclose() tasks execute

        assert len(closed) == 17
        assert set(closed) == {f"evicted-{i}" for i in range(17)}
        assert fresh is rl._shared_redis_clients[("redis://fresh:6379/0", id(asyncio.get_running_loop()))]

        # Now trigger a clear_rate_limit Redis failure and confirm the popped client is closed.
        class _Cfg:
            class redis:
                url = "redis://fresh:6379/0"

        monkeypatch.setattr(rl, "load_config", lambda: _Cfg())
        req = StarletteRequest(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/auth/login",
                "headers": [],
                "client": ("203.0.113.11", 12345),
            }
        )
        await rl.clear_rate_limit(req, identity="bob@example.com")
        assert "fresh-redis://fresh:6379/0" in closed
        assert ("redis://fresh:6379/0", id(asyncio.get_running_loop())) not in rl._shared_redis_clients
    finally:
        rl._shared_redis_clients.clear()
        rl._shared_redis_clients.update(saved)
