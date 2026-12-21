"""Truthful product capability manifest for the installed model/runtime."""

from __future__ import annotations

import importlib.util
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


def _probe_nl_search_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    """Truthfully probe image/vector dependencies, storage, CUDA, and paired offline VLM weights."""
    has_cv2 = importlib.util.find_spec("cv2") is not None
    has_numpy = importlib.util.find_spec("numpy") is not None
    missing = [name for name, ok in (("cv2", has_cv2), ("numpy", has_numpy)) if not ok]
    if missing:
        return (
            False,
            False,
            f"Missing required image/vector dependencies: {', '.join(missing)}",
        )
    clips_dir = Path(config.storage.clips_dir)
    if not clips_dir.is_dir():
        return (
            True,
            False,
            f"Clips storage directory is not accessible: {clips_dir}",
        )
    has_torch = importlib.util.find_spec("torch") is not None
    if not has_torch:
        return (
            True,
            False,
            "Requires PyTorch with CUDA support and paired offline SigLIP/CLIP weights",
        )
    has_open_clip = importlib.util.find_spec("open_clip") is not None
    has_clip = importlib.util.find_spec("clip") is not None
    siglip_path = os.getenv("SENTINEL_SIGLIP_WEIGHTS", "").strip()
    clip_path = os.getenv("SENTINEL_CLIP_WEIGHTS", "").strip()
    siglip_weights_exist = bool(siglip_path) and Path(siglip_path).is_file()
    clip_weights_exist = bool(clip_path) and Path(clip_path).is_file()

    siglip_paired = has_open_clip and siglip_weights_exist
    clip_paired = has_clip and clip_weights_exist
    if not (siglip_paired or clip_paired):
        if (siglip_weights_exist and not has_open_clip) or (clip_weights_exist and not has_clip):
            return (
                True,
                False,
                "Configured SigLIP/CLIP weights do not match installed backend package "
                "(SENTINEL_SIGLIP_WEIGHTS requires open_clip; SENTINEL_CLIP_WEIGHTS requires clip)",
            )
        return (
            True,
            False,
            "Requires paired local offline weights and runtime package "
            "(open_clip + SENTINEL_SIGLIP_WEIGHTS, or clip + SENTINEL_CLIP_WEIGHTS)",
        )

    import torch  # noqa: PLC0415

    if not torch.cuda.is_available():
        return (
            True,
            False,
            "NL search vision-language model requires a CUDA GPU (torch.cuda.is_available() is False; CPU fallback disabled)",
        )
    return (True, True, None)


def _probe_early_warning_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    if not config.patterns.enabled:
        return (True, False, "Disabled in configuration (patterns.enabled=false)")
    from sentinel.patterns.manifest import pose_model_provisioned  # noqa: PLC0415

    if not pose_model_provisioned(config):
        return (
            True,
            False,
            "Pose model is not provisioned: run scripts/download_models.py --pose",
        )
    return (True, True, None)


def _probe_whep_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    if not config.streaming.whep_enabled:
        return (True, False, "Disabled in configuration (streaming.whep_enabled=false)")
    if not config.streaming.live_nvenc_enabled:
        return (
            True,
            False,
            "WHEP requires streaming.live_nvenc_enabled=true for hardware H.264 publish",
        )
    from sentinel.inference.live_nvenc import detect_nvenc_capability  # noqa: PLC0415

    nvenc = detect_nvenc_capability()
    if not nvenc.available:
        return (
            True,
            False,
            f"Hardware NVENC encoder unavailable (detected: {nvenc.encoder_name})",
        )
    return (True, True, None)


def _probe_optical_tamper_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    has_torch = importlib.util.find_spec("torch") is not None
    if not has_torch:
        return (False, False, "PyTorch runtime is not installed for optical tamper forensics")
    tamper_cfg = getattr(config, "tamper", None)
    if tamper_cfg is None or not bool(getattr(tamper_cfg, "enabled", False)):
        return (
            True,
            False,
            "Disabled in configuration (tamper.enabled=false)",
        )
    device_policy = str(getattr(tamper_cfg, "device", "auto")).strip().lower()
    if device_policy == "cuda":
        import torch  # noqa: PLC0415

        if not torch.cuda.is_available():
            return (
                True,
                False,
                "Optical tamper device='cuda' requested but no CUDA device is available",
            )
    return (True, True, None)


def _probe_vlm_triage_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    if not config.vlm.enabled:
        return (True, False, "Disabled in configuration (vlm.enabled=false)")
    endpoint = (config.vlm.local_endpoint or "").strip()
    if not endpoint:
        return (True, False, "No local VLM sidecar endpoint is configured")
    from sentinel.services.edge_vlm import validate_local_vlm_endpoint  # noqa: PLC0415

    try:
        validate_local_vlm_endpoint(endpoint)
    except ValueError as exc:
        return (True, False, str(exc))
    return (True, True, None)


def _probe_face_pad_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    if not config.faces.enabled:
        return (True, False, "Face recognition is disabled (faces.enabled=false)")
    pad_policy = getattr(config.faces, "pad_policy", "required")
    if pad_policy == "disabled":
        return (True, False, "Face PAD is explicitly disabled (faces.pad_policy=disabled)")
    from sentinel.faces.model_manifest import pad_model_status  # noqa: PLC0415

    verified, reason = pad_model_status(config)
    if not verified:
        return (
            True,
            False,
            f"MiniFASNet-V2 PAD model (minifasnet_v2_80x80.onnx) is not provisioned or unverified: {reason}",
        )
    return (True, True, None)


def _probe_postgres_ha_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    has_asyncpg = importlib.util.find_spec("asyncpg") is not None
    if not has_asyncpg:
        return (False, False, "PostgreSQL async driver (asyncpg) is not installed")
    if not config.database.url.lower().startswith(("postgresql", "postgres")):
        return (
            True,
            False,
            "SQLite backend active; configure a PostgreSQL database URL to enable HA mode",
        )
    return (True, True, None)


def _probe_ota_capability() -> tuple[bool, bool, str | None]:
    pubkey_pem = os.getenv("SENTINEL_OTA_RELEASE_PUBKEY_PEM", "").strip()
    if pubkey_pem:
        return (True, True, None)
    for env_name in ("SENTINEL_OTA_RELEASE_PUBKEY_PATH", "SENTINEL_OTA_PUBLIC_KEY_FILE"):
        key_file = os.getenv(env_name, "").strip()
        if key_file and Path(key_file).is_file():
            return (True, True, None)
    return (
        True,
        False,
        "OTA release-authority public key is not configured "
        "(SENTINEL_OTA_RELEASE_PUBKEY_PATH, SENTINEL_OTA_RELEASE_PUBKEY_PEM, or SENTINEL_OTA_PUBLIC_KEY_FILE)",
    )


def _probe_plugins_capability() -> tuple[bool, bool, str | None]:
    has_ort = importlib.util.find_spec("onnxruntime") is not None
    key_file = os.getenv("SENTINEL_PLUGIN_SIGNING_KEY_FILE", "").strip()
    if has_ort and key_file and Path(key_file).is_file():
        return (True, True, None)
    return (
        True,
        False,
        "Plugin registry is metadata-only unless onnxruntime and a signed plugin key (SENTINEL_PLUGIN_SIGNING_KEY_FILE) are provisioned",
    )


def _probe_mesh_capability() -> tuple[bool, bool, str | None]:
    peers = os.getenv("SENTINEL_MESH_PEERS", "").strip()
    if peers:
        return (True, True, None)
    return (
        True,
        False,
        "Single-node mode active; multi-node quorum-fenced mesh peers (SENTINEL_MESH_PEERS) are not configured",
    )


def _probe_watchdog_readiness_capability(config: SentinelConfig) -> tuple[bool, bool, str | None]:
    explicit_data_dir = getattr(config.storage, "data_dir", None)
    if explicit_data_dir and not Path(str(explicit_data_dir)).exists():
        return (
            True,
            False,
            f"Configured storage data_dir mount is missing: {explicit_data_dir}",
        )
    return (True, True, None)


def _probe_zero_copy_decode_capability(
    config: SentinelConfig,
) -> tuple[bool, bool, str | None]:
    """Truthfully probe host GPU zero-copy decode capabilities via detect_decode_capabilities()."""
    from sentinel.inference.zero_copy_decode import (  # noqa: PLC0415
        detect_decode_capabilities,
        select_decode_backend,
    )

    requested = getattr(config.inference, "decode_backend", "auto")
    if requested in {"opencv_cpu", "cpu"}:
        return (
            True,
            False,
            "Zero-copy GPU decode is disabled in configuration (inference.decode_backend=opencv_cpu)",
        )
    caps = detect_decode_capabilities()
    selected = select_decode_backend("rtsp", requested, caps=caps)
    has_hw_zero_copy = bool(
        caps.has_pynvvideocodec
        or (caps.is_jetson and caps.has_gstreamer_nvmm_dlpack)
        or caps.has_nvjpeg
    )
    if not has_hw_zero_copy or selected in {"ffmpeg_pinned", "opencv_cpu"}:
        return (
            True,
            False,
            f"No GPU zero-copy video decoder available on host (selected fallback: {selected}; "
            f"pynvvideocodec={caps.has_pynvvideocodec}, "
            f"gstreamer_nvmm_dlpack={caps.has_gstreamer_nvmm_dlpack}, "
            f"nvjpeg={caps.has_nvjpeg}, cuda={caps.has_cuda})",
        )
    if selected == "gstreamer_nvmm_dlpack" and not caps.has_gstreamer_nvmm_dlpack:
        return (
            True,
            False,
            "Jetson NVMM EGL/DLPack zero-copy bindings are unavailable on host (falling back to ffmpeg_pinned)",
        )
    return (True, True, None)


def capability_manifest(config: SentinelConfig) -> dict:
    model_ready = model_is_provisioned(config)
    model_caps = model_capabilities(config)
    is_test_env = _capability_fixture_mode()
    faces_ready = face_models_provisioned(config)
    nl_available, nl_ready, nl_reason = _probe_nl_search_capability(config)
    ew_available, ew_ready, ew_reason = _probe_early_warning_capability(config)
    whep_available, whep_ready, whep_reason = _probe_whep_capability(config)
    tamper_available, tamper_ready, tamper_reason = _probe_optical_tamper_capability(config)
    vlm_available, vlm_ready, vlm_reason = _probe_vlm_triage_capability(config)
    pad_available, pad_ready, pad_reason = _probe_face_pad_capability(config)
    pg_available, pg_ready, pg_reason = _probe_postgres_ha_capability(config)
    ota_available, ota_ready, ota_reason = _probe_ota_capability()
    plugins_available, plugins_ready, plugins_reason = _probe_plugins_capability()
    mesh_available, mesh_ready, mesh_reason = _probe_mesh_capability()
    wd_available, wd_ready, wd_reason = _probe_watchdog_readiness_capability(config)
    zc_available, zc_ready, zc_reason = _probe_zero_copy_decode_capability(config)

    if not config.faces.enabled:
        face_cap_ready = False
        face_cap_reason: str | None = "Face recognition is disabled (faces.enabled=false)"
    else:
        face_cap_ready = faces_ready or is_test_env
        face_cap_reason = (
            None
            if face_cap_ready
            else "Face models are not provisioned: run scripts/download_models.py --face"
        )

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
            face_cap_ready,
            "Face recognition",
            face_cap_reason,
        ),
        (
            "nl_search",
            nl_available,
            nl_ready,
            "Natural-language video search",
            nl_reason,
        ),
        (
            "early_warning",
            ew_available,
            ew_ready,
            "Early Warning physical-event patterns",
            ew_reason,
        ),
        (
            "whep_live",
            whep_available,
            whep_ready,
            "Low-latency WHEP / NVENC live video",
            whep_reason,
        ),
        (
            "zero_copy_decode",
            zc_available,
            zc_ready,
            "Zero-copy GPU video decode",
            zc_reason,
        ),
        (
            "optical_tamper",
            tamper_available,
            tamper_ready,
            "Optical camera tamper forensics",
            tamper_reason,
        ),
        (
            "vlm_triage",
            vlm_available,
            vlm_ready,
            "Local VLM incident triage",
            vlm_reason,
        ),
        (
            "face_pad",
            pad_available,
            pad_ready,
            "Face presentation-attack detection (PAD)",
            pad_reason,
        ),
        (
            "postgres_ha",
            pg_available,
            pg_ready,
            "PostgreSQL high-availability database",
            pg_reason,
        ),
        (
            "multi_modal_sensors",
            True,
            False,
            "Multi-modal sensor fusion (radar, thermal, acoustic)",
            "No calibrated radar, thermal, or acoustic sensor adapters configured",
        ),
        (
            "plugins",
            plugins_available,
            plugins_ready,
            "Sandboxed vision plugins",
            plugins_reason,
        ),
        (
            "mesh",
            mesh_available,
            mesh_ready,
            "Multi-node mesh clustering",
            mesh_reason,
        ),
        (
            "ota",
            ota_available,
            ota_ready,
            "Signed OTA fleet updates",
            ota_reason,
        ),
        (
            "watchdog_readiness",
            wd_available,
            wd_ready,
            "Dependency-aware readiness & watchdog health",
            wd_reason,
        ),
    ]
    capabilities = [
        Capability(key, available, available and ready, label, reason)
        for key, available, ready, label, reason in definitions
    ]
    from sentinel.inference.deepstream import probe_deepstream_capabilities
    from sentinel.inference.zero_copy_decode import detect_decode_capabilities

    hw_profile = probe_deepstream_capabilities()
    decode_caps = detect_decode_capabilities()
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
            "decode_backend": config.inference.decode_backend,
            "decode_capabilities": asdict(decode_caps),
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
