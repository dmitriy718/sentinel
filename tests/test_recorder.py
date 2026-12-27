"""Memory and failure-path tests for edge clip recording."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np

from sentinel.inference.recorder import ClipRecorder


def test_compressed_pre_roll_obeys_memory_limit(tmp_path, monkeypatch):
    recorder = ClipRecorder(
        str(tmp_path),
        tenant_id=1,
        camera_id=2,
        pre_roll_seconds=10,
        fps=30,
        max_buffer_mb=1,
    )
    timestamps = iter(float(value) for value in range(1, 10))
    monkeypatch.setattr(
        "sentinel.inference.recorder.time.monotonic",
        lambda: next(timestamps),
    )
    monkeypatch.setattr(recorder, "_encode_frame", lambda _frame: b"x" * 600_000)

    frame = np.zeros((2, 2, 3), dtype=np.uint8)
    for _ in range(4):
        recorder.feed_frame(frame)

    assert recorder._buffer_bytes <= 1024 * 1024
    assert len(recorder._buffer) == 1
    recorder.shutdown()


def test_zero_post_roll_writes_and_reports_completion(tmp_path, monkeypatch):
    completed = threading.Event()
    result: list[tuple] = []
    recorder = ClipRecorder(
        str(tmp_path),
        tenant_id=1,
        camera_id=2,
        pre_roll_seconds=0,
        post_roll_seconds=0,
        fps=8,
        completion_callback=lambda *args: (result.append(args), completed.set()),
    )

    def fake_write(clip_path: str, _frames: list[bytes]) -> None:
        Path(clip_path).write_bytes(b"valid-clip")

    monkeypatch.setattr(recorder, "_write_clip", fake_write)
    frame = np.zeros((8, 8, 3), dtype=np.uint8)
    clip_path, thumbnail_path = recorder.trigger_recording(frame, "event-1")
    recorder.shutdown(wait=True)

    assert completed.wait(1)
    assert clip_path and Path(clip_path).read_bytes() == b"valid-clip"
    assert thumbnail_path and Path(thumbnail_path).is_file()
    assert result[0][0] == {"event-1"}
    assert result[0][4] == len(b"valid-clip")
    assert result[0][5] is None


def test_transcode_falls_back_without_ffmpeg(tmp_path, monkeypatch):
    source = tmp_path / "raw.mp4"
    destination = tmp_path / "clip.mp4"
    source.write_bytes(b"mp4v")
    monkeypatch.setattr("sentinel.inference.recorder.shutil.which", lambda _: None)

    ClipRecorder._transcode_to_h264(str(source), str(destination))

    assert destination.read_bytes() == b"mp4v"
    assert not source.exists()


def test_transcode_uses_resolved_executable(tmp_path, monkeypatch):
    source = tmp_path / "raw.mp4"
    destination = tmp_path / "clip.mp4"
    source.write_bytes(b"mp4v")
    executable = str(tmp_path / "trusted-ffmpeg")
    invocation: list[str] = []

    monkeypatch.setattr(
        "sentinel.inference.recorder.shutil.which",
        lambda _: executable,
    )

    def fake_run(command, **_kwargs):
        invocation.extend(command)
        from pathlib import Path

        Path(command[-1]).write_bytes(b"h264")

    monkeypatch.setattr("sentinel.inference.recorder.subprocess.run", fake_run)
    ClipRecorder._transcode_to_h264(str(source), str(destination))

    assert invocation[0] == executable
    assert destination.read_bytes() == b"h264"
    assert not source.exists()
