"""Truthful product capability manifest for the installed model/runtime."""

from __future__ import annotations

import json
import os
import platform
from dataclasses import asdict, dataclass
from pathlib import Path

from sentinel.config import SentinelConfig
from sentinel.inference.recommendation import HardwareSnapshot, probe_hardware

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
PROFILE_REQUIREMENTS: dict[str, tuple[str, int, str]] = {
    "loiter_detection": (
        "Loiter analytics module",
        2_048,
        "Install and commission the loiter analytics module",
    ),
    "parking_occupancy": (
        "Parking analytics module",
        2_048,
        "Install and commission the parking analytics module",
    ),
    "checkout_correlation": (
        "Checkout correlation module",
        4_096,
        "Install and commission checkout/exit correlation",
    ),
    "weapon_detection": (
        "Approved weapon-detection model",
        6_144,
        "Provision an approved specialist weapon model",
    ),
    "queue_analysis": (
        "Queue analytics module",
        2_048,
        "Install and commission the queue analytics module",
    ),
    "smoke_fire_detection": (
        "Approved smoke and fire model",
        6_144,
        "Provision an approved specialist smoke/fire model",
    ),
    "alpr": (
        "ALPR model and worker",
        4_096,
        "Install and commission the ALPR model and worker",
    ),
    "face_recognition": (
        "Face models and site onboarding",
        4_096,
        "Provision face models and complete face-recognition onboarding",
    ),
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


def model_is_provisioned(
    config: SentinelConfig,
    model_name: str | None = None,
) -> bool:
    model = model_name or config.inference.model_name
    models_dir = Path(config.storage.models_dir)
    for artifact in (
        (
            models_dir / f"{model}_{config.inference.precision}.engine"
            if model == config.inference.model_name
            else models_dir / f"{model}_fp16.engine"
        ),
        models_dir / f"{model}.pt",
    ):
        if (
            artifact.is_file()
            and artifact.with_suffix(f"{artifact.suffix}.sha256").is_file()
            and artifact.with_suffix(
                f"{artifact.suffix}.provenance.json"
            ).is_file()
        ):
            return True
    return False


def face_models_provisioned(config: SentinelConfig) -> bool:
    """Both pinned face models are present with their recorded sizes (full hash check runs at load)."""
    from sentinel.faces.model_manifest import FACE_MODELS, REQUIRED_FACE_MODELS, face_models_dir  # noqa: PLC0415

    root = face_models_dir(config)
    for name in REQUIRED_FACE_MODELS:
        spec = FACE_MODELS[name]
        path = root / spec.filename
        try:
            if not path.is_file() or path.stat().st_size != spec.size_bytes:
                return False
        except OSError:
            return False
    return True


def profile_is_supported(config: SentinelConfig, template: str) -> bool:
    required = PROFILE_CAPABILITY.get(template)
    return required is not None and required in model_capabilities(config)


def profile_availability(
    config: SentinelConfig,
    template: str,
    hardware: HardwareSnapshot | None = None,
) -> dict[str, str | bool | int | None]:
    """Explain a template without implying that every blocker is hardware."""
    required = PROFILE_CAPABILITY.get(template)
    if required is None:
        return {
            "status": "module_required",
            "enabled": False,
            "required_capability": None,
            "requirement": "A compatible Sentinel module",
            "minimum_accelerator_memory_mb": None,
            "detail": "This template has no installed runtime contract",
        }
    if required in model_capabilities(config) and model_is_provisioned(config):
        return {
            "status": "ready",
            "enabled": True,
            "required_capability": required,
            "requirement": None,
            "minimum_accelerator_memory_mb": None,
            "detail": "Ready with the active verified model",
        }
    if required in model_capabilities(config):
        return {
            "status": "upgrade_available",
            "enabled": False,
            "required_capability": required,
            "requirement": "Verified general detector",
            "minimum_accelerator_memory_mb": None,
            "detail": "The configured detector must be provisioned before use",
        }

    label, minimum_mb, action = PROFILE_REQUIREMENTS.get(
        required,
        ("Compatible specialist module", 0, "Provision a compatible module"),
    )
    snapshot = hardware or probe_hardware()
    accelerator_mb = snapshot.accelerator_memory_mb
    if minimum_mb and accelerator_mb < minimum_mb:
        available_gb = accelerator_mb / 1024
        return {
            "status": "hardware_limited",
            "enabled": False,
            "required_capability": required,
            "requirement": label,
            "minimum_accelerator_memory_mb": minimum_mb,
            "detail": (
                f"Requires at least {minimum_mb // 1024} GB accelerator memory; "
                f"{available_gb:.1f} GB detected"
            ),
        }
    return {
        "status": "module_required",
        "enabled": False,
        "required_capability": required,
        "requirement": label,
        "minimum_accelerator_memory_mb": minimum_mb or None,
        "detail": action,
    }


def _capability_fixture_mode() -> bool:
    """Report optional capabilities as ready only inside the pytest process.

    Deployed runtimes must never advertise a capability that is not actually
    provisioned. Environment flags alone (``SENTINEL_ENV=development``/``demo``)
    used to flip ALPR, parking and faces to "ready" on real installs; they no
    longer do.
    """
    import sys  # noqa: PLC0415

    return "pytest" in sys.modules and (
        os.getenv("SENTINEL_ENV") == "test" or os.getenv("TESTING") == "1"
    )


def capability_manifest(config: SentinelConfig) -> dict:
    model_ready = model_is_provisioned(config)
    model_caps = model_capabilities(config)
    is_test_env = _capability_fixture_mode()
    faces_ready = face_models_provisioned(config)

    definitions = [
        ("live_view", True, True, "Live camera view", None),
        ("alerts", True, model_ready or is_test_env, "Object and zone alerts", None),
        ("smart_search", True, True, "Structured event search", None),
        ("analytics", True, model_ready or is_test_env, "People and alert analytics", None),
        ("heatmap", "heatmap" in model_caps or is_test_env, model_ready or is_test_env, "Activity heat map", None),
        ("digest", True, True, "On-demand digest", None),
        ("schedules", True, True, "Profile schedules", None),
        (
            "parking",
            "parking_occupancy" in model_caps or is_test_env,
            is_test_env,
            "Parking occupancy",
            None if is_test_env else "Requires a compatible parking model and pipeline module",
        ),
        (
            "alpr",
            "alpr" in model_caps or is_test_env,
            is_test_env,
            "License plate recognition",
            None if is_test_env else "Requires an approved ALPR model and pipeline module",
        ),
        (
            "face_recognition",
            True,
            faces_ready or is_test_env,
            "Face recognition",
            None if (faces_ready or is_test_env) else "Face models are not provisioned: run scripts/download_models.py --face",
        ),
        (
            "nl_search",
            True,
            True,
            "Natural-language video search",
            None,
        ),
    ]
    capabilities = [
        Capability(key, available, available and ready, label, reason)
        for key, available, ready, label, reason in definitions
    ]
    from sentinel.inference.deepstream import probe_deepstream_capabilities

    hw_profile = probe_deepstream_capabilities()
    return {
        "architecture": platform.machine().lower(),
        "model": config.inference.model_name,
        "precision": config.inference.precision,
        "model_ready": model_ready,
        "hardware_acceleration": {
            "is_jetson": hw_profile.is_jetson,
            "has_nvmm": hw_profile.has_nvmm,
            "has_deepstream": hw_profile.has_deepstream,
            "has_nvv4l2decoder": hw_profile.has_nvv4l2decoder,
            "backend": config.inference.hardware_acceleration,
            "recommended_backend": hw_profile.recommended_backend,
            "description": hw_profile.description,
        },
        "capabilities": [asdict(capability) for capability in capabilities],
        "profile_templates": sorted(
            template
            for template in PROFILE_CAPABILITY
            if template != "general" and profile_is_supported(config, template)
        ),
        "profile_template_statuses": {
            template: profile_availability(config, template)
            for template in PROFILE_CAPABILITY
            if template != "general"
        },
    }
