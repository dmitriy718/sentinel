"""Cross-platform OpenCV camera capture helpers."""

from __future__ import annotations

import os


def usb_camera_index(source_uri: str) -> int:
    """Convert a Linux device path or Windows index to an OpenCV index."""
    if source_uri.startswith("/dev/video"):
        source_uri = source_uri.removeprefix("/dev/video")
    return int(source_uri)


def open_video_capture(source_uri: str, source_type: str):
    """Open a camera using the native backend for the current platform."""
    import cv2

    if source_type == "usb":
        index = usb_camera_index(source_uri)
        backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_V4L2
        return cv2.VideoCapture(index, backend)

    if source_type == "rtsp":
        return cv2.VideoCapture(source_uri)

    if source_type == "csi":
        gst = (
            "nvarguscamerasrc ! "
            "video/x-raw(memory:NVMM),width=1920,height=1080,framerate=30/1 ! "
            "nvvideoconvert ! video/x-raw,format=BGRx ! "
            "videoconvert ! video/x-raw,format=BGR ! appsink drop=1"
        )
        return cv2.VideoCapture(gst, cv2.CAP_GSTREAMER)

    return cv2.VideoCapture(source_uri)
