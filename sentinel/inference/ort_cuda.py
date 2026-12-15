"""Shared CUDA-only ONNX Runtime session helpers (biometric-free).

Provides ``create_cuda_session`` and ``ensure_gpu_session`` for all GPU ORT
workloads (pose, VoI contextual bandit, risk E-Net, GOP forensics, and faces)
without coupling non-biometric packages to ``sentinel.faces.*``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import numpy as np

from sentinel.inference.gpu import GPUUnavailableError

CUDA_PROVIDER = "CUDAExecutionProvider"


class SessionLike(Protocol):  # pragma: no cover - typing only
    def get_inputs(self) -> Sequence[Any]: ...

    def get_outputs(self) -> Sequence[Any]: ...

    def get_providers(self) -> list[str]: ...

    def run(self, output_names: Any, input_feed: Mapping[str, np.ndarray]) -> list[Any]: ...


SessionFactory = Callable[[Path], SessionLike]


def ensure_gpu_session(session: SessionLike, model_path: Path | str = "") -> SessionLike:
    """Raise :class:`GPUUnavailableError` unless CUDA is the primary provider."""
    providers = list(session.get_providers() or [])
    if not providers or providers[0] != CUDA_PROVIDER:
        raise GPUUnavailableError(
            f"Model {Path(model_path).name or '<session>'} is not running on "
            f"{CUDA_PROVIDER} (active providers: {providers}). CPU inference is not "
            "permitted."
        )
    return session


def create_cuda_session(
    model_path: Path | str,
    *,
    device_id: int = 0,
    provider_options: dict[str, Any] | None = None,
    allow_shape_ops_on_host: bool = False,
) -> SessionLike:
    """Create a CUDA-only ORT session (1 intra/inter thread, no spinning).

    ``provider_options`` are merged into the CUDA provider options (for example
    ``gpu_mem_limit`` / ``arena_extend_strategy``).

    Dynamic-batch models such as RTMPose contain scalar int64 ``Shape``/``Concat``
    dimension-metadata ops that ORT intentionally keeps on host memory while
    running all neural operators on ``CUDAExecutionProvider``. Passing
    ``allow_shape_ops_on_host=True`` enables that ORT partitioning while still
    verifying an active CUDA device and asserting ``CUDAExecutionProvider`` is
    the primary active provider (never permitting CPU neural fallback).
    """
    try:
        import onnxruntime as ort  # noqa: PLC0415 - optional inference dependency
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise GPUUnavailableError(
            "onnxruntime-gpu is not installed; inference requires CUDA"
        ) from exc

    available = ort.get_available_providers()
    if CUDA_PROVIDER not in available:
        raise GPUUnavailableError(
            f"{CUDA_PROVIDER} is not available in this onnxruntime build "
            f"(available: {available}); install onnxruntime-gpu"
        )
    preload = getattr(ort, "preload_dlls", None)
    if preload is not None:
        try:
            preload()
        except Exception:  # pragma: no cover - session creation reports the real error
            pass
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    if not allow_shape_ops_on_host:
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    options.log_severity_level = 3
    cuda_options: dict[str, Any] = {
        "device_id": int(device_id),
        "cudnn_conv_algo_search": "HEURISTIC",
    }
    if provider_options:
        cuda_options.update(provider_options)
        if "device_id" not in provider_options:
            cuda_options["device_id"] = int(device_id)
    providers = [(CUDA_PROVIDER, cuda_options)]
    try:
        session = ort.InferenceSession(str(model_path), options, providers=providers)
    except Exception as exc:  # ORT raises a variety of runtime errors
        raise GPUUnavailableError(
            f"Could not create a CUDA session for {Path(model_path).name}: {exc}"
        ) from exc
    return ensure_gpu_session(session, model_path)


__all__ = [
    "CUDA_PROVIDER",
    "GPUUnavailableError",
    "SessionFactory",
    "SessionLike",
    "create_cuda_session",
    "ensure_gpu_session",
]
