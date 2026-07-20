"""Run the detection pipeline for a camera.

Loads zones from the database so the pipeline knows what to watch for.

Usage (on Jetson):
    sudo -u sentinel /opt/sentinel/venv/bin/python scripts/run_pipeline.py \
        --camera-id 1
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


async def load_camera(camera_id: int) -> tuple[dict, list[dict], dict]:
    """Load the authoritative camera, active zones, and profile configuration."""
    from sqlalchemy import select
    from sentinel.models.base import get_engine, get_session
    from sentinel.models.camera import Camera
    from sentinel.models.camera_profile import CameraProfile
    from sentinel.models.zone import Zone
    from sentinel.utils.camera_source import reveal_camera_uri

    config = load_config()
    engine = get_engine(config.database.url)
    zones = []
    profile_config = {}

    async for session in get_session(engine):
        camera_result = await session.execute(
            select(Camera).where(
                Camera.id == camera_id,
                Camera.deleted_at.is_(None),
                Camera.is_enabled.is_(True),
            )
        )
        camera = camera_result.scalar_one_or_none()
        if camera is None:
            await engine.dispose()
            raise RuntimeError(f"Enabled camera {camera_id} was not found")
        camera_data = {
            "id": camera.id,
            "tenant_id": camera.tenant_id,
            "source_uri": reveal_camera_uri(camera.source_uri),
            "source_type": camera.source_type,
        }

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
            return camera_data, [], {}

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
    return camera_data, zones, profile_config


async def load_zones(camera_id: int) -> tuple[list[dict], dict]:
    """Reload zones without trusting any process environment source values."""
    _camera, zones, profile_config = await load_camera(camera_id)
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
                    pipeline.profile_config = new_config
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
    parser.add_argument("--model", type=str)
    args = parser.parse_args()

    config = load_config()
    setup_logging(
        "sentinel.pipeline",
        log_file=Path(config.storage.logs_dir) / "pipeline.log",
    )

    # Load zones from database
    camera, zones, profile_config = asyncio.run(load_camera(args.camera_id))
    print(f"Loaded {len(zones)} zones for camera {args.camera_id}")
    for z in zones:
        print(f"  - {z['name']} ({z['zone_type']})")

    pipeline = DetectionPipeline(
        camera_id=args.camera_id,
        tenant_id=camera["tenant_id"],
        source_uri=camera["source_uri"],
        source_type=camera["source_type"],
        config=config,
        zones=zones,
        model_name=args.model,
        profile_config=profile_config,
    )

    start_zone_reload_listener(args.camera_id, pipeline)

    print(f"Starting pipeline for camera {args.camera_id}")
    print("Press Ctrl+C to stop")

    try:
        pipeline.run()
    except KeyboardInterrupt:
        pipeline.stop()
        print("Pipeline stopped.")


if __name__ == "__main__":
    main()
