"""Cross-platform OpenCV camera capture helpers."""

from __future__ import annotations

import os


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


def _open_with_timeouts(source_uri: str, backend: int):
    import cv2

    parameters: list[int] = []
    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
        parameters.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 5000])
    if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
        parameters.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000])
    try:
        return cv2.VideoCapture(source_uri, backend, parameters)
    except (TypeError, cv2.error):
        return cv2.VideoCapture(source_uri, backend)


def open_video_capture(source_uri: str, source_type: str):
    """Open a camera using the native backend for the current platform."""
    import cv2

    if source_type == "usb":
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
        return _open_with_timeouts(source_uri, cv2.CAP_FFMPEG)

    if source_type == "csi":
        gst = (
            "nvarguscamerasrc ! "
            "video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
            "nvvideoconvert ! video/x-raw,format=BGRx ! "
            "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
        )
        return cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)

    return cv2.VideoCapture(source_uri)
