"""Plugin Architecture & Custom Model Registry API Router."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.models.plugin import InstalledPlugin
from sentinel.models.user import User
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import global_plugin_registry

router = APIRouter(prefix="/api/plugins", tags=["plugins"])


class RegisterPluginRequest(BaseModel):
    plugin_id: str = Field(
        ...,
        pattern=r"^[a-zA-Z0-9_\-\.]+$",
        max_length=64,
        description="Unique slug, e.g. custom-wildlife-v1",
    )
    name: str = Field(..., min_length=1, max_length=100)
    version: str = Field("1.0.0", pattern=r"^[0-9]+\.[0-9]+\.[0-9]+.*$", max_length=32)
    plugin_type: str = Field("vision_detector", pattern=r"^(vision_detector|pipeline_filter|alert_sink)$", description="vision_detector, pipeline_filter, or alert_sink")
    description: str | None = Field(None, max_length=255)
    author: str | None = Field("Community", max_length=100)
    entrypoint: str | None = Field(None, max_length=255)
    output_classes: list[str] | None = Field(None, description="Detection class labels")
    config: dict[str, Any] | None = Field(default_factory=dict)


class ExecutePluginRequest(BaseModel):
    confidence_threshold: float = Field(0.4, ge=0.01, le=1.0)


@router.get("", summary="List installed plugins")
async def list_plugins(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List all installed vision model plugins and extensions."""
    await global_plugin_registry.sync_installed_plugins_from_db(db, current_user.tenant_id)

    res = await db.execute(
        select(InstalledPlugin).where(InstalledPlugin.tenant_id == current_user.tenant_id)
    )
    plugins = res.scalars().all()

    loaded = global_plugin_registry.list_loaded_plugins()

    return {
        "installed_count": len(plugins),
        "loaded_in_memory": len(loaded),
        "plugins": [
            {
                "id": p.id,
                "plugin_id": p.plugin_id,
                "name": p.name,
                "version": p.version,
                "plugin_type": p.plugin_type,
                "description": p.description,
                "author": p.author,
                "output_classes": p.output_classes or [],
                "is_active": p.is_active,
                "installed_at": p.installed_at.isoformat(),
            }
            for p in plugins
        ],
    }


@router.post("/register", summary="Register and install custom model plugin", status_code=status.HTTP_201_CREATED)
async def register_plugin(
    payload: RegisterPluginRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Install a new vision detector or pipeline extension plugin (owner/admin only)."""
    require_owner(current_user)

    # Check if already installed
    existing = await db.execute(
        select(InstalledPlugin).where(
            InstalledPlugin.tenant_id == current_user.tenant_id,
            InstalledPlugin.plugin_id == payload.plugin_id,
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plugin '{payload.plugin_id}' is already installed",
        )

    # Instantiate and register manifest
    manifest = PluginManifest(
        plugin_id=payload.plugin_id,
        name=payload.name,
        version=payload.version,
        plugin_type=PluginType(payload.plugin_type),
        description=payload.description or "",
        author=payload.author or "",
        entrypoint=payload.entrypoint or "",
        output_classes=payload.output_classes or [],
        runtime_config=payload.config or {},
    )
    global_plugin_registry.register_manifest(manifest)

    # Persist to database
    plugin_record = InstalledPlugin(
        tenant_id=current_user.tenant_id,
        plugin_id=payload.plugin_id,
        name=payload.name,
        version=payload.version,
        plugin_type=payload.plugin_type,
        description=payload.description,
        author=payload.author,
        entrypoint=payload.entrypoint,
        output_classes=payload.output_classes,
        is_active=True,
        config_json=payload.config,
    )
    db.add(plugin_record)
    await db.commit()
    await db.refresh(plugin_record)

    return {
        "id": plugin_record.id,
        "plugin_id": plugin_record.plugin_id,
        "name": plugin_record.name,
        "status": "installed_and_active",
    }


@router.post("/{plugin_id}/activate", summary="Activate plugin")
async def activate_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Activate custom plugin in live inference pipeline."""
    require_owner(current_user)
    res = await db.execute(
        select(InstalledPlugin).where(
            InstalledPlugin.tenant_id == current_user.tenant_id,
            InstalledPlugin.plugin_id == plugin_id,
        )
    )
    plugin = res.scalar_one_or_none()
    if not plugin:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found")

    plugin.is_active = True
    await db.commit()
    return {"plugin_id": plugin_id, "is_active": True}


@router.post("/{plugin_id}/deactivate", summary="Deactivate plugin")
async def deactivate_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Deactivate custom plugin."""
    require_owner(current_user)
    res = await db.execute(
        select(InstalledPlugin).where(
            InstalledPlugin.tenant_id == current_user.tenant_id,
            InstalledPlugin.plugin_id == plugin_id,
        )
    )
    plugin = res.scalar_one_or_none()
    if not plugin:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found")

    plugin.is_active = False
    await db.commit()
    return {"plugin_id": plugin_id, "is_active": False}


@router.post("/{plugin_id}/execute", summary="Execute custom vision detector test")
async def execute_plugin(
    plugin_id: str,
    payload: ExecutePluginRequest,
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Execute plugin detection on synthetic test frame."""
    try:
        import numpy as np
        dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    except ImportError:
        dummy_frame = None
    try:
        detections = global_plugin_registry.execute_detector(
            plugin_id=plugin_id,
            frame=dummy_frame,
            confidence_threshold=payload.confidence_threshold,
        )
        return {
            "plugin_id": plugin_id,
            "detection_count": len(detections),
            "detections": detections,
        }
    except KeyError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.delete("/{plugin_id}", summary="Uninstall plugin")
async def uninstall_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Uninstall a custom plugin."""
    require_owner(current_user)
    res = await db.execute(
        select(InstalledPlugin).where(
            InstalledPlugin.tenant_id == current_user.tenant_id,
            InstalledPlugin.plugin_id == plugin_id,
        )
    )
    plugin = res.scalar_one_or_none()
    if not plugin:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found")

    await db.delete(plugin)
    await db.commit()
    return {"plugin_id": plugin_id, "status": "uninstalled"}
