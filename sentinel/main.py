"""FastAPI application entry point."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI

from sentinel.config import load_config


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifecycle."""
    config = load_config()
    app.state.config = config
    yield


app = FastAPI(
    title="Sentinel AI",
    description="Edge AI Surveillance & Business Analytics",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/api/health")
async def health_check() -> dict[str, str]:
    """Health check endpoint (no auth required)."""
    return {"status": "ok", "version": "0.1.0"}
