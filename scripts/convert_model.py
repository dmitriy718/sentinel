"""Download and convert YOLO model to TensorRT engine.

Run this ON THE JETSON:
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/convert_model.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.inference.engine import ModelManager


def main():
    manager = ModelManager()

    print("=== YOLO Model Setup ===")
    print(f"Models directory: {manager.models_dir}")

    engine_path = manager.export_to_engine(
        model_name="yolov8s", precision="fp16", imgsz=640
    )
    print(f"TensorRT engine ready: {engine_path}")
    print(f"Engine size: {engine_path.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
