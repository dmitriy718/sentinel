"""Run all enabled cameras with one shared model and bounded frame batches."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

sys.path.insert(0, str(Path(__file__).parent.parent))

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from sentinel.config import load_config
from sentinel.gpu_runtime import (
    ACTION_DETECT_POSE_BURST,
    ACTION_SKIP,
    CameraVoIInput,
    GPURoiTensorBus,
    GPUWorkerCoordinator,
    NVMLGovernor,
    VoIScheduler,
    get_default_nvml_governor,
    get_default_voi_scheduler,
    get_default_vram_ledger,
    read_camera_epistemic_sd,
)
from sentinel.inference.cpu_pool import OrderedCameraWorkerPool
from sentinel.inference.engine import ModelManager
from sentinel.inference.gpu import (
    GPUUnavailableError,
    configure_gpu_vram_ledger,
    publish_status,
    require_gpu,
)
from sentinel.inference.live import (
    CaptureReader,
    EncodeBudget,
    LiveDemand,
    LiveOutput,
    LiveSettings,
    TransientPublisher,
)
from sentinel.inference.live_nvenc import LiveEncoderManager
from sentinel.inference.pipeline import DetectionPipeline
try:
    from sentinel.inference.tamper_cuda import TamperForensicsStage
except ImportError:  # environments without PyTorch (e.g. core unit-test runner)
    TamperForensicsStage = None  # type: ignore[assignment,misc]
from sentinel.inference.zero_copy_decode import (
    DecodeCapabilities,
    ZeroCopyFrameSource,
    detect_decode_capabilities,
    select_decode_backend,
)
from sentinel.license import validate_license
from sentinel.models.base import get_engine
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.zone import Zone
from sentinel.startup_validation import validate_startup_config
from sentinel.utils.camera_source import (
    is_camera_uri_protected,
    redact_camera_uri,
    reveal_camera_uri,
)
from sentinel.utils.logging import setup_logging
from sentinel.utils.transient_redis import get_transient_redis

logger = logging.getLogger("sentinel.inference.runtime")


@dataclass
class CameraDefinition:
    camera_id: int
    tenant_id: int
    source_uri: str
    source_type: str
    zones: list[dict]
    profile_config: dict
    decode_backend: str = "auto"


@dataclass
class CameraRuntime:
    definition: CameraDefinition
    pipeline: DetectionPipeline
    reader: CaptureReader
    last_seq: int = 0
    was_connected: bool = False


def build_tamper_stage(config) -> TamperForensicsStage | None:
    """Create the shared :class:`TamperForensicsStage` when enabled in config."""
    tamper_cfg = getattr(config, "tamper", None)
    if tamper_cfg is None or not bool(getattr(tamper_cfg, "enabled", False)):
        return None
    if TamperForensicsStage is None:
        from sentinel.inference.tamper_cuda import TamperForensicsStage as _TamperForensicsStage

        return _TamperForensicsStage.from_config(config)
    return TamperForensicsStage.from_config(config)


def build_live_encoder_manager(
    config,
    *,
    vram_ledger=None,
    idle_stop_s: float = 30.0,
    streamer_factory=None,
) -> LiveEncoderManager | None:
    """Create a demand-gated :class:`LiveEncoderManager` only when WHEP+NVENC are enabled."""
    streaming = getattr(config, "streaming", None)
    if streaming is None:
        return None
    if not (bool(streaming.whep_enabled) and bool(streaming.live_nvenc_enabled)):
        return None
    publish_secret = (
        streaming.resolve_mediamtx_publish_secret()
        if callable(getattr(streaming, "resolve_mediamtx_publish_secret", None))
        else getattr(streaming, "mediamtx_publish_secret", None)
    )
    return LiveEncoderManager(
        vram_ledger=vram_ledger,
        rtsp_base_url=getattr(streaming, "mediamtx_rtsp_url", "rtsp://mediamtx:8554"),
        publish_secret=publish_secret,
        idle_stop_s=idle_stop_s,
        streamer_factory=streamer_factory,
    )


def build_zero_copy_source_for_camera(
    definition: CameraDefinition,
    config,
    *,
    vram_ledger=None,
    caps: DecodeCapabilities | None = None,
) -> ZeroCopyFrameSource | None:
    """Create an opt-in :class:`ZeroCopyFrameSource` according to decode_backend config."""
    cam_req = str(getattr(definition, "decode_backend", "auto") or "auto").strip().lower()
    cfg_req = str(getattr(config.inference, "decode_backend", "auto") or "auto").strip().lower()
    requested = cam_req if cam_req and cam_req != "auto" else cfg_req
    if requested in {"opencv_cpu", "cpu"}:
        return None
    return ZeroCopyFrameSource(
        camera_id=definition.camera_id,
        source_uri=definition.source_uri,
        source_type=definition.source_type,
        requested_backend=requested,  # type: ignore[arg-type]
        nvdec_max_surfaces=int(getattr(config.inference, "nvdec_max_surfaces", 3)),
        vram_ledger=vram_ledger,
        caps=caps,
    )


def aggregate_decode_telemetry(
    cameras: dict[int, CameraRuntime],
    config,
    *,
    caps: DecodeCapabilities | None = None,
) -> dict:
    """Aggregate honest decode transfer telemetry across active camera readers."""
    eff_caps = caps or detect_decode_capabilities()
    cfg_req = str(getattr(config.inference, "decode_backend", "auto") or "auto").strip().lower()
    default_backend = select_decode_backend("rtsp", cfg_req, caps=eff_caps)  # type: ignore[arg-type]

    if not cameras:
        return {
            "backend_selected": default_backend,
            "decode_mode": "host_copy_fallback"
            if default_backend in {"ffmpeg_pinned", "opencv_cpu"}
            else "gpu_zero_copy",
            "zero_copy_active": False,
            "frames_decoded": 0,
            "zero_copy_frames": 0,
            "d2h_bytes_copied": 0,
            "h2d_bytes_copied": 0,
            "host_copies_count": 0,
            "cameras": {},
        }

    per_cam: dict[str, dict] = {}
    frames_decoded = 0
    zero_copy_frames = 0
    d2h_bytes = 0
    h2d_bytes = 0
    host_copies = 0
    modes: set[str] = set()
    backends: list[str] = []
    all_zc_active = True

    for cam_id, runtime in sorted(cameras.items()):
        tele = runtime.reader.decode_telemetry()
        per_cam[str(cam_id)] = tele
        frames_decoded += int(tele.get("frames_decoded", 0))
        zero_copy_frames += int(tele.get("zero_copy_frames", 0))
        d2h_bytes += int(tele.get("d2h_bytes_copied", 0))
        h2d_bytes += int(tele.get("h2d_bytes_copied", 0))
        host_copies += int(tele.get("host_copies_count", 0))
        modes.add(str(tele.get("decode_mode", "host_copy_fallback")))
        backends.append(str(tele.get("backend_selected", default_backend)))
        if not bool(tele.get("zero_copy_active", False)):
            all_zc_active = False

    if "host_copy_fallback" in modes or h2d_bytes > 0:
        decode_mode = "host_copy_fallback"
        zero_copy_active = False
    elif "gpu_lazy_d2h" in modes or d2h_bytes > 0 or host_copies > 0:
        decode_mode = "gpu_lazy_d2h"
        zero_copy_active = False
    elif zero_copy_frames > 0 and all_zc_active:
        decode_mode = "gpu_zero_copy"
        zero_copy_active = True
    else:
        decode_mode = (
            "host_copy_fallback"
            if default_backend in {"ffmpeg_pinned", "opencv_cpu"}
            else "gpu_zero_copy"
        )
        zero_copy_active = False

    return {
        "backend_selected": backends[0] if len(set(backends)) == 1 else "mixed",
        "decode_mode": decode_mode,
        "zero_copy_active": zero_copy_active,
        "frames_decoded": frames_decoded,
        "zero_copy_frames": zero_copy_frames,
        "d2h_bytes_copied": d2h_bytes,
        "h2d_bytes_copied": h2d_bytes,
        "host_copies_count": host_copies,
        "cameras": per_cam,
    }


def resolve_camera_source_for_inference(
    camera_id: int,
    source_type: str | None,
    raw_uri: str | None,
    *,
    environment: str = "production",
) -> tuple[str | None, str | None]:
    """Validate and decrypt a camera URI for inference, quarantining unsafe/corrupt rows.

    Returns ``(plaintext_uri, None)`` when safe to start capture, or
    ``(None, quarantine_reason)`` when the camera must be quarantined without
    affecting other cameras. All logged URIs are strictly redacted.
    """
    if not isinstance(raw_uri, str) or not raw_uri.strip():
        logger.error("Camera %s quarantined: missing source_uri", camera_id)
        return None, "missing_source_uri"

    is_prod = (environment or "").strip().lower() == "production"
    if not is_camera_uri_protected(raw_uri, source_type):
        redacted = redact_camera_uri(raw_uri)
        if is_prod:
            logger.error(
                "Camera %s quarantined: unprotected RTSP credential in production "
                "(uri=%s); run 'sentinelctl cameras verify-credentials --repair'",
                camera_id,
                redacted,
            )
            return None, "unprotected_rtsp_uri"
        logger.warning(
            "Camera %s has unprotected RTSP credential (uri=%s); "
            "run 'sentinelctl cameras verify-credentials --repair'",
            camera_id,
            redacted,
        )

    try:
        return reveal_camera_uri(raw_uri), None
    except Exception as exc:
        logger.error(
            "Camera %s quarantined: credential decryption failed (%s, uri=%s)",
            camera_id,
            type(exc).__name__,
            redact_camera_uri(raw_uri),
        )
        return None, "credential_decryption_failed"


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
        env_name = getattr(config, "environment", "production")
        for camera in cameras:
            source_uri, quarantine_reason = resolve_camera_source_for_inference(
                camera.id,
                camera.source_type,
                camera.source_uri,
                environment=env_name,
            )
            if quarantine_reason is not None or source_uri is None:
                continue
            profile = profile_by_camera.get(camera.id)
            definitions[camera.id] = CameraDefinition(
                camera_id=camera.id,
                tenant_id=camera.tenant_id,
                source_uri=source_uri,
                source_type=camera.source_type,
                zones=zones_by_profile.get(profile.id, []) if profile else [],
                profile_config=(profile.config or {}) if profile else {},
                decode_backend=str(getattr(camera, "decode_backend", "auto") or "auto"),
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
        self._gpu_paused = False
        self.gpu = None
        self.vram_ledger = get_default_vram_ledger(0)
        self.gpu_coordinator: GPUWorkerCoordinator | None = None
        self._worker_id = f"inference-{os.getpid()}"
        self._worker_heartbeat_at = 0.0
        self.gpu_bus: GPURoiTensorBus | None = None
        self._decode_caps: DecodeCapabilities = detect_decode_capabilities()
        self.voi_scheduler: VoIScheduler = get_default_voi_scheduler(0)
        self.nvml_governor: NVMLGovernor = get_default_nvml_governor(0)
        self._nvml_tick_at = 0.0
        self._ledger_publish_at = 0.0
        self.face_stage = None
        self.pattern_stage = None
        self.gop_forensics = None
        self.tamper_stage: TamperForensicsStage | None = build_tamper_stage(self.config)
        self._pattern_status_at = 0.0
        self._status_at = 0.0
        import redis as redis_sync

        self._status_redis = redis_sync.Redis.from_url(
            self.config.redis.url, socket_connect_timeout=2, socket_timeout=2
        )
        self._transient_redis = None
        try:
            self._transient_redis = get_transient_redis(self.config, socket_timeout=0.1)
        except Exception:
            self._transient_redis = None
        self._loaded_model_sha256: str | None = None
        self._loaded_trt_hmac: str | None = None
        # Reuse one loop and engine for periodic reconciliation. Creating an
        # asyncio loop every five seconds can close it before aiosqlite worker
        # callbacks settle, producing tracebacks and unbounded edge-device logs.
        self._db_loop = asyncio.new_event_loop()
        self._db_engine = get_engine(self.config.database.url)
        # AI Vision live view. One capture reader thread per licensed camera
        # reads at source rate (latest-frame slot, no backlog); live JPEG
        # encoding happens only while a viewer's demand key exists and within
        # one global encode budget. redis-transient is optional: failures
        # pause live encoding and never affect detection.
        self.live_settings = LiveSettings.from_config(self.config)
        transient_factory = lambda: get_transient_redis(self.config)  # noqa: E731
        self.live_demand = LiveDemand(transient_factory)
        self.live_publisher = TransientPublisher(transient_factory)
        self.live_output = LiveOutput(self.live_publisher, self.live_demand)
        self.encode_budget = EncodeBudget(self.live_settings.encode_budget_fps)
        self._live_stats_at = 0.0
        self.live_encoder_manager: LiveEncoderManager | None = build_live_encoder_manager(
            self.config, vram_ledger=self.vram_ledger
        )
        self.cpu_pool = OrderedCameraWorkerPool()

    @property
    def _device_label(self) -> str:
        if self.gpu is None:
            return "GPU"
        return f"cuda:{self.gpu.device_index} {self.gpu.name}"

    def stop(self, *_args) -> None:
        self.running = False

    def _validate_startup(self) -> None:
        """Validate startup configuration for the inference worker; fail closed in production."""
        report = validate_startup_config(self.config, role="inference")
        for finding in report.warnings:
            logger.warning(
                "Startup validation warning [%s/%s]: %s",
                finding.component,
                finding.code,
                finding.message,
            )
        for finding in report.errors:
            logger.error(
                "Startup validation error [%s/%s]: %s",
                finding.component,
                finding.code,
                finding.message,
            )
        if self.config.environment == "production" and not report.ok:
            summary = "; ".join(f"{f.code}: {f.message}" for f in report.errors)
            raise RuntimeError(
                f"Refusing to start Sentinel inference worker in production with fatal configuration errors: {summary}"
            )

    def _pause_readers_for_gpu_pause(self) -> None:
        if getattr(self, "_gpu_paused", False):
            return
        self._gpu_paused = True
        single_reader = getattr(self, "reader", None)
        if single_reader is not None and callable(getattr(single_reader, "pause", None)):
            single_reader.pause()
        for runtime in getattr(self, "cameras", {}).values():
            reader = getattr(runtime, "reader", None)
            if reader is not None and callable(getattr(reader, "pause", None)):
                reader.pause()

    def _resume_readers_from_gpu_pause(self) -> None:
        if not getattr(self, "_gpu_paused", False):
            return
        self._gpu_paused = False
        if getattr(self, "_throttle_level", None) == "pause":
            return
        single_reader = getattr(self, "reader", None)
        if single_reader is not None and callable(getattr(single_reader, "resume", None)):
            single_reader.resume()
        for runtime in getattr(self, "cameras", {}).values():
            reader = getattr(runtime, "reader", None)
            if reader is not None and callable(getattr(reader, "resume", None)):
                reader.resume()

    def _drain_gpu_for_pause(self) -> None:
        """Pause readers, synchronize CUDA work, and empty PyTorch cache before ACKing pause."""
        self._pause_readers_for_gpu_pause()
        try:
            import torch

            if torch.cuda.is_available():
                if self.gpu is not None:
                    torch.cuda.synchronize(self.gpu.device_index)
                else:
                    torch.cuda.synchronize()
                if hasattr(torch.cuda, "empty_cache"):
                    torch.cuda.empty_cache()
        except Exception:
            logger.debug("CUDA drain sync skipped", exc_info=True)

    def _poll_gpu_pause(self) -> bool:
        """Poll coordinator for an active pause request; no-op if Redis is unavailable."""
        if self.gpu_coordinator is None:
            if getattr(self, "_gpu_paused", False):
                self._resume_readers_from_gpu_pause()
            return False
        try:
            paused = bool(
                self.gpu_coordinator.ack_pause_if_requested(
                    self._worker_id,
                    drain_fn=self._drain_gpu_for_pause,
                )
            )
        except Exception:
            logger.debug("GPU pause coordinator poll skipped", exc_info=True)
            return False
        if paused:
            self._pause_readers_for_gpu_pause()
        elif getattr(self, "_gpu_paused", False):
            self._resume_readers_from_gpu_pause()
        return paused

    def _release_own_redis_vram_leases(self) -> None:
        """Release all Redis VRAM leases owned by this inference process on clean shutdown."""
        if self.vram_ledger is None or self._status_redis is None:
            return
        gpu_uuid = (
            self.gpu_coordinator.gpu_uuid
            if self.gpu_coordinator is not None
            else f"gpu-{self.vram_ledger.device_index}"
        )
        released: set[tuple[str, str]] = set()
        try:
            leases = self.vram_ledger.read_redis_leases(self._status_redis, gpu_uuid=gpu_uuid)
            for lease in leases.values():
                if lease.get("owner_id") == self.vram_ledger.owner_id:
                    slot_name = str(lease.get("slot") or "")
                    tag = str(lease.get("tag") or "")
                    if slot_name and tag:
                        self.vram_ledger.release_redis_slot(
                            self._status_redis, slot_name, tag, gpu_uuid=gpu_uuid
                        )
                        released.add((slot_name, tag))
        except Exception:
            logger.debug("Could not enumerate Redis VRAM leases on shutdown", exc_info=True)
        try:
            snap = self.vram_ledger.snapshot()
            for slot_name, slot_data in (snap.get("slots") or {}).items():
                for tag in list((slot_data.get("allocations") or {}).keys()):
                    if (slot_name, tag) not in released:
                        self.vram_ledger.release_redis_slot(
                            self._status_redis, slot_name, tag, gpu_uuid=gpu_uuid
                        )
        except Exception:
            logger.debug("Could not release local VRAM leases on shutdown", exc_info=True)

    def _ensure_model(self) -> None:
        if self.model is not None:
            return
        from ultralytics import YOLO

        manager = ModelManager(self.config.storage.models_dir)
        artifact = manager.resolve_runtime_model(
            self.config.inference.model_name,
            self.config.inference.precision,
        )
        self._loaded_model_sha256 = manager.calculate_sha256(artifact)
        self._loaded_trt_hmac = None
        if artifact.suffix == ".engine":
            from sentinel.inference.tensorrt_builder import verify_engine_hmac  # noqa: PLC0415

            hmac_record = verify_engine_hmac(artifact)
            self._loaded_trt_hmac = str(hmac_record["hmac_sha256"])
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
            try:
                self.vram_ledger = configure_gpu_vram_ledger(
                    self.gpu,
                    apply_hardware_caps=True,
                    redis_client=self._status_redis,
                )
            except Exception:
                logger.debug(
                    "Redis VRAM coordination unavailable during startup; falling back to local ledger",
                    exc_info=True,
                )
                self.vram_ledger = configure_gpu_vram_ledger(
                    self.gpu,
                    apply_hardware_caps=True,
                    redis_client=None,
                )
            self.gpu_coordinator = GPUWorkerCoordinator(
                self._status_redis,
                gpu_uuid=f"gpu-{self.gpu.device_index}",
                device_index=self.gpu.device_index,
            )
            try:
                self.gpu_coordinator.register_worker(
                    self._worker_id,
                    role="inference",
                    pid=os.getpid(),
                )
            except Exception:
                logger.debug("GPU worker registration skipped (Redis unavailable)", exc_info=True)
            try:
                self.gpu_bus = GPURoiTensorBus(
                    device_index=self.gpu.device_index,
                    vram_ledger=self.vram_ledger,
                )
            except Exception:
                logger.warning("GPURoiTensorBus initialization deferred", exc_info=True)
            self.vram_ledger.reconcile_with_nvml()
            self.vram_ledger.publish(self._status_redis)
            if self.live_encoder_manager is not None:
                self.live_encoder_manager.set_vram_ledger(self.vram_ledger)
            publish_status(
                self._status_redis,
                "running",
                gpu=self.gpu,
                decode_telemetry=self.collect_decode_telemetry(),
                whep_encoder=self.collect_whep_encoder_status(),
                tamper=self.collect_tamper_status(),
            )
            return True
        return False

    def _init_face_stage(self) -> None:
        from sentinel.faces.live import LiveFaceStage

        faces = self.config.faces
        if not faces.enabled:
            self.face_stage = LiveFaceStage(
                unavailable_reason="face recognition kill switch is engaged (faces.enabled=false)"
            )
            return
        from sentinel.faces.model_manifest import face_models_dir

        from sentinel.utils.transient_redis import get_transient_redis

        self.face_stage = LiveFaceStage.from_models_dir(
            str(face_models_dir(self.config)),
            live_fps=faces.live_fps,
            max_people=faces.max_people_per_frame,
            device_id=self.gpu.device_index if self.gpu else 0,
            transient=get_transient_redis(self.config, socket_timeout=0.5),
            vram_ledger=self.vram_ledger,
            gpu_bus=self.gpu_bus,
            pad_policy=faces.pad_policy,
            pad_ir_policy=faces.pad_ir_policy,
            pad_model_sha256=faces.pad_model_sha256,
        )
        if self.face_stage.available:
            logger.info("Live face detection ready on GPU %s", self._device_label)

    def _init_pattern_stage(self) -> None:
        from sentinel.patterns.stage import PatternStage

        self.pattern_stage = PatternStage.from_config(
            self.config,
            device_id=self.gpu.device_index if self.gpu else 0,
            redis_client=self._status_redis,
            gpu_bus=self.gpu_bus,
            vram_ledger=self.vram_ledger,
        )
        if self.pattern_stage.available:
            logger.info("Early Warning pattern stage ready on GPU %s", self._device_label)

    def _init_gop_forensics(self) -> None:
        models_dir = Path(self.config.storage.models_dir)
        candidates = (
            models_dir / "provenance" / "gop_forensics_fp16.onnx",
            models_dir / "gop_forensics_fp16.onnx",
        )
        model_path = next((p for p in candidates if p.is_file()), None)
        if model_path is None:
            self.gop_forensics = None
            return
        try:
            from sentinel.provenance.gop_forensics_cuda import GOPForensicsCUDA

            self.gop_forensics = GOPForensicsCUDA(
                model_path,
                device_id=self.gpu.device_index if self.gpu else 0,
                vram_ledger=self.vram_ledger,
                verify_manifest=True,
            )
            logger.info("GOP forensics CUDA head ready (%s)", model_path.name)
        except Exception:
            logger.warning("GOP forensics initialization unavailable", exc_info=True)
            self.gop_forensics = None

    def _refresh_pattern_settings(self) -> None:
        if self.pattern_stage is None or not self.cameras:
            return
        from sentinel.patterns.policy import load_pattern_settings

        async def load():
            async with async_sessionmaker(self._db_engine, expire_on_commit=False)() as session:
                return await load_pattern_settings(
                    session,
                    patterns_enabled=self.config.patterns.enabled,
                    camera_ids=set(self.cameras),
                )

        try:
            resolved = self._db_loop.run_until_complete(load())
        except Exception:
            # Fail-safe per plan R1/F2: on reconcile error keep last-known state
            # (a cold start has no settings, which fails closed to off).
            logger.exception("Could not reconcile Early Warning settings; keeping last-known state")
            return
        for camera_id, runtime in self.cameras.items():
            self.pattern_stage.set_settings(camera_id, resolved.get(camera_id), runtime.pipeline.trace)

    def _refresh_face_gates(self) -> None:
        if self.face_stage is None or not self.cameras:
            return
        from sentinel.faces.gates import load_camera_contexts

        async def load():
            async with async_sessionmaker(self._db_engine, expire_on_commit=False)() as session:
                return await load_camera_contexts(
                    session,
                    faces_enabled=self.config.faces.enabled,
                    camera_ids=set(self.cameras),
                )

        try:
            contexts = self._db_loop.run_until_complete(load())
        except Exception:
            logger.exception("Could not evaluate face compliance gates; face stage stays closed")
            contexts = {}
        for camera_id, runtime in self.cameras.items():
            ctx = contexts.get(camera_id)
            p2_stream = self.gpu_bus.p2_stream if self.gpu_bus is not None else None
            if ctx is None:
                self.face_stage.forget(camera_id)
                self.vram_ledger.on_face_gate_decision(camera_id, False, p2_stream=p2_stream)
                continue
            self.face_stage.set_gate(camera_id, ctx.gate, runtime.pipeline.trace, context=ctx)
            self.vram_ledger.on_face_gate_decision(
                camera_id, bool(ctx.gate.open), p2_stream=p2_stream
            )

    def _reconcile(self) -> None:
        definitions = self._db_loop.run_until_complete(
            load_camera_definitions(self.config, self._db_engine)
        )
        for camera_id in set(self.cameras) - set(definitions):
            runtime = self.cameras.pop(camera_id)
            self._close_camera(runtime)
            if self.gpu_bus is not None:
                self.gpu_bus.forget_camera(camera_id)
            else:
                self.vram_ledger.unregister_p2_camera(camera_id)
            if self.face_stage is not None:
                self.face_stage.forget(camera_id)
            if self.pattern_stage is not None:
                self.pattern_stage.forget(camera_id)
            if self.tamper_stage is not None:
                self.tamper_stage.reset_reference(camera_id)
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
                    tamper_stage=self.tamper_stage,
                )
                pipeline.running = True
                pipeline.live = self.live_output
                reader = self._start_reader(definition)
                self.cameras[camera_id] = CameraRuntime(definition, pipeline, reader)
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
                    or runtime.definition.decode_backend != definition.decode_backend
                )
                runtime.definition = definition
                runtime.pipeline.zones = definition.zones
                runtime.pipeline.profile_config = definition.profile_config
                if source_changed:
                    self._stop_reader(runtime.reader)
                    self.cpu_pool.flush_camera(camera_id, timeout=5.0)
                    if self.live_encoder_manager is not None:
                        self.live_encoder_manager.stop_camera(camera_id)
                    if self.tamper_stage is not None:
                        self.tamper_stage.reset_reference(camera_id)
                    runtime.reader = self._start_reader(definition)
                    runtime.last_seq = 0
                    runtime.was_connected = False
        if definitions:
            self._ensure_model()
        for runtime in self.cameras.values():
            runtime.pipeline.gpu_bus = self.gpu_bus
            runtime.pipeline.face_stage = self.face_stage
            runtime.pipeline.pattern_stage = self.pattern_stage
            runtime.pipeline.gop_forensics = self.gop_forensics
            runtime.pipeline.tamper_stage = self.tamper_stage
            if self._loaded_model_sha256 is not None:
                runtime.pipeline._loaded_model_sha256 = self._loaded_model_sha256
            if self._loaded_trt_hmac is not None:
                runtime.pipeline._loaded_trt_hmac = self._loaded_trt_hmac
        self._refresh_face_gates()
        self._refresh_pattern_settings()
        # Deterministic VRAMLedger slot caps and ORT kSameAsRequested arenas
        # replace the legacy 5-second torch.cuda.empty_cache() global sync stall.
        self.vram_ledger.publish(self._status_redis)
        import gc
        gc.collect()

    def collect_decode_telemetry(self) -> dict:
        return aggregate_decode_telemetry(
            self.cameras, self.config, caps=self._decode_caps
        )

    def collect_whep_encoder_status(self) -> dict:
        if self.live_encoder_manager is not None:
            return self.live_encoder_manager.status()
        return {
            "enabled": False,
            "active_cameras": [],
            "nvenc_available": False,
            "sei_embedded": False,
            "sei_sync_mode": "disabled",
            "total_frames_pushed": 0,
        }

    def collect_tamper_status(self) -> dict:
        if self.tamper_stage is not None:
            return self.tamper_stage.status()
        tamper_cfg = getattr(self.config, "tamper", None)
        return {
            "enabled": False,
            "device_policy": str(getattr(tamper_cfg, "device", "auto")),
            "last_device_used": "none",
            "check_hz": float(getattr(tamper_cfg, "check_hz", 1.0)),
            "cameras_monitored": 0,
            "confirmed_events_total": 0,
            "avg_latency_ms": 0.0,
            "frames_analyzed": 0,
            "frames_skipped_cadence": 0,
        }

    def _sync_tamper_reconnects(self) -> None:
        """Reset tamper baseline when a camera reader drops and reconnects."""
        if self.tamper_stage is None:
            return
        for camera_id, runtime in list(self.cameras.items()):
            connected = bool(getattr(runtime.reader, "connected", False))
            if not connected and runtime.was_connected:
                runtime.was_connected = False
                self.tamper_stage.reset_reference(camera_id)
            elif connected:
                runtime.was_connected = True

    def _feed_live_encoder(self, camera_id: int, captured) -> None:
        manager = self.live_encoder_manager
        if manager is None:
            return
        has_demand = self.live_demand.whep_watched(camera_id)
        if not has_demand:
            manager.ensure_streaming(
                camera_id, 0, 0, self.live_settings.max_fps, has_demand=False
            )
            return
        frame = (
            captured.ensure_cpu_bgr()
            if callable(getattr(captured, "ensure_cpu_bgr", None))
            else getattr(captured, "frame", None)
        )
        if frame is None or not hasattr(frame, "shape") or not hasattr(frame, "tobytes"):
            return
        height, width = int(frame.shape[0]), int(frame.shape[1])
        pts_ns = int(getattr(captured, "monotonic_pts_ns", None) or time.monotonic_ns())
        manager.push_frame(
            camera_id,
            frame.tobytes(),
            width=width,
            height=height,
            fps=self.live_settings.max_fps,
            seq=int(getattr(captured, "seq", 0)),
            monotonic_pts_ns=pts_ns,
            has_demand=True,
        )

    def _start_reader(self, definition: CameraDefinition) -> CaptureReader:
        self.live_demand.register(definition.camera_id)
        zero_copy_source = build_zero_copy_source_for_camera(
            definition,
            self.config,
            vram_ledger=self.vram_ledger,
            caps=self._decode_caps,
        )
        reader = CaptureReader(
            definition.camera_id,
            definition.source_uri,
            definition.source_type,
            settings=self.live_settings,
            demand=self.live_demand,
            budget=self.encode_budget,
            publisher=self.live_publisher,
            zero_copy_source=zero_copy_source,
            gpu_bus=self.gpu_bus,
        )
        if self._throttle_level == "pause" or self._gpu_paused:
            reader.pause()
        reader.start()
        return reader

    @staticmethod
    def _stop_reader(reader: CaptureReader) -> None:
        reader.stop()
        reader.join(timeout=10)
        if reader.is_alive():
            logger.warning(
                "Camera %s capture reader did not stop within 10 s", reader.camera_id
            )

    def _close_camera(self, runtime: CameraRuntime) -> None:
        self._stop_reader(runtime.reader)
        self.cpu_pool.flush_camera(runtime.definition.camera_id, timeout=5.0)
        self.live_demand.unregister(runtime.definition.camera_id)
        if self.live_encoder_manager is not None:
            self.live_encoder_manager.stop_camera(runtime.definition.camera_id)
        runtime.pipeline.shutdown()

    def _publish_live_stats(self, now: float) -> None:
        """Expose per-camera reader metrics to the API's /metrics endpoint."""
        if now - self._live_stats_at < 5:
            return
        self._live_stats_at = now
        stats = {
            "updated": time.time(),
            "encode_budget_fps": self.live_settings.encode_budget_fps,
            "encode_active_variants": self.encode_budget.active_variants(),
            "demand_errors": self.live_demand.errors,
            "publish_errors": self.live_publisher.errors,
            "cpu_pool": self.cpu_pool.stats(),
            "whep_encoder": self.collect_whep_encoder_status(),
            "cameras": {
                str(camera_id): runtime.reader.stats()
                for camera_id, runtime in self.cameras.items()
            },
        }
        self.live_publisher.write_stats(stats)

    def run(self) -> None:
        self._validate_startup()
        if not self.wait_for_gpu():
            return
        self.live_demand.start()
        self._init_face_stage()
        self._init_pattern_stage()
        self._init_gop_forensics()
        try:
            while self.running:
                now = time.monotonic()
                if now - self._nvml_tick_at >= 1.0:
                    self._nvml_tick_at = now
                    nvml_ctrl = self.nvml_governor.publish(self._status_redis)
                    scaled_fps = max(
                        1.0,
                        self.live_settings.encode_budget_fps * nvml_ctrl.encode_fps_scale,
                    )
                    self.encode_budget.total_fps = float(scaled_fps)
                if now - self._ledger_publish_at >= 5.0:
                    self._ledger_publish_at = now
                    if self.live_encoder_manager is not None:
                        self.live_encoder_manager.reap_idle()
                    self.vram_ledger.reconcile_with_nvml()
                    self.vram_ledger.publish(self._status_redis)
                    self.voi_scheduler.publish(self._status_redis)
                if now - self._worker_heartbeat_at >= 10.0:
                    self._worker_heartbeat_at = now
                    if self.gpu_coordinator is not None:
                        try:
                            self.gpu_coordinator.heartbeat_worker(
                                self._worker_id,
                                role="inference",
                                pid=os.getpid(),
                            )
                        except Exception:
                            logger.debug("GPU worker heartbeat skipped", exc_info=True)
                    try:
                        self.vram_ledger.renew_own_redis_leases(self._status_redis)
                    except Exception:
                        logger.debug("VRAM lease renewal skipped", exc_info=True)
                if now - self._status_at >= 10:
                    self._status_at = now
                    publish_status(
                        self._status_redis,
                        "running",
                        gpu=self.gpu,
                        decode_telemetry=self.collect_decode_telemetry(),
                        whep_encoder=self.collect_whep_encoder_status(),
                        tamper=self.collect_tamper_status(),
                    )
                    if self.face_stage is not None:
                        self.face_stage.publish_status(self._status_redis)
                if self.pattern_stage is not None and now - self._pattern_status_at >= 5:
                    self._pattern_status_at = now
                    self.pattern_stage.poll_throttle(self._status_redis)
                    self.pattern_stage.publish_status(self._status_redis)
                if now - self.last_reconcile >= 5:
                    self._reconcile()
                    self.last_reconcile = now
                self._publish_live_stats(now)
                if self._poll_gpu_pause():
                    time.sleep(0.05)
                    continue
                if not self.cameras:
                    time.sleep(1.0)
                    continue
                self._sync_tamper_reconnects()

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
                            runtime.reader.pause()
                    self._throttle_level = level
                    time.sleep(0.5)
                    continue
                if self._throttle_level == "pause":
                    if self.tamper_stage is not None:
                        self.tamper_stage.reset_all()
                    if not self._gpu_paused:
                        for runtime in self.cameras.values():
                            runtime.reader.resume()
                self._throttle_level = level
                self._cycle += 1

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
                skip_non_burst = bool(self._cycle % divisor)
                burst_allowed = (
                    self.pattern_stage is not None
                    and self._throttle_level not in ("throttle", "pause")
                )
                if skip_non_burst and not burst_allowed:
                    time.sleep(0.03)
                    continue
                # Evaluate Dual-Ascent Lagrangian VoI schedule bounded by min(C_mode, C_NVML)
                mode_budget_ms = {
                    "efficiency": 12.0,
                    "balanced": 20.0,
                    "detail": 28.0,
                }.get(resource_mode, 20.0)
                nvml_last = self.nvml_governor.last_state
                nvml_budget_ms = (
                    nvml_last.budget_ms if nvml_last is not None else mode_budget_ms
                )
                nvml_cutoff = bool(nvml_last.emergency_cutoff) if nvml_last is not None else False
                effective_budget_ms = min(mode_budget_ms, nvml_budget_ms)

                if self._transient_redis is None:
                    try:
                        self._transient_redis = get_transient_redis(
                            self.config, socket_timeout=0.1
                        )
                    except Exception:
                        self._transient_redis = None
                transient_client = self._transient_redis

                voi_inputs: list[CameraVoIInput] = []
                camera_epi_sd: dict[int, float] = {}
                for camera_id, runtime in list(self.cameras.items()):
                    wants_burst = bool(
                        self.pattern_stage is not None
                        and self.pattern_stage.wants_frames(camera_id)
                    )
                    rec_active = bool(
                        getattr(getattr(runtime.pipeline, "recorder", None), "active", False)
                    )
                    epi_sd = read_camera_epistemic_sd(
                        camera_id,
                        transient_redis=transient_client,
                        pattern_stage=self.pattern_stage,
                    )
                    camera_epi_sd[camera_id] = epi_sd
                    zone_risk = min(1.0, 0.25 * len(runtime.definition.zones))
                    kin_entropy = 0.85 if wants_burst else 0.10
                    voi_inputs.append(
                        CameraVoIInput(
                            camera_id=camera_id,
                            kinematic_entropy=kin_entropy,
                            epistemic_sd=epi_sd,
                            zone_risk=zone_risk,
                            active_alert=rec_active,
                            stage="critical" if rec_active else None,
                        )
                    )

                voi_plan = self.voi_scheduler.schedule(
                    voi_inputs,
                    budget_ms=effective_budget_ms,
                    max_budget_ms=28.0,
                    emergency_cutoff=nvml_cutoff,
                )

                # Take the newest frame from each VoI-selected reader; a camera whose reader
                # has nothing newer than the last inferred frame is skipped, so
                # the same or a stale frame is never inferred twice.
                frames = []
                for camera_id, runtime in list(self.cameras.items()):
                    action_a = voi_plan.actions.get(camera_id, ACTION_SKIP)
                    is_pinned = camera_id in voi_plan.pinned_cameras
                    if not is_pinned:
                        if action_a == ACTION_SKIP:
                            continue
                        if (
                            skip_non_burst
                            and action_a != ACTION_DETECT_POSE_BURST
                            and not (
                                self.pattern_stage is not None
                                and self.pattern_stage.wants_frames(camera_id)
                            )
                        ):
                            continue
                    captured = runtime.reader.take_new(runtime.last_seq)
                    if captured is not None:
                        frames.append((camera_id, captured))
                if not frames or self.model is None:
                    time.sleep(0.03 if skip_non_burst else 0.05)
                    continue
                batch_size = min(
                    self.config.inference.batch_size, len(frames)
                )
                det_conf = (
                    min(
                        float(self.config.inference.tracker_low_threshold),
                        float(self.config.inference.confidence_threshold),
                    )
                    if self.config.inference.tracker == "bytetrack"
                    else float(self.config.inference.confidence_threshold)
                )
                for offset in range(0, len(frames), batch_size):
                    chunk = frames[offset : offset + batch_size]
                    started = time.perf_counter()
                    use_gpu_batch = (
                        self.gpu_bus is not None
                        and str(getattr(self.config.inference, "decode_backend", "auto")).strip().lower()
                        not in {"cpu", "opencv_cpu"}
                        and all(getattr(cap, "gpu_rgb_chw", None) is not None for _cid, cap in chunk)
                    )
                    if use_gpu_batch and self.gpu_bus is not None:
                        try:
                            for cid, cap in chunk:
                                if (
                                    self.gpu_bus.get_frame_rgb_gpu(cid, expected_seq=cap.seq)
                                    is None
                                ):
                                    self.gpu_bus.ingest_dlpack(
                                        cid,
                                        cap.gpu_rgb_chw,
                                        pix_fmt="rgb",
                                        seq=cap.seq,
                                    )
                            model_input = self.gpu_bus.prepare_yolo_batch(
                                [cid for cid, _cap in chunk],
                                imgsz=self.config.inference.input_size,
                                fp16=self.use_half,
                            )
                        except Exception:
                            logger.debug("GPU zero-copy YOLO batch prep failed; falling back to host frames", exc_info=True)
                            model_input = [captured.frame for _camera_id, captured in chunk]
                    else:
                        model_input = [captured.frame for _camera_id, captured in chunk]
                    results = self.model(
                        model_input,
                        verbose=False,
                        conf=det_conf,
                        imgsz=self.config.inference.input_size,
                        quantize=16 if self.use_half else None,
                        device=self.gpu.device_index,
                    )
                    infer_ms = (time.perf_counter() - started) * 1000 / max(len(chunk), 1)
                    batch_bucket = len(chunk)
                    for (camera_id, captured), result in zip(
                        chunk,
                        results,
                        strict=True,
                    ):
                        runtime = self.cameras.get(camera_id)
                        if runtime is None:
                            continue
                        runtime.last_seq = captured.seq
                        if self.gpu_bus is not None:
                            try:
                                if getattr(captured, "gpu_rgb_chw", None) is not None:
                                    if (
                                        self.gpu_bus.get_frame_rgb_gpu(
                                            camera_id, expected_seq=captured.seq
                                        )
                                        is None
                                    ):
                                        self.gpu_bus.ingest_dlpack(
                                            camera_id,
                                            captured.gpu_rgb_chw,
                                            pix_fmt="rgb",
                                            seq=captured.seq,
                                        )
                                else:
                                    self.gpu_bus.upload_frame_bgr(
                                        camera_id, captured.frame, seq=captured.seq
                                    )
                            except Exception:
                                logger.debug("GPU tensor bus upload skipped", exc_info=True)
                        cam_action = voi_plan.actions.get(camera_id, 1)
                        iobind_ms = (
                            self.gpu_bus.last_pose_iobind_ms
                            if self.gpu_bus is not None and self.gpu_bus.last_pose_iobind_ms > 0
                            else None
                        )
                        pattern_gpu_ms = (
                            float(self.pattern_stage.camera_gpu_ms(camera_id))
                            if self.pattern_stage is not None
                            and callable(getattr(self.pattern_stage, "camera_gpu_ms", None))
                            else 0.0
                        )
                        extra_gpu_ms = (
                            pattern_gpu_ms
                            if pattern_gpu_ms > 0.0
                            else (float(iobind_ms) if iobind_ms is not None else 0.0)
                        )
                        combined_gpu_ms = infer_ms + extra_gpu_ms
                        self.voi_scheduler.record_trajectory(
                            kinematic_entropy=0.85 if cam_action == ACTION_DETECT_POSE_BURST else 0.15,
                            epistemic_sd=camera_epi_sd.get(camera_id, 0.0),
                            zone_risk=min(1.0, 0.25 * len(runtime.definition.zones)),
                            nvml_headroom=voi_plan.nvml_headroom,
                            action_a=cam_action,
                            gpu_ms=combined_gpu_ms,
                            alert_info_gain=1.0 if camera_id in voi_plan.pinned_cameras else 0.0,
                            tenant_id=runtime.definition.tenant_id,
                        )
                        bus_bucket = self.gpu_bus.last_bucket if self.gpu_bus is not None else batch_bucket
                        vram_alloc = self.vram_ledger.allocated_mb
                        vram_total = self.vram_ledger.total_memory_mb
                        p2_kernels = self.vram_ledger.p2_face_kernels_for(camera_id)
                        p2_open = self.vram_ledger.is_p2_gate_open(camera_id)
                        dev_label = self._device_label
                        voi_lam = voi_plan.lambda_shadow_price

                        def _finish_camera_frame(
                            _rt=runtime,
                            _cap=captured,
                            _res=result,
                            _ims=infer_ms,
                            _dev=dev_label,
                            _lam=voi_lam,
                            _bkt=bus_bucket,
                            _va=vram_alloc,
                            _vt=vram_total,
                            _p2k=p2_kernels,
                            _p2o=p2_open,
                            _iob=iobind_ms,
                        ) -> None:
                            if not _rt.pipeline.running:
                                return
                            if (
                                getattr(_cap, "annexb_packets", None)
                                and getattr(_rt.pipeline, "recorder", None) is not None
                            ):
                                for pkt in _cap.annexb_packets:
                                    _rt.pipeline.recorder.feed_annexb_packet(
                                        pkt,
                                        pts_s=_cap.ts,
                                        monotonic_pts_ns=getattr(_cap, "monotonic_pts_ns", None),
                                        qp_hint=getattr(_cap, "qp_hint", 26.0),
                                    )
                            _rt.pipeline.process_result(
                                getattr(_cap, "_cpu_bgr", None)
                                if hasattr(_cap, "_cpu_bgr")
                                else _cap.frame,
                                _res,
                                infer_ms=_ims,
                                device=_dev,
                                seq=_cap.seq,
                                capture_ts=_cap.ts,
                                gpu_rgb_chw=getattr(_cap, "gpu_rgb_chw", None),
                                captured=_cap,
                            )
                            self._feed_live_encoder(_rt.definition.camera_id, _cap)
                            _rt.pipeline.trace.gpu_bus(
                                voi_lambda=_lam,
                                bucket=_bkt,
                                vram_allocated_mb=_va,
                                vram_total_mb=_vt,
                                p2_face_kernels=_p2k,
                                p2_gate_open=_p2o,
                                pose_iobind_ms=_iob,
                            )

                        self.cpu_pool.submit(camera_id, _finish_camera_frame)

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
                if self.pattern_stage is not None:
                    self.pattern_stage.record_loop_ms(elapsed * 1000.0)
                sleep_needed = target_interval - elapsed
                if sleep_needed > 0.003:
                    time.sleep(sleep_needed)
        finally:
            self.cpu_pool.shutdown(wait=True, timeout=10.0)
            if self.live_encoder_manager is not None:
                self.live_encoder_manager.stop_all()
            if self.pattern_stage is not None:
                self.pattern_stage.stop()
            if self.gpu_bus is not None:
                self.gpu_bus.shutdown()
            else:
                self.vram_ledger.zeroize_all_p2(reason="runtime_shutdown")
            if self.tamper_stage is not None:
                self.tamper_stage.reset_all()
            for runtime in self.cameras.values():
                self._close_camera(runtime)
            self.cameras.clear()
            self.live_demand.stop()
            self._release_own_redis_vram_leases()
            if self.gpu_coordinator is not None:
                try:
                    self.gpu_coordinator.unregister_worker(self._worker_id)
                except Exception:
                    logger.debug("GPU worker unregister skipped", exc_info=True)
            if self._transient_redis is not None:
                try:
                    self._transient_redis.close()
                except Exception:
                    pass
                self._transient_redis = None
            try:
                self._status_redis.close()
            except Exception:
                pass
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
