"""Tests for automated TensorRT engine compilation and job tracking."""

from __future__ import annotations

from unittest.mock import patch


from sentinel.inference.tensorrt_builder import EngineBuildJob, TensorRTBuilder


def test_find_trtexec(tmp_path):
    """Verify trtexec discovery finds executable or returns None."""
    with patch("shutil.which", return_value="/usr/local/cuda/bin/trtexec"):
        path = TensorRTBuilder.find_trtexec()
        assert path == "/usr/local/cuda/bin/trtexec"


def test_builder_job_lifecycle(tmp_path):
    """Verify asynchronous job state progression and status lookup."""
    builder = TensorRTBuilder(tmp_path)

    fake_pt = tmp_path / "yolo11s.pt"
    fake_pt.write_bytes(b"dummy_weights" * 100)
    builder.model_manager.write_checksum(fake_pt)
    builder.model_manager.write_provenance(fake_pt, source="https://test.local", acquisition="test")

    with patch.object(builder, "_run_build_thread"):
        job = builder.start_build("yolo11s", precision="fp16")
        assert isinstance(job, EngineBuildJob)
        assert job.model_name == "yolo11s"
        assert job.precision == "fp16"
        assert job.status in {"queued", "building"}
        assert job.job_id.startswith("trtbld-")

        fetched = builder.get_job(job.job_id)
        assert fetched is not None
        assert fetched.job_id == job.job_id


def test_list_compiled_engines(tmp_path):
    """Verify listing engines returns file metadata and provenance status."""
    builder = TensorRTBuilder(tmp_path)

    engine_file = tmp_path / "yolo11s_fp16.engine"
    engine_file.write_bytes(b"dummy_engine_bytes" * 50)
    builder.model_manager.write_checksum(engine_file)
    builder.model_manager.write_provenance(engine_file, source="test", acquisition="test")

    engines = builder.list_compiled_engines()
    assert len(engines) == 1
    assert engines[0]["filename"] == "yolo11s_fp16.engine"
    assert engines[0]["has_provenance"] is True
    assert engines[0]["size_bytes"] > 0
