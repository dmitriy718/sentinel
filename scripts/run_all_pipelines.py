"""Run all enabled cameras with one shared model and bounded frame batches."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sentinel.config import load_config
from sentinel.inference.capture import open_video_capture
from sentinel.inference.engine import ModelManager
from sentinel.inference.gpu import GPUUnavailableError, publish_status, require_gpu
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.license import validate_license
from sentinel.models.base import get_engine
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.zone import Zone
from sentinel.utils.camera_source import reveal_camera_uri
from sentinel.utils.logging import setup_logging
from sentinel.utils.network import redact_url_credentials

logger = logging.getLogger("sentinel.inference.runtime")


@dataclass
class CameraDefinition:
    camera_id: int
    tenant_id: int
    source_uri: str
    source_type: str
    zones: list[dict]
    profile_config: dict


@dataclass
class CameraRuntime:
    definition: CameraDefinition
    pipeline: DetectionPipeline
    capture: object | None = None
    retry_at: float = 0.0
    retry_delay: float = 1.0


async def load_camera_definitions(
    config,
    engine: AsyncEngine,
) -> dict[int, CameraDefinition]:
    """Load all enabled cameras and active profile state in three queries."""
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        camera_result = await session.execute(
            select(Camera).where(
                Camera.is_enabled.is_(True),
                Camera.deleted_at.is_(None),
            )
        )
        cameras = camera_result.scalars().all()
        license_info = validate_license()
        if not license_info.valid:
            logger.error("Inference disabled: %s", license_info.message)
            return {}
        cameras = sorted(cameras, key=lambda camera: camera.id)[
            : license_info.max_cameras
        ]
        camera_ids = [camera.id for camera in cameras]
        if not camera_ids:
            return {}
        profile_result = await session.execute(
            select(CameraProfile).where(
                CameraProfile.camera_id.in_(camera_ids),
                CameraProfile.is_active.is_(True),
            )
        )
        profiles = profile_result.scalars().all()
        profile_by_camera = {profile.camera_id: profile for profile in profiles}
        profile_ids = [profile.id for profile in profiles]
        zones_by_profile: dict[int, list[dict]] = {}
        if profile_ids:
            zone_result = await session.execute(
                select(Zone).where(
                    Zone.profile_id.in_(profile_ids),
                    Zone.is_enabled.is_(True),
                )
            )
            for zone in zone_result.scalars():
                zones_by_profile.setdefault(zone.profile_id, []).append(
                    {
                        "id": zone.id,
                        "name": zone.name,
                        "zone_type": zone.zone_type,
                        "polygon": zone.polygon,
                        "config": zone.config,
                        "is_enabled": zone.is_enabled,
                    }
                )
        definitions: dict[int, CameraDefinition] = {}
        for camera in cameras:
            try:
                source_uri = reveal_camera_uri(camera.source_uri)
            except Exception:
                logger.error(
                    "Camera %s credentials are unavailable; camera skipped",
                    camera.id,
                )
                continue
            profile = profile_by_camera.get(camera.id)
            definitions[camera.id] = CameraDefinition(
                camera_id=camera.id,
                tenant_id=camera.tenant_id,
                source_uri=source_uri,
                source_type=camera.source_type,
                zones=zones_by_profile.get(profile.id, []) if profile else [],
                profile_config=(profile.config or {}) if profile else {},
            )
        return definitions


class SharedInferenceRuntime:
    """One model in memory, many isolated camera state machines."""

    def __init__(self) -> None:
        self.config = load_config()
        self.cameras: dict[int, CameraRuntime] = {}
        self.model = None
        self.use_half = False
        self.running = True
        self.restart_requested = False
        self.last_reconcile = 0.0
        self._cycle = 0
        self._throttle_level: str | None = None
        self.gpu = None
        self._status_at = 0.0
        import redis as redis_sync

        self._status_redis = redis_sync.Redis.from_url(
            self.config.redis.url, socket_connect_timeout=2, socket_timeout=2
        )
        # Reuse one loop and engine for periodic reconciliation. Creating an
        # asyncio loop every five seconds can close it before aiosqlite worker
        # callbacks settle, producing tracebacks and unbounded edge-device logs.
        self._db_loop = asyncio.new_event_loop()
        self._db_engine = get_engine(self.config.database.url)
        self.capture_executor = ThreadPoolExecutor(
            max_workers=self.config.inference.capture_workers,
            thread_name_prefix="camera-capture",
        )

    @property
    def _device_label(self) -> str:
        if self.gpu is None:
            return "GPU"
        return f"cuda:{self.gpu.device_index} {self.gpu.name}"

    def stop(self, *_args) -> None:
        self.running = False

    def _ensure_model(self) -> None:
        if self.model is not None:
            return
        from ultralytics import YOLO

        manager = ModelManager(self.config.storage.models_dir)
        artifact = manager.resolve_runtime_model(
            self.config.inference.model_name,
            self.config.inference.precision,
        )
        self.model = YOLO(str(artifact), task="detect")
        # A GPU is guaranteed here (wait_for_gpu ran first); never CPU.
        self.use_half = artifact.suffix == ".pt" and self.config.inference.precision == "fp16"
        logger.info(
            "Loaded one shared verified model on GPU %s (%s): %s",
            self.gpu.device_index, self.gpu.name, artifact,
        )

    def wait_for_gpu(self) -> bool:
        """Block until a usable CUDA GPU is proven. Inference never runs on CPU."""
        while self.running:
            try:
                self.gpu = require_gpu(0)
            except GPUUnavailableError as exc:
                logger.critical("Inference stopped: %s. Sentinel never runs inference on CPU.", exc)
                publish_status(self._status_redis, "gpu_unavailable", reason=str(exc))
                for _ in range(60):
                    if not self.running:
                        return False
                    if _ % 10 == 0:
                        publish_status(self._status_redis, "gpu_unavailable", reason=str(exc))
                    time.sleep(1)
                continue
            logger.info(
                "GPU ready: %s (compute %s, %d MB, torch %s, CUDA %s)",
                self.gpu.name, self.gpu.compute_capability, self.gpu.total_memory_mb,
                self.gpu.torch_version, self.gpu.cuda_version,
            )
            publish_status(self._status_redis, "running", gpu=self.gpu)
            return True
        return False

    def _reconcile(self) -> None:
        definitions = self._db_loop.run_until_complete(
            load_camera_definitions(self.config, self._db_engine)
        )
        for camera_id in set(self.cameras) - set(definitions):
            runtime = self.cameras.pop(camera_id)
            self._close_camera(runtime)
            logger.info("Stopped removed/disabled camera %s", camera_id)
        for camera_id, definition in definitions.items():
            runtime = self.cameras.get(camera_id)
            if runtime is None:
                pipeline = DetectionPipeline(
                    camera_id=camera_id,
                    tenant_id=definition.tenant_id,
                    source_uri=definition.source_uri,
                    source_type=definition.source_type,
                    config=self.config,
                    zones=definition.zones,
                    profile_config=definition.profile_config,
                )
                pipeline.running = True
                self.cameras[camera_id] = CameraRuntime(definition, pipeline)
                logger.info("Registered camera %s", camera_id)
                pipeline.trace.emit(
                    "system",
                    f"camera attached · detector {self.config.inference.model_name} on "
                    f"{self._device_label} · {len(definition.zones)} zone(s) · "
                    f"confidence threshold {self.config.inference.confidence_threshold:.2f}",
                )
            else:
                source_changed = (
                    runtime.definition.source_uri != definition.source_uri
                    or runtime.definition.source_type != definition.source_type
                )
                runtime.definition = definition
                runtime.pipeline.zones = definition.zones
                runtime.pipeline.profile_config = definition.profile_config
                if source_changed:
                    if runtime.capture is not None:
                        runtime.capture.release()
                    runtime.capture = None
                    runtime.retry_at = 0
        if definitions:
            self._ensure_model()
        if DetectionPipeline._cuda_available():
            try:
                import torch
                torch.cuda.empty_cache()
            except Exception:
                pass
        import gc
        gc.collect()

    @staticmethod
    def _close_camera(runtime: CameraRuntime) -> None:
        if runtime.capture is not None:
            runtime.capture.release()
        runtime.pipeline.shutdown()

    def _read_frame(self, runtime: CameraRuntime):
        now = time.monotonic()
        if runtime.capture is None:
            if now < runtime.retry_at:
                return None
            capture = open_video_capture(
                runtime.definition.source_uri,
                runtime.definition.source_type,
            )
            if not capture.isOpened():
                capture.release()
                runtime.retry_at = now + runtime.retry_delay
                runtime.retry_delay = min(runtime.retry_delay * 2, 30)
                logger.warning(
                    "Camera %s unavailable (%s); retry in %.0fs",
                    runtime.definition.camera_id,
                    redact_url_credentials(runtime.definition.source_uri),
                    runtime.retry_delay,
                )
                return None
            runtime.capture = capture
            runtime.retry_delay = 1
        ok, frame = runtime.capture.read()
        if not ok or frame is None:
            runtime.capture.release()
            runtime.capture = None
            runtime.retry_at = now + runtime.retry_delay
            return None
        return frame

    def run(self) -> None:
        if not self.wait_for_gpu():
            return
        try:
            while self.running:
                now = time.monotonic()
                if now - self._status_at >= 10:
                    self._status_at = now
                    publish_status(self._status_redis, "running", gpu=self.gpu)
                if now - self.last_reconcile >= 5:
                    self._reconcile()
                    self.last_reconcile = now
                if not self.cameras:
                    time.sleep(1.0)
                    continue

                sample = next(iter(self.cameras.values())).pipeline.redis_client
                try:
                    if sample.getdel(
                        "sentinel:control:restart_inference"
                    ) == b"1":
                        logger.warning("Clean inference restart requested")
                        self.restart_requested = True
                        return
                    raw_level = sample.get("sentinel:control:throttle")
                    level = raw_level.decode() if raw_level else None
                    raw_mode = sample.get("sentinel:control:resource_mode")
                    resource_mode = (
                        raw_mode.decode()
                        if raw_mode
                        else self.config.inference.resource_mode
                    )
                except Exception:
                    level = None
                    resource_mode = self.config.inference.resource_mode
                if level == "pause":
                    if self._throttle_level != "pause":
                        logger.warning("Inference paused for thermal safety")
                        for runtime in self.cameras.values():
                            if runtime.capture is not None:
                                runtime.capture.release()
                                runtime.capture = None
                    self._throttle_level = level
                    time.sleep(0.5)
                    continue
                self._throttle_level = level
                self._cycle += 1

                runtime_items = list(self.cameras.items())
                futures = [
                    (
                        camera_id,
                        self.capture_executor.submit(
                            self._read_frame,
                            runtime,
                        ),
                    )
                    for camera_id, runtime in runtime_items
                ]
                frames = []
                for camera_id, future in futures:
                    try:
                        frame = future.result()
                    except Exception:
                        logger.exception(
                            "Camera %s capture failed",
                            camera_id,
                        )
                        continue
                    if frame is not None:
                        frames.append((camera_id, frame))
                thermal_divisor = (
                    4
                    if self._throttle_level == "throttle"
                    else 2 if self._throttle_level == "reduce" else 1
                )
                mode_divisor = {
                    "efficiency": 4,
                    "balanced": 2,
                    "detail": 1,
                }.get(resource_mode, 2)
                divisor = max(thermal_divisor, mode_divisor)
                if self._cycle % divisor:
                    time.sleep(0.03)
                    continue
                if not frames or self.model is None:
                    time.sleep(0.05)
                    continue
                batch_size = min(
                    self.config.inference.batch_size, len(frames)
                )
                for offset in range(0, len(frames), batch_size):
                    chunk = frames[offset : offset + batch_size]
                    started = time.perf_counter()
                    results = self.model(
                        [frame for _camera_id, frame in chunk],
                        verbose=False,
                        conf=self.config.inference.confidence_threshold,
                        imgsz=self.config.inference.input_size,
                        quantize=16 if self.use_half else None,
                        device=self.gpu.device_index,
                    )
                    infer_ms = (time.perf_counter() - started) * 1000 / max(len(chunk), 1)
                    for (camera_id, frame), result in zip(
                        chunk,
                        results,
                        strict=True,
                    ):
                        self.cameras[camera_id].pipeline.process_result(
                            frame, result, infer_ms=infer_ms, device=self._device_label
                        )

                # Enforce smooth frame-rate pacing to prevent 100% CPU spinning
                target_interval = {
                    "efficiency": 0.10,  # ~10 FPS
                    "balanced": 0.05,    # ~20 FPS
                    "detail": 0.033,     # ~30 FPS
                }.get(resource_mode, 0.05)
                if self._throttle_level == "throttle":
                    target_interval *= 2.0
                elif self._throttle_level == "reduce":
                    target_interval *= 1.5

                elapsed = time.monotonic() - now
                sleep_needed = target_interval - elapsed
                if sleep_needed > 0.003:
                    time.sleep(sleep_needed)
        finally:
            for runtime in self.cameras.values():
                self._close_camera(runtime)
            self.cameras.clear()
            self.capture_executor.shutdown(wait=True, cancel_futures=True)
            self._db_loop.run_until_complete(self._db_engine.dispose())
            self._db_loop.run_until_complete(self._db_loop.shutdown_asyncgens())
            self._db_loop.close()


def main() -> None:
    config = load_config()
    setup_logging(
        "sentinel.inference.runtime",
        log_file=Path(config.storage.logs_dir) / "inference.log",
    )
    runtime = SharedInferenceRuntime()
    signal.signal(signal.SIGINT, runtime.stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, runtime.stop)
    runtime.run()
    if runtime.restart_requested:
        logger.warning("Replacing inference process after clean shutdown")
        os.execv(sys.executable, [sys.executable, *sys.argv])


if __name__ == "__main__":
    main()
