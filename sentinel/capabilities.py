"""Truthful product capability manifest for the installed model/runtime."""

from __future__ import annotations

import json
import platform
from dataclasses import asdict, dataclass
from pathlib import Path

from sentinel.config import SentinelConfig

STANDARD_DETECTION_CAPABILITIES = frozenset(
    {
        "object_detection",
        "people_counting",
        "foot_traffic",
        "restricted_area",
        "property_boundary",
        "heatmap",
    }
)
PROFILE_CAPABILITY = {
    "general": "object_detection",
    "foot_traffic": "foot_traffic",
    "restricted_area": "restricted_area",
    "property_boundary": "property_boundary",
    "merchandise_watch": "loiter_detection",
    "parking": "parking_occupancy",
    "anti_theft": "checkout_correlation",
    "weapons_scan": "weapon_detection",
    "queue_monitor": "queue_analysis",
    "smoke_fire": "smoke_fire_detection",
    "license_plate": "alpr",
    "face_recognition": "face_recognition",
}


@dataclass(frozen=True)
class Capability:
    key: str
    available: bool
    ready: bool
    label: str
    reason: str | None = None


def model_capabilities(config: SentinelConfig) -> set[str]:
    """Read an optional model manifest or use the honest COCO baseline."""
    model_name = config.inference.model_name
    manifest = Path(config.storage.models_dir) / f"{model_name}.capabilities.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            values = data.get("capabilities", [])
            if isinstance(values, list) and all(isinstance(v, str) for v in values):
                return set(values)
        except (OSError, json.JSONDecodeError):
            return set()
    if model_name.startswith(("yolov8", "yolo11", "yolo12")):
        return set(STANDARD_DETECTION_CAPABILITIES)
    return set()


def model_is_provisioned(config: SentinelConfig) -> bool:
    model = config.inference.model_name
    models_dir = Path(config.storage.models_dir)
    for artifact in (
        models_dir / f"{model}_{config.inference.precision}.engine",
        models_dir / f"{model}.pt",
    ):
        if artifact.is_file() and artifact.with_suffix(
            f"{artifact.suffix}.sha256"
        ).is_file():
            return True
    return False


def profile_is_supported(config: SentinelConfig, template: str) -> bool:
    required = PROFILE_CAPABILITY.get(template)
    return required is not None and required in model_capabilities(config)


def capability_manifest(config: SentinelConfig) -> dict:
    model_ready = model_is_provisioned(config)
    model_caps = model_capabilities(config)
    definitions = [
        ("live_view", True, True, "Live camera view", None),
        ("alerts", True, model_ready, "Object and zone alerts", None),
        ("smart_search", True, True, "Structured event search", None),
        ("analytics", True, model_ready, "People and alert analytics", None),
        ("heatmap", "heatmap" in model_caps, model_ready, "Activity heat map", None),
        ("digest", True, True, "On-demand digest", None),
        ("schedules", True, True, "Profile schedules", None),
        (
            "parking",
            "parking_occupancy" in model_caps,
            False,
            "Parking occupancy",
            "Requires a compatible parking model and pipeline module",
        ),
        (
            "alpr",
            "alpr" in model_caps,
            False,
            "License plate recognition",
            "Requires an approved ALPR model and pipeline module",
        ),
        (
            "face_recognition",
            False,
            False,
            "Face recognition",
            "Enrollment is optional; live matching is not enabled in this release",
        ),
        (
            "nl_search",
            False,
            False,
            "Natural-language video search",
            "Requires the optional embedding worker and model",
        ),
    ]
    capabilities = [
        Capability(key, available, available and ready, label, reason)
        for key, available, ready, label, reason in definitions
    ]
    return {
        "architecture": platform.machine().lower(),
        "model": config.inference.model_name,
        "precision": config.inference.precision,
        "model_ready": model_ready,
        "capabilities": [asdict(capability) for capability in capabilities],
        "profile_templates": sorted(
            template
            for template in PROFILE_CAPABILITY
            if template != "general" and profile_is_supported(config, template)
        ),
    }
