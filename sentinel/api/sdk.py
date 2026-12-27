"""Auto-Generated Client SDK API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from sentinel.api.deps import get_current_user
from sentinel.models.user import User
from sentinel.sdk.generator import SDKGenerator
from sentinel.version import API_VERSION, __version__

router = APIRouter(prefix="/api/sdk", tags=["sdk"])


def _generator_for_request(request: Request) -> SDKGenerator:
    """Create or reuse an OpenAPI-backed SDKGenerator bound to the live FastAPI schema."""
    schema = request.app.openapi()
    cache = getattr(request.app.state, "_sdk_generator_cache", None)
    schema_id = id(schema)
    if cache is not None and cache[0] == schema_id:
        return cache[1]
    generator = SDKGenerator(openapi_schema=schema)
    request.app.state._sdk_generator_cache = (schema_id, generator)
    return generator


@router.get("/stats", summary="Get SDK generation telemetry and supported languages")
async def get_sdk_stats(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve supported SDK languages, OpenAPI schema digest, and features."""
    generator = _generator_for_request(request)
    meta = generator.get_metadata()
    return {
        "supported_languages": ["python", "typescript", "go"],
        "generator_version": __version__,
        "sdk_version": __version__,
        "api_version": API_VERSION,
        "openapi_version": meta["openapi_version"],
        "openapi_sha256": meta["openapi_sha256"],
        "total_paths": meta["total_paths"],
        "total_schemas": meta["total_schemas"],
        "features": [
            "OpenAPI-driven typed models and endpoint manifest",
            "Typed asynchronous HTTP client with automatic 401 refresh",
            "Bearer token and HttpOnly cookie + CSRF Origin authentication",
            "Typed SentinelAPIError parsing with X-Request-ID",
            "Live stream ticket and WebSocket URL contract helpers",
            "X-API-Version compatibility verification",
        ],
    }


@router.get("/bundle/{language}", summary="Download client SDK zip bundle")
async def download_sdk_bundle(
    language: str,
    request: Request,
    current_user: User = Depends(get_current_user),
) -> Response:
    """Download zipped SDK package for Python, TypeScript, or Go."""
    lang = language.lower()
    generator = _generator_for_request(request)
    meta = generator.get_metadata()
    try:
        zip_bytes = generator.build_zip_bundle(lang)
        filename = f"sentinel-{lang}-sdk.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": f"attachment; filename={filename}",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "X-OpenAPI-SHA256": meta["openapi_sha256"],
                "X-SDK-Version": __version__,
            },
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.get("/manifest/{language}", summary="Preview generated SDK files")
async def preview_sdk_manifest(
    language: str,
    request: Request,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Preview file structure, version, and OpenAPI schema digest of generated SDK."""
    lang = language.lower()
    generator = _generator_for_request(request)
    meta = generator.get_metadata()
    if lang == "python":
        files = generator.generate_python_sdk()
    elif lang in ("typescript", "ts"):
        files = generator.generate_typescript_sdk()
    elif lang == "go":
        files = generator.generate_go_sdk()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported SDK language '{language}'",
        )

    return {
        "language": lang,
        "sdk_version": __version__,
        "api_version": API_VERSION,
        "openapi_sha256": meta["openapi_sha256"],
        "total_paths": meta["total_paths"],
        "total_schemas": meta["total_schemas"],
        "total_files": len(files),
        "files": sorted(files.keys()),
    }
