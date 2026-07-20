"""Tests for timelapse service — directory management and listing."""

from unittest.mock import MagicMock


from sentinel.services.timelapse import get_timelapse_dir, list_timelapses


def _mock_config(tmp_path):
    """Create a mock config with clips_dir pointing to tmp_path."""
    config = MagicMock()
    config.storage.clips_dir = str(tmp_path / "clips")
    return config


def test_get_timelapse_dir_creates_directory(tmp_path):
    config = _mock_config(tmp_path)
    result = get_timelapse_dir(config, 1)
    assert result.exists()
    assert result.name == "1"


def test_get_timelapse_dir_parent_of_clips(tmp_path):
    config = _mock_config(tmp_path)
    result = get_timelapse_dir(config, 1)
    assert result.parent.name == "timelapses"


def test_list_timelapses_empty(tmp_path):
    config = _mock_config(tmp_path)
    get_timelapse_dir(config, 1)  # ensure dir exists
    result = list_timelapses(config, 1, {1, 2})
    assert result == []


def test_list_timelapses_with_files(tmp_path):
    config = _mock_config(tmp_path)
    tl_dir = get_timelapse_dir(config, 1)
    (tl_dir / "camera1_timelapse_20260316.mp4").write_bytes(b"\x00" * 100)
    (tl_dir / "camera2_test_20260316.mp4").write_bytes(b"\x00" * 200)

    result = list_timelapses(config, 1, {1, 2})
    assert len(result) == 2
    assert result[0]["url"].startswith("/api/timelapse/download/")
    assert "path" not in result[0]


def test_list_timelapses_camera_id_parsed(tmp_path):
    config = _mock_config(tmp_path)
    tl_dir = get_timelapse_dir(config, 1)
    (tl_dir / "camera3_timelapse_20260316.mp4").write_bytes(b"\x00" * 100)

    result = list_timelapses(config, 1, {3})
    assert result[0]["camera_id"] == 3


def test_list_timelapses_filter_by_camera(tmp_path):
    config = _mock_config(tmp_path)
    tl_dir = get_timelapse_dir(config, 1)
    (tl_dir / "camera1_a.mp4").write_bytes(b"\x00" * 100)
    (tl_dir / "camera2_b.mp4").write_bytes(b"\x00" * 100)

    result = list_timelapses(config, 1, {1, 2}, camera_id=1)
    assert len(result) == 1
    assert result[0]["camera_id"] == 1


def test_list_timelapses_size_bytes(tmp_path):
    config = _mock_config(tmp_path)
    tl_dir = get_timelapse_dir(config, 1)
    (tl_dir / "camera1_test.mp4").write_bytes(b"\x00" * 512)

    result = list_timelapses(config, 1, {1})
    assert result[0]["size_bytes"] == 512
