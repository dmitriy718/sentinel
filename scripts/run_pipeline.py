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
import threading
from pathlib import Path

# Suppress harmless ONNX Runtime warning about DRM GPU discovery on Jetson
os.environ.setdefault("ORT_TENSORRT_FP16_ENABLE", "1")
os.environ.setdefault("ONNXRUNTIME_LOG_SEVERITY_LEVEL", "3")  # ERROR only

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.config import load_config
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.utils.logging import setup_logging


async def load_zones(camera_id: int) -> tuple[list[dict], dict]:
    """Load zones for the active profile and return (zones, profile_config)."""
    from sqlalchemy import select
    from sentinel.models.base import get_engine, get_session
    from sentinel.models.camera_profile import CameraProfile
    from sentinel.models.zone import Zone

    config = load_config()
    engine = get_engine(config.database.url)
    zones = []
    profile_config = {}

    async for session in get_session(engine):
        # Find active profile for this camera
        profile_result = await session.execute(
            select(CameraProfile).where(
                CameraProfile.camera_id == camera_id,
                CameraProfile.is_active.is_(True),
            )
        )
        profile = profile_result.scalar_one_or_none()

        if profile is None:
            await engine.dispose()
            return [], {}

        profile_config = profile.config or {}

        result = await session.execute(
            select(Zone).where(
                Zone.profile_id == profile.id,
                Zone.is_enabled.is_(True),
            )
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
    return zones, profile_config


def start_zone_reload_listener(camera_id: int, pipeline):
    """Background thread that listens for profile switch events via Redis."""
    def _listen():
        import redis as sync_redis
        try:
            config = load_config()
            r = sync_redis.from_url(config.redis.url)
            pubsub = r.pubsub()
            pubsub.subscribe(f"sentinel:zone-reload:{camera_id}")
            print(f"Zone reload listener started for camera {camera_id}")
            for message in pubsub.listen():
                if message["type"] != "message":
                    continue
                try:
                    new_zones, new_config = asyncio.run(load_zones(camera_id))
                    pipeline.zones = new_zones
                    print(f"Reloaded {len(new_zones)} zones for camera {camera_id}")
                except Exception as e:
                    print(f"Zone reload error: {e}")
        except Exception as e:
            print(f"Zone reload listener failed to start: {e}")

    thread = threading.Thread(target=_listen, daemon=True)
    thread.start()


def main():
    parser = argparse.ArgumentParser(description="Run Sentinel detection pipeline")
    parser.add_argument("--camera-id", type=int, required=True)
    parser.add_argument("--tenant-id", type=int, default=1)
    parser.add_argument("--source", type=str, required=True)
    parser.add_argument("--source-type", type=str, default="usb", choices=["usb", "csi", "rtsp"])
    parser.add_argument("--model", type=str, default="yolov8s")
    args = parser.parse_args()

    config = load_config()
    setup_logging(
        "sentinel.pipeline",
        log_file=Path(config.storage.logs_dir) / "pipeline.log",
    )

    # Load zones from database
    zones, profile_config = asyncio.run(load_zones(args.camera_id))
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

    start_zone_reload_listener(args.camera_id, pipeline)

    print(f"Starting pipeline for camera {args.camera_id} ({args.source})")
    print("Press Ctrl+C to stop")

    try:
        pipeline.run()
    except KeyboardInterrupt:
        pipeline.stop()
        print("Pipeline stopped.")


if __name__ == "__main__":
    main()
