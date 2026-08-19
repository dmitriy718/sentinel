"""NVIDIA DeepStream & GStreamer NVMM Zero-Copy Hardware Acceleration Pipeline.

Provides hardware-accelerated zero-copy video ingestion for NVIDIA Jetson
(Orin, Xavier, Nano) and discrete NVIDIA GPU systems using DeepStream 7.0 /
GStreamer NVMM (NVIDIA Memory Management) buffer architecture.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger("sentinel.inference.deepstream")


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
        depay = "rtph264depay ! h264parse" if codec == "h264" else (
            "rtph265depay ! h265parse" if codec == "h265" else (
                "decodebin"
            )
        )

        if use_nvmm:
            # NVIDIA Jetson NVMM zero-copy pipeline: nvv4l2decoder -> nvvidconv -> appsink
            if codec == "auto":
                return (
                    f"rtspsrc location={rtsp_uri} latency={latency_ms} buffer-mode=auto drop-on-latency=true ! "
                    f"decodebin ! "
                    f"nvvidconv ! "
                    f"video/x-raw, width={width}, height={height}, format={output_format} ! "
                    f"appsink drop=true max-buffers=2 sync=false"
                )
            decoder = "nvv4l2decoder enable-max-performance=1 drop-frame-interval=0"
            return (
                f"rtspsrc location={rtsp_uri} latency={latency_ms} buffer-mode=auto drop-on-latency=true ! "
                f"{depay} ! "
                f"{decoder} ! "
                f"video/x-raw(memory:NVMM) ! "
                f"nvvidconv ! "
                f"video/x-raw, width={width}, height={height}, format={output_format} ! "
                f"appsink drop=true max-buffers=2 sync=false"
            )

        # Standard CPU/FFmpeg fallback GStreamer pipeline
        return (
            f"rtspsrc location={rtsp_uri} latency={latency_ms} ! "
            f"decodebin ! "
            f"videoconvert ! "
            f"video/x-raw, format={output_format} ! "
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
        return (
            f"nvarguscamerasrc sensor-id={sensor_id} ! "
            f"video/x-raw(memory:NVMM), width={width}, height={height}, format=NV12, framerate={fps}/1 ! "
            f"nvvidconv ! "
            f"video/x-raw, width={width}, height={height}, format={output_format} ! "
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
        if use_mjpeg:
            return (
                f"v4l2src device={device_path} ! "
                f"image/jpeg, width={width}, height={height}, framerate={fps}/1 ! "
                f"nvv4l2decoder mjpeg=1 ! "
                f"nvvidconv ! "
                f"video/x-raw, width={width}, height={height}, format={output_format} ! "
                f"appsink drop=true max-buffers=2 sync=false"
            )
        return (
            f"v4l2src device={device_path} ! "
            f"video/x-raw, width={width}, height={height}, framerate={fps}/1 ! "
            f"nvvidconv ! "
            f"video/x-raw, format={output_format} ! "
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
        return (
            f"filesrc location={file_path} ! "
            f"qtdemux ! "
            f"h264parse ! "
            f"nvv4l2decoder ! "
            f"nvvidconv ! "
            f"video/x-raw, width={width}, height={height}, format={output_format} ! "
            f"appsink drop=true max-buffers=2 sync=false"
        )
