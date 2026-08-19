"""Tests for DeepStream & GStreamer NVMM zero-copy hardware acceleration."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


from sentinel.config import SentinelConfig
from sentinel.inference.capture import open_video_capture
from sentinel.inference.deepstream import (
    DeepStreamPipelineBuilder,
    HardwareAccelerationProfile,
    probe_deepstream_capabilities,
)


def test_deepstream_probe_capabilities_structure():
    """Verify hardware profile probe returns valid typing and structure."""
    profile = probe_deepstream_capabilities()
    assert isinstance(profile, HardwareAccelerationProfile)
    assert isinstance(profile.is_jetson, bool)
    assert isinstance(profile.has_nvmm, bool)
    assert isinstance(profile.has_deepstream, bool)
    assert isinstance(profile.has_nvv4l2decoder, bool)
    assert profile.recommended_backend in {
        "deepstream",
        "gstreamer_nvmm",
        "opencv_native",
        "cpu",
    }
    assert isinstance(profile.description, str)


def test_build_rtsp_pipeline_with_nvmm():
    """Verify NVMM hardware decoding pipeline for RTSP H.264 / H.265."""
    pipeline_h264 = DeepStreamPipelineBuilder.build_rtsp_pipeline(
        "rtsp://192.168.1.100:554/stream1",
        codec="h264",
        use_nvmm=True,
        width=1920,
        height=1080,
        fps=30,
        latency_ms=100,
    )
    assert "rtspsrc location=rtsp://192.168.1.100:554/stream1" in pipeline_h264
    assert "latency=100" in pipeline_h264
    assert "rtph264depay ! h264parse" in pipeline_h264
    assert "nvv4l2decoder" in pipeline_h264
    assert "video/x-raw(memory:NVMM)" in pipeline_h264
    assert "nvvidconv" in pipeline_h264
    assert "appsink" in pipeline_h264


def test_build_rtsp_pipeline_fallback():
    """Verify standard GStreamer fallback when NVMM is not present."""
    pipeline_fallback = DeepStreamPipelineBuilder.build_rtsp_pipeline(
        "rtsp://192.168.1.100:554/stream1",
        use_nvmm=False,
    )
    assert "rtspsrc location=rtsp://192.168.1.100:554/stream1" in pipeline_fallback
    assert "decodebin" in pipeline_fallback
    assert "videoconvert" in pipeline_fallback
    assert "appsink" in pipeline_fallback


def test_build_csi_pipeline():
    """Verify CSI ISP pipeline using nvarguscamerasrc."""
    pipeline_csi = DeepStreamPipelineBuilder.build_csi_pipeline(
        sensor_id=1,
        width=1280,
        height=720,
        fps=60,
    )
    assert "nvarguscamerasrc sensor-id=1" in pipeline_csi
    assert "video/x-raw(memory:NVMM), width=1280, height=720" in pipeline_csi
    assert "framerate=60/1" in pipeline_csi
    assert "nvvidconv" in pipeline_csi
    assert "appsink" in pipeline_csi


def test_build_v4l2_pipeline():
    """Verify USB V4L2 MJPEG and raw pipelines."""
    pipeline_mjpeg = DeepStreamPipelineBuilder.build_v4l2_pipeline(
        device_path="/dev/video2",
        use_mjpeg=True,
    )
    assert "v4l2src device=/dev/video2" in pipeline_mjpeg
    assert "nvv4l2decoder mjpeg=1" in pipeline_mjpeg
    assert "nvvidconv" in pipeline_mjpeg

    pipeline_raw = DeepStreamPipelineBuilder.build_v4l2_pipeline(
        device_path="/dev/video0",
        use_mjpeg=False,
    )
    assert "v4l2src device=/dev/video0" in pipeline_raw
    assert "nvvidconv" in pipeline_raw


def test_build_file_pipeline():
    """Verify video file hardware replay pipeline."""
    pipeline_file = DeepStreamPipelineBuilder.build_file_pipeline("/mnt/data/test.mp4")
    assert "filesrc location=/mnt/data/test.mp4" in pipeline_file
    assert "qtdemux" in pipeline_file
    assert "h264parse" in pipeline_file
    assert "nvv4l2decoder" in pipeline_file


@patch("cv2.VideoCapture")
def test_open_video_capture_with_deepstream_rtsp(mock_video_capture):
    """Verify open_video_capture builds DeepStream GStreamer pipeline when enabled."""
    config = SentinelConfig(
        inference={
            "deepstream_enabled": True,
            "hardware_acceleration": "deepstream",
        }
    )

    mock_cap = MagicMock()
    mock_cap.isOpened.return_value = True
    mock_video_capture.return_value = mock_cap

    with patch(
        "sentinel.inference.capture.probe_deepstream_capabilities",
        return_value=HardwareAccelerationProfile(
            is_jetson=True,
            has_nvmm=True,
            has_deepstream=True,
            has_nvv4l2decoder=True,
            has_nvvidconv=True,
            recommended_backend="deepstream",
            description="Jetson DeepStream",
        ),
    ):
        cap = open_video_capture("rtsp://cam1.local:554/live", "rtsp", config=config)
        assert cap.isOpened()
        assert mock_video_capture.called
        call_args = mock_video_capture.call_args[0]
        # Must be called with GStreamer launch string and CAP_GSTREAMER
        assert "rtspsrc" in call_args[0]
        assert "nvvidconv" in call_args[0]
        assert "appsink" in call_args[0]


@patch("cv2.VideoCapture")
def test_open_video_capture_pipeline_override(mock_video_capture):
    """Verify manual GStreamer pipeline override takes precedence."""
    config = SentinelConfig(
        inference={
            "deepstream_pipeline_override": "videotestsrc ! appsink",
        }
    )
    open_video_capture("rtsp://cam1.local:554/live", "rtsp", config=config)
    assert mock_video_capture.called
    assert mock_video_capture.call_args[0][0] == "videotestsrc ! appsink"
