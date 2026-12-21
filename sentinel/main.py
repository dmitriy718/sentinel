"""FastAPI application entry point for the Sentinel API.

The runtime capability manifest is the source of truth for installed and ready
features. Route presence does not imply that an optional inference pipeline is
available.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncGenerator

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from sentinel.api.acoustic import router as acoustic_router
from urllib.parse import urlsplit

from sentinel.api.admin import router as admin_router
from sentinel.api.alerts import router as alerts_router
from sentinel.api.alpr import router as alpr_router
from sentinel.api.analytics import router as analytics_router
from sentinel.api.audit_chain import router as audit_chain_router
from sentinel.api.auth import router as auth_router
from sentinel.api.camera_bridge import router as camera_bridge_router
from sentinel.api.inference_trace import router as inference_trace_router
from sentinel.api.cameras import router as cameras_router
from sentinel.api.cellular import router as cellular_router
from sentinel.api.digest import router as digest_router
from sentinel.api.digital_twin import router as digital_twin_router
from sentinel.api.e2ee import router as e2ee_router
from sentinel.api.faces import router as faces_router
from sentinel.api.federated import router as federated_router
from sentinel.api.fleet import router as fleet_router
from sentinel.api.ha_bridge import router as ha_bridge_router
from sentinel.api.heatmap import router as heatmap_router
from sentinel.api.hotkeys import router as hotkeys_router
from sentinel.api.incidents import router as incidents_router
from sentinel.api.live import router as live_router
from sentinel.api.marketing_leads import router as marketing_leads_router
from sentinel.api.mesh import router as mesh_router
from sentinel.api.metrics import router as metrics_router
from sentinel.api.motion_proposal import router as motion_proposal_router
from sentinel.api.nl_search import router as nl_search_router
from sentinel.api.onboarding import router as onboarding_router
from sentinel.api.footage_changes import owners_router as footage_owners_router
from sentinel.api.footage_changes import router as footage_changes_router
from sentinel.api.onvif import router as onvif_router
from sentinel.api.parking import router as parking_router
from sentinel.api.patterns import router as patterns_router
from sentinel.api.plugins import router as plugins_router
from sentinel.api.preroll import router as preroll_router
from sentinel.api.privacy import router as privacy_router
from sentinel.api.profiles import router as profiles_router
from sentinel.api.reid import router as reid_router
from sentinel.api.rules import router as rules_router
from sentinel.api.s3_archive import router as s3_archive_router
from sentinel.api.schedules import router as schedules_router
from sentinel.api.sdk import router as sdk_router
from sentinel.api.search import router as search_router
from sentinel.api.sensors import router as sensors_router
from sentinel.api.settings import router as settings_router
from sentinel.api.simulator import router as simulator_router
from sentinel.api.sso import router as sso_router
from sentinel.api.stream import internal_router as mediamtx_internal_router, router as stream_router
from sentinel.api.system import router as system_router
from sentinel.api.timelapse import router as timelapse_router
from sentinel.api.trust import router as trust_router
from sentinel.api.webhooks import router as webhooks_router
from sentinel.api.zones import router as zones_router
from sentinel.config import load_config
from sentinel.version import API_VERSION, __version__
from sentinel.middleware.error_handler import GlobalErrorHandler
from sentinel.middleware.request_id import RequestIDMiddleware
from sentinel.middleware.rate_limit import RateLimitMiddleware
from sentinel.middleware.security_headers import SecurityHeadersMiddleware
from sentinel.services import session_revocation
from sentinel.services.live_relay import origin_allowed
from sentinel.startup_validation import validate_startup_config
from sentinel.migrations import run_migrations
from sentinel.models.base import Base, get_engine
import sentinel.models  # noqa: F401 -- registers all tables with Base.metadata

logger = logging.getLogger(__name__)

_application_config = load_config()
_interactive_docs_enabled = _application_config.environment != "production"

# ---------------------------------------------------------------------------
# OpenAPI tag metadata — groups endpoints in Swagger UI and ReDoc
# ---------------------------------------------------------------------------
tags_metadata = [
    {
        "name": "auth",
        "description": (
            "Authentication and authorization. Obtain JWT tokens, manage "
            "sessions, and handle user credentials."
        ),
    },
    {
        "name": "cameras",
        "description": (
            "Camera management. Add, configure, and monitor IP camera feeds "
            "connected to the Sentinel appliance."
        ),
    },
    {
        "name": "alerts",
        "description": (
            "Alert management. View, acknowledge, and dismiss real-time "
            "security alerts generated by the AI inference pipeline."
        ),
    },
    {
        "name": "analytics",
        "description": (
            "Business analytics. People counting, occupancy trends, dwell "
            "time metrics, and historical traffic data."
        ),
    },
    {
        "name": "incidents",
        "description": (
            "Incident tracking. Create, update, and resolve security "
            "incidents with associated evidence and audit trails."
        ),
    },
    {
        "name": "parking",
        "description": (
            "Optional parking management API. It returns service unavailable "
            "unless a compatible model and parking pipeline are installed."
        ),
    },
    {
        "name": "alpr",
        "description": (
            "Optional license plate API. It returns service unavailable unless "
            "an approved ALPR model and pipeline are installed."
        ),
    },
    {
        "name": "faces",
        "description": (
            "Front-line face recognition enabled by default with fail-closed "
            "jurisdiction and consent gates per camera. Provides encrypted "
            "identity enrollment, consent releases, auto-enrollment funnel "
            "diagnostics, and privacy-preserving retention controls."
        ),
    },
    {
        "name": "search",
        "description": (
            "Smart search. Query recorded footage and detections using "
            "structured filters such as time range, camera, and object type."
        ),
    },
    {
        "name": "nl-search",
        "description": (
            "Dependency-gated natural-language video search API. Requires "
            "OpenCV, NumPy, PyTorch, open_clip, and offline SigLIP/CLIP "
            "weights; excludes pattern:* clips."
        ),
    },
    {
        "name": "settings",
        "description": (
            "Application settings. Configure notification preferences, "
            "detection thresholds, retention policies, and display options."
        ),
    },
    {
        "name": "admin",
        "description": (
            "Administration. User management, license activation, backup/"
            "restore, and system-wide configuration."
        ),
    },
    {
        "name": "system",
        "description": (
            "System diagnostics. Hardware health, CPU/GPU temperatures, "
            "disk usage, service status, and uptime monitoring."
        ),
    },
    {
        "name": "webhooks",
        "description": (
            "Webhook management. Register external endpoints to receive "
            "real-time push notifications for alerts and events."
        ),
    },
    {
        "name": "zones",
        "description": (
            "Detection zones. Define and manage regions of interest within "
            "camera views to focus AI analysis on specific areas."
        ),
    },
    {
        "name": "heatmap",
        "description": (
            "Heatmap overlays. Generate spatial activity heatmaps showing "
            "movement density and dwell patterns over time."
        ),
    },
    {
        "name": "stream",
        "description": (
            "Live streaming. Tickets for the AI Vision WebSocket live view "
            "(/ws/live/{camera_id}) and MJPEG setup previews."
        ),
    },
    {
        "name": "digest",
        "description": (
            "On-demand digests. Preview daily or weekly summaries of alerts, "
            "analytics, and system health."
        ),
    },
    {
        "name": "privacy",
        "description": (
            "Privacy management. Define masking zones, manage data retention "
            "consent, and enforce GDPR/CCPA compliance controls."
        ),
    },
    {
        "name": "profiles",
        "description": (
            "User profiles. Manage user accounts, switch between profiles, "
            "and configure per-user preferences and permissions."
        ),
    },
    {
        "name": "schedules",
        "description": (
            "Monitoring schedules. Define time-based rules for when cameras "
            "and detection pipelines are active or dormant."
        ),
    },
    {
        "name": "timelapse",
        "description": (
            "Timelapse generation. Create compressed time-lapse videos from "
            "recorded footage for quick visual review of long periods."
        ),
    },
    {
        "name": "hotkeys",
        "description": (
            "Keyboard hotkeys. Configure and manage keyboard shortcuts for "
            "rapid navigation and actions in the Sentinel dashboard."
        ),
    },
    {
        "name": "patterns",
        "description": (
            "Early Warning physical-event patterns. Observable scene and pose "
            "events, SOP playbooks, shadow mode, and site calibration."
        ),
    },
]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifecycle."""
    config = load_config()
    app.state.config = config
    app.state.started_at = time.monotonic()

    report = validate_startup_config(config, role="api")
    app.state.startup_validation = report
    for finding in report.warnings:
        logger.warning(
            "Startup validation warning [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    for finding in report.errors:
        logger.error(
            "Startup validation error [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    if config.environment == "production" and not report.ok:
        summary = "; ".join(f"{f.code}: {f.message}" for f in report.errors)
        raise RuntimeError(
            f"Refusing to start Sentinel in production with fatal configuration errors: {summary}"
        )

    engine = get_engine(config.database.url, echo=config.database.echo)
    app.state.engine = engine
    heartbeat = None
    revocation_listener_started = False
    try:
        # A packaged appliance must be able to start against an empty volume.
        # Account bootstrap remains an explicit deployment step.
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        await run_migrations(engine)
        if config.redis.url:
            try:
                await session_revocation.get_hub().start_remote_listener(
                    wait_ready_timeout=0.25 if config.environment != "test" else 0.0
                )
                revocation_listener_started = True
            except Exception:
                logger.debug(
                    "Session revocation remote listener could not start; periodic re-checks still apply",
                    exc_info=True,
                )
        if config.remote.admin_url:
            from sentinel.remote import HeartbeatClient

            heartbeat = HeartbeatClient(
                admin_url=config.remote.admin_url,
                api_key=config.remote.api_key,
                interval_s=config.remote.heartbeat_interval_s,
            )
            heartbeat.start()
        yield
    finally:
        if revocation_listener_started:
            await session_revocation.get_hub().stop_remote_listener()
        if heartbeat is not None:
            heartbeat.stop()
        await engine.dispose()
        app.state.engine = None


# Close live sockets promptly on logout, password and role changes.
session_revocation.install()

app = FastAPI(
    title="Sentinel by Horizon",
    description=(
        "Edge-first camera operations and analytics API.\n\n"
        "Sentinel runs on supported edge and workstation hardware with "
        "local capture and inference, delivering camera monitoring, supported "
        "object and zone alerts, structured search, people counting, heat maps, "
        "incident evidence, schedules, and device health. Consult "
        "`/api/system/capabilities` for installed and ready features.\n\n"
        "**Base URL:** `https://<appliance-ip>:8443/api/`\n\n"
        "**Authentication:** Operational endpoints require a valid JWT bearer "
        "token obtained from `/api/auth/login`. Only explicitly documented "
        "liveness and public appliance-information endpoints are anonymous.\n\n"
        "A product of **Horizon Services** — "
        "[horizonsvc.com](https://horizonsvc.com)"
    ),
    version=__version__,
    terms_of_service="https://horizonsvc.com/terms",
    contact={
        "name": "Horizon Services Support",
        "url": "https://horizonsvc.com/support",
        "email": "support@horizonsvc.com",
    },
    license_info={
        "name": "GNU Affero General Public License v3 or later",
        "identifier": "AGPL-3.0-or-later",
        "url": "https://www.gnu.org/licenses/agpl-3.0.html",
    },
    openapi_tags=tags_metadata,
    lifespan=lifespan,
    openapi_url="/openapi.json" if _interactive_docs_enabled else None,
    docs_url="/docs" if _interactive_docs_enabled else None,
    redoc_url="/redoc" if _interactive_docs_enabled else None,
)


# ---------------------------------------------------------------------------
# API Version middleware — adds X-API-Version header to every response
# ---------------------------------------------------------------------------
class APIVersionMiddleware(BaseHTTPMiddleware):
    """Injects the API version into every response via the X-API-Version header."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-API-Version"] = API_VERSION
        return response


# Registration order is innermost -> outermost because Starlette executes
# add_middleware in LIFO order (last added = outermost, runs first on request).
# Effective request execution order (outermost -> innermost):
# 1. SecurityHeadersMiddleware — outermost; attaches defensive headers to EVERY response (incl. 403/429/500)
# 2. APIVersionMiddleware — attaches X-API-Version to EVERY response (incl. 403/429/500)
# 3. RequestIDMiddleware — assigns request.state.request_id before downstream handlers & attaches X-Request-ID to EVERY response
# 4. GlobalErrorHandler — catches unhandled exceptions from CORS, CSRF, RateLimit, and routes
# 5. CORSMiddleware — handles preflight OPTIONS and attaches CORS headers to normal & CSRF/RateLimit responses
# 6. CSRFOriginMiddleware — rejects bad origins with 403 (flows out through CORS, RequestID, APIVersion, SecurityHeaders)
# 7. RateLimitMiddleware — innermost middleware before routes (429 rejections flow out through CSRF, CORS, RequestID, APIVersion, SecurityHeaders)

def _configured_cors_origins() -> list[str]:
    cfg = load_config()
    origins: list[str] = []
    if cfg.environment != "production":
        origins.extend(
            [
                "https://localhost:8443",
                "https://127.0.0.1:8443",
                "http://localhost:5173",
                "http://127.0.0.1:5173",
            ]
        )
    for item in cfg.streaming.live_allowed_origins:
        if item and item.strip():
            origins.append(item.strip().rstrip("/"))
    env_extra = os.environ.get("SENTINEL_CORS_ALLOWED_ORIGINS", "")
    for item in env_extra.split(","):
        if item and item.strip():
            origins.append(item.strip().rstrip("/"))
    return list(dict.fromkeys(origins))


def _extract_origin_from_referer(referer: str | None) -> str | None:
    if not referer:
        return None
    parts = urlsplit(referer)
    if parts.scheme in {"http", "https"} and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return None


class CSRFOriginMiddleware(BaseHTTPMiddleware):
    """Reject cross-origin cookie-authenticated state-changing requests (CSRF defense)."""

    async def dispatch(self, request: Request, call_next) -> Response:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            has_auth_cookie = (
                "sentinel_access" in request.cookies
                or "sentinel_refresh" in request.cookies
            )
            auth_header = request.headers.get("authorization", "")
            uses_bearer = auth_header.lower().startswith("bearer ")
            if has_auth_cookie and not uses_bearer:
                origin = request.headers.get("origin") or _extract_origin_from_referer(
                    request.headers.get("referer")
                )
                cfg = load_config()
                host_hdr = request.headers.get("host", "")
                host_name = host_hdr.split(":")[0].strip().lower()
                if origin is None:
                    if not (cfg.environment == "test" and host_name in {"testserver", "test"}):
                        return JSONResponse(
                            status_code=403,
                            content={
                                "detail": "Cross-origin cookie request rejected (missing Origin)"
                            },
                        )
                else:
                    allowed = _configured_cors_origins()
                    try:
                        ok = origin_allowed(
                            origin,
                            host_hdr,
                            allowed,
                            require_https=(cfg.environment == "production"),
                        )
                    except TypeError:
                        ok = origin_allowed(origin, host_hdr, allowed)
                    if not ok:
                        return JSONResponse(
                            status_code=403,
                            content={
                                "detail": "Cross-origin cookie request rejected (Origin mismatch)"
                            },
                        )
        return await call_next(request)


# Register innermost -> outermost (LIFO):
# 7. Rate limit (innermost before routes)
app.add_middleware(RateLimitMiddleware)
# 6. CSRF Origin check (403 responses flow back through CORS, RequestID, APIVersion, SecurityHeaders)
app.add_middleware(CSRFOriginMiddleware)
# 5. CORS: explicit configured origins + localhost dev servers in non-production (never broad LAN regex)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_configured_cors_origins(),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Request-ID",
        "X-API-Version",
        "X-Idempotency-Key",
        "Accept",
    ],
    expose_headers=["X-Request-ID", "X-API-Version"],
)
# 4. Global error handler — catches unhandled exceptions from CORS, CSRF, RateLimit, and routes
app.add_middleware(GlobalErrorHandler)
# 3. Request ID tracking — assigns request.state.request_id & stamps X-Request-ID on every response
app.add_middleware(RequestIDMiddleware)
# 2. API version header — sourced from sentinel.version.API_VERSION
app.add_middleware(APIVersionMiddleware)
# 1. Security headers (outermost) — X-Content-Type-Options, X-Frame-Options, HSTS, etc.
app.add_middleware(SecurityHeadersMiddleware)

app.include_router(acoustic_router)
app.include_router(admin_router)
app.include_router(alpr_router)
app.include_router(analytics_router)
app.include_router(audit_chain_router)
app.include_router(auth_router)
app.include_router(camera_bridge_router)
app.include_router(inference_trace_router)
app.include_router(cameras_router)
app.include_router(cellular_router)
app.include_router(alerts_router)
app.include_router(digest_router)
app.include_router(digital_twin_router)
app.include_router(e2ee_router)
app.include_router(faces_router)
app.include_router(federated_router)
app.include_router(fleet_router)
app.include_router(ha_bridge_router)
app.include_router(heatmap_router)
app.include_router(hotkeys_router)
app.include_router(incidents_router)
app.include_router(live_router)
app.include_router(marketing_leads_router)
app.include_router(mesh_router)
app.include_router(metrics_router)
app.include_router(motion_proposal_router)
app.include_router(nl_search_router)
app.include_router(onboarding_router)
app.include_router(onvif_router)
app.include_router(parking_router)
app.include_router(patterns_router)
app.include_router(plugins_router)
app.include_router(preroll_router)
app.include_router(privacy_router)
app.include_router(profiles_router)
app.include_router(reid_router)
app.include_router(rules_router)
app.include_router(s3_archive_router)
app.include_router(schedules_router)
app.include_router(sdk_router)
app.include_router(search_router)
app.include_router(sensors_router)
app.include_router(settings_router)
app.include_router(simulator_router)
app.include_router(sso_router)
app.include_router(stream_router)
app.include_router(mediamtx_internal_router)
app.include_router(system_router)
app.include_router(timelapse_router)
app.include_router(trust_router)
app.include_router(footage_changes_router)
app.include_router(footage_owners_router)
app.include_router(webhooks_router)
app.include_router(zones_router)


@app.get("/api/health", tags=["system"])
async def health_check() -> dict[str, str]:
    """Compatibility liveness probe. It intentionally checks only the process."""
    return {"status": "alive", "version": app.version}


@app.get("/api/live", tags=["system"])
async def liveness_check() -> dict[str, str]:
    """Minimal process liveness probe for supervisors."""
    return {"status": "alive", "version": app.version}


@app.get("/api/ready", tags=["system"])
async def readiness_check(request: Request):
    """Dependency readiness probe without customer, camera, or secret metadata."""
    from sentinel.api.system import collect_dependency_readiness

    config = load_config()
    started_at = getattr(request.app.state, "started_at", None)
    uptime_seconds = int(time.monotonic() - started_at) if started_at is not None else 0
    dep = await collect_dependency_readiness(
        request,
        config,
        engine=getattr(request.app.state, "engine", None),
        storage_ready_threshold=95.0,
    )
    is_ready = bool(dep["ready"])
    payload = {
        "status": "ok" if is_ready else "degraded",
        "version": request.app.version,
        "uptime_seconds": uptime_seconds,
        "redis": "connected" if dep["redis_connected"] else "disconnected",
        "database": "connected" if dep["database_connected"] else "disconnected",
        "startup_validation": dep["startup_report"].summary_dict(),
        "credential_protection": dep["credential_protection"],
        "unresolved_camera_count": dep["unresolved_camera_count"],
        "checks": dep["checks"],
        "degraded_reasons": dep["degraded_reasons"],
    }
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content=payload,
    )


# Native workstation runs do not have the deployment Nginx sidecar, so serve
# the already-built dashboard directly. API routes remain registered first and
# unknown /api paths keep their JSON 404 instead of falling through to the SPA.
_dashboard_dir = Path(__file__).resolve().parent / "web" / "static"
_dashboard_index = _dashboard_dir / "index.html"
if _dashboard_index.is_file():
    _dashboard_assets = _dashboard_dir / "assets"
    if _dashboard_assets.is_dir():
        app.mount(
            "/assets",
            StaticFiles(directory=_dashboard_assets),
            name="dashboard-assets",
        )

    @app.get("/", include_in_schema=False)
    async def dashboard_index() -> FileResponse:
        return FileResponse(_dashboard_index)

    @app.get("/{spa_path:path}", include_in_schema=False)
    async def dashboard_route(spa_path: str) -> FileResponse:
        if spa_path == "api" or spa_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")

        requested = (_dashboard_dir / spa_path).resolve()
        try:
            requested.relative_to(_dashboard_dir)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Not Found") from exc
        if requested.is_file():
            return FileResponse(requested)
        if Path(spa_path).suffix:
            raise HTTPException(status_code=404, detail="Not Found")
        return FileResponse(_dashboard_index)
