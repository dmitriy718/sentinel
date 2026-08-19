"""Active Learning & Edge Fine-Tuning Service for Sentinel AI.

Captures operator feedback, tracks edge false-positive datasets, computes
fine-tuning readiness indices, and prepares YOLO-formatted training partitions.
"""

from __future__ import annotations

import json
import logging
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from sentinel.config import load_config
from sentinel.storage.false_positives import YOLO_CLASSES, save_false_positive

logger = logging.getLogger("sentinel.services.active_learning")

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
                # Add enhanced active learning metadata
                record_path = Path(saved_dir) / "active_learning.json"
                payload = asdict(submission)
                record_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            return saved_dir
        return None

    def get_dataset_stats(self, tenant_id: int) -> dict[str, Any]:
        """Compute dataset volume, class breakdown, and fine-tuning readiness."""
        tenant_fp_dir = self.fp_dir / str(tenant_id)
        if not tenant_fp_dir.is_dir():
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
            if alert_dir.is_dir() and (alert_dir / "frame.jpg").is_file():
                total_samples += 1
                meta_path = alert_dir / "metadata.json"
                if meta_path.is_file():
                    try:
                        meta = json.loads(meta_path.read_text(encoding="utf-8"))
                        cls_name = meta.get("class_name") or "unknown"
                        classes[cls_name] = classes.get(cls_name, 0) + 1
                    except (OSError, json.JSONDecodeError):
                        pass

                al_path = alert_dir / "active_learning.json"
                if al_path.is_file():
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
            if tenant_fp_dir.is_dir():
                for alert_dir in tenant_fp_dir.iterdir():
                    frame_path = alert_dir / "frame.jpg"
                    meta_path = alert_dir / "metadata.json"
                    if frame_path.is_file():
                        archive.write(frame_path, f"images/train/{alert_dir.name}.jpg")
                        if meta_path.is_file():
                            try:
                                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                                bbox = meta.get("bbox")
                                cls_name = meta.get("class_name", "person")
                                cls_id = YOLO_CLASSES.get(cls_name, 0)
                                if bbox and all(k in bbox for k in ("x1", "y1", "x2", "y2")):
                                    # Normalize box for 1280x720 default
                                    w, h = 1280, 720
                                    bx = ((bbox["x1"] + bbox["x2"]) / 2) / w
                                    by = ((bbox["y1"] + bbox["y2"]) / 2) / h
                                    bw = (bbox["x2"] - bbox["x1"]) / w
                                    bh = (bbox["y2"] - bbox["y1"]) / h
                                    label_txt = f"{cls_id} {bx:.6f} {by:.6f} {bw:.6f} {bh:.6f}\n"
                                    archive.writestr(f"labels/train/{alert_dir.name}.txt", label_txt)
                            except Exception:
                                pass

        return output_zip_path
