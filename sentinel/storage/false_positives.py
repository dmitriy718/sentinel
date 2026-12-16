"""False positive data collection for model retraining.

When a user marks an alert as false_positive, the system saves:
- The original frame (JPEG)
- The bounding boxes and class labels that were wrong
- Metadata (camera, timestamp, confidence)

This data can be exported in YOLO annotation format for fine-tuning.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("sentinel.storage.false_positives")

# YOLO class ID mapping (matching COCO classes used by YOLOv8)
YOLO_CLASSES = {
    "person": 0, "bicycle": 1, "car": 2, "motorcycle": 3,
    "bus": 5, "truck": 7, "backpack": 24, "handbag": 26,
    "knife": 43, "scissors": 76,
}


def save_false_positive(
    alert_id: int,
    camera_id: int | None,
    thumbnail_path: str | None,
    bbox: dict | None,
    class_name: str | None,
    confidence: float,
    data_dir: str = "/mnt/sentinel-data",
    tenant_id: int | None = None,
) -> str | None:
    """Save false positive data for retraining.

    Args:
        alert_id: The alert ID marked as false positive.
        camera_id: Camera that produced the detection.
        thumbnail_path: Path to the alert thumbnail (frame at detection time).
        bbox: Bounding box dict with x1, y1, x2, y2 (pixel coordinates).
        class_name: The detected class name that was wrong.
        confidence: The detection confidence score.
        data_dir: Sentinel data directory root.

    Returns:
        Path to the saved false positive record, or None on failure.
    """
    fp_dir = Path(data_dir) / "false_positives"
    if tenant_id is not None:
        if tenant_id < 1:
            raise ValueError("tenant_id must be positive")
        fp_dir /= str(tenant_id)
    try:
        fp_dir.mkdir(parents=True, exist_ok=True)
        record_dir = fp_dir / str(alert_id)
        record_dir.mkdir(exist_ok=True)
    except OSError as exc:
        logger.warning(f"Could not create false positive directory {fp_dir}: {exc}")
        return None

    # Copy the thumbnail frame ONLY after verifying strict non-symlink containment in tenant clips_dir
    if thumbnail_path:
        src = Path(thumbnail_path)
        clips_root = (Path(data_dir) / "clips").resolve()
        tenant_clips_root = (clips_root / str(tenant_id)).resolve() if tenant_id is not None else clips_root
        try:
            if src.is_symlink():
                raise ValueError("Symlink thumbnail rejected")
            resolved_src = src.resolve()
            resolved_src.relative_to(tenant_clips_root)
            is_valid_src = resolved_src.is_file()
        except Exception:
            logger.warning(
                "Rejected thumbnail path outside tenant clips boundary for alert %s",
                alert_id,
            )
            return None
        if is_valid_src:
            dest_image = record_dir / "frame.jpg"
            # Source footage is read-only (0440). Copy contents only, not the
            # mode, so re-marking the same alert can overwrite its training copy.
            dest_image.unlink(missing_ok=True)
            shutil.copyfile(resolved_src, dest_image)
        else:
            logger.warning(f"No thumbnail for false positive alert {alert_id}")
            return None
    else:
        logger.warning(f"No thumbnail for false positive alert {alert_id}")
        return None

    # Save metadata
    metadata = {
        "alert_id": alert_id,
        "camera_id": camera_id,
        "class_name": class_name,
        "confidence": confidence,
        "bbox": bbox,
        "marked_at": datetime.now(timezone.utc).isoformat(),
    }
    metadata_path = record_dir / "metadata.json"
    temporary = metadata_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    os.replace(temporary, metadata_path)

    logger.info(f"Saved false positive data for alert {alert_id}")
    return str(record_dir)


def export_yolo_dataset(
    data_dir: str = "/mnt/sentinel-data",
    output_dir: str | None = None,
    image_width: int = 1280,
    image_height: int = 720,
) -> dict:
    """Export collected false positives in YOLO annotation format.

    Creates a dataset structure ready for training:
        output_dir/
        ├── images/
        │   ├── fp_001.jpg
        │   └── fp_002.jpg
        ├── labels/
        │   ├── fp_001.txt  (empty = no objects = negative sample)
        │   └── fp_002.txt
        └── dataset.yaml

    False positive frames are exported as NEGATIVE samples (empty label files)
    because the detection was wrong — the object shouldn't have been detected.

    Args:
        data_dir: Sentinel data directory.
        output_dir: Output directory for YOLO dataset. Default: data_dir/exports/fp_dataset.
        image_width: Expected image width for bbox normalization.
        image_height: Expected image height for bbox normalization.

    Returns:
        Summary dict with export statistics.
    """
    fp_dir = Path(data_dir) / "false_positives"
    if not fp_dir.exists():
        return {"exported": 0, "error": "No false positive data found"}

    if output_dir is None:
        output_dir = str(Path(data_dir) / "exports" / "fp_dataset")

    out = Path(output_dir)
    images_dir = out / "images"
    labels_dir = out / "labels"
    images_dir.mkdir(parents=True, exist_ok=True)
    labels_dir.mkdir(parents=True, exist_ok=True)

    exported = 0
    class_counts: dict[str, int] = {}

    for record_dir in sorted(fp_dir.iterdir()):
        if not record_dir.is_dir():
            continue

        frame_path = record_dir / "frame.jpg"
        meta_path = record_dir / "metadata.json"

        if not frame_path.exists():
            continue

        # Read metadata
        metadata = {}
        if meta_path.exists():
            metadata = json.loads(meta_path.read_text())

        alert_id = record_dir.name
        image_name = f"fp_{alert_id}"

        # Copy image
        shutil.copy2(frame_path, images_dir / f"{image_name}.jpg")

        # Create label file
        # For false positives, we create an EMPTY label file
        # This tells YOLO "there are no objects in this image"
        # which teaches the model to NOT detect in these cases
        label_file = labels_dir / f"{image_name}.txt"
        label_file.write_text("")  # empty = negative sample

        class_name = metadata.get("class_name", "unknown")
        class_counts[class_name] = class_counts.get(class_name, 0) + 1
        exported += 1

    # Write dataset.yaml
    dataset_yaml = {
        "path": str(out),
        "train": "images",
        "val": "images",
        "names": {v: k for k, v in YOLO_CLASSES.items()},
    }

    import yaml
    (out / "dataset.yaml").write_text(yaml.dump(dataset_yaml, default_flow_style=False))

    # Write summary
    summary = {
        "exported": exported,
        "output_dir": str(out),
        "class_distribution": class_counts,
        "note": "False positives exported as negative samples (empty labels). "
                "Merge with original COCO dataset for fine-tuning.",
    }
    (out / "export_summary.json").write_text(json.dumps(summary, indent=2))

    logger.info(f"Exported {exported} false positive samples to {out}")
    return summary
