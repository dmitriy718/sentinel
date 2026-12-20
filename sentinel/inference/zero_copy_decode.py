"""Zero-copy NVDEC / GStreamer NVMM / nvJPEG video decode with DLPack GPU handoff.

Rank 25 hardening:
- Keeps GPU-decoded surfaces in device memory (``gpu_rgb_chw``) with lazy D2H
  materialization (``ensure_cpu_bgr()``) instead of eagerly copying every frame
  to CPU NumPy arrays.
- Instruments actual D2H / H2D bytes copied and host-copy counts in thread-safe
  :class:`DecodeTransferStats` so runtime telemetry truthfully distinguishes
  ``gpu_zero_copy``, ``gpu_lazy_d2h``, and ``host_copy_fallback``.
- Implements explicit ``pynvvideocodec``, ``nvjpeg``, ``ffmpeg_pinned``,
  ``gstreamer_nvmm_dlpack`` (with honest host-availability verification and
  fail-over), and ``opencv_cpu`` paths without silent empty-iterator stubs.
- Guarantees ``SLOT_MEDIA_CODECS`` VRAM release on normal close, context exit,
  and error paths.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
import importlib.util
import logging
from pathlib import Path
import threading
import time
from typing import Any, Literal

from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger
from sentinel.inference.live import CapturedFrame

logger = logging.getLogger(__name__)

DecodeBackend = Literal[
    "auto",
    "pynvvideocodec",
    "gstreamer_nvmm_dlpack",
    "nvjpeg",
    "ffmpeg_pinned",
    "opencv_cpu",
]

DecodeMode = Literal[
    "gpu_zero_copy",
    "gpu_lazy_d2h",
    "host_copy_fallback",
]

_HOST_FALLBACK_BACKENDS = frozenset({"ffmpeg_pinned", "opencv_cpu", "cpu"})


@dataclass(frozen=True)
class DecodeCapabilities:
    """Detected hardware decode capabilities on the active node."""

    is_jetson: bool = False
    has_pynvvideocodec: bool = False
    has_gstreamer_nvmm: bool = False
    has_nvjpeg: bool = False
    has_cuda: bool = False
    has_gstreamer_nvmm_dlpack: bool = False


class DecodeTransferStats:
    """Thread-safe byte/copy counters tracking zero-copy vs lazy-D2H vs host fallback."""

    def __init__(
        self,
        *,
        backend_selected: str = "ffmpeg_pinned",
        decode_mode: DecodeMode = "host_copy_fallback",
        zero_copy_active: bool = False,
        status_detail: str | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._frames_decoded: int = 0
        self._d2h_bytes_copied: int = 0
        self._h2d_bytes_copied: int = 0
        self._host_copies_count: int = 0
        self._zero_copy_frames: int = 0
        self._decode_mode: DecodeMode = decode_mode
        self._backend_selected: str = str(backend_selected)
        self._zero_copy_active: bool = bool(zero_copy_active)
        self._status_detail: str | None = status_detail

    @property
    def frames_decoded(self) -> int:
        with self._lock:
            return self._frames_decoded

    @property
    def d2h_bytes_copied(self) -> int:
        with self._lock:
            return self._d2h_bytes_copied

    @property
    def h2d_bytes_copied(self) -> int:
        with self._lock:
            return self._h2d_bytes_copied

    @property
    def host_copies_count(self) -> int:
        with self._lock:
            return self._host_copies_count

    @property
    def zero_copy_frames(self) -> int:
        with self._lock:
            return self._zero_copy_frames

    @property
    def decode_mode(self) -> DecodeMode:
        with self._lock:
            return self._decode_mode

    @property
    def backend_selected(self) -> str:
        with self._lock:
            return self._backend_selected

    @property
    def zero_copy_active(self) -> bool:
        with self._lock:
            return self._zero_copy_active

    @property
    def status_detail(self) -> str | None:
        with self._lock:
            return self._status_detail

    def record_gpu_frame(self, *, is_zero_copy: bool = True) -> None:
        with self._lock:
            self._frames_decoded += 1
            if is_zero_copy:
                self._zero_copy_frames += 1
                if self._host_copies_count == 0 and self._h2d_bytes_copied == 0:
                    self._decode_mode = "gpu_zero_copy"
                    self._zero_copy_active = True

    def record_d2h_copy(self, nbytes: int) -> None:
        n = max(0, int(nbytes))
        with self._lock:
            self._d2h_bytes_copied += n
            self._host_copies_count += 1
            self._zero_copy_active = False
            if self._h2d_bytes_copied == 0:
                self._decode_mode = "gpu_lazy_d2h"
            else:
                self._decode_mode = "host_copy_fallback"

    def record_h2d_copy(self, nbytes: int, *, increment_frame: bool = False) -> None:
        n = max(0, int(nbytes))
        with self._lock:
            self._h2d_bytes_copied += n
            if increment_frame:
                self._frames_decoded += 1
            self._decode_mode = "host_copy_fallback"
            self._zero_copy_active = False

    def record_host_frame(self, *, h2d_bytes: int = 0) -> None:
        with self._lock:
            self._frames_decoded += 1
            if h2d_bytes > 0:
                self._h2d_bytes_copied += int(h2d_bytes)
            self._decode_mode = "host_copy_fallback"
            self._zero_copy_active = False

    def mark_fallback(
        self,
        backend_selected: str,
        *,
        status_detail: str | None = None,
    ) -> None:
        with self._lock:
            self._backend_selected = str(backend_selected)
            self._decode_mode = "host_copy_fallback"
            self._zero_copy_active = False
            if status_detail is not None:
                self._status_detail = status_detail

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "frames_decoded": self._frames_decoded,
                "d2h_bytes_copied": self._d2h_bytes_copied,
                "h2d_bytes_copied": self._h2d_bytes_copied,
                "host_copies_count": self._host_copies_count,
                "zero_copy_frames": self._zero_copy_frames,
                "decode_mode": self._decode_mode,
                "backend_selected": self._backend_selected,
                "zero_copy_active": self._zero_copy_active,
                "status_detail": self._status_detail,
            }


class CapturedGPUFrame(CapturedFrame):
    """Decoded frame carrying optional GPU RGB CHW surface with lazy D2H copy.

    Internal GPU-native consumers read :attr:`gpu_rgb_chw` directly with zero
    D2H transfers. Legacy CPU consumers reading :attr:`frame` or calling
    :meth:`ensure_cpu_bgr` materialize a cached host BGR ``np.ndarray`` and
    honestly record the D2H byte transfer in :attr:`transfer_stats`.
    """

    def __init__(
        self,
        frame: Any = None,
        seq: int = 0,
        ts: float = 0.0,
        *,
        monotonic_pts_ns: int = 0,
        gpu_rgb_chw: Any = None,
        annexb_packets: list[bytes] | None = None,
        qp_hint: float = 26.0,
        backend_used: str = "ffmpeg_pinned",
        transfer_stats: DecodeTransferStats | None = None,
        _record_in_stats: bool = True,
    ) -> None:
        object.__setattr__(self, "_cpu_bgr", frame)
        object.__setattr__(self, "seq", int(seq))
        object.__setattr__(self, "ts", float(ts))
        object.__setattr__(self, "monotonic_pts_ns", int(monotonic_pts_ns))
        object.__setattr__(self, "gpu_rgb_chw", gpu_rgb_chw)
        object.__setattr__(
            self,
            "annexb_packets",
            list(annexb_packets) if annexb_packets is not None else [],
        )
        object.__setattr__(self, "qp_hint", float(qp_hint))
        object.__setattr__(self, "backend_used", str(backend_used))
        object.__setattr__(self, "_materialize_lock", threading.Lock())

        is_gpu_zero_copy = (
            gpu_rgb_chw is not None
            and frame is None
            and str(backend_used).strip().lower() not in _HOST_FALLBACK_BACKENDS
        )
        if transfer_stats is None:
            stats = DecodeTransferStats(
                backend_selected=str(backend_used),
                decode_mode="gpu_zero_copy" if is_gpu_zero_copy else "host_copy_fallback",
                zero_copy_active=is_gpu_zero_copy,
            )
        else:
            stats = transfer_stats
        object.__setattr__(self, "transfer_stats", stats)

        if _record_in_stats:
            if is_gpu_zero_copy:
                stats.record_gpu_frame(is_zero_copy=True)
            elif frame is not None and str(backend_used).strip().lower() in _HOST_FALLBACK_BACKENDS:
                stats.record_host_frame()

    @property
    def stats(self) -> DecodeTransferStats:
        return self.transfer_stats

    @property
    def has_cpu_bgr(self) -> bool:
        return self._cpu_bgr is not None

    @property
    def has_gpu_frame(self) -> bool:
        return self.gpu_rgb_chw is not None

    @property
    def frame_hw(self) -> tuple[int, int]:
        """Return ``(height, width)`` without triggering a D2H copy."""
        gpu = self.gpu_rgb_chw
        if gpu is not None and hasattr(gpu, "shape") and len(gpu.shape) == 3:
            return int(gpu.shape[1]), int(gpu.shape[2])
        cpu = self._cpu_bgr
        if cpu is not None and hasattr(cpu, "shape") and len(cpu.shape) >= 2:
            return int(cpu.shape[0]), int(cpu.shape[1])
        return (0, 0)

    def ensure_cpu_bgr(self) -> Any:
        """Lazily materialize a host uint8 BGR ``(H, W, 3)`` array from ``gpu_rgb_chw``.

        Only the first materialization performs a D2H copy and increments
        ``d2h_bytes_copied`` and ``host_copies_count``; subsequent calls return
        the cached host array with zero additional copies.
        """
        with self._materialize_lock:
            if self._cpu_bgr is not None:
                return self._cpu_bgr
            if self.gpu_rgb_chw is None:
                raise RuntimeError(
                    f"CapturedGPUFrame(seq={self.seq}) has neither CPU BGR nor GPU RGB surface"
                )
            import numpy as np

            rgb = self.gpu_rgb_chw
            if hasattr(rgb, "ndim") and int(rgb.ndim) == 3 and int(rgb.shape[0]) == 3:
                bgr_tensor = rgb[[2, 1, 0]].permute(1, 2, 0).contiguous()
                arr = bgr_tensor.detach().to("cpu").numpy()
            elif hasattr(rgb, "detach"):
                arr = rgb.detach().to("cpu").numpy()
            else:
                arr = np.asarray(rgb, dtype=np.uint8)
            if not isinstance(arr, np.ndarray):
                arr = np.asarray(arr, dtype=np.uint8)
            if arr.dtype != np.uint8:
                arr = arr.astype(np.uint8, copy=False)
            object.__setattr__(self, "_cpu_bgr", arr)
            if self.transfer_stats is not None:
                self.transfer_stats.record_d2h_copy(int(arr.nbytes))
            return arr

    @property
    def frame(self) -> Any:
        """Backward-compatible property delegating lazily to :meth:`ensure_cpu_bgr`."""
        if self._cpu_bgr is not None:
            return self._cpu_bgr
        if self.gpu_rgb_chw is not None:
            return self.ensure_cpu_bgr()
        return None

    def __repr__(self) -> str:
        # Never access self.frame inside __repr__ (would trigger unintended D2H copy).
        return (
            f"CapturedGPUFrame(seq={self.seq}, ts={self.ts}, "
            f"backend_used={self.backend_used!r}, "
            f"has_gpu_rgb={self.gpu_rgb_chw is not None}, "
            f"has_cpu_bgr={self._cpu_bgr is not None})"
        )


def _detect_is_jetson() -> bool:
    if Path("/etc/nv_tegra_release").exists():
        return True
    compat = Path("/proc/device-tree/compatible")
    if compat.exists():
        try:
            raw = compat.read_bytes()
            if b"nvidia,tegra" in raw or b"nvidia,jetson" in raw:
                return True
        except OSError:
            pass
    return False


def _detect_cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _detect_gstreamer_nvmm_dlpack(is_jetson: bool, has_gst_nvmm: bool, has_cuda: bool) -> bool:
    """Verify Jetson NVMM EGL/DLPack surface handoff availability on the active host."""
    if not (is_jetson and has_gst_nvmm and has_cuda):
        return False
    return (
        importlib.util.find_spec("pyds") is not None
        or importlib.util.find_spec("nvbufsurface") is not None
    )


def detect_decode_capabilities() -> DecodeCapabilities:
    """Probe the runtime environment for NVDEC/NVMM/nvJPEG support truthfully."""
    is_jetson = _detect_is_jetson()
    has_cuda = _detect_cuda_available()

    # PyNvVideoCodec targets discrete GPUs (dGPU NVDEC); never expose on Jetson or without CUDA.
    has_pynv = (
        False
        if (is_jetson or not has_cuda)
        else importlib.util.find_spec("PyNvVideoCodec") is not None
    )

    has_gst_nvmm = False
    if importlib.util.find_spec("gi") is not None:
        try:
            import gi  # type: ignore[import-not-found]

            gi.require_version("Gst", "1.0")
            from gi.repository import Gst  # type: ignore[import-not-found]

            if not Gst.is_initialized():
                Gst.init(None)
            has_gst_nvmm = Gst.ElementFactory.find("nvv4l2decoder") is not None
        except Exception:
            has_gst_nvmm = False

    has_gst_nvmm_dlpack = _detect_gstreamer_nvmm_dlpack(is_jetson, has_gst_nvmm, has_cuda)

    # nvJPEG GPU decode requires CUDA + torchvision CUDA JPEG op (or standalone nvjpeg).
    has_nvjpeg = False
    if has_cuda:
        try:
            import torch
            import torchvision.io as tvio  # type: ignore[import-not-found]

            has_tv_cuda_jpeg = hasattr(tvio, "decode_jpeg") and hasattr(
                getattr(torch.ops, "image", None), "decode_jpegs_cuda"
            )
            has_nvjpeg = bool(has_tv_cuda_jpeg or importlib.util.find_spec("nvjpeg") is not None)
        except Exception:
            has_nvjpeg = importlib.util.find_spec("nvjpeg") is not None

    return DecodeCapabilities(
        is_jetson=is_jetson,
        has_pynvvideocodec=has_pynv,
        has_gstreamer_nvmm=has_gst_nvmm,
        has_nvjpeg=has_nvjpeg,
        has_cuda=has_cuda,
        has_gstreamer_nvmm_dlpack=has_gst_nvmm_dlpack,
    )


def select_decode_backend(
    source_type: str,
    requested: DecodeBackend = "auto",
    *,
    caps: DecodeCapabilities | None = None,
    codec: str | None = None,
) -> str:
    """Select the zero-copy decode backend respecting Jetson/dGPU constraints."""
    eff_caps = caps or detect_decode_capabilities()
    src = (source_type or "rtsp").strip().lower()
    req = (requested or "auto").strip().lower()
    fmt = (codec or "").strip().lower()

    if req in {"opencv_cpu", "cpu"}:
        return "opencv_cpu"

    # Never select PyNvVideoCodec on Jetson SoCs (no dGPU NVDEC desktop driver).
    if eff_caps.is_jetson and req in {"auto", "pynvvideocodec"}:
        return "gstreamer_nvmm_dlpack" if eff_caps.has_gstreamer_nvmm else "ffmpeg_pinned"

    if req != "auto":
        if req == "nvjpeg" and not eff_caps.has_nvjpeg:
            return "ffmpeg_pinned"
        if req == "pynvvideocodec" and not eff_caps.has_pynvvideocodec:
            return "gstreamer_nvmm_dlpack" if eff_caps.has_gstreamer_nvmm else "ffmpeg_pinned"
        if req == "gstreamer_nvmm_dlpack" and not eff_caps.has_gstreamer_nvmm:
            return "ffmpeg_pinned"
        return req

    if src in {"usb", "v4l2", "webcam"}:
        if fmt in {"mjpeg", "mjpg", "jpeg"} and eff_caps.has_nvjpeg:
            return "nvjpeg"
        if fmt in {"h264", "hevc", "h265"}:
            if eff_caps.has_pynvvideocodec and not eff_caps.is_jetson:
                return "pynvvideocodec"
            if eff_caps.has_gstreamer_nvmm:
                return "gstreamer_nvmm_dlpack"
        return "ffmpeg_pinned"

    if eff_caps.has_pynvvideocodec and not eff_caps.is_jetson:
        return "pynvvideocodec"
    if eff_caps.has_gstreamer_nvmm:
        return "gstreamer_nvmm_dlpack"
    if fmt in {"mjpeg", "mjpg", "jpeg"} and eff_caps.has_nvjpeg:
        return "nvjpeg"
    return "ffmpeg_pinned"


def dlpack_surface_to_rgb_chw(
    surface: Any,
    *,
    pix_fmt: str = "nv12",
    height: int | None = None,
    width: int | None = None,
) -> Any:
    """Convert a CUDA DLPack surface or Tensor (RGBA/BGRA/RGB/NV12) to uint8 (3, H, W) RGB."""
    import torch

    if isinstance(surface, torch.Tensor):
        tensor = surface
    elif hasattr(surface, "__dlpack__"):
        tensor = torch.utils.dlpack.from_dlpack(surface)
    else:
        tensor = torch.as_tensor(surface)

    fmt = pix_fmt.strip().lower()
    if fmt == "rgba":
        if tensor.ndim == 3 and tensor.shape[-1] in (3, 4):
            rgb = tensor[..., :3].permute(2, 0, 1)
        elif tensor.ndim == 3 and tensor.shape[0] in (3, 4):
            rgb = tensor[:3, ...]
        else:
            raise ValueError(f"Unsupported RGBA surface shape: {tuple(tensor.shape)}")
        return rgb.to(dtype=torch.uint8).contiguous()

    if fmt == "bgra":
        if tensor.ndim == 3 and tensor.shape[-1] in (3, 4):
            rgb = tensor[..., :3][..., [2, 1, 0]].permute(2, 0, 1)
        elif tensor.ndim == 3 and tensor.shape[0] in (3, 4):
            rgb = tensor[:3, ...][[2, 1, 0]]
        else:
            raise ValueError(f"Unsupported BGRA surface shape: {tuple(tensor.shape)}")
        return rgb.to(dtype=torch.uint8).contiguous()

    if fmt == "rgb":
        if tensor.ndim == 3 and tensor.shape[0] == 3:
            return tensor.to(dtype=torch.uint8).contiguous()
        if tensor.ndim == 3 and tensor.shape[-1] == 3:
            return tensor.permute(2, 0, 1).to(dtype=torch.uint8).contiguous()
        raise ValueError(f"Unsupported RGB surface shape: {tuple(tensor.shape)}")

    if fmt == "nv12":
        if tensor.ndim == 2:
            total_h, w = int(tensor.shape[0]), int(tensor.shape[1])
            h = int(height) if height is not None else (total_h * 2) // 3
            w = int(width) if width is not None else w
            y_plane = tensor[:h, :w].to(dtype=torch.float32)
            uv_plane = tensor[h : h + h // 2, :w].reshape(h // 2, w // 2, 2).to(dtype=torch.float32)
        elif tensor.ndim == 3 and tensor.shape[-1] == 1:
            return dlpack_surface_to_rgb_chw(
                tensor.squeeze(-1), pix_fmt="nv12", height=height, width=width
            )
        else:
            raise ValueError(f"Unsupported NV12 surface shape: {tuple(tensor.shape)}")

        u_half = uv_plane[..., 0]
        v_half = uv_plane[..., 1]
        u_full = u_half.repeat_interleave(2, dim=0).repeat_interleave(2, dim=1)
        v_full = v_half.repeat_interleave(2, dim=0).repeat_interleave(2, dim=1)
        # Ensure exact dimensions if odd height/width occurred
        u_full = u_full[:h, :w]
        v_full = v_full[:h, :w]

        # BT.709 limited-range NV12 -> full-range RGB (stays entirely on tensor's device)
        c = y_plane - 16.0
        d = u_full - 128.0
        e = v_full - 128.0
        y_coeff = 1.16438356 * c
        r = y_coeff + 1.79274107 * e
        g = y_coeff - 0.21324861 * d - 0.53290933 * e
        b = y_coeff + 2.11240179 * d
        rgb = torch.stack((r, g, b), dim=0).clamp_(0.0, 255.0).round_().to(dtype=torch.uint8)
        return rgb.contiguous()

    raise ValueError(f"Unsupported pixel format for zero-copy conversion: {pix_fmt}")


class ZeroCopyFrameSource:
    """Zero-copy GPU decode session reserving ``media_codecs`` VRAM cleanly."""

    def __init__(
        self,
        camera_id: int,
        source_uri: str,
        source_type: str = "rtsp",
        *,
        requested_backend: DecodeBackend = "auto",
        nvdec_max_surfaces: int = 3,
        vram_ledger: VRAMLedger | None = None,
        surface_budget_mb: int = 64,
        frame_generator: Callable[[], Iterable[CapturedGPUFrame]] | None = None,
        caps: DecodeCapabilities | None = None,
        codec: str | None = None,
        device_index: int = 0,
        jpeg_packet_source: Callable[[], Iterable[bytes]] | None = None,
        capture_factory: Callable[[str, str], Any] | None = None,
        nvjpeg_decode_fn: Callable[[Any], Any] | None = None,
    ) -> None:
        self.camera_id = int(camera_id)
        self.source_uri = source_uri
        self.source_type = source_type
        self.requested_backend = requested_backend
        self.caps = caps or detect_decode_capabilities()
        self.backend = select_decode_backend(
            source_type, requested_backend, caps=self.caps, codec=codec
        )
        self.nvdec_max_surfaces = max(1, min(8, int(nvdec_max_surfaces)))
        self.vram_ledger = vram_ledger
        self.surface_budget_mb = max(0, int(surface_budget_mb))
        self.device_index = int(device_index)
        self._frame_generator = frame_generator
        self._jpeg_packet_source = jpeg_packet_source
        self._capture_factory = capture_factory
        self._nvjpeg_decode_fn = nvjpeg_decode_fn
        self._iter: Iterator[CapturedGPUFrame] | None = None
        self._capture: Any = None
        self._reserved_tag = f"cam-{self.camera_id}-{self.backend}"
        self._reserved_mb = 0
        self._closed = False
        self._seq = 0
        self._pynv_demuxer: Any = None
        self._pynv_decoder: Any = None
        self.stats = DecodeTransferStats(
            backend_selected=self.backend,
            decode_mode=(
                "host_copy_fallback"
                if self.backend in _HOST_FALLBACK_BACKENDS
                else "gpu_zero_copy"
            ),
            zero_copy_active=False,
        )

    def __enter__(self) -> ZeroCopyFrameSource:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Literal[False]:
        self.close()
        return False

    def _reserve_budget(self) -> None:
        if self._reserved_mb > 0 or self.vram_ledger is None or self.surface_budget_mb <= 0:
            return
        try:
            self.vram_ledger.reserve(
                SLOT_MEDIA_CODECS,
                self._reserved_tag,
                self.surface_budget_mb,
            )
            self._reserved_mb = self.surface_budget_mb
        except Exception:
            logger.debug(
                "ZeroCopyFrameSource cam %s: media_codecs slot saturated (%s MB requested)",
                self.camera_id,
                self.surface_budget_mb,
                exc_info=True,
            )

    def _verify_gstreamer_nvmm_dlpack(self) -> bool:
        """Verify Jetson NVMM EGL/DLPack runtime availability on this host."""
        return bool(
            self.caps.is_jetson
            and self.caps.has_gstreamer_nvmm
            and self.caps.has_gstreamer_nvmm_dlpack
            and self.caps.has_cuda
        )

    def _open_capture_handle(self) -> Any:
        if self._capture_factory is not None:
            return self._capture_factory(self.source_uri, self.source_type)
        from sentinel.inference.capture import open_video_capture

        return open_video_capture(self.source_uri, self.source_type)

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"ZeroCopyFrameSource for camera {self.camera_id} is closed")
        self._reserve_budget()
        if self._iter is not None:
            return
        try:
            if self._frame_generator is not None:
                self._iter = iter(self._frame_generator())
                return
            if self.backend == "pynvvideocodec":
                if self.caps.has_pynvvideocodec and not self.caps.is_jetson:
                    self._iter = self._iter_pynvvideocodec()
                    return
                logger.warning(
                    "Camera %s: pynvvideocodec unavailable on host; failing over to ffmpeg_pinned",
                    self.camera_id,
                )
                self.stats.mark_fallback(
                    "ffmpeg_pinned", status_detail="pynvvideocodec_unavailable_on_host"
                )
                self._iter = self._iter_ffmpeg_pinned()
                return
            if self.backend == "nvjpeg":
                self._iter = self._iter_nvjpeg()
                return
            if self.backend == "gstreamer_nvmm_dlpack":
                if self._verify_gstreamer_nvmm_dlpack():
                    self._iter = self._iter_gstreamer_nvmm_dlpack()
                    return
                logger.warning(
                    "Camera %s: gstreamer_nvmm_dlpack unavailable on host; failing over to ffmpeg_pinned",
                    self.camera_id,
                )
                self.stats.mark_fallback(
                    "ffmpeg_pinned", status_detail="unavailable_on_host"
                )
                self._iter = self._iter_ffmpeg_pinned()
                return
            if self.backend == "opencv_cpu":
                self.stats.mark_fallback("opencv_cpu", status_detail="explicit_cpu_decode")
                self._iter = self._iter_opencv_cpu()
                return
            # Explicit ffmpeg_pinned path (pinned host staging -> async H2D).
            self.stats.mark_fallback("ffmpeg_pinned")
            self._iter = self._iter_ffmpeg_pinned()
        except Exception:
            self.close()
            raise

    def _iter_pynvvideocodec(self) -> Iterator[CapturedGPUFrame]:  # pragma: no cover - hardware only
        import PyNvVideoCodec as nvc  # type: ignore[import-not-found]

        demuxer = nvc.CreateDemuxer(self.source_uri)
        decoder = nvc.CreateDecoder(
            gpuid=self.device_index,
            codec=demuxer.GetNvCodecId(),
            cudacontext=0,
            cudastream=0,
            usedevicememory=True,
            maxnumdecodesurfaces=self.nvdec_max_surfaces,
        )
        self._pynv_demuxer = demuxer
        self._pynv_decoder = decoder
        for packet in demuxer:
            raw_pkt = bytes(packet.Data()) if hasattr(packet, "Data") else b""
            annexb = [raw_pkt] if raw_pkt else []
            for surface in decoder.Decode(packet):
                self._seq += 1
                rgb_chw = dlpack_surface_to_rgb_chw(surface, pix_fmt="nv12")
                # Keep decoded surface strictly on GPU; host BGR is materialized lazily on demand.
                yield CapturedGPUFrame(
                    frame=None,
                    seq=self._seq,
                    ts=time.time(),
                    monotonic_pts_ns=time.monotonic_ns(),
                    gpu_rgb_chw=rgb_chw,
                    annexb_packets=annexb,
                    qp_hint=26.0,
                    backend_used="pynvvideocodec",
                    transfer_stats=self.stats,
                )
                annexb = []
                del rgb_chw

    def _iter_gstreamer_nvmm_dlpack(
        self,
    ) -> Iterator[CapturedGPUFrame]:  # pragma: no cover - Jetson hardware only
        import gi  # type: ignore[import-not-found]

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # type: ignore[import-not-found]
        from sentinel.inference.deepstream import DeepStreamPipelineBuilder

        if not Gst.is_initialized():
            Gst.init(None)
        if self.source_type == "usb" and self.source_uri.startswith("/dev/video"):
            pipeline_desc = DeepStreamPipelineBuilder.build_v4l2_pipeline(
                device_path=self.source_uri
            )
        else:
            pipeline_desc = DeepStreamPipelineBuilder.build_rtsp_pipeline(
                self.source_uri, use_nvmm=True
            )
        pipeline = Gst.parse_launch(pipeline_desc)
        sink = pipeline.get_by_name("sink") or pipeline.get_by_name("appsink0")
        if sink is None:
            self.stats.mark_fallback("ffmpeg_pinned", status_detail="unavailable_on_host")
            yield from self._iter_ffmpeg_pinned()
            return
        pipeline.set_state(Gst.State.PLAYING)
        try:
            while not self._closed:
                sample = sink.emit("try-pull-sample", 250_000_000)
                if sample is None:
                    continue
                buf = sample.get_buffer()
                if not hasattr(buf, "__dlpack__"):
                    self.stats.mark_fallback(
                        "ffmpeg_pinned", status_detail="unavailable_on_host"
                    )
                    yield from self._iter_ffmpeg_pinned()
                    return
                self._seq += 1
                rgb_chw = dlpack_surface_to_rgb_chw(buf, pix_fmt="rgba")
                yield CapturedGPUFrame(
                    frame=None,
                    seq=self._seq,
                    ts=time.time(),
                    monotonic_pts_ns=time.monotonic_ns(),
                    gpu_rgb_chw=rgb_chw,
                    backend_used="gstreamer_nvmm_dlpack",
                    transfer_stats=self.stats,
                )
        finally:
            pipeline.set_state(Gst.State.NULL)

    def _iter_jpeg_packets(self) -> Iterable[bytes] | None:
        if self._jpeg_packet_source is not None:
            return self._jpeg_packet_source()
        path = Path(self.source_uri)
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".mjpg", ".mjpeg"}:
            return [path.read_bytes()]
        return None

    def _decode_jpeg_gpu(self, jpeg_bytes: bytes) -> Any:
        import torch

        raw = torch.frombuffer(bytearray(jpeg_bytes), dtype=torch.uint8)
        if self._nvjpeg_decode_fn is not None:
            return self._nvjpeg_decode_fn(raw)
        if not torch.cuda.is_available():
            raise RuntimeError("CUDA device unavailable for torchvision nvJPEG decode")
        import torchvision.io as tvio  # type: ignore[import-not-found]

        return tvio.decode_jpeg(
            raw,
            mode=tvio.ImageReadMode.RGB,
            device=f"cuda:{self.device_index}",
        )

    def _decode_jpeg_cpu_fallback(self, jpeg_bytes: bytes) -> tuple[Any, Any]:
        import numpy as np
        import torch

        arr: Any = None
        try:
            import cv2

            buf = np.frombuffer(jpeg_bytes, dtype=np.uint8)
            arr = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        except Exception:
            arr = None
        if arr is None:
            import torchvision.io as tvio  # type: ignore[import-not-found]

            raw = torch.frombuffer(bytearray(jpeg_bytes), dtype=torch.uint8)
            rgb_cpu = tvio.decode_jpeg(raw, mode=tvio.ImageReadMode.RGB, device="cpu")
            arr = rgb_cpu[[2, 1, 0]].permute(1, 2, 0).contiguous().numpy()
        arr = np.ascontiguousarray(arr, dtype=np.uint8)
        rgb_chw = self._host_bgr_to_gpu_or_tensor(arr)
        return arr, rgb_chw

    def _iter_nvjpeg(self) -> Iterator[CapturedGPUFrame]:
        packets = self._iter_jpeg_packets()
        if packets is None:
            logger.info(
                "Camera %s: nvjpeg requested without JPEG packet source; falling back to ffmpeg_pinned",
                self.camera_id,
            )
            self.stats.mark_fallback(
                "ffmpeg_pinned", status_detail="nvjpeg_no_jpeg_stream_fallback"
            )
            yield from self._iter_ffmpeg_pinned()
            return

        can_try_gpu = bool(self._nvjpeg_decode_fn is not None or self.caps.has_nvjpeg)
        for jpeg_bytes in packets:
            if self._closed:
                break
            if not jpeg_bytes:
                continue
            self._seq += 1
            if can_try_gpu:
                try:
                    rgb_chw = self._decode_jpeg_gpu(jpeg_bytes)
                    yield CapturedGPUFrame(
                        frame=None,
                        seq=self._seq,
                        ts=time.time(),
                        monotonic_pts_ns=time.monotonic_ns(),
                        gpu_rgb_chw=rgb_chw,
                        backend_used="nvjpeg",
                        transfer_stats=self.stats,
                    )
                    continue
                except Exception:
                    logger.warning(
                        "Camera %s: nvjpeg GPU decode unavailable (%s); falling back to host decode",
                        self.camera_id,
                        self.source_type,
                        exc_info=True,
                    )
                    can_try_gpu = False
            arr, rgb_chw = self._decode_jpeg_cpu_fallback(jpeg_bytes)
            self.stats.mark_fallback(
                "ffmpeg_pinned", status_detail="nvjpeg_unavailable_fallback"
            )
            self.stats.record_h2d_copy(int(arr.nbytes), increment_frame=True)
            yield CapturedGPUFrame(
                frame=arr,
                seq=self._seq,
                ts=time.time(),
                monotonic_pts_ns=time.monotonic_ns(),
                gpu_rgb_chw=rgb_chw,
                backend_used="ffmpeg_pinned",
                transfer_stats=self.stats,
                _record_in_stats=False,
            )

    def _host_bgr_to_gpu_or_tensor(self, cpu_bgr: Any) -> Any:
        """Stage a contiguous host BGR frame via pinned memory -> async H2D when CUDA is present."""
        import numpy as np
        import torch

        arr = np.ascontiguousarray(cpu_bgr, dtype=np.uint8)
        host_bgr = torch.from_numpy(arr)
        if torch.cuda.is_available():
            try:
                pinned = host_bgr.pin_memory()
                gpu_bgr = pinned.to(
                    device=f"cuda:{self.device_index}", non_blocking=True
                )
                return gpu_bgr.permute(2, 0, 1)[[2, 1, 0]].contiguous()
            except RuntimeError:
                logger.debug(
                    "Camera %s: CUDA pinned H2D upload failed; keeping host tensor",
                    self.camera_id,
                    exc_info=True,
                )
        return host_bgr.permute(2, 0, 1)[[2, 1, 0]].contiguous()

    def _iter_ffmpeg_pinned(self) -> Iterator[CapturedGPUFrame]:
        import numpy as np

        cap = self._open_capture_handle()
        self._capture = cap
        if cap is None or not cap.isOpened():
            if cap is not None:
                cap.release()
            self._capture = None
            return
        try:
            while not self._closed:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                arr = np.ascontiguousarray(frame, dtype=np.uint8)
                rgb_chw = self._host_bgr_to_gpu_or_tensor(arr)
                self._seq += 1
                self.stats.record_h2d_copy(int(arr.nbytes), increment_frame=True)
                yield CapturedGPUFrame(
                    frame=arr,
                    seq=self._seq,
                    ts=time.time(),
                    monotonic_pts_ns=time.monotonic_ns(),
                    gpu_rgb_chw=rgb_chw,
                    backend_used="ffmpeg_pinned",
                    transfer_stats=self.stats,
                    _record_in_stats=False,
                )
        finally:
            try:
                cap.release()
            except Exception:
                logger.debug("Camera %s ffmpeg_pinned capture release failed", self.camera_id, exc_info=True)
            if self._capture is cap:
                self._capture = None

    def _iter_opencv_cpu(self) -> Iterator[CapturedGPUFrame]:
        import numpy as np

        cap = self._open_capture_handle()
        self._capture = cap
        if cap is None or not cap.isOpened():
            if cap is not None:
                cap.release()
            self._capture = None
            return
        try:
            while not self._closed:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                arr = np.ascontiguousarray(frame, dtype=np.uint8)
                self._seq += 1
                self.stats.record_h2d_copy(int(arr.nbytes), increment_frame=True)
                yield CapturedGPUFrame(
                    frame=arr,
                    seq=self._seq,
                    ts=time.time(),
                    monotonic_pts_ns=time.monotonic_ns(),
                    gpu_rgb_chw=None,
                    backend_used="opencv_cpu",
                    transfer_stats=self.stats,
                    _record_in_stats=False,
                )
        finally:
            try:
                cap.release()
            except Exception:
                logger.debug("Camera %s opencv_cpu capture release failed", self.camera_id, exc_info=True)
            if self._capture is cap:
                self._capture = None

    @property
    def can_reconnect(self) -> bool:
        """Return True for live camera/RTSP sources (False for injected finite generators)."""
        return self._frame_generator is None and self._jpeg_packet_source is None

    def reset_stream(self) -> None:
        """Reset an exhausted/failed live capture iterator so the next read reconnects."""
        if self._closed:
            return
        if self._iter is not None and hasattr(self._iter, "close"):
            try:
                self._iter.close()
            except Exception:
                logger.debug(
                    "ZeroCopyFrameSource cam %s iterator reset close failed",
                    self.camera_id,
                    exc_info=True,
                )
        if self._capture is not None:
            try:
                self._capture.release()
            except Exception:
                logger.debug(
                    "ZeroCopyFrameSource cam %s capture reset release failed",
                    self.camera_id,
                    exc_info=True,
                )
        self._iter = None
        self._capture = None
        self._pynv_decoder = None
        self._pynv_demuxer = None

    def read_next(
        self,
        *,
        on_annexb_packet: Callable[[bytes], Any] | None = None,
    ) -> CapturedGPUFrame | None:
        """Read next frame, account stats cleanly, and emit any Annex-B packets."""
        self._ensure_open()
        if self._iter is None:
            return None
        try:
            frame = next(self._iter)
        except StopIteration:
            return None

        if getattr(frame, "transfer_stats", None) is not self.stats:
            object.__setattr__(frame, "transfer_stats", self.stats)
            backend_name = str(getattr(frame, "backend_used", self.backend)).strip().lower()
            is_gpu_zero = (
                getattr(frame, "gpu_rgb_chw", None) is not None
                and getattr(frame, "_cpu_bgr", None) is None
                and backend_name not in _HOST_FALLBACK_BACKENDS
            )
            if is_gpu_zero:
                self.stats.record_gpu_frame(is_zero_copy=True)
            else:
                cpu_arr = getattr(frame, "_cpu_bgr", None)
                if (
                    cpu_arr is not None
                    and backend_name in _HOST_FALLBACK_BACKENDS
                    and hasattr(cpu_arr, "nbytes")
                ):
                    self.stats.record_h2d_copy(int(cpu_arr.nbytes), increment_frame=True)
                else:
                    self.stats.record_host_frame()

        if on_annexb_packet is not None and getattr(frame, "annexb_packets", None):
            for pkt in frame.annexb_packets:
                if pkt:
                    on_annexb_packet(pkt)
        return frame

    def close(self) -> None:
        """Release decoder handles and ALWAYS return reserved ``media_codecs`` VRAM."""
        if self._closed and self._reserved_mb == 0:
            return
        self._closed = True
        try:
            if self._iter is not None and hasattr(self._iter, "close"):
                try:
                    self._iter.close()
                except Exception:
                    logger.debug(
                        "ZeroCopyFrameSource cam %s iterator close failed",
                        self.camera_id,
                        exc_info=True,
                    )
            if self._capture is not None:
                try:
                    self._capture.release()
                except Exception:
                    logger.debug(
                        "ZeroCopyFrameSource cam %s capture release failed",
                        self.camera_id,
                        exc_info=True,
                    )
        finally:
            self._iter = None
            self._capture = None
            self._pynv_decoder = None
            self._pynv_demuxer = None
            if self.vram_ledger is not None and self._reserved_mb > 0:
                try:
                    self.vram_ledger.release(SLOT_MEDIA_CODECS, self._reserved_tag)
                finally:
                    self._reserved_mb = 0


def benchmark_decode_pipeline(
    frames_or_source: ZeroCopyFrameSource | Iterable[CapturedGPUFrame],
    *,
    warmup: int = 2,
    max_frames: int | None = None,
    consumer: Callable[[CapturedGPUFrame], Any] | None = None,
) -> dict[str, Any]:
    """Benchmark a decode source or frame iterable with exact D2H/H2D copy counts."""
    warmup_n = max(0, int(warmup))
    limit = None if max_frames is None else max(0, int(max_frames))

    def _frame_iter() -> Iterator[CapturedGPUFrame]:
        if isinstance(frames_or_source, ZeroCopyFrameSource):
            while True:
                item = frames_or_source.read_next()
                if item is None:
                    break
                yield item
        else:
            yield from frames_or_source

    seen_stats: dict[int, DecodeTransferStats] = {}
    if isinstance(frames_or_source, ZeroCopyFrameSource):
        seen_stats[id(frames_or_source.stats)] = frames_or_source.stats

    total_frames = 0
    warmup_consumed = 0
    measured_frames = 0
    t_first = time.perf_counter()
    t_measure_start: float | None = None

    for frame in _frame_iter():
        if limit is not None and total_frames >= limit:
            break
        if total_frames == warmup_n:
            t_measure_start = time.perf_counter()
        if consumer is not None:
            consumer(frame)
        st = getattr(frame, "transfer_stats", None)
        if isinstance(st, DecodeTransferStats):
            seen_stats[id(st)] = st
        total_frames += 1
        if total_frames <= warmup_n:
            warmup_consumed += 1
        else:
            measured_frames += 1

    t_end = time.perf_counter()
    if measured_frames > 0 and t_measure_start is not None:
        elapsed_s = max(1e-9, t_end - t_measure_start)
        fps = measured_frames / elapsed_s
    else:
        elapsed_s = max(1e-9, t_end - t_first)
        fps = total_frames / elapsed_s if total_frames > 0 else 0.0

    if len(seen_stats) == 1:
        agg = next(iter(seen_stats.values())).to_dict()
    elif seen_stats:
        snapshots = [s.to_dict() for s in seen_stats.values()]
        frames_decoded = sum(int(s["frames_decoded"]) for s in snapshots)
        d2h = sum(int(s["d2h_bytes_copied"]) for s in snapshots)
        h2d = sum(int(s["h2d_bytes_copied"]) for s in snapshots)
        host_copies = sum(int(s["host_copies_count"]) for s in snapshots)
        zc_frames = sum(int(s["zero_copy_frames"]) for s in snapshots)
        modes = {s["decode_mode"] for s in snapshots}
        backends = [s["backend_selected"] for s in snapshots]
        if "host_copy_fallback" in modes or h2d > 0:
            decode_mode: DecodeMode = "host_copy_fallback"
            zc_active = False
        elif "gpu_lazy_d2h" in modes or d2h > 0 or host_copies > 0:
            decode_mode = "gpu_lazy_d2h"
            zc_active = False
        elif zc_frames > 0:
            decode_mode = "gpu_zero_copy"
            zc_active = True
        else:
            decode_mode = "host_copy_fallback"
            zc_active = False
        agg = {
            "frames_decoded": frames_decoded,
            "d2h_bytes_copied": d2h,
            "h2d_bytes_copied": h2d,
            "host_copies_count": host_copies,
            "zero_copy_frames": zc_frames,
            "decode_mode": decode_mode,
            "backend_selected": backends[0] if backends else "unknown",
            "zero_copy_active": zc_active,
            "status_detail": None,
        }
    else:
        agg = DecodeTransferStats(backend_selected="unknown").to_dict()

    denom = max(1, total_frames)
    return {
        "frames_total": total_frames,
        "warmup_frames": warmup_consumed,
        "measured_frames": measured_frames,
        "elapsed_s": round(elapsed_s, 6),
        "fps": round(fps, 2),
        "frames_decoded": agg["frames_decoded"],
        "d2h_bytes_copied": agg["d2h_bytes_copied"],
        "h2d_bytes_copied": agg["h2d_bytes_copied"],
        "host_copies_count": agg["host_copies_count"],
        "zero_copy_frames": agg["zero_copy_frames"],
        "decode_mode": agg["decode_mode"],
        "backend_selected": agg["backend_selected"],
        "zero_copy_active": agg["zero_copy_active"],
        "status_detail": agg["status_detail"],
        "d2h_bytes_per_frame": round(agg["d2h_bytes_copied"] / denom, 2),
        "h2d_bytes_per_frame": round(agg["h2d_bytes_copied"] / denom, 2),
    }
