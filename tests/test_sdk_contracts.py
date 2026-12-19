"""Rank 23 — OpenAPI-driven SDK contract tests (Python, TypeScript, Go).

Verifies:
1. Deterministic OpenAPI schema embedding (`openapi.json`, `openapi_sha256`,
   `schema_manifest.json`, `sentinel.version.__version__`, `API_VERSION`)
   across Python, TypeScript, and Go bundles and `/api/sdk/*` endpoints.
2. Live Python SDK execution by dynamically importing the unpacked ZIP bundle
   and running real requests over `httpx.ASGITransport(app=app)`:
   - login + token rotation
   - system status + X-API-Version compatibility check
   - cameras list with credential redaction and optional/omitted `source_uri`
   - real alert pagination (`limit`/`offset` + `iter_alerts`) and incident
     envelope pagination (`items`/`total`/`limit`/`offset`)
   - stream ticket issuance (`POST /api/stream/ticket`) + WebSocket URL helper
   - transparent single-retry refresh on `401` (Bearer & Cookie + CSRF Origin)
   - typed `SentinelAPIError` parsing on 401, 404, 422, and 503 responses
3. TypeScript SDK strict type-check (`tsc --noEmit`) + OpenAPI field contract
   assertions.
4. Go SDK OpenAPI struct/tag/method contract assertions + `gofmt`/`go vet`
   when installed, plus structural syntax verification.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import re
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import fakeredis
import pytest
import redis as redis_lib
from httpx import ASGITransport

from sentinel.api import stream as stream_api
from sentinel.api.deps import get_db_session
from sentinel.main import app
from sentinel.models.alert import Alert
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.sdk.generator import SDKGenerator
from sentinel.utils.camera_source import protect_camera_uri
from sentinel.utils.security import hash_password
from sentinel.version import API_VERSION, __version__

ROOT = Path(__file__).resolve().parent.parent


def _find_tsc() -> Path | None:
    """Locate TypeScript compiler binary if installed in worktree, parent repo, or PATH."""
    candidates = [
        ROOT / "frontend" / "node_modules" / ".bin" / "tsc",
        ROOT.parent.parent / "frontend" / "node_modules" / ".bin" / "tsc",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    which = shutil.which("tsc")
    return Path(which) if which else None


def _import_unpacked_python_sdk(zip_bytes: bytes, dest_dir: Path):
    """Unpack the generated Python SDK zip and dynamically import `sentinel_client`."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        zf.extractall(dest_dir)
    pkg_root = dest_dir / "sentinel-python-sdk"
    assert (pkg_root / "sentinel_client" / "__init__.py").is_file()

    # Evict any prior sentinel_client module from sys.modules so each test
    # loads freshly from the unpacked bundle.
    for mod_name in [m for m in list(sys.modules) if m == "sentinel_client" or m.startswith("sentinel_client.")]:
        del sys.modules[mod_name]

    sys.path.insert(0, str(pkg_root))
    try:
        mod = importlib.import_module("sentinel_client")
        assert Path(mod.__file__).resolve().is_relative_to(pkg_root.resolve())
        return mod, pkg_root
    finally:
        if str(pkg_root) in sys.path:
            sys.path.remove(str(pkg_root))


async def _seed_contract_world():
    """Seed an isolated in-memory DB with tenant, user, cameras, 5 alerts, and 2 incidents."""
    engine = get_engine("sqlite+aiosqlite:///")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async for session in get_session(engine):
        tenant = Tenant(name="Contract Corp", slug="contract-corp")
        session.add(tenant)
        await session.flush()

        user = User(
            tenant_id=tenant.id,
            email="sdk@test.com",
            password_hash=hash_password("SdkPassword123!"),
            role="owner",
        )
        session.add(user)

        cam_rtsp = Camera(
            tenant_id=tenant.id,
            name="Front Gate RTSP",
            source_type="rtsp",
            source_uri=protect_camera_uri(
                "rtsp://camuser:SuperSecret99@192.0.2.10:554/stream1", "rtsp"
            ),
            resolution="1920x1080",
            fps=30,
        )
        cam_usb = Camera(
            tenant_id=tenant.id,
            name="Lobby USB",
            source_type="usb",
            source_uri="/dev/video0",
            resolution="1280x720",
            fps=25,
        )
        session.add_all([cam_rtsp, cam_usb])
        await session.flush()

        base_time = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        alerts: list[Alert] = []
        severities = ["critical", "high", "medium", "low", "info"]
        alert_types = ["intrusion", "person", "vehicle", "loitering", "fire"]
        for i in range(5):
            a = Alert(
                tenant_id=tenant.id,
                camera_id=cam_rtsp.id,
                alert_type=alert_types[i],
                severity=severities[i],
                confidence=round(0.75 + i * 0.05, 2),
                status="new",
                created_at=base_time + timedelta(minutes=i),
            )
            session.add(a)
            alerts.append(a)
        await session.flush()

        inc1 = Incident(
            tenant_id=tenant.id,
            title="Perimeter Breach Alpha",
            description="First incident for pagination check",
            status="open",
            severity="critical",
            alert_ids=[alerts[0].id],
            camera_ids=[cam_rtsp.id],
            created_at=base_time + timedelta(minutes=10),
        )
        inc2 = Incident(
            tenant_id=tenant.id,
            title="Loading Dock Beta",
            description="Second incident for pagination check",
            status="investigating",
            severity="high",
            alert_ids=[alerts[1].id],
            camera_ids=[cam_rtsp.id],
            created_at=base_time + timedelta(minutes=20),
        )
        session.add_all([inc1, inc2])
        await session.commit()
        return engine, {
            "tenant_id": tenant.id,
            "email": "sdk@test.com",
            "password": "SdkPassword123!",
            "cam_rtsp_id": cam_rtsp.id,
            "cam_usb_id": cam_usb.id,
            "alert_ids": [a.id for a in alerts],
            "incident_ids": [inc1.id, inc2.id],
        }
    raise RuntimeError("Failed to seed database")


@pytest.mark.asyncio
async def test_openapi_digest_and_version_embedded_in_all_bundles_and_api(authed_client):
    """All 3 SDK bundles and /api/sdk/* routes expose identical OpenAPI SHA-256 and version."""
    schema = app.openapi()
    gen = SDKGenerator(openapi_schema=schema)
    expected_openapi_json = gen.canonical_openapi_json()
    expected_sha256 = hashlib.sha256(expected_openapi_json.encode("utf-8")).hexdigest()
    assert expected_sha256 == gen.compute_openapi_sha256()

    # Check /api/sdk/stats
    stats_res = await authed_client.get("/api/sdk/stats")
    assert stats_res.status_code == 200
    stats = stats_res.json()
    assert stats["sdk_version"] == __version__
    assert stats["generator_version"] == __version__
    assert stats["api_version"] == API_VERSION
    assert stats["openapi_sha256"] == expected_sha256
    assert stats["total_paths"] == len(schema["paths"])
    assert stats["total_schemas"] == len(schema["components"]["schemas"])

    expected_manifest = gen.build_schema_manifest()
    assert len(expected_manifest) >= len(schema["paths"])

    for lang in ("python", "typescript", "go"):
        # Check /api/sdk/manifest/{lang}
        man_res = await authed_client.get(f"/api/sdk/manifest/{lang}")
        assert man_res.status_code == 200
        manifest_payload = man_res.json()
        assert manifest_payload["sdk_version"] == __version__
        assert manifest_payload["api_version"] == API_VERSION
        assert manifest_payload["openapi_sha256"] == expected_sha256
        assert "openapi.json" in manifest_payload["files"]
        assert "schema_manifest.json" in manifest_payload["files"]

        # Check /api/sdk/bundle/{lang}
        bundle_res = await authed_client.get(f"/api/sdk/bundle/{lang}")
        assert bundle_res.status_code == 200
        assert bundle_res.headers["x-openapi-sha256"] == expected_sha256
        assert bundle_res.headers["x-sdk-version"] == __version__

        with zipfile.ZipFile(io.BytesIO(bundle_res.content)) as zf:
            prefix = f"sentinel-{lang}-sdk/"
            raw_openapi = zf.read(f"{prefix}openapi.json").decode("utf-8")
            assert raw_openapi == expected_openapi_json
            assert hashlib.sha256(raw_openapi.encode("utf-8")).hexdigest() == expected_sha256

            raw_manifest = json.loads(zf.read(f"{prefix}schema_manifest.json").decode("utf-8"))
            assert raw_manifest == expected_manifest

            # Verify version & SHA-256 constants exist inside generated source files
            combined_src = "\n".join(
                zf.read(name).decode("utf-8")
                for name in zf.namelist()
                if not name.endswith(("openapi.json", "schema_manifest.json"))
            )
            assert __version__ in combined_src
            assert API_VERSION in combined_src
            assert expected_sha256 in combined_src


@pytest.mark.asyncio
async def test_generated_python_sdk_live_contracts_against_asgi_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Import unpacked Python SDK and verify auth, refresh, pagination, streaming, and errors."""
    engine, world = await _seed_contract_world()

    async def override_db():
        async for s in get_session(engine):
            yield s

    app.dependency_overrides[get_db_session] = override_db
    fake_server = fakeredis.FakeServer()
    monkeypatch.setattr(
        stream_api,
        "ticket_redis",
        lambda: fakeredis.FakeRedis(server=fake_server),
    )
    prev_engine = getattr(app.state, "engine", None)
    app.state.engine = engine

    try:
        schema = app.openapi()
        gen = SDKGenerator(openapi_schema=schema)
        expected_sha256 = gen.compute_openapi_sha256()
        zip_bytes = gen.build_zip_bundle("python")
        sdk, _pkg_root = _import_unpacked_python_sdk(zip_bytes, tmp_path / "py_sdk")

        assert sdk.SDK_VERSION == __version__
        assert sdk.API_VERSION == API_VERSION
        assert sdk.OPENAPI_SHA256 == expected_sha256
        assert any(
            ep["path"] == "/api/stream/ticket" and ep["method"] == "POST"
            for ep in sdk.SCHEMA_MANIFEST
        )

        # Verify Camera model tolerates omitted or None source_uri without failing
        redacted_cam = sdk.Camera.model_validate(
            {
                "id": 99,
                "name": "Redacted Cam",
                "source_type": "rtsp",
                "resolution": "1920x1080",
                "fps": 30,
                "is_enabled": True,
                "is_online": False,
            }
        )
        assert redacted_cam.source_uri is None

        transport = ASGITransport(app=app)
        async with sdk.SentinelClient(
            base_url="http://test",
            transport=transport,
        ) as client:
            # 1. Login -> access + refresh tokens
            tokens = await client.login(world["email"], world["password"])
            assert tokens.access_token
            assert tokens.refresh_token
            assert tokens.token_type == "bearer"
            assert client.access_token == tokens.access_token
            assert client.refresh_token == tokens.refresh_token

            # 2. System status + version compatibility
            sys_status = await client.get_system_status()
            assert sys_status.status in ("ok", "degraded")
            assert sys_status.version == __version__
            assert isinstance(sys_status.uptime_seconds, int)
            assert sys_status.redis in ("connected", "disconnected")
            assert sys_status.database == "connected"

            compat = await client.check_version_compatibility()
            assert compat.compatible is True
            assert compat.exact_api_match is True
            assert compat.sdk_version == __version__
            assert compat.sdk_api_version == API_VERSION
            assert compat.server_version == __version__
            assert compat.server_api_version == API_VERSION
            assert compat.openapi_sha256 == expected_sha256

            # 3. Cameras list with redacted RTSP credentials
            cameras = await client.list_cameras()
            assert len(cameras) == 2
            rtsp_cam = next(c for c in cameras if c.id == world["cam_rtsp_id"])
            assert rtsp_cam.name == "Front Gate RTSP"
            assert rtsp_cam.is_enabled is True
            assert isinstance(rtsp_cam.is_online, bool)
            assert rtsp_cam.source_uri is not None
            assert "SuperSecret99" not in rtsp_cam.source_uri

            # 4. Real alert pagination (5 seeded alerts, page size 2)
            page1 = await client.list_alerts(limit=2, offset=0)
            page2 = await client.list_alerts(limit=2, offset=2)
            page3 = await client.list_alerts(limit=2, offset=4)
            assert len(page1) == 2
            assert len(page2) == 2
            assert len(page3) == 1
            seen_ids = [a.id for a in (*page1, *page2, *page3)]
            assert len(seen_ids) == 5
            assert set(seen_ids) == set(world["alert_ids"])

            iter_ids = [a.id async for a in client.iter_alerts(page_size=2)]
            assert iter_ids == seen_ids

            # Incident envelope pagination ({items, total, limit, offset})
            inc_page1 = await client.list_incidents(limit=1, offset=0)
            inc_page2 = await client.list_incidents(limit=1, offset=1)
            assert inc_page1.total == 2
            assert inc_page1.limit == 1
            assert inc_page1.offset == 0
            assert len(inc_page1.items) == 1
            assert len(inc_page2.items) == 1
            assert inc_page1.items[0].id != inc_page2.items[0].id
            assert {inc_page1.items[0].id, inc_page2.items[0].id} == set(world["incident_ids"])

            # 5. Stream ticket issuance + WebSocket URL helper
            ticket = await client.create_stream_ticket(world["cam_rtsp_id"], purpose="live")
            assert len(ticket.ticket) >= 32
            assert ticket.expires_in > 0
            ws_url = client.build_live_ws_url(world["cam_rtsp_id"], ticket.ticket)
            assert ws_url.startswith(f"ws://test/ws/live/{world['cam_rtsp_id']}?ticket=")
            assert ticket.ticket in ws_url

            # Verify WSS scheme conversion for HTTPS base URLs
            https_client = sdk.SentinelClient(base_url="https://edge.sentinel.local:8443")
            try:
                wss_url = https_client.build_live_ws_url(7, "tok+1/2=")
                assert wss_url == "wss://edge.sentinel.local:8443/ws/live/7?ticket=tok%2B1%2F2%3D"
            finally:
                await https_client.close()

            # 6. Automatic 401 refresh & retry (Bearer mode)
            old_refresh = client.refresh_token
            client.access_token = "expired.or.corrupted.jwt"
            refreshed_cameras = await client.list_cameras()
            assert len(refreshed_cameras) == 2
            assert client.access_token != "expired.or.corrupted.jwt"
            assert client.refresh_token != old_refresh  # rotated refresh token

            # 7. Typed error handling (404, 422, 401, 503)
            with pytest.raises(sdk.SentinelAPIError) as exc_cam_404:
                await client.get_camera(999999)
            assert exc_cam_404.value.status_code == 404
            assert exc_cam_404.value.detail == "Camera not found"
            assert exc_cam_404.value.request_id

            with pytest.raises(sdk.SentinelAPIError) as exc_alert_404:
                await client.get_alert(999999)
            assert exc_alert_404.value.status_code == 404
            assert exc_alert_404.value.detail == "Alert not found"

            with pytest.raises(sdk.SentinelAPIError) as exc_422:
                await client.list_alerts(limit=9999, offset=0)
            assert exc_422.value.status_code == 422
            assert isinstance(exc_422.value.detail, list)

            # 503 when Redis is unavailable for live stream ticket
            class _DownRedis:
                def set(self, *_a: Any, **_kw: Any):
                    raise redis_lib.ConnectionError("redis down")

                def close(self) -> None:
                    pass

            monkeypatch.setattr(stream_api, "ticket_redis", lambda: _DownRedis())
            with pytest.raises(sdk.SentinelAPIError) as exc_503:
                await client.create_stream_ticket(world["cam_rtsp_id"], purpose="live")
            assert exc_503.value.status_code == 503
            assert "broker" in str(exc_503.value.detail).lower()

        # 8. Bad credentials -> typed 401 SentinelAPIError (no refresh loop)
        async with sdk.SentinelClient(
            base_url="http://test",
            transport=ASGITransport(app=app),
        ) as bad_client:
            with pytest.raises(sdk.SentinelAPIError) as exc_401:
                await bad_client.login(world["email"], "WrongPassword!")
            assert exc_401.value.status_code == 401
            assert exc_401.value.detail == "Invalid credentials"

        # 8b. Corrupted access + corrupted refresh token -> single refresh fails cleanly with 401
        async with sdk.SentinelClient(
            base_url="http://test",
            transport=ASGITransport(app=app),
        ) as broken_refresh_client:
            broken_refresh_client.access_token = "bad.access.token"
            broken_refresh_client.refresh_token = "bad.refresh.token"
            with pytest.raises(sdk.SentinelAPIError) as exc_refresh_401:
                await broken_refresh_client.list_cameras()
            assert exc_refresh_401.value.status_code == 401

        # 8c. Version compatibility detects both minor-compatible and major-incompatible servers
        import httpx as _httpx

        def _make_version_transport(server_ver: str, header_api: str):
            def _handler(request: _httpx.Request) -> _httpx.Response:
                return _httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "version": server_ver,
                        "uptime_seconds": 42,
                        "redis": "connected",
                        "database": "connected",
                    },
                    headers={"X-API-Version": header_api},
                )

            return _httpx.MockTransport(_handler)

        async with sdk.SentinelClient(
            base_url="http://test",
            transport=_make_version_transport("5.0.0", "5.0"),
        ) as major_mismatch_client:
            mismatch = await major_mismatch_client.check_version_compatibility()
            assert mismatch.compatible is False
            assert mismatch.exact_api_match is False
            assert mismatch.server_api_version == "5.0"

        async with sdk.SentinelClient(
            base_url="http://test",
            transport=_make_version_transport("4.9.0", "4.9"),
        ) as minor_compat_client:
            minor_compat = await minor_compat_client.check_version_compatibility()
            assert minor_compat.compatible is True
            assert minor_compat.exact_api_match is False
            assert minor_compat.server_api_version == "4.9"

        # 9. Cookie auth mode + CSRF Origin header + automatic 401 refresh
        monkeypatch.setattr(
            stream_api,
            "ticket_redis",
            lambda: fakeredis.FakeRedis(server=fake_server),
        )
        async with sdk.SentinelClient(
            base_url="http://appliance.local:8443",
            transport=ASGITransport(app=app),
            auth_mode="cookie",
        ) as cookie_client:
            await cookie_client.login(world["email"], world["password"])
            # Corrupt the sentinel_access cookie while keeping sentinel_refresh cookie
            cookie_client._http.cookies.set(
                "sentinel_access", "bad.cookie.token", domain="appliance.local", path="/api"
            )
            cams_cookie = await cookie_client.list_cameras()
            assert len(cams_cookie) == 2
            # State-changing POST in cookie mode must satisfy CSRFOriginMiddleware
            cookie_ticket = await cookie_client.create_stream_ticket(
                world["cam_rtsp_id"], purpose="live"
            )
            assert len(cookie_ticket.ticket) >= 32
    finally:
        app.state.engine = prev_engine
        app.dependency_overrides.clear()
        await engine.dispose()


def test_typescript_sdk_contracts_and_tsc_typecheck(tmp_path: Path):
    """Verify generated TypeScript SDK matches OpenAPI schemas and passes strict `tsc --noEmit`."""
    schema = app.openapi()
    gen = SDKGenerator(openapi_schema=schema)
    expected_sha256 = gen.compute_openapi_sha256()
    ts_files = gen.generate_typescript_sdk()

    types_src = ts_files["src/types.ts"]
    client_src = ts_files["src/client.ts"]
    errors_src = ts_files["src/errors.ts"]

    # Check OpenAPI fields reflected accurately in TypeScript interfaces
    schemas = schema["components"]["schemas"]
    for prop in schemas["ServiceStatusResponse"]["properties"]:
        assert f"{prop}" in types_src
    assert "export type SystemStatus = ServiceStatusResponse;" in types_src
    # Old bogus fields must be completely gone
    assert "appliance_name" not in types_src
    assert "gpu_utilization_pct" not in types_src

    # Camera source_uri must be optional/nullable
    assert re.search(r"source_uri\?:\s*string \| null;", types_src)
    for prop in ("id", "name", "source_type", "resolution", "fps", "is_enabled", "is_online"):
        assert prop in types_src

    # Alert & IncidentListResponse pagination fields
    for prop in schemas["AlertResponse"]["properties"]:
        assert prop in types_src
    for prop in ("items", "total", "limit", "offset"):
        assert prop in types_src

    # Client contract methods & features
    for symbol in (
        "SentinelAPIError",
        "login(",
        "refresh(",
        "getSystemStatus(",
        "checkVersionCompatibility(",
        "listCameras(",
        "listAlerts(",
        "listIncidents(",
        "createStreamTicket(",
        "buildLiveWsUrl(",
        "/api/stream/ticket",
        "x-api-version",
        "x-request-id",
        "Origin",
    ):
        assert symbol in client_src or symbol in errors_src

    assert expected_sha256 in types_src
    assert f'"version": "{__version__}"' in ts_files["package.json"]

    # Extract bundle and run strict TypeScript compiler when available
    ts_dir = tmp_path / "ts_sdk"
    with zipfile.ZipFile(io.BytesIO(gen.build_zip_bundle("typescript"))) as zf:
        zf.extractall(ts_dir)
    extracted = ts_dir / "sentinel-typescript-sdk"
    tsc_bin = _find_tsc()
    if tsc_bin is not None:
        proc = subprocess.run(
            [str(tsc_bin), "--noEmit", "-p", str(extracted / "tsconfig.json")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"tsc --noEmit failed:\n{proc.stdout}\n{proc.stderr}"


def _assert_balanced_go_delimiters(source: str, filename: str) -> None:
    """Verify balanced {}, (), [] outside Go strings/raw strings/comments."""
    stack: list[str] = []
    pairs = {"}": "{", ")": "(", "]": "["}
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        # Line comment
        if ch == "/" and i + 1 < n and source[i + 1] == "/":
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        # Block comment
        if ch == "/" and i + 1 < n and source[i + 1] == "*":
            end = source.find("*/", i + 2)
            assert end != -1, f"Unterminated block comment in {filename}"
            i = end + 2
            continue
        # Double-quoted string
        if ch == '"':
            i += 1
            while i < n and source[i] != '"':
                if source[i] == "\\":
                    i += 1
                i += 1
            assert i < n, f"Unterminated string in {filename}"
            i += 1
            continue
        # Backtick raw string (struct tags)
        if ch == "`":
            end = source.find("`", i + 1)
            assert end != -1, f"Unterminated raw string in {filename}"
            i = end + 1
            continue
        # Rune literal
        if ch == "'":
            i += 1
            if i < n and source[i] == "\\":
                i += 1
            i += 2
            continue
        if ch in "{([":
            stack.append(ch)
        elif ch in "})]":
            assert stack and stack[-1] == pairs[ch], f"Mismatched {ch} in {filename}"
            stack.pop()
        i += 1
    assert not stack, f"Unclosed delimiters {stack} in {filename}"


def test_go_sdk_contracts_and_syntax(tmp_path: Path):
    """Verify generated Go SDK matches OpenAPI schemas, tags, methods, and syntax."""
    schema = app.openapi()
    gen = SDKGenerator(openapi_schema=schema)
    expected_sha256 = gen.compute_openapi_sha256()
    go_files = gen.generate_go_sdk()

    types_src = go_files["types.go"]
    client_src = go_files["client.go"]
    errors_src = go_files["errors.go"]
    version_src = go_files["version.go"]

    assert f'SDKVersion    = "{__version__}"' in version_src
    assert f'APIVersion    = "{API_VERSION}"' in version_src
    assert f'OpenAPISHA256 = "{expected_sha256}"' in version_src

    # Verify OpenAPI JSON tags for core schemas in Go types.go
    schemas = schema["components"]["schemas"]
    for schema_name in (
        "ServiceStatusResponse",
        "CameraResponse",
        "AlertResponse",
        "IncidentListResponse",
        "TokenResponse",
    ):
        assert f"type {schema_name} struct {{" in types_src
        for prop_name in schemas[schema_name]["properties"]:
            assert f'`json:"{prop_name}' in types_src, f"Missing JSON tag {prop_name} in {schema_name}"

    # Verify CameraResponse source_uri is optional (omitempty) and old bogus fields removed
    assert '`json:"source_uri,omitempty"`' in types_src
    assert "type SystemStatus = ServiceStatusResponse" in types_src
    assert "ApplianceName" not in types_src
    assert "GPUUtilizationPct" not in types_src

    # Verify Go client methods & error/refresh/CSRF/streaming contracts
    for symbol in (
        "type SentinelAPIError struct",
        "func (e *SentinelAPIError) Error() string",
        "func (c *Client) Login(",
        "func (c *Client) Refresh(",
        "func (c *Client) GetSystemStatus(",
        "func (c *Client) CheckVersionCompatibility(",
        "func (c *Client) ListCameras(",
        "func (c *Client) ListAlerts(",
        "func (c *Client) ListIncidents(",
        "func (c *Client) CreateStreamTicket(",
        "func (c *Client) BuildLiveWSURL(",
        "/api/stream/ticket",
        "X-API-Version",
        "X-Request-ID",
        '"Origin"',
    ):
        assert symbol in client_src or symbol in errors_src

    # Validate syntax structure across every generated .go file
    go_dir = tmp_path / "go_sdk"
    with zipfile.ZipFile(io.BytesIO(gen.build_zip_bundle("go"))) as zf:
        zf.extractall(go_dir)
    extracted = go_dir / "sentinel-go-sdk"

    for fname, content in go_files.items():
        if fname.endswith(".go"):
            assert "package sentinel\n" in content
            _assert_balanced_go_delimiters(content, fname)

    # Run gofmt / go vet if Go toolchain is installed in this environment
    gofmt = shutil.which("gofmt")
    if gofmt:
        go_paths = [str(p) for p in sorted(extracted.glob("*.go"))]
        fmt_proc = subprocess.run([gofmt, "-e", *go_paths], capture_output=True, text=True, check=False)
        assert fmt_proc.returncode == 0, f"gofmt syntax check failed:\n{fmt_proc.stderr}"

    go_bin = shutil.which("go")
    if go_bin:
        vet_proc = subprocess.run(
            [go_bin, "vet", "./..."],
            cwd=str(extracted),
            capture_output=True,
            text=True,
            check=False,
        )
        assert vet_proc.returncode == 0, f"go vet failed:\n{vet_proc.stdout}\n{vet_proc.stderr}"
