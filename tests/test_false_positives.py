"""Tests for false positive collection and YOLO export."""

from pathlib import Path

from sentinel.storage.false_positives import save_false_positive, export_yolo_dataset


def test_save_false_positive(tmp_path: Path):
    # Create a fake thumbnail inside confined clips dir (outside paths must be rejected)
    outside_thumb = tmp_path / "outside.jpg"
    outside_thumb.write_bytes(b"\xff\xd8\xff\xe0fake jpeg data")
    assert (
        save_false_positive(
            alert_id=41,
            camera_id=1,
            thumbnail_path=str(outside_thumb),
            bbox={"x1": 10, "y1": 20, "x2": 100, "y2": 200},
            class_name="person",
            confidence=0.75,
            data_dir=str(tmp_path),
        )
        is None
    )

    thumb = tmp_path / "clips" / "thumb.jpg"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"\xff\xd8\xff\xe0fake jpeg data")

    result = save_false_positive(
        alert_id=42,
        camera_id=1,
        thumbnail_path=str(thumb),
        bbox={"x1": 10, "y1": 20, "x2": 100, "y2": 200},
        class_name="person",
        confidence=0.75,
        data_dir=str(tmp_path),
    )

    assert result is not None
    record_dir = Path(result)
    assert (record_dir / "frame.jpg").exists()
    assert (record_dir / "metadata.json").exists()


def test_save_false_positive_no_thumbnail(tmp_path: Path):
    result = save_false_positive(
        alert_id=1,
        camera_id=1,
        thumbnail_path=None,
        bbox=None,
        class_name="person",
        confidence=0.5,
        data_dir=str(tmp_path),
    )
    assert result is None


def test_export_empty_dataset(tmp_path: Path):
    result = export_yolo_dataset(data_dir=str(tmp_path))
    assert result["exported"] == 0


def test_export_with_data(tmp_path: Path):
    # Create false positive data
    fp_dir = tmp_path / "false_positives" / "1"
    fp_dir.mkdir(parents=True)
    (fp_dir / "frame.jpg").write_bytes(b"fake image")
    (fp_dir / "metadata.json").write_text('{"class_name": "person", "confidence": 0.6}')

    result = export_yolo_dataset(data_dir=str(tmp_path))

    assert result["exported"] == 1
    output_dir = Path(result["output_dir"])
    assert (output_dir / "images" / "fp_1.jpg").exists()
    assert (output_dir / "labels" / "fp_1.txt").exists()
    # Label file should be empty (negative sample)
    assert (output_dir / "labels" / "fp_1.txt").read_text() == ""
    assert (output_dir / "dataset.yaml").exists()
