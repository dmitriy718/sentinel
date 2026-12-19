"""Auto-Generated Client SDK API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status

from sentinel.api.deps import get_current_user
from sentinel.models.user import User
from sentinel.sdk.generator import global_sdk_generator
from sentinel.version import __version__

router = APIRouter(prefix="/api/sdk", tags=["sdk"])


@router.get("/stats", summary="Get SDK generation telemetry and supported languages")
async def get_sdk_stats(
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Retrieve supported SDK languages and features."""
    return {
        "supported_languages": ["python", "typescript", "go"],
        "generator_version": __version__,
        "sdk_version": __version__,
        "features": [
            "Typed asynchronous HTTP client",
            "Automatic JWT Bearer token injection",
            "Full endpoint data model deserialization",
            "Error status handling and reconnection",
        ],
    }


@router.get("/bundle/{language}", summary="Download client SDK zip bundle")
async def download_sdk_bundle(
    language: str,
    current_user: User = Depends(get_current_user),
) -> Response:
    """Download zipped SDK package for Python, TypeScript, or Go."""
    lang = language.lower()
    try:
        zip_bytes = global_sdk_generator.build_zip_bundle(lang)
        filename = f"sentinel-{lang}-sdk.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )


@router.get("/manifest/{language}", summary="Preview generated SDK files")
async def preview_sdk_manifest(
    language: str,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Preview file structure and contents of generated SDK."""
    lang = language.lower()
    if lang == "python":
        files = global_sdk_generator.generate_python_sdk()
    elif lang in ("typescript", "ts"):
        files = global_sdk_generator.generate_typescript_sdk()
    elif lang == "go":
        files = global_sdk_generator.generate_go_sdk()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported SDK language '{language}'",
        )

    return {
        "language": lang,
        "total_files": len(files),
        "files": list(files.keys()),
    }
