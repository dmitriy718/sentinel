"""Cross-platform OpenCV camera capture helpers."""

from __future__ import annotations

import os

from sentinel.inference.deepstream import (
    DeepStreamPipelineBuilder,
    probe_deepstream_capabilities,
)


def usb_camera_spec(source_uri: str) -> tuple[int, str | None]:
    """Convert a device path/index and optional Windows backend hint."""
    backend = None
    if "@" in source_uri:
        source_uri, backend = source_uri.rsplit("@", 1)
        backend = backend.lower()
        if backend not in {"dshow", "msmf"}:
            raise ValueError("Unsupported Windows camera backend")
    if source_uri.startswith("/dev/video"):
        source_uri = source_uri.removeprefix("/dev/video")
    index = int(source_uri)
    if index < 0:
        raise ValueError("Camera index cannot be negative")
    return index, backend


def usb_camera_index(source_uri: str) -> int:
    """Backward-compatible helper returning only the OpenCV camera index."""
    return usb_camera_spec(source_uri)[0]


def _open_with_timeouts(source_uri: str | int, backend: int):
    import cv2

    if backend == cv2.CAP_V4L2 or (isinstance(source_uri, int) and os.name != "nt"):
        cap = cv2.VideoCapture(source_uri, backend)
        if cap.isOpened():
            return cap
        cap.release()

    parameters: list[int] = []
    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
        parameters.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000])
    if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
        parameters.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
    try:
        cap = cv2.VideoCapture(source_uri, backend, parameters)
        if cap.isOpened():
            return cap
        cap.release()
    except (TypeError, cv2.error, Exception):
        pass
    return cv2.VideoCapture(source_uri, backend)


def open_video_capture(
    source_uri: str,
    source_type: str,
    config=None,
):
    """Open a camera using hardware-accelerated DeepStream/GStreamer or native platform backend."""
    import cv2

    deepstream_enabled = False
    hw_accel = "auto"
    pipeline_override = None
    if config is not None:
        deepstream_enabled = getattr(config.inference, "deepstream_enabled", False)
        hw_accel = getattr(config.inference, "hardware_acceleration", "auto")
        pipeline_override = getattr(config.inference, "deepstream_pipeline_override", None)

    profile = probe_deepstream_capabilities()
    use_hw = (
        deepstream_enabled
        or hw_accel in {"deepstream", "gstreamer_nvmm"}
        or (hw_accel == "auto" and profile.has_nvmm)
    )

    if pipeline_override:
        return cv2.VideoCapture(pipeline_override, cv2.CAP_GSTREAMER)

    if source_type == "usb":
        if use_hw and profile.has_nvv4l2decoder and source_uri.startswith("/dev/video"):
            gst = DeepStreamPipelineBuilder.build_v4l2_pipeline(device_path=source_uri)
            cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
            if cap.isOpened():
                return cap
            cap.release()

        index, backend_hint = usb_camera_spec(source_uri)
        if os.name != "nt":
            return _open_with_timeouts(index, cv2.CAP_V4L2)

        backends = {
            "dshow": cv2.CAP_DSHOW,
            "msmf": cv2.CAP_MSMF,
        }
        if backend_hint:
            return _open_with_timeouts(index, backends[backend_hint])
        # Existing camera records do not have a hint. DirectShow remains the
        # first choice, with Media Foundation as the laptop-camera fallback.
        capture = _open_with_timeouts(index, cv2.CAP_DSHOW)
        if capture.isOpened():
            return capture
        capture.release()
        return _open_with_timeouts(index, cv2.CAP_MSMF)

    if source_type == "rtsp":
        if use_hw and (profile.has_nvv4l2decoder or profile.has_nvmm):
            gst = DeepStreamPipelineBuilder.build_rtsp_pipeline(
                source_uri,
                use_nvmm=profile.has_nvmm,
            )
            cap = cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)
            if cap.isOpened():
                return cap
            cap.release()
        ffmpeg_threads = os.getenv("SENTINEL_FFMPEG_THREADS", "4")
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", f"rtsp_transport;tcp|threads;{ffmpeg_threads}")
        return _open_with_timeouts(source_uri, cv2.CAP_FFMPEG)

    if source_type == "csi":
        try:
            sensor_id = int(source_uri.removeprefix("csi://").removeprefix("/dev/video"))
        except ValueError:
            sensor_id = 0
        gst = DeepStreamPipelineBuilder.build_csi_pipeline(sensor_id=sensor_id)
        return cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)

    return cv2.VideoCapture(source_uri)
