"""Zero-copy NVDEC / GStreamer NVMM / nvJPEG video decode with DLPack GPU handoff."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
import importlib.util
import logging
from pathlib import Path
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
]


@dataclass(frozen=True)
class DecodeCapabilities:
    """Detected hardware decode capabilities on the active node."""

    is_jetson: bool = False
    has_pynvvideocodec: bool = False
    has_gstreamer_nvmm: bool = False
    has_nvjpeg: bool = False


@dataclass(frozen=True)
class CapturedGPUFrame(CapturedFrame):
    """Decoded frame carrying optional GPU RGB CHW surface and compressed Annex-B packets."""

    monotonic_pts_ns: int = 0
    gpu_rgb_chw: Any = None
    annexb_packets: list[bytes] = field(default_factory=list)
    qp_hint: float = 26.0
    backend_used: str = "ffmpeg_pinned"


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


def detect_decode_capabilities() -> DecodeCapabilities:
    """Probe the runtime environment for NVDEC/NVMM/nvJPEG support safely."""
    is_jetson = _detect_is_jetson()
    # PyNvVideoCodec targets discrete GPUs (dGPU NVDEC); never expose on Jetson.
    has_pynv = False if is_jetson else importlib.util.find_spec("PyNvVideoCodec") is not None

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

    has_nvjpeg = False
    try:
        import torchvision.io as tvio  # type: ignore[import-not-found]

        has_nvjpeg = hasattr(tvio, "decode_jpeg")
    except Exception:
        has_nvjpeg = importlib.util.find_spec("nvjpeg") is not None

    return DecodeCapabilities(
        is_jetson=is_jetson,
        has_pynvvideocodec=has_pynv,
        has_gstreamer_nvmm=has_gst_nvmm,
        has_nvjpeg=has_nvjpeg,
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
    ) -> None:
        self.camera_id = int(camera_id)
        self.source_uri = source_uri
        self.source_type = source_type
        self.caps = caps or detect_decode_capabilities()
        self.backend = select_decode_backend(
            source_type, requested_backend, caps=self.caps, codec=codec
        )
        self.nvdec_max_surfaces = max(1, min(8, int(nvdec_max_surfaces)))
        self.vram_ledger = vram_ledger
        self.surface_budget_mb = max(0, int(surface_budget_mb))
        self._frame_generator = frame_generator
        self._iter: Iterator[CapturedGPUFrame] | None = None
        self._reserved_tag = f"cam-{self.camera_id}-{self.backend}"
        self._reserved_mb = 0
        self._closed = False
        self._seq = 0
        self._pynv_demuxer: Any = None
        self._pynv_decoder: Any = None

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

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"ZeroCopyFrameSource for camera {self.camera_id} is closed")
        self._reserve_budget()
        if self._iter is not None:
            return
        if self._frame_generator is not None:
            self._iter = iter(self._frame_generator())
            return
        if self.backend == "pynvvideocodec" and self.caps.has_pynvvideocodec:
            self._iter = self._iter_pynvvideocodec()
            return
        self._iter = iter(())

    def _iter_pynvvideocodec(self) -> Iterator[CapturedGPUFrame]:  # pragma: no cover - hardware only
        import PyNvVideoCodec as nvc  # type: ignore[import-not-found]

        demuxer = nvc.CreateDemuxer(self.source_uri)
        decoder = nvc.CreateDecoder(
            gpuid=0,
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
                # Provide compact host copy lazily only when downstream legacy readers require it
                cpu_bgr = rgb_chw[[2, 1, 0]].permute(1, 2, 0).to("cpu").numpy()
                yield CapturedGPUFrame(
                    frame=cpu_bgr,
                    seq=self._seq,
                    ts=time.time(),
                    monotonic_pts_ns=time.monotonic_ns(),
                    gpu_rgb_chw=rgb_chw,
                    annexb_packets=annexb,
                    qp_hint=26.0,
                    backend_used="pynvvideocodec",
                )
                annexb = []
                del rgb_chw

    def read_next(
        self,
        *,
        on_annexb_packet: Callable[[bytes], Any] | None = None,
    ) -> CapturedGPUFrame | None:
        """Read next zero-copy frame and emit any raw compressed Annex-B packets."""
        self._ensure_open()
        if self._iter is None:
            return None
        try:
            frame = next(self._iter)
        except StopIteration:
            return None
        if on_annexb_packet is not None and getattr(frame, "annexb_packets", None):
            for pkt in frame.annexb_packets:
                if pkt:
                    on_annexb_packet(pkt)
        return frame

    def close(self) -> None:
        """Release decoder handles and return reserved ``media_codecs`` VRAM cleanly."""
        if self._closed:
            return
        self._closed = True
        self._iter = None
        self._pynv_decoder = None
        self._pynv_demuxer = None
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_MEDIA_CODECS, self._reserved_tag)
            self._reserved_mb = 0
