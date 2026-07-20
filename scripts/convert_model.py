"""Download and convert YOLO model to TensorRT engine.

Run this ON THE JETSON:
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/convert_model.py
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.inference.engine import ModelManager


def main():
    from sentinel.config import load_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--calibration-data",
        help="Ultralytics dataset YAML required for INT8 calibration",
    )
    args = parser.parse_args()
    config = load_config()
    manager = ModelManager(config.storage.models_dir)

    print("=== YOLO Model Setup ===")
    print(f"Models directory: {manager.models_dir}")

    engine_path = manager.export_to_engine(
        model_name=config.inference.model_name,
        precision=config.inference.precision,
        imgsz=config.inference.input_size,
        calibration_data=args.calibration_data,
    )
    print(f"TensorRT engine ready: {engine_path}")
    print(f"Engine size: {engine_path.stat().st_size / 1024 / 1024:.1f} MB")


if __name__ == "__main__":
    main()
