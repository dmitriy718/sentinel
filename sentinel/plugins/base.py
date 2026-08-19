"""Plugin Architecture base classes and interfaces."""

from __future__ import annotations

import abc
import enum
import logging
from dataclasses import dataclass, field
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None

logger = logging.getLogger("sentinel.plugins")


class PluginType(str, enum.Enum):
    VISION_DETECTOR = "vision_detector"
    PIPELINE_FILTER = "pipeline_filter"
    ALERT_SINK = "alert_sink"


@dataclass
class PluginManifest:
    """Descriptor manifest for custom Sentinel plugins and models."""

    plugin_id: str
    name: str
    version: str
    plugin_type: PluginType
    description: str = ""
    author: str = "Community"
    entrypoint: str = ""
    input_tensor_shape: list[int] | None = None
    output_classes: list[str] = field(default_factory=list)
    is_wasm: bool = False
    runtime_config: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "version": self.version,
            "plugin_type": self.plugin_type.value,
            "description": self.description,
            "author": self.author,
            "entrypoint": self.entrypoint,
            "input_tensor_shape": self.input_tensor_shape,
            "output_classes": self.output_classes,
            "is_wasm": self.is_wasm,
            "runtime_config": self.runtime_config,
        }


class BasePlugin(abc.ABC):
    """Abstract base class for all Sentinel plugins."""

    def __init__(self, manifest: PluginManifest) -> None:
        self.manifest = manifest
        self.is_initialized = False

    def initialize(self, config: dict[str, Any] | None = None) -> None:
        """Initialize plugin resources."""
        self.is_initialized = True

    def shutdown(self) -> None:
        """Release plugin resources."""
        self.is_initialized = False


class VisionDetectorPlugin(BasePlugin):
    """Custom Vision Detector Plugin (e.g. PPE Compliance, Wildlife, Thermal)."""

    def __init__(self, manifest: PluginManifest) -> None:
        super().__init__(manifest)

    @abc.abstractmethod
    def detect(
        self,
        frame: Any,
        confidence_threshold: float = 0.4,
    ) -> list[dict[str, Any]]:
        """
        Run custom vision inference.
        Returns: list of detections with [x1, y1, x2, y2], class_name, confidence.
        """
        pass


class PipelineFilterPlugin(BasePlugin):
    """Pre/Post-processing frame filter plugin (e.g. CLAHE enhancement, thermal false color)."""

    @abc.abstractmethod
    def filter_frame(
        self,
        frame: Any,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """Transform frame and return (transformed_frame, updated_metadata)."""
        pass


class AlertSinkPlugin(BasePlugin):
    """Custom external alert notification sink (e.g. MQTT relay, dry-contact GPIO trigger)."""

    @abc.abstractmethod
    async def send_alert(self, alert_payload: dict[str, Any]) -> bool:
        """Transmit alert payload to third-party sink."""
        pass


class ExamplePPEDetector(VisionDetectorPlugin):
    """Reference implementation of a PPE (Personal Protective Equipment) detector."""

    def detect(
        self,
        frame: Any,
        confidence_threshold: float = 0.4,
    ) -> list[dict[str, Any]]:
        # Deterministic reference detection for tests and demonstration
        h, w = frame.shape[:2] if (frame is not None and hasattr(frame, "shape")) else (720, 1280)
        return [
            {
                "bbox": [int(w * 0.2), int(h * 0.1), int(w * 0.4), int(h * 0.8)],
                "class_name": "hard_hat",
                "confidence": 0.94,
            },
            {
                "bbox": [int(w * 0.2), int(h * 0.3), int(w * 0.4), int(h * 0.7)],
                "class_name": "safety_vest",
                "confidence": 0.89,
            },
        ]
