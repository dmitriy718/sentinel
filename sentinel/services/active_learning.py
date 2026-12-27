"""Active Learning & Edge Fine-Tuning Service for Sentinel AI.

Captures operator feedback, tracks edge false-positive datasets, computes
fine-tuning readiness indices, and prepares YOLO-formatted training partitions.
"""

from __future__ import annotations

import json
import logging
import math
import os
import struct
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from sentinel.config import load_config
from sentinel.storage.false_positives import YOLO_CLASSES, save_false_positive

logger = logging.getLogger("sentinel.services.active_learning")


def _validate_tenant_id(tenant_id: int) -> int:
    if isinstance(tenant_id, bool) or not isinstance(tenant_id, int) or tenant_id < 1:
        raise ValueError("tenant_id must be a positive integer")
    return tenant_id


def _read_image_dimensions(path: Path) -> tuple[int, int] | None:
    """Read (width, height) from an image file without hardcoding defaults."""
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(path) as img:
            w, h = img.size
            if w > 0 and h > 0:
                return int(w), int(h)
    except Exception:
        pass
    try:
        data = path.read_bytes()
        # JPEG SOF marker scan fallback (no external deps needed).
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    break
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                    if w > 0 and h > 0:
                        return int(w), int(h)
                    return None
                seg_len = struct.unpack(">H", data[i + 2 : i + 4])[0]
                if seg_len < 2:
                    break
                i += 2 + seg_len
        # PNG IHDR header fallback.
        if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            w, h = struct.unpack(">II", data[16:24])
            if w > 0 and h > 0:
                return int(w), int(h)
    except OSError:
        pass
    return None

FeedbackReason = Literal[
    "shadow_or_reflection",
    "background_object",
    "wrong_classification",
    "transient_glitch",
    "weather_or_glare",
    "other",
]


@dataclass
class FeedbackSubmission:
    """Operator verification or false positive feedback."""

    alert_id: int
    camera_id: int | None
    is_false_positive: bool
    reason: FeedbackReason = "other"
    notes: str | None = None
    corrected_class: str | None = None
    corrected_bbox: dict | None = None
    submitted_by: int | None = None
    submitted_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ActiveLearningManager:
    """Manages active learning datasets and training readiness."""

    def __init__(self, data_dir: str | Path | None = None):
        if data_dir is None:
            config = load_config()
            self.data_dir = Path(config.storage.clips_dir).resolve().parent
        else:
            self.data_dir = Path(data_dir)
        self.fp_dir = self.data_dir / "false_positives"
        try:
            self.fp_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def record_feedback(
        self,
        submission: FeedbackSubmission,
        thumbnail_path: str | None,
        original_bbox: dict | None,
        original_class: str | None,
        confidence: float,
        tenant_id: int,
    ) -> str | None:
        """Record operator feedback into the active learning dataset."""
        _validate_tenant_id(tenant_id)
        if submission.is_false_positive:
            saved_dir = save_false_positive(
                alert_id=submission.alert_id,
                camera_id=submission.camera_id,
                thumbnail_path=thumbnail_path,
                bbox=submission.corrected_bbox or original_bbox,
                class_name=original_class,
                confidence=confidence,
                data_dir=str(self.data_dir),
                tenant_id=tenant_id,
            )
            if saved_dir:
                # Atomically write enhanced active learning metadata
                record_path = Path(saved_dir) / "active_learning.json"
                tmp_path = record_path.with_name(
                    f".active_learning.{uuid.uuid4().hex}.tmp"
                )
                payload = asdict(submission)
                tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
                os.replace(tmp_path, record_path)
            return saved_dir
        return None

    def get_dataset_stats(self, tenant_id: int) -> dict[str, Any]:
        """Compute dataset volume, class breakdown, and fine-tuning readiness."""
        _validate_tenant_id(tenant_id)
        tenant_fp_dir = self.fp_dir / str(tenant_id)
        if tenant_fp_dir.is_symlink() or not tenant_fp_dir.is_dir():
            return {
                "total_samples": 0,
                "classes": {},
                "reasons": {},
                "readiness_score": 0.0,
                "ready_for_fine_tuning": False,
                "recommended_min_samples": 20,
            }

        total_samples = 0
        classes: dict[str, int] = {}
        reasons: dict[str, int] = {}

        for alert_dir in tenant_fp_dir.iterdir():
            if alert_dir.is_symlink() or not alert_dir.is_dir():
                continue
            frame_path = alert_dir / "frame.jpg"
            if frame_path.is_symlink() or not frame_path.is_file():
                continue
            total_samples += 1
            meta_path = alert_dir / "metadata.json"
            if not meta_path.is_symlink() and meta_path.is_file():
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                    cls_name = meta.get("class_name") or "unknown"
                    classes[cls_name] = classes.get(cls_name, 0) + 1
                except (OSError, json.JSONDecodeError):
                    pass

            al_path = alert_dir / "active_learning.json"
            if not al_path.is_symlink() and al_path.is_file():
                try:
                    al_data = json.loads(al_path.read_text(encoding="utf-8"))
                    r = al_data.get("reason", "other")
                    reasons[r] = reasons.get(r, 0) + 1
                except (OSError, json.JSONDecodeError):
                    pass

        min_samples = 20
        readiness = min(1.0, total_samples / min_samples)

        return {
            "total_samples": total_samples,
            "classes": classes,
            "reasons": reasons,
            "readiness_score": round(readiness, 2),
            "ready_for_fine_tuning": total_samples >= min_samples,
            "recommended_min_samples": min_samples,
        }

    def export_yolo_zip(self, tenant_id: int, output_zip_path: Path) -> Path:
        """Export tenant feedback dataset into a YOLO-formatted training zip."""
        _validate_tenant_id(tenant_id)
        if ".." in output_zip_path.parts or output_zip_path.is_symlink():
            raise ValueError("Unsafe output_zip_path")
        tenant_fp_dir = self.fp_dir / str(tenant_id)
        output_zip_path.parent.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(output_zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            # Add dataset.yaml
            yaml_content = (
                "path: dataset\n"
                "train: images/train\n"
                "val: images/val\n"
                "names:\n"
            )
            for name, idx in sorted(YOLO_CLASSES.items(), key=lambda x: x[1]):
                yaml_content += f"  {idx}: {name}\n"
            archive.writestr("dataset.yaml", yaml_content)

            # Add images and labels
            if not tenant_fp_dir.is_symlink() and tenant_fp_dir.is_dir():
                for alert_dir in tenant_fp_dir.iterdir():
                    if alert_dir.is_symlink() or not alert_dir.is_dir():
                        continue
                    frame_path = alert_dir / "frame.jpg"
                    meta_path = alert_dir / "metadata.json"
                    if frame_path.is_symlink() or not frame_path.is_file():
                        continue
                    archive.write(frame_path, f"images/train/{alert_dir.name}.jpg")
                    if not meta_path.is_symlink() and meta_path.is_file():
                        try:
                            meta = json.loads(meta_path.read_text(encoding="utf-8"))
                            bbox = meta.get("bbox")
                            cls_name = meta.get("class_name", "person")
                            cls_id = YOLO_CLASSES.get(cls_name, 0)
                            dims = _read_image_dimensions(frame_path)
                            if (
                                dims is not None
                                and isinstance(bbox, dict)
                                and all(k in bbox for k in ("x1", "y1", "x2", "y2"))
                            ):
                                w, h = dims
                                x1, y1, x2, y2 = (
                                    float(bbox["x1"]),
                                    float(bbox["y1"]),
                                    float(bbox["x2"]),
                                    float(bbox["y2"]),
                                )
                                if (
                                    all(math.isfinite(v) for v in (x1, y1, x2, y2))
                                    and x2 > x1
                                    and y2 > y1
                                ):
                                    bx = max(0.0, min(1.0, ((x1 + x2) / 2.0) / w))
                                    by = max(0.0, min(1.0, ((y1 + y2) / 2.0) / h))
                                    bw = max(0.0, min(1.0, (x2 - x1) / w))
                                    bh = max(0.0, min(1.0, (y2 - y1) / h))
                                    label_txt = f"{cls_id} {bx:.6f} {by:.6f} {bw:.6f} {bh:.6f}\n"
                                    archive.writestr(f"labels/train/{alert_dir.name}.txt", label_txt)
                        except Exception:
                            pass

        return output_zip_path
