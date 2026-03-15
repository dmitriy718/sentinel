"""Run the detection pipeline for a camera.

Usage (on Jetson):
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/run_pipeline.py \
        --camera-id 1 --source /dev/video0 --source-type usb
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.utils.logging import setup_logging


def main():
    parser = argparse.ArgumentParser(description="Run Sentinel detection pipeline")
    parser.add_argument("--camera-id", type=int, required=True)
    parser.add_argument("--tenant-id", type=int, default=1)
    parser.add_argument("--source", type=str, required=True)
    parser.add_argument("--source-type", type=str, default="usb", choices=["usb", "csi", "rtsp"])
    parser.add_argument("--model", type=str, default="yolov8s")
    args = parser.parse_args()

    setup_logging("sentinel.pipeline")
    config = load_config()

    pipeline = DetectionPipeline(
        camera_id=args.camera_id,
        tenant_id=args.tenant_id,
        source_uri=args.source,
        source_type=args.source_type,
        config=config,
        model_name=args.model,
    )

    print(f"Starting pipeline for camera {args.camera_id} ({args.source})")
    print("Press Ctrl+C to stop")

    try:
        pipeline.run()
    except KeyboardInterrupt:
        pipeline.stop()
        print("Pipeline stopped.")


if __name__ == "__main__":
    main()
