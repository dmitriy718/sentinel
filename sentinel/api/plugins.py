"""Plugin Architecture & Declarative Signed ONNX Registry API Router."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
)
from sentinel.middleware.rate_limit import enforce_rate_limit
from sentinel.models.plugin import InstalledPlugin
from sentinel.models.user import User
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import (
    BUILTIN_PLUGIN_IDS,
    PluginCapabilityError,
    PluginNotExecutableError,
    PluginSandboxError,
    PluginSandboxExecutionError,
    PluginSignatureError,
    PluginTimeoutError,
    global_plugin_registry,
)
from sentinel.plugins.sandbox import (
    DEFAULT_SANDBOX_MAX_MEMORY_MB,
    DEFAULT_SANDBOX_TIMEOUT_MS,
    MAX_SANDBOX_MAX_MEMORY_MB,
    MAX_SANDBOX_TIMEOUT_MS,
    MIN_SANDBOX_MAX_MEMORY_MB,
    MIN_SANDBOX_TIMEOUT_MS,
)
from sentinel.utils.audit import log_audit
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select

router = APIRouter(prefix="/api/plugins", tags=["plugins"])

_PLUGIN_EXECUTE_SEMAPHORE = asyncio.Semaphore(4)
_PLUGIN_EXECUTE_WAIT_TIMEOUT_S = 2.0

_BUNDLE_KEYS = (
    "signed_onnx_bundle",
    "onnx_model_path",
    "onnx_sha256",
    "manifest_signature_b64",
    "signing_public_key_pem",
)


class SignedONNXBundlePayload(BaseModel):
    onnx_model_path: str = Field(..., min_length=1, max_length=512)
    onnx_sha256: str = Field(..., min_length=64, max_length=64)
    manifest_signature_b64: str = Field(..., min_length=16, max_length=512)
    signing_public_key_pem: str = Field(..., min_length=32, max_length=4096)
    capabilities: list[str] | None = Field(default=None, max_length=16)
    max_memory_mb: int = Field(
        default=DEFAULT_SANDBOX_MAX_MEMORY_MB,
        ge=MIN_SANDBOX_MAX_MEMORY_MB,
        le=MAX_SANDBOX_MAX_MEMORY_MB,
    )
    timeout_ms: int = Field(
        default=DEFAULT_SANDBOX_TIMEOUT_MS,
        ge=MIN_SANDBOX_TIMEOUT_MS,
        le=MAX_SANDBOX_TIMEOUT_MS,
    )


class RegisterPluginRequest(BaseModel):
    plugin_id: str = Field(
        ...,
        pattern=r"^[a-zA-Z0-9_\-\.]+$",
        max_length=64,
        description="Unique slug, e.g. custom-wildlife-v1",
    )
    name: str = Field(..., min_length=1, max_length=100)
    version: str = Field("1.0.0", pattern=r"^[0-9]+\.[0-9]+\.[0-9]+.*$", max_length=32)
    plugin_type: str = Field(
        "vision_detector",
        pattern=r"^(vision_detector|pipeline_filter|alert_sink)$",
        description="vision_detector, pipeline_filter, or alert_sink",
    )
    description: str | None = Field(None, max_length=255)
    author: str | None = Field("Community", max_length=100)
    entrypoint: str | None = Field(None, max_length=255)
    output_classes: list[str] | None = Field(
        None, max_length=128, description="Detection class labels"
    )
    capabilities: list[str] | None = Field(
        default=None,
        max_length=16,
        description="Explicit capability grants (allowlist: vision_detect, read_frame_readonly)",
    )
    signed_onnx_bundle: SignedONNXBundlePayload | None = Field(
        default=None,
        description="Optional Ed25519-signed ONNX bundle executed in an isolated subprocess sandbox",
    )
    onnx_model_path: str | None = Field(default=None, max_length=512)
    onnx_sha256: str | None = Field(default=None, max_length=64)
    manifest_signature_b64: str | None = Field(default=None, max_length=512)
    signing_public_key_pem: str | None = Field(default=None, max_length=4096)
    max_memory_mb: int | None = Field(default=None)
    timeout_ms: int | None = Field(default=None)
    config: dict[str, Any] | None = Field(default_factory=dict)


class ExecutePluginRequest(BaseModel):
    confidence_threshold: float = Field(0.4, ge=0.01, le=1.0)
    frame_shape: tuple[int, int, int] = Field(
        default=(720, 1280, 3),
        description="Bounded synthetic test frame dimensions (height, width, channels)",
    )

    @field_validator("frame_shape")
    @classmethod
    def validate_frame_shape(cls, value: tuple[int, int, int]) -> tuple[int, int, int]:
        h, w, c = value
        if not (16 <= h <= 2160 and 16 <= w <= 3840 and c in {1, 3}):
            raise ValueError("frame_shape must be (16..2160, 16..3840, 1 or 3)")
        return value


async def _get_tenant_plugin(
    db: AsyncSession,
    plugin_id: str,
    tenant_id: int,
) -> InstalledPlugin | None:
    """Resolve an ``InstalledPlugin`` by slug with strict ``get_tenant_entity`` enforcement."""
    stmt = tenant_select(
        InstalledPlugin,
        tenant_id,
        InstalledPlugin.plugin_id == plugin_id,
    )
    row = (await db.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    return await get_tenant_entity(db, InstalledPlugin, row.id, tenant_id)


def _has_signed_bundle_config(cfg: dict[str, Any] | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    return any(cfg.get(k) is not None for k in _BUNDLE_KEYS)


def _merge_runtime_config(payload: RegisterPluginRequest) -> dict[str, Any]:
    cfg: dict[str, Any] = dict(payload.config or {})
    if payload.capabilities is not None:
        cfg["capabilities"] = list(payload.capabilities)
    if payload.signed_onnx_bundle is not None:
        bundle_dict = payload.signed_onnx_bundle.model_dump(exclude_none=True)
        if "capabilities" not in bundle_dict and payload.capabilities is not None:
            bundle_dict["capabilities"] = list(payload.capabilities)
        cfg["signed_onnx_bundle"] = bundle_dict
    else:
        for field_name in (
            "onnx_model_path",
            "onnx_sha256",
            "manifest_signature_b64",
            "signing_public_key_pem",
            "max_memory_mb",
            "timeout_ms",
        ):
            val = getattr(payload, field_name)
            if val is not None:
                cfg[field_name] = val
    return cfg


def _serialize_plugin_record(
    p: InstalledPlugin,
    *,
    tenant_id: int,
    include_sandbox: bool = False,
) -> dict[str, Any]:
    state = global_plugin_registry.get_plugin_state(p.plugin_id, tenant_id=tenant_id)
    cfg = p.config_json if isinstance(p.config_json, dict) else {}
    if state is not None:
        execution_mode = state.execution_mode
        is_active = bool(state.is_active and p.is_active) if p.plugin_id not in BUILTIN_PLUGIN_IDS else state.is_active
        capabilities = list(state.capabilities)
        reserved_vram_mb = state.reserved_vram_mb if is_active else 0
    else:
        if p.plugin_id in BUILTIN_PLUGIN_IDS:
            execution_mode = "builtin"
        elif _has_signed_bundle_config(cfg):
            execution_mode = "signed_onnx_sandbox"
        else:
            execution_mode = "metadata_only"
        is_active = bool(p.is_active) if execution_mode != "metadata_only" else False
        raw_caps = cfg.get("capabilities")
        capabilities = list(raw_caps) if isinstance(raw_caps, list) else []
        reserved_vram_mb = 0

    item: dict[str, Any] = {
        "id": p.id,
        "plugin_id": p.plugin_id,
        "name": p.name,
        "version": p.version,
        "plugin_type": p.plugin_type,
        "description": p.description,
        "author": p.author,
        "output_classes": p.output_classes or [],
        "execution_mode": execution_mode,
        "is_active": is_active,
        "capabilities": capabilities,
        "reserved_vram_mb": reserved_vram_mb,
        "installed_at": p.installed_at.isoformat(),
    }
    if include_sandbox:
        item["sandbox"] = state.to_dict() if state is not None else None
    return item


@router.get("", summary="List installed plugins")
async def list_plugins(
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """List all installed plugins with truthful execution mode, capabilities, and VRAM state."""
    await global_plugin_registry.sync_installed_plugins_from_db(db, current_user.tenant_id)

    res = await db.execute(tenant_select(InstalledPlugin, current_user.tenant_id))
    plugins = res.scalars().all()
    loaded = global_plugin_registry.list_loaded_plugins(tenant_id=current_user.tenant_id)

    return {
        "installed_count": len(plugins),
        "loaded_in_memory": len(loaded),
        "plugins": [
            _serialize_plugin_record(p, tenant_id=current_user.tenant_id)
            for p in plugins
        ],
    }


@router.get("/{plugin_id}", summary="Get installed plugin details")
async def get_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Return truthful execution mode, capability grants, and VRAM reservation for a plugin."""
    if plugin_id in BUILTIN_PLUGIN_IDS:
        state = global_plugin_registry.get_plugin_state(
            plugin_id, tenant_id=current_user.tenant_id
        )
        loaded = next(
            (
                item
                for item in global_plugin_registry.list_loaded_plugins(
                    tenant_id=current_user.tenant_id
                )
                if item["plugin_id"] == plugin_id
            ),
            None,
        )
        if state is None or loaded is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
            )
        manifest = loaded["manifest"]
        return {
            "plugin_id": plugin_id,
            "name": manifest["name"],
            "version": manifest["version"],
            "plugin_type": manifest["plugin_type"],
            "description": manifest["description"],
            "author": manifest["author"],
            "output_classes": manifest["output_classes"],
            "execution_mode": state.execution_mode,
            "is_active": state.is_active,
            "capabilities": list(state.capabilities),
            "reserved_vram_mb": state.reserved_vram_mb,
            "sandbox": state.to_dict(),
        }

    await global_plugin_registry.sync_installed_plugins_from_db(db, current_user.tenant_id)
    plugin = await _get_tenant_plugin(db, plugin_id, current_user.tenant_id)
    if plugin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
        )
    return _serialize_plugin_record(
        plugin, tenant_id=current_user.tenant_id, include_sandbox=True
    )


@router.post(
    "/register",
    summary="Register custom model plugin",
    status_code=status.HTTP_201_CREATED,
)
async def register_plugin(
    payload: RegisterPluginRequest,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Register a declarative plugin (owner/admin only).

    - Verified Ed25519-signed ONNX bundles activate in an isolated subprocess sandbox
      (``execution_mode="signed_onnx_sandbox"``, ``is_active=True``).
    - Vetted built-in plugins expose ``execution_mode="builtin"``, ``is_active=True``.
    - Custom registrations without a verified signed ONNX bundle are recorded truthfully
      as ``execution_mode="metadata_only"``, ``is_active=False``, reserving ``0 MB`` VRAM.
    """
    require_owner_or_admin(current_user)

    existing_tenant = await _get_tenant_plugin(db, payload.plugin_id, current_user.tenant_id)
    if existing_tenant is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plugin '{payload.plugin_id}' is already installed",
        )

    runtime_config = _merge_runtime_config(payload)
    manifest = PluginManifest(
        plugin_id=payload.plugin_id,
        name=payload.name,
        version=payload.version,
        plugin_type=PluginType(payload.plugin_type),
        description=payload.description or "",
        author=payload.author or "",
        entrypoint=payload.entrypoint or "",
        output_classes=payload.output_classes or [],
        runtime_config=runtime_config,
    )
    try:
        global_plugin_registry.register_manifest(
            manifest, tenant_id=current_user.tenant_id
        )
    except (PluginCapabilityError, PluginSignatureError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except PluginSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    state = global_plugin_registry.get_plugin_state(
        payload.plugin_id, tenant_id=current_user.tenant_id
    )
    execution_mode = state.execution_mode if state is not None else "metadata_only"
    is_active = state.is_active if state is not None else False
    capabilities = list(state.capabilities) if state is not None else []
    reserved_vram_mb = state.reserved_vram_mb if state is not None else 0

    persisted_config = dict(runtime_config)
    persisted_config["execution_mode"] = execution_mode
    persisted_config["capabilities"] = capabilities

    if execution_mode == "signed_onnx_sandbox":
        status_label = "signed_onnx_sandbox_active"
    elif execution_mode == "builtin":
        status_label = "builtin_active"
    else:
        status_label = "registered_metadata_only"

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
        is_active=is_active,
        config_json=persisted_config,
    )
    try:
        db.add(plugin_record)
        await db.flush()
        await log_audit(
            db,
            current_user.tenant_id,
            current_user.id,
            action="plugin.register",
            resource_type="plugin",
            resource_id=payload.plugin_id,
            details={
                "version": payload.version,
                "plugin_type": payload.plugin_type,
                "execution_mode": execution_mode,
                "is_active": is_active,
                "capabilities": capabilities,
                "reserved_vram_mb": reserved_vram_mb,
            },
        )
        await db.commit()
        await db.refresh(plugin_record)
    except IntegrityError as exc:
        await db.rollback()
        if payload.plugin_id not in BUILTIN_PLUGIN_IDS:
            global_plugin_registry.unregister_plugin(
                payload.plugin_id, tenant_id=current_user.tenant_id
            )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Plugin '{payload.plugin_id}' is already installed",
        ) from exc
    except Exception:
        if payload.plugin_id not in BUILTIN_PLUGIN_IDS:
            global_plugin_registry.unregister_plugin(
                payload.plugin_id, tenant_id=current_user.tenant_id
            )
        raise

    return {
        "id": plugin_record.id,
        "plugin_id": plugin_record.plugin_id,
        "name": plugin_record.name,
        "execution_mode": execution_mode,
        "is_active": is_active,
        "capabilities": capabilities,
        "reserved_vram_mb": reserved_vram_mb,
        "status": status_label,
    }


@router.post("/{plugin_id}/activate", summary="Activate signed ONNX plugin")
async def activate_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Activate a verified signed ONNX plugin in the isolated sandbox."""
    require_owner_or_admin(current_user)
    plugin = await _get_tenant_plugin(db, plugin_id, current_user.tenant_id)
    if plugin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
        )

    cfg = plugin.config_json if isinstance(plugin.config_json, dict) else {}
    if plugin_id not in BUILTIN_PLUGIN_IDS and not _has_signed_bundle_config(cfg):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="plugin_not_executable_metadata_only",
        )

    manifest = PluginManifest(
        plugin_id=plugin.plugin_id,
        name=plugin.name,
        version=plugin.version,
        plugin_type=PluginType(plugin.plugin_type),
        description=plugin.description or "",
        author=plugin.author or "",
        entrypoint=plugin.entrypoint or "",
        output_classes=plugin.output_classes or [],
        runtime_config=cfg,
    )
    try:
        global_plugin_registry.register_manifest(
            manifest, tenant_id=current_user.tenant_id
        )
    except (PluginCapabilityError, PluginSignatureError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    except PluginSandboxError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    plugin.is_active = True
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="plugin.activate",
        resource_type="plugin",
        resource_id=plugin_id,
    )
    await db.commit()
    state = global_plugin_registry.get_plugin_state(
        plugin_id, tenant_id=current_user.tenant_id
    )
    return {
        "plugin_id": plugin_id,
        "execution_mode": state.execution_mode if state is not None else "signed_onnx_sandbox",
        "is_active": True,
        "reserved_vram_mb": state.reserved_vram_mb if state is not None else 0,
    }


@router.post("/{plugin_id}/deactivate", summary="Deactivate plugin")
async def deactivate_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Deactivate custom plugin and release any VRAM reservation."""
    require_owner_or_admin(current_user)
    plugin = await _get_tenant_plugin(db, plugin_id, current_user.tenant_id)
    if plugin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
        )

    cfg = plugin.config_json if isinstance(plugin.config_json, dict) else {}
    execution_mode = (
        "builtin"
        if plugin_id in BUILTIN_PLUGIN_IDS
        else ("signed_onnx_sandbox" if _has_signed_bundle_config(cfg) else "metadata_only")
    )

    plugin.is_active = False
    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="plugin.deactivate",
        resource_type="plugin",
        resource_id=plugin_id,
    )
    await db.commit()
    if plugin_id not in BUILTIN_PLUGIN_IDS and execution_mode == "signed_onnx_sandbox":
        global_plugin_registry.unregister_plugin(
            plugin_id, tenant_id=current_user.tenant_id
        )
    return {
        "plugin_id": plugin_id,
        "execution_mode": execution_mode,
        "is_active": False,
        "reserved_vram_mb": 0,
    }


@router.post("/{plugin_id}/execute", summary="Execute vision detector plugin")
async def execute_plugin(
    plugin_id: str,
    payload: ExecutePluginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Execute a built-in or signed ONNX sandboxed plugin on a bounded test frame (owner/admin only).

    Metadata-only plugins return HTTP ``501 Not Implemented`` with
    ``detail="plugin_not_executable_metadata_only"`` instead of synthetic bounding boxes.
    """
    require_owner_or_admin(current_user)
    await enforce_rate_limit(
        request,
        identity=f"tenant:{current_user.tenant_id}:user:{current_user.id}",
        group_override="plugins:execute",
        limit_override=(20, 60),
    )

    if plugin_id not in BUILTIN_PLUGIN_IDS:
        plugin = await _get_tenant_plugin(db, plugin_id, current_user.tenant_id)
        if plugin is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
            )
        cfg = plugin.config_json if isinstance(plugin.config_json, dict) else {}
        if not _has_signed_bundle_config(cfg):
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail="plugin_not_executable_metadata_only",
            )
        if not plugin.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Plugin is deactivated",
            )
        if (
            global_plugin_registry.get_plugin_state(
                plugin_id, tenant_id=current_user.tenant_id
            )
            is None
        ):
            await global_plugin_registry.sync_installed_plugins_from_db(
                db, current_user.tenant_id
            )

    def _run_sync() -> list[dict[str, Any]]:
        try:
            import numpy as np

            dummy_frame = np.zeros(payload.frame_shape, dtype=np.uint8)
        except ImportError:
            dummy_frame = None
        return global_plugin_registry.execute_detector(
            plugin_id=plugin_id,
            frame=dummy_frame,
            confidence_threshold=payload.confidence_threshold,
            tenant_id=current_user.tenant_id,
        )

    try:
        await asyncio.wait_for(
            _PLUGIN_EXECUTE_SEMAPHORE.acquire(),
            timeout=_PLUGIN_EXECUTE_WAIT_TIMEOUT_S,
        )
    except asyncio.TimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Plugin execution capacity saturated; retry shortly",
        ) from exc

    try:
        detections = await asyncio.to_thread(_run_sync)
    except PluginNotExecutableError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="plugin_not_executable_metadata_only",
        ) from exc
    except PluginTimeoutError as exc:
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail=str(exc),
        ) from exc
    except (PluginSignatureError, PluginCapabilityError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except PluginSandboxExecutionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(exc),
        ) from exc
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)
        ) from exc
    finally:
        _PLUGIN_EXECUTE_SEMAPHORE.release()

    state = global_plugin_registry.get_plugin_state(
        plugin_id, tenant_id=current_user.tenant_id
    )
    response: dict[str, Any] = {
        "plugin_id": plugin_id,
        "execution_mode": state.execution_mode if state is not None else "builtin",
        "detection_count": len(detections),
        "detections": detections,
    }
    telemetry = global_plugin_registry.get_last_execution_telemetry(
        plugin_id, tenant_id=current_user.tenant_id
    )
    if telemetry is not None:
        response["sandbox_telemetry"] = telemetry
    return response


@router.delete("/{plugin_id}", summary="Uninstall plugin")
async def uninstall_plugin(
    plugin_id: str,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Uninstall a custom plugin and release its GPU sandbox reservation."""
    require_owner_or_admin(current_user)
    plugin = await _get_tenant_plugin(db, plugin_id, current_user.tenant_id)
    if plugin is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Plugin not found"
        )

    await log_audit(
        db,
        current_user.tenant_id,
        current_user.id,
        action="plugin.uninstall",
        resource_type="plugin",
        resource_id=plugin_id,
    )
    await db.delete(plugin)
    await db.commit()

    if plugin_id not in BUILTIN_PLUGIN_IDS:
        global_plugin_registry.unregister_plugin(
            plugin_id, tenant_id=current_user.tenant_id
        )

    return {"plugin_id": plugin_id, "status": "uninstalled"}
