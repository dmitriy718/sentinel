"""TensorRT model loader and manager."""

from __future__ import annotations

import json
import logging
from pathlib import Path

logger = logging.getLogger("sentinel.inference.engine")


class ModelManager:
    """Manages YOLO model files — download, export, TensorRT conversion."""

    def __init__(self, models_dir: str = "/mnt/sentinel-data/models"):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    def get_engine_path(self, model_name: str = "yolov8s", precision: str = "fp16") -> Path:
        return self.models_dir / f"{model_name}_{precision}.engine"

    def get_onnx_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{model_name}.onnx"

    def get_pt_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{model_name}.pt"

    def engine_exists(self, model_name: str = "yolov8s", precision: str = "fp16") -> bool:
        return self.get_engine_path(model_name, precision).exists()

    def download_model(self, model_name: str = "yolov8s") -> Path:
        """Download YOLO model weights if not present."""
        pt_path = self.get_pt_path(model_name)
        if pt_path.exists():
            logger.info(f"Model already exists: {pt_path}")
            return pt_path

        logger.info(f"Downloading {model_name}...")
        from ultralytics import YOLO

        model = YOLO(f"{model_name}.pt")
        downloaded = Path(f"{model_name}.pt")
        if downloaded.exists():
            downloaded.rename(pt_path)
        logger.info(f"Model saved to {pt_path}")
        return pt_path

    def export_to_engine(
        self,
        model_name: str = "yolov8s",
        precision: str = "fp16",
        imgsz: int = 640,
    ) -> Path:
        """Export YOLO model to TensorRT engine (must run on Jetson)."""
        engine_path = self.get_engine_path(model_name, precision)
        if engine_path.exists():
            logger.info(f"Engine already exists: {engine_path}")
            return engine_path

        pt_path = self.download_model(model_name)
        logger.info(f"Exporting {model_name} to TensorRT {precision}...")

        from ultralytics import YOLO

        model = YOLO(str(pt_path))
        half = precision == "fp16"
        model.export(format="engine", half=half, imgsz=imgsz, device=0)

        exported = pt_path.with_suffix(".engine")
        if exported.exists() and exported != engine_path:
            exported.rename(engine_path)

        meta = {"model_name": model_name, "precision": precision, "imgsz": imgsz}
        meta_path = engine_path.with_suffix(".json")
        meta_path.write_text(json.dumps(meta, indent=2))

        logger.info(f"Engine saved to {engine_path}")
        return engine_path
