"""FastAPI application entry point."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from sentinel.api.admin import router as admin_router
from sentinel.api.alerts import router as alerts_router
from sentinel.api.alpr import router as alpr_router
from sentinel.api.analytics import router as analytics_router
from sentinel.api.auth import router as auth_router
from sentinel.api.cameras import router as cameras_router
from sentinel.api.digest import router as digest_router
from sentinel.api.faces import router as faces_router
from sentinel.api.heatmap import router as heatmap_router
from sentinel.api.hotkeys import router as hotkeys_router
from sentinel.api.incidents import router as incidents_router
from sentinel.api.nl_search import router as nl_search_router
from sentinel.api.parking import router as parking_router
from sentinel.api.schedules import router as schedules_router
from sentinel.api.stream import router as stream_router
from sentinel.api.system import router as system_router
from sentinel.api.privacy import router as privacy_router
from sentinel.api.search import router as search_router
from sentinel.api.settings import router as settings_router
from sentinel.api.profiles import router as profiles_router
from sentinel.api.timelapse import router as timelapse_router
from sentinel.api.webhooks import router as webhooks_router
from sentinel.api.zones import router as zones_router
from sentinel.config import load_config
from sentinel.middleware.error_handler import GlobalErrorHandler
from sentinel.middleware.request_id import RequestIDMiddleware
from sentinel.middleware.security_headers import SecurityHeadersMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifecycle."""
    config = load_config()
    app.state.config = config
    yield


app = FastAPI(
    title="Sentinel by Horizon",
    description="Edge AI Surveillance & Business Analytics — A Horizon Services Product",
    version="1.2.0",
    lifespan=lifespan,
    docs_url=None,  # disable Swagger UI in production
    redoc_url=None,  # disable ReDoc in production
)

# Middleware execution order: last added = outermost (runs first on request)
# 1. GlobalErrorHandler — outermost, catches all exceptions
# 2. SecurityHeaders — adds defensive HTTP headers to every response
# 3. RequestID — assigns unique ID to each request for tracing
# 4. CORS — handles cross-origin requests

# Global error handler — catches all unhandled exceptions, logs, and notifies
app.add_middleware(GlobalErrorHandler)

# Security headers — X-Content-Type-Options, X-Frame-Options, HSTS, etc.
app.add_middleware(SecurityHeadersMiddleware)

# Request ID tracking — UUID per request, X-Request-ID header
app.add_middleware(RequestIDMiddleware)

# CORS: only allow requests from the same origin (Nginx serves both API and SPA)
# In development, also allow localhost:5173 (Vite dev server)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://localhost:8443",
        "https://127.0.0.1:8443",
        "http://localhost:5173",  # Vite dev server
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    expose_headers=["X-Request-ID"],
)

app.include_router(admin_router)
app.include_router(alpr_router)
app.include_router(auth_router)
app.include_router(cameras_router)
app.include_router(alerts_router)
app.include_router(analytics_router)
app.include_router(digest_router)
app.include_router(faces_router)
app.include_router(heatmap_router)
app.include_router(hotkeys_router)
app.include_router(incidents_router)
app.include_router(nl_search_router)
app.include_router(parking_router)
app.include_router(privacy_router)
app.include_router(profiles_router)
app.include_router(schedules_router)
app.include_router(search_router)
app.include_router(settings_router)
app.include_router(stream_router)
app.include_router(system_router)
app.include_router(timelapse_router)
app.include_router(webhooks_router)
app.include_router(zones_router)


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint (no auth required)."""
    return {"status": "ok", "version": "1.2.0"}
