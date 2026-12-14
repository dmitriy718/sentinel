"""Unit tests for PreRollCircularBuffer and PreRollManager."""

import time
from sentinel.storage.circular_buffer import (
    BufferedFrame,
    PreRollCircularBuffer,
    PreRollManager,
)


def test_circular_buffer_capacity_and_eviction():
    # 5 frames capacity buffer
    buf = PreRollCircularBuffer(camera_id=1, duration_seconds=1.0, fps=5.0)
    assert buf.max_frames == 5

    frame_bytes = b"JPEG_DUMMY_FRAME_DATA_12345"
    for i in range(10):
        buf.push(frame_bytes=frame_bytes, timestamp=100.0 + i)

    # Deque must have exactly max_frames items
    assert len(buf._buffer) == 5

    # Telemetry should reflect 10 frames pushed and 5 frames evicted (flash wear saved)
    telemetry = buf.get_telemetry()
    assert telemetry["current_frame_count"] == 5
    assert telemetry["total_frames_pushed"] == 10
    assert telemetry["flash_writes_avoided_bytes"] == len(frame_bytes) * 5
    assert telemetry["flash_writes_avoided_mb"] >= 0.0


def test_circular_buffer_extraction():
    buf = PreRollCircularBuffer(camera_id=2, duration_seconds=5.0, fps=10.0)

    now = time.time()
    for i in range(20):
        buf.push(
            frame_bytes=f"frame_{i}".encode("utf-8"),
            timestamp=now - (20 - i) * 0.1,  # past 2 seconds of frames
            is_keyframe=(i % 10 == 0),
            metadata={"seq": i},
        )

    # Extract past 1 second of frames
    extracted = buf.get_preroll(duration_seconds=1.0)
    assert len(extracted) >= 5
    assert all(isinstance(f, BufferedFrame) for f in extracted)
    assert extracted[-1].metadata["seq"] == 19


def test_preroll_manager_multi_camera():
    manager = PreRollManager()

    f1 = manager.push_frame(camera_id=1, frame_bytes=b"cam1_frame", timestamp=time.time())
    f2 = manager.push_frame(camera_id=2, frame_bytes=b"cam2_frame", timestamp=time.time())

    assert f1.frame_index == 1
    assert f2.frame_index == 1

    extracted_cam1 = manager.extract_preroll(camera_id=1, duration_seconds=5.0)
    assert len(extracted_cam1) == 1
    assert extracted_cam1[0].data == b"cam1_frame"

    telemetry = manager.get_global_telemetry()
    assert telemetry["active_camera_buffers"] == 2
    assert telemetry["total_frames_in_ram"] == 2


def test_preroll_manager_telemetry_for_cameras_filters_buffers():
    manager = PreRollManager()
    manager.push_frame(camera_id=1, frame_bytes=b"a", timestamp=time.time())
    manager.push_frame(camera_id=2, frame_bytes=b"bb", timestamp=time.time())
    manager.push_frame(camera_id=2, frame_bytes=b"bb", timestamp=time.time())

    scoped = manager.get_telemetry_for_cameras([2, 99])
    assert scoped["active_camera_buffers"] == 1
    assert scoped["total_frames_in_ram"] == 2
    assert [c["camera_id"] for c in scoped["cameras"]] == [2]

    empty = manager.get_telemetry_for_cameras([])
    assert empty["active_camera_buffers"] == 0
    assert empty["cameras"] == []
