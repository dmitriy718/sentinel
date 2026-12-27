"""NVIDIA DeepStream & GStreamer NVMM Zero-Copy Hardware Acceleration Pipeline.

Provides hardware-accelerated zero-copy video ingestion for NVIDIA Jetson
(Orin, Xavier, Nano) and discrete NVIDIA GPU systems using DeepStream 7.0 /
GStreamer NVMM (NVIDIA Memory Management) buffer architecture.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

logger = logging.getLogger("sentinel.inference.deepstream")

_ALLOWED_OUTPUT_FORMATS = frozenset({"BGR", "RGB", "NV12", "RGBA", "BGRA", "I420", "GRAY8"})
_ALLOWED_RTSP_SCHEMES = frozenset({"rtsp", "rtsps"})
_V4L2_DEVICE_RE = re.compile(r"^/dev/video[0-9]{1,4}$")
_GST_FORBIDDEN_CHARS = frozenset("!\"'`$;|&<>\\")


def _reject_gst_injection(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid {field_name}: must be a non-empty string")
    for ch in value:
        code = ord(ch)
        if code < 0x20 or code == 0x7F or ch.isspace() or ch in _GST_FORBIDDEN_CHARS:
            raise ValueError(
                f"Invalid {field_name}: forbidden character detected"
            )
    return value


def _validate_output_format(output_format: str) -> str:
    fmt = _reject_gst_injection(output_format, field_name="output_format")
    if fmt not in _ALLOWED_OUTPUT_FORMATS:
        raise ValueError(
            f"Unsupported output_format {fmt!r}; expected one of {sorted(_ALLOWED_OUTPUT_FORMATS)}"
        )
    return fmt


def _validate_rtsp_uri(rtsp_uri: str) -> str:
    uri = _reject_gst_injection(rtsp_uri, field_name="rtsp_uri")
    parsed = urlsplit(uri)
    if parsed.scheme.lower() not in _ALLOWED_RTSP_SCHEMES or not parsed.hostname:
        raise ValueError(
            "Invalid rtsp_uri: scheme must be rtsp or rtsps with a valid hostname"
        )
    return uri


def _validate_v4l2_device(device_path: str) -> str:
    dev = _reject_gst_injection(device_path, field_name="device_path")
    if not _V4L2_DEVICE_RE.fullmatch(dev):
        raise ValueError(
            f"Invalid device_path {dev!r}: expected /dev/video<N>"
        )
    return dev


def _validate_file_path(file_path: str) -> str:
    path_str = _reject_gst_injection(file_path, field_name="file_path")
    if ".." in Path(path_str).parts:
        raise ValueError("Invalid file_path: parent directory traversal forbidden")
    return path_str


def _validate_positive_int(value: int, *, field_name: str, minimum: int = 1, maximum: int = 16384) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not (minimum <= value <= maximum):
        raise ValueError(
            f"Invalid {field_name}: expected integer in [{minimum}, {maximum}]"
        )
    return value


@dataclass(frozen=True)
class HardwareAccelerationProfile:
    """Hardware decoding and memory management profile."""

    is_jetson: bool
    has_nvmm: bool
    has_deepstream: bool
    has_nvv4l2decoder: bool
    has_nvvidconv: bool
    recommended_backend: Literal["deepstream", "gstreamer_nvmm", "opencv_native", "cpu"]
    description: str


def probe_deepstream_capabilities() -> HardwareAccelerationProfile:
    """Probe system for NVIDIA DeepStream 7.x, Jetson NVMM, and hardware codecs."""
    # Check for Jetson platform via Tegra release or device-tree model
    is_jetson = False
    if os.path.exists("/etc/nv_tegra_release"):
        is_jetson = True
    elif os.path.exists("/proc/device-tree/model"):
        try:
            model = Path("/proc/device-tree/model").read_text(encoding="utf-8", errors="ignore").lower()
            if "jetson" in model or "tegra" in model or "orin" in model or "xavier" in model:
                is_jetson = True
        except OSError:
            pass

    # Check for DeepStream binaries and libraries
    has_deepstream = False
    if shutil.which("deepstream-app") is not None:
        has_deepstream = True
    elif os.path.exists("/opt/nvidia/deepstream/deepstream"):
        has_deepstream = True

    # Check GStreamer plugin availability via gst-inspect-1.0
    has_nvv4l2decoder = False
    has_nvvidconv = False
    has_nvmm = is_jetson

    if shutil.which("gst-inspect-1.0") is not None:
        try:
            res_dec = subprocess.run(
                ["gst-inspect-1.0", "nvv4l2decoder"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            has_nvv4l2decoder = res_dec.returncode == 0
        except (subprocess.SubprocessError, OSError):
            has_nvv4l2decoder = False

        try:
            res_conv = subprocess.run(
                ["gst-inspect-1.0", "nvvidconv"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            has_nvvidconv = res_conv.returncode == 0
        except (subprocess.SubprocessError, OSError):
            has_nvvidconv = False

    # Determine recommended backend
    if is_jetson and (has_deepstream or (has_nvv4l2decoder and has_nvvidconv)):
        backend = "deepstream" if has_deepstream else "gstreamer_nvmm"
        description = "NVIDIA Jetson NVMM hardware-accelerated zero-copy pipeline"
    elif has_nvv4l2decoder:
        backend = "gstreamer_nvmm"
        description = "NVIDIA GStreamer NVDEC hardware decode pipeline"
    else:
        backend = "opencv_native"
        description = "Standard OpenCV video capture (CPU decode with CUDA inference)"

    return HardwareAccelerationProfile(
        is_jetson=is_jetson,
        has_nvmm=has_nvmm,
        has_deepstream=has_deepstream,
        has_nvv4l2decoder=has_nvv4l2decoder,
        has_nvvidconv=has_nvvidconv,
        recommended_backend=backend,
        description=description,
    )


class DeepStreamPipelineBuilder:
    """Build optimized GStreamer / DeepStream launch strings for video ingestion."""

    @staticmethod
    def build_rtsp_pipeline(
        rtsp_uri: str,
        *,
        width: int = 1920,
        height: int = 1080,
        fps: int = 30,
        codec: Literal["h264", "h265", "auto"] = "auto",
        latency_ms: int = 150,
        output_format: str = "BGR",
        use_nvmm: bool = True,
    ) -> str:
        """Generate a low-latency RTSP ingestion pipeline with NVMM hardware decoding."""
        safe_uri = _validate_rtsp_uri(rtsp_uri)
        safe_fmt = _validate_output_format(output_format)
        safe_w = _validate_positive_int(width, field_name="width", maximum=8192)
        safe_h = _validate_positive_int(height, field_name="height", maximum=8192)
        _validate_positive_int(fps, field_name="fps", maximum=240)
        safe_latency = _validate_positive_int(latency_ms, field_name="latency_ms", minimum=0, maximum=10000)
        if codec not in {"h264", "h265", "auto"}:
            raise ValueError(f"Unsupported codec: {codec!r}")

        depay = "rtph264depay ! h264parse" if codec == "h264" else (
            "rtph265depay ! h265parse" if codec == "h265" else (
                "decodebin"
            )
        )

        if use_nvmm:
            # NVIDIA Jetson NVMM zero-copy pipeline: nvv4l2decoder -> nvvidconv -> appsink
            if codec == "auto":
                return (
                    f"rtspsrc location={safe_uri} latency={safe_latency} buffer-mode=auto drop-on-latency=true ! "
                    f"decodebin ! "
                    f"nvvidconv ! "
                    f"video/x-raw, width={safe_w}, height={safe_h}, format={safe_fmt} ! "
                    f"appsink drop=true max-buffers=2 sync=false"
                )
            decoder = "nvv4l2decoder enable-max-performance=1 drop-frame-interval=0"
            return (
                f"rtspsrc location={safe_uri} latency={safe_latency} buffer-mode=auto drop-on-latency=true ! "
                f"{depay} ! "
                f"{decoder} ! "
                f"video/x-raw(memory:NVMM) ! "
                f"nvvidconv ! "
                f"video/x-raw, width={safe_w}, height={safe_h}, format={safe_fmt} ! "
                f"appsink drop=true max-buffers=2 sync=false"
            )

        # Standard CPU/FFmpeg fallback GStreamer pipeline
        return (
            f"rtspsrc location={safe_uri} latency={safe_latency} ! "
            f"decodebin ! "
            f"videoconvert ! "
            f"video/x-raw, format={safe_fmt} ! "
            f"appsink drop=true max-buffers=2 sync=false"
        )

    @staticmethod
    def build_csi_pipeline(
        sensor_id: int = 0,
        *,
        width: int = 1920,
        height: int = 1080,
        fps: int = 30,
        output_format: str = "BGR",
    ) -> str:
        """Generate an ISP-accelerated CSI camera capture pipeline using nvarguscamerasrc."""
        safe_sensor = _validate_positive_int(sensor_id, field_name="sensor_id", minimum=0, maximum=64)
        safe_fmt = _validate_output_format(output_format)
        safe_w = _validate_positive_int(width, field_name="width", maximum=8192)
        safe_h = _validate_positive_int(height, field_name="height", maximum=8192)
        safe_fps = _validate_positive_int(fps, field_name="fps", maximum=240)
        return (
            f"nvarguscamerasrc sensor-id={safe_sensor} ! "
            f"video/x-raw(memory:NVMM), width={safe_w}, height={safe_h}, format=NV12, framerate={safe_fps}/1 ! "
            f"nvvidconv ! "
            f"video/x-raw, width={safe_w}, height={safe_h}, format={safe_fmt} ! "
            f"appsink drop=true max-buffers=2 sync=false"
        )

    @staticmethod
    def build_v4l2_pipeline(
        device_path: str = "/dev/video0",
        *,
        width: int = 1920,
        height: int = 1080,
        fps: int = 30,
        output_format: str = "BGR",
        use_mjpeg: bool = True,
    ) -> str:
        """Generate a hardware-accelerated V4L2 USB camera pipeline."""
        safe_dev = _validate_v4l2_device(device_path)
        safe_fmt = _validate_output_format(output_format)
        safe_w = _validate_positive_int(width, field_name="width", maximum=8192)
        safe_h = _validate_positive_int(height, field_name="height", maximum=8192)
        safe_fps = _validate_positive_int(fps, field_name="fps", maximum=240)
        if use_mjpeg:
            return (
                f"v4l2src device={safe_dev} ! "
                f"image/jpeg, width={safe_w}, height={safe_h}, framerate={safe_fps}/1 ! "
                f"nvv4l2decoder mjpeg=1 ! "
                f"nvvidconv ! "
                f"video/x-raw, width={safe_w}, height={safe_h}, format={safe_fmt} ! "
                f"appsink drop=true max-buffers=2 sync=false"
            )
        return (
            f"v4l2src device={safe_dev} ! "
            f"video/x-raw, width={safe_w}, height={safe_h}, framerate={safe_fps}/1 ! "
            f"nvvidconv ! "
            f"video/x-raw, format={safe_fmt} ! "
            f"appsink drop=true max-buffers=2 sync=false"
        )

    @staticmethod
    def build_file_pipeline(
        file_path: str,
        *,
        width: int = 1920,
        height: int = 1080,
        output_format: str = "BGR",
    ) -> str:
        """Generate a hardware-accelerated video file replay pipeline."""
        safe_file = _validate_file_path(file_path)
        safe_fmt = _validate_output_format(output_format)
        safe_w = _validate_positive_int(width, field_name="width", maximum=8192)
        safe_h = _validate_positive_int(height, field_name="height", maximum=8192)
        return (
            f"filesrc location={safe_file} ! "
            f"qtdemux ! "
            f"h264parse ! "
            f"nvv4l2decoder ! "
            f"nvvidconv ! "
            f"video/x-raw, width={safe_w}, height={safe_h}, format={safe_fmt} ! "
            f"appsink drop=true max-buffers=2 sync=false"
        )
