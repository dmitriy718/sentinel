"""GPU requirement for every inference workload.

Sentinel never runs AI inference on the CPU. The inference service proves a
usable CUDA device exists (a real kernel runs on it) before loading any model.
If there is none it stays idle, reports why, and re-checks periodically. It
never falls back to CPU.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger("sentinel.inference.gpu")

STATUS_KEY = "sentinel:inference:status"
STATUS_TTL_SECONDS = 30
INFERENCE_VRAM_LEASE_TAG = "ultralytics_yolo"
FACES_VRAM_LEASE_TAG = "faces:sface_embed"


class GPUUnavailableError(RuntimeError):
    """No usable CUDA GPU; inference must not start."""


@dataclass(frozen=True)
class GPUInfo:
    name: str
    device_index: int
    compute_capability: str
    total_memory_mb: int
    torch_version: str
    cuda_version: str | None


def require_gpu(device_index: int = 0) -> GPUInfo:
    """Return GPU details, or raise GPUUnavailableError. Never selects CPU."""
    try:
        import torch
    except ImportError as exc:  # pragma: no cover - inference image always has torch
        raise GPUUnavailableError("PyTorch is not installed in the inference runtime") from exc
    if not torch.cuda.is_available():
        build = getattr(torch.version, "cuda", None)
        detail = "this PyTorch build has no CUDA support" if not build else "no CUDA device is visible"
        raise GPUUnavailableError(f"GPU required for inference: {detail}")
    if device_index >= torch.cuda.device_count():
        raise GPUUnavailableError(f"GPU {device_index} is not present")
    major, minor = torch.cuda.get_device_capability(device_index)
    arch = f"sm_{major}{minor}"
    supported = torch.cuda.get_arch_list()
    if supported and arch not in supported and not any(
        a.startswith("compute_") for a in supported
    ):
        raise GPUUnavailableError(
            f"GPU architecture {arch} is not supported by this PyTorch build ({', '.join(supported)})"
        )
    try:
        probe = torch.ones((64, 64), device=f"cuda:{device_index}")
        float((probe @ probe).sum().item())
        torch.cuda.synchronize(device_index)
    except Exception as exc:
        raise GPUUnavailableError(f"GPU kernel test failed: {exc}") from exc
    props = torch.cuda.get_device_properties(device_index)
    return GPUInfo(
        name=props.name,
        device_index=device_index,
        compute_capability=f"{major}.{minor}",
        total_memory_mb=int(props.total_memory // (1024 * 1024)),
        torch_version=torch.__version__,
        cuda_version=getattr(torch.version, "cuda", None),
    )


def publish_status(
    redis_client,
    state: str,
    *,
    gpu: GPUInfo | None = None,
    reason: str | None = None,
    decode_telemetry: dict[str, Any] | None = None,
    whep_encoder: dict[str, Any] | None = None,
    tamper: dict[str, Any] | None = None,
) -> None:
    """Best-effort status for the readiness center (expires if inference dies)."""
    payload: dict[str, Any] = {
        "state": state,
        "gpu": asdict(gpu) if gpu else None,
        "reason": (reason or "")[:300] or None,
        "updated_at": time.time(),
    }
    if decode_telemetry is not None:
        payload["decode_telemetry"] = decode_telemetry
    if whep_encoder is not None:
        payload["whep_encoder"] = whep_encoder
    if tamper is not None:
        payload["tamper"] = tamper
    try:
        redis_client.set(STATUS_KEY, json.dumps(payload), ex=STATUS_TTL_SECONDS)
    except Exception:
        logger.debug("Could not publish inference status", exc_info=True)


def read_status(raw: bytes | str | None) -> dict | None:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def configure_gpu_vram_ledger(
    gpu: GPUInfo,
    *,
    role: str = "inference",
    apply_hardware_caps: bool = True,
    redis_client: Any = None,
):
    """Install and enforce the deterministic 8 GB VRAM ledger for ``gpu``."""
    from sentinel.gpu_runtime.vram_ledger import (
        SLOT_FACE_ORT_P2,
        SLOT_YOLO_PYTORCH,
        VRAMLedger,
        reset_default_vram_ledger,
    )

    is_jetson = os.path.exists("/etc/nv_tegra_release")
    is_inference = role != "faces"
    ledger = VRAMLedger(
        total_memory_mb=gpu.total_memory_mb,
        device_index=gpu.device_index,
        is_jetson=is_jetson,
        apply_hardware_caps=bool(apply_hardware_caps and is_inference),
    )
    if is_inference:
        ledger.coordinate_redis_slot(
            redis_client,
            SLOT_YOLO_PYTORCH,
            INFERENCE_VRAM_LEASE_TAG,
            ledger.slot_cap_mb(SLOT_YOLO_PYTORCH),
        )
    elif redis_client is not None:
        faces_mb = min(192, max(1, ledger.slot_cap_mb(SLOT_FACE_ORT_P2) // 2))
        ledger.coordinate_redis_slot(
            redis_client,
            SLOT_FACE_ORT_P2,
            FACES_VRAM_LEASE_TAG,
            faces_mb,
        )
    reset_default_vram_ledger(ledger)
    return ledger
