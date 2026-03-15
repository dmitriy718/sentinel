"""Run the detection pipeline for a camera.

Loads zones from the database so the pipeline knows what to watch for.

Usage (on Jetson):
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/run_pipeline.py \
        --camera-id 1 --source /dev/video0 --source-type usb
"""

import argparse
import asyncio
import os
import sys
from pathlib import Path

# Suppress harmless ONNX Runtime warning about DRM GPU discovery on Jetson
os.environ.setdefault("ORT_TENSORRT_FP16_ENABLE", "1")
os.environ.setdefault("ONNXRUNTIME_LOG_SEVERITY_LEVEL", "3")  # ERROR only

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.utils.logging import setup_logging


async def load_zones(camera_id: int) -> list[dict]:
    """Load zones for a camera from the database."""
    from sqlalchemy import select
    from sentinel.models.base import get_engine, get_session
    from sentinel.models.zone import Zone

    config = load_config()
    engine = get_engine(config.database.url)
    zones = []

    async for session in get_session(engine):
        result = await session.execute(
            select(Zone).where(Zone.camera_id == camera_id, Zone.is_enabled == True)
        )
        for zone in result.scalars().all():
            zones.append({
                "id": zone.id,
                "name": zone.name,
                "zone_type": zone.zone_type,
                "polygon": zone.polygon,
                "config": zone.config,
                "is_enabled": zone.is_enabled,
            })

    await engine.dispose()
    return zones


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

    # Load zones from database
    zones = asyncio.run(load_zones(args.camera_id))
    print(f"Loaded {len(zones)} zones for camera {args.camera_id}")
    for z in zones:
        print(f"  - {z['name']} ({z['zone_type']})")

    pipeline = DetectionPipeline(
        camera_id=args.camera_id,
        tenant_id=args.tenant_id,
        source_uri=args.source,
        source_type=args.source_type,
        config=config,
        zones=zones,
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
