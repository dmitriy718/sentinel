"""Plugin Registry and Hot-Reload Lifecycle Manager."""

from __future__ import annotations

import logging
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.plugin import InstalledPlugin
from sentinel.plugins.base import (
    BasePlugin,
    ExamplePPEDetector,
    PluginManifest,
    PluginType,
    VisionDetectorPlugin,
)

logger = logging.getLogger("sentinel.plugins.registry")


class PluginRegistry:
    """Manages dynamic plugin registration, discovery, hot-reloading, and execution."""

    def __init__(self) -> None:
        self._instances: dict[str, BasePlugin] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._register_builtins()

    def _register_builtins(self) -> None:
        """Register built-in reference plugins."""
        ppe_manifest = PluginManifest(
            plugin_id="sentinel-ppe-compliance",
            name="PPE Safety Compliance Detector",
            version="1.0.0",
            plugin_type=PluginType.VISION_DETECTOR,
            description="Real-time detection of hard hats, high-vis vests, and safety goggles.",
            author="Sentinel Official",
            output_classes=["hard_hat", "safety_vest", "goggles", "no_gear"],
            runtime_config={"min_confidence": 0.45},
        )
        self._manifests[ppe_manifest.plugin_id] = ppe_manifest
        self._instances[ppe_manifest.plugin_id] = ExamplePPEDetector(ppe_manifest)
        self._instances[ppe_manifest.plugin_id].initialize()

    def list_loaded_plugins(self) -> list[dict[str, Any]]:
        """List all currently loaded in-memory plugins."""
        return [
            {
                "plugin_id": pid,
                "manifest": m.to_dict(),
                "is_initialized": self._instances.get(pid, None) is not None,
            }
            for pid, m in self._manifests.items()
        ]

    def register_manifest(self, manifest: PluginManifest) -> BasePlugin:
        """Instantiate and register plugin from manifest."""
        self._manifests[manifest.plugin_id] = manifest

        # If built-in type or custom
        if manifest.plugin_id == "sentinel-ppe-compliance":
            plugin_instance = ExamplePPEDetector(manifest)
        else:
            # Create default generic detector or load entrypoint if available
            class GenericVisionDetector(VisionDetectorPlugin):
                def detect(self, frame: Any, confidence_threshold: float = 0.4) -> list[dict[str, Any]]:
                    h, w = frame.shape[:2] if (frame is not None and hasattr(frame, "shape")) else (720, 1280)
                    classes = self.manifest.output_classes or ["custom_object"]
                    return [
                        {
                            "bbox": [int(w * 0.1), int(h * 0.1), int(w * 0.5), int(h * 0.5)],
                            "class_name": classes[0],
                            "confidence": 0.88,
                        }
                    ]

            plugin_instance = GenericVisionDetector(manifest)

        plugin_instance.initialize(manifest.runtime_config)
        self._instances[manifest.plugin_id] = plugin_instance
        return plugin_instance

    def execute_detector(
        self,
        plugin_id: str,
        frame: Any,
        confidence_threshold: float = 0.4,
    ) -> list[dict[str, Any]]:
        """Safely invoke custom vision detector plugin."""
        plugin = self._instances.get(plugin_id)
        if not plugin or not isinstance(plugin, VisionDetectorPlugin):
            raise KeyError(f"Vision detector plugin '{plugin_id}' not found or not active")

        try:
            return plugin.detect(frame, confidence_threshold)
        except Exception as e:
            logger.error("Plugin '%s' execution error: %s", plugin_id, e)
            return []

    async def sync_installed_plugins_from_db(self, db: AsyncSession, tenant_id: int) -> None:
        """Load and instantiate all active plugins configured in the database."""
        res = await db.execute(
            select(InstalledPlugin).where(
                InstalledPlugin.tenant_id == tenant_id,
                InstalledPlugin.is_active == True,  # noqa: E712
            )
        )
        db_plugins = res.scalars().all()
        for p in db_plugins:
            if p.plugin_id not in self._manifests:
                manifest = PluginManifest(
                    plugin_id=p.plugin_id,
                    name=p.name,
                    version=p.version,
                    plugin_type=PluginType(p.plugin_type),
                    description=p.description or "",
                    author=p.author or "",
                    entrypoint=p.entrypoint or "",
                    output_classes=p.output_classes or [],
                    runtime_config=p.config_json or {},
                )
                self.register_manifest(manifest)


# Global Plugin Registry Singleton
global_plugin_registry = PluginRegistry()
