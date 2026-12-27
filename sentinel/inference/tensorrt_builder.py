"""Automated TensorRT Engine Builder for Sentinel AI.

Executes asynchronous background compilation of YOLO and custom vision models
into optimized TensorRT execution engines (.engine) using either `trtexec`
or the Ultralytics TensorRT export backend with FP16/INT8 quantization and calibration.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import subprocess
import threading
import time
from typing import Any, Literal
import uuid

from sentinel.inference.engine import ModelManager
from sentinel.provenance.key_vault import KeyVault, zeroize_bytearray
from sentinel.security.hardware_rot import global_hardware_rot

logger = logging.getLogger("sentinel.inference.tensorrt_builder")

_TRTEXEC_PATHS = [
    "/usr/src/tensorrt/bin/trtexec",
    "/usr/local/cuda/bin/trtexec",
    "/usr/bin/trtexec",
]


@dataclass
class EngineBuildJob:
    """State and progress of a TensorRT engine compilation job."""

    job_id: str
    model_name: str
    precision: Literal["fp32", "fp16", "int8"]
    input_size: int
    batch_size: int
    status: Literal["queued", "building", "completed", "failed", "cancelled"] = "queued"
    progress: int = 0  # 0 - 100
    engine_path: str | None = None
    sha256: str | None = None
    trt_hmac: str | None = None
    error_message: str | None = None
    logs: list[str] = field(default_factory=list)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: str | None = None
    build_duration_seconds: float | None = None


class EngineTamperError(RuntimeError):
    """Raised when a TensorRT .engine binary fails KeyVault HMAC attestation."""


def engine_hmac_sidecar_path(engine_path: str | Path) -> Path:
    path = Path(engine_path)
    return path.with_suffix(f"{path.suffix}.hmac.json")


def resolve_gpu_identifier(device_index: int = 0) -> str:
    """Resolve hardware GPU UUID/name identifier for binding compiled TensorRT caches."""
    override = os.environ.get("SENTINEL_TRT_GPU_ID")
    if override:
        return override.strip()
    try:
        import pynvml  # noqa: PLC0415

        pynvml.nvmlInit()
        handle = pynvml.nvmlDeviceGetHandleByIndex(device_index)
        gpu_uuid = pynvml.nvmlDeviceGetUUID(handle)
        if isinstance(gpu_uuid, bytes):
            gpu_uuid = gpu_uuid.decode("utf-8", errors="ignore")
        if gpu_uuid:
            return str(gpu_uuid).strip()
    except Exception:
        pass
    try:
        import torch  # noqa: PLC0415

        if torch.cuda.is_available() and device_index < torch.cuda.device_count():
            props = torch.cuda.get_device_properties(device_index)
            uuid_attr = getattr(props, "uuid", None)
            if uuid_attr is not None:
                return f"GPU-{uuid_attr}"
            return f"{props.name}-sm{props.major}{props.minor}"
    except Exception:
        pass
    return "gpu-unbound-host"


def resolve_trt_version() -> str:
    override = os.environ.get("SENTINEL_TRT_VERSION")
    if override:
        return override.strip()
    try:
        import tensorrt as trt  # type: ignore[import-not-found]  # noqa: PLC0415

        return str(getattr(trt, "__version__", "unknown"))
    except Exception:
        return "trt-runtime-default"


def compute_trt_engine_hmac(
    vault_trt_key: bytes,
    *,
    onnx_sha256: str,
    gpu_id: str,
    trt_version: str,
    engine_bytes: bytes | None = None,
    engine_path: str | Path | None = None,
) -> str:
    """Compute ``HMAC-SHA256(vault_trt_key, onnx_sha256 || gpu_id || trt_version || engine_bytes)``."""
    if not vault_trt_key:
        raise ValueError("vault_trt_key cannot be empty")
    if (engine_bytes is None) == (engine_path is None):
        raise ValueError("Provide exactly one of engine_bytes or engine_path")

    mac = hmac.new(vault_trt_key, digestmod=hashlib.sha256)
    header = f"sentinel-trt-hmac-v1|{onnx_sha256.strip().lower()}|{gpu_id.strip()}|{trt_version.strip()}|"
    mac.update(header.encode("utf-8"))
    if engine_bytes is not None:
        mac.update(engine_bytes)
    else:
        assert engine_path is not None
        with Path(engine_path).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                mac.update(chunk)
    return mac.hexdigest()


def seal_engine_hmac(
    engine_path: str | Path,
    *,
    onnx_sha256: str,
    gpu_id: str | None = None,
    trt_version: str | None = None,
    vault: KeyVault | None = None,
) -> dict[str, Any]:
    """Bind a compiled TensorRT ``.engine`` cache file to a KeyVault HMAC sidecar."""
    target = Path(engine_path)
    if not target.is_file():
        raise FileNotFoundError(f"TensorRT engine not found: {target}")
    active_vault = vault or global_hardware_rot.vault
    resolved_gpu = gpu_id or resolve_gpu_identifier(0)
    resolved_trt = trt_version or resolve_trt_version()

    trt_key = bytearray(active_vault.derive_trt_hmac_key())
    try:
        tag = compute_trt_engine_hmac(
            bytes(trt_key),
            onnx_sha256=onnx_sha256,
            gpu_id=resolved_gpu,
            trt_version=resolved_trt,
            engine_path=target,
        )
    finally:
        zeroize_bytearray(trt_key)

    record = {
        "schema_version": 1,
        "engine": target.name,
        "onnx_sha256": onnx_sha256.strip().lower(),
        "gpu_id": resolved_gpu,
        "trt_version": resolved_trt,
        "hmac_sha256": tag,
        "sealed_at": datetime.now(timezone.utc).isoformat(),
    }
    sidecar = engine_hmac_sidecar_path(target)
    tmp = sidecar.with_suffix(f"{sidecar.suffix}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, sidecar)
        try:
            dir_fd = os.open(str(sidecar.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return record


def _verify_engine_hmac_record(
    target: Path,
    *,
    expected_onnx_sha256: str | None = None,
    expected_gpu_id: str | None = None,
    expected_trt_version: str | None = None,
    vault: KeyVault | None = None,
    engine_bytes: bytes | None = None,
) -> dict[str, Any]:
    sidecar = engine_hmac_sidecar_path(target)
    if not sidecar.is_file():
        raise EngineTamperError(f"Missing TensorRT HMAC attestation sidecar: {sidecar}")
    if sidecar.stat().st_size > 16 * 1024:
        raise EngineTamperError(f"Oversized TensorRT HMAC sidecar: {sidecar}")

    try:
        record = json.loads(sidecar.read_text(encoding="utf-8"))
    except Exception as exc:
        raise EngineTamperError(f"Corrupted TensorRT HMAC sidecar {sidecar}: {exc}") from exc

    required = {"schema_version", "engine", "onnx_sha256", "gpu_id", "trt_version", "hmac_sha256"}
    if not isinstance(record, dict) or not required.issubset(record):
        raise EngineTamperError(f"Incomplete TensorRT HMAC sidecar: {sidecar}")
    if record["schema_version"] != 1 or record["engine"] != target.name:
        raise EngineTamperError(f"TensorRT HMAC sidecar name mismatch for {target.name}")

    onnx_sha = str(record["onnx_sha256"]).lower()
    gpu_id = str(record["gpu_id"])
    trt_ver = str(record["trt_version"])
    recorded_hmac = str(record["hmac_sha256"]).lower()

    if expected_onnx_sha256 and not hmac.compare_digest(onnx_sha, expected_onnx_sha256.lower()):
        raise EngineTamperError("TensorRT engine parent ONNX SHA-256 mismatch")
    if expected_gpu_id and gpu_id != expected_gpu_id:
        raise EngineTamperError(
            f"TensorRT engine GPU UUID mismatch (expected {expected_gpu_id}, cached {gpu_id})"
        )
    if expected_trt_version and trt_ver != expected_trt_version:
        raise EngineTamperError(
            f"TensorRT version mismatch (expected {expected_trt_version}, cached {trt_ver})"
        )

    active_vault = vault or global_hardware_rot.vault
    trt_key = bytearray(active_vault.derive_trt_hmac_key())
    try:
        actual_hmac = compute_trt_engine_hmac(
            bytes(trt_key),
            onnx_sha256=onnx_sha,
            gpu_id=gpu_id,
            trt_version=trt_ver,
            engine_bytes=engine_bytes,
            engine_path=None if engine_bytes is not None else target,
        )
    finally:
        zeroize_bytearray(trt_key)

    if not hmac.compare_digest(recorded_hmac, actual_hmac):
        raise EngineTamperError(
            f"Refusing to deserialize tampered TensorRT engine binary: {target}"
        )
    return record


def verify_engine_hmac(
    engine_path: str | Path,
    *,
    expected_onnx_sha256: str | None = None,
    expected_gpu_id: str | None = None,
    expected_trt_version: str | None = None,
    vault: KeyVault | None = None,
) -> dict[str, Any]:
    """Verify ``.engine`` HMAC sidecar before TensorRT deserialization; raises :class:`EngineTamperError`."""
    target = Path(engine_path)
    if not target.is_file():
        raise EngineTamperError(f"TensorRT engine binary is missing: {target}")
    return _verify_engine_hmac_record(
        target,
        expected_onnx_sha256=expected_onnx_sha256,
        expected_gpu_id=expected_gpu_id,
        expected_trt_version=expected_trt_version,
        vault=vault,
    )


def load_verified_engine_bytes(
    engine_path: str | Path,
    *,
    expected_onnx_sha256: str | None = None,
    expected_gpu_id: str | None = None,
    expected_trt_version: str | None = None,
    vault: KeyVault | None = None,
) -> bytes:
    """Read ``.engine`` once (no symlink/TOCTOU), verify KeyVault HMAC over those bytes, and return them."""
    target = Path(engine_path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError as exc:
        raise EngineTamperError(f"TensorRT engine binary is missing or unsafe: {target}") from exc
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise EngineTamperError(f"TensorRT engine must be a regular file: {target}")
        engine_bytes = fh.read()
    _verify_engine_hmac_record(
        target,
        expected_onnx_sha256=expected_onnx_sha256,
        expected_gpu_id=expected_gpu_id,
        expected_trt_version=expected_trt_version,
        vault=vault,
        engine_bytes=engine_bytes,
    )
    return engine_bytes


class TensorRTBuilder:
    """Asynchronous manager for TensorRT engine builds."""

    _jobs: OrderedDict[str, EngineBuildJob] = OrderedDict()
    _max_jobs = 128
    _lock = threading.Lock()

    def __init__(self, models_dir: str | Path, *, vault: KeyVault | None = None):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.model_manager = ModelManager(self.models_dir)
        self.vault = vault or global_hardware_rot.vault

    def seal_engine(
        self,
        engine_path: str | Path,
        *,
        onnx_sha256: str,
        gpu_id: str | None = None,
        trt_version: str | None = None,
    ) -> dict[str, Any]:
        return seal_engine_hmac(
            engine_path,
            onnx_sha256=onnx_sha256,
            gpu_id=gpu_id,
            trt_version=trt_version,
            vault=self.vault,
        )

    def verify_engine(
        self,
        engine_path: str | Path,
        *,
        expected_onnx_sha256: str | None = None,
        expected_gpu_id: str | None = None,
        expected_trt_version: str | None = None,
    ) -> dict[str, Any]:
        return verify_engine_hmac(
            engine_path,
            expected_onnx_sha256=expected_onnx_sha256,
            expected_gpu_id=expected_gpu_id,
            expected_trt_version=expected_trt_version,
            vault=self.vault,
        )

    def load_engine_bytes(
        self,
        engine_path: str | Path,
        *,
        expected_onnx_sha256: str | None = None,
        expected_gpu_id: str | None = None,
        expected_trt_version: str | None = None,
    ) -> bytes:
        return load_verified_engine_bytes(
            engine_path,
            expected_onnx_sha256=expected_onnx_sha256,
            expected_gpu_id=expected_gpu_id,
            expected_trt_version=expected_trt_version,
            vault=self.vault,
        )

    @staticmethod
    def find_trtexec() -> str | None:
        """Locate the trtexec binary on the system or Jetson environment."""
        which_path = shutil.which("trtexec")
        if which_path:
            return which_path
        for candidate in _TRTEXEC_PATHS:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return None

    def list_jobs(self) -> list[dict[str, Any]]:
        """Return all tracked engine build jobs."""
        with self._lock:
            return [asdict(job) for job in self._jobs.values()]

    def get_job(self, job_id: str) -> EngineBuildJob | None:
        """Get status of a specific compilation job."""
        with self._lock:
            return self._jobs.get(job_id)

    def list_compiled_engines(self) -> list[dict[str, Any]]:
        """List all compiled TensorRT engines in the models directory."""
        engines: list[dict[str, Any]] = []
        for engine_file in self.models_dir.glob("*.engine"):
            sha_file = engine_file.with_suffix(".engine.sha256")
            provenance_file = engine_file.with_suffix(".engine.provenance.json")
            hmac_file = engine_hmac_sidecar_path(engine_file)

            sha256 = None
            if sha_file.is_file():
                try:
                    sha256 = sha_file.read_text(encoding="ascii").split()[0]
                except OSError:
                    pass

            trt_hmac = None
            if hmac_file.is_file():
                try:
                    trt_hmac = json.loads(hmac_file.read_text(encoding="utf-8")).get("hmac_sha256")
                except (OSError, json.JSONDecodeError):
                    pass

            engines.append(
                {
                    "filename": engine_file.name,
                    "path": str(engine_file),
                    "size_bytes": engine_file.stat().st_size,
                    "sha256": sha256,
                    "has_provenance": provenance_file.is_file(),
                    "has_hmac": hmac_file.is_file(),
                    "trt_hmac": trt_hmac,
                    "created_at": datetime.fromtimestamp(
                        engine_file.stat().st_mtime, timezone.utc
                    ).isoformat(),
                }
            )
        return engines

    def start_build(
        self,
        model_name: str = "yolo11s",
        *,
        precision: Literal["fp32", "fp16", "int8"] = "fp16",
        input_size: int = 640,
        batch_size: int = 1,
        calibration_data: str | None = None,
        workspace_mb: int = 2048,
    ) -> EngineBuildJob:
        """Queue and asynchronously launch a TensorRT compilation job."""
        job_id = f"trtbld-{uuid.uuid4().hex[:12]}"
        job = EngineBuildJob(
            job_id=job_id,
            model_name=model_name,
            precision=precision,
            input_size=input_size,
            batch_size=batch_size,
        )

        with self._lock:
            self._jobs[job_id] = job
            while len(self._jobs) > self._max_jobs:
                self._jobs.popitem(last=False)

        # Spawn background build thread
        thread = threading.Thread(
            target=self._run_build_thread,
            args=(job_id, model_name, precision, input_size, batch_size, calibration_data, workspace_mb),
            daemon=True,
        )
        thread.start()
        return job

    def _validate_calibration_data(self, calibration_data: str | None) -> str | None:
        if calibration_data is None:
            return None
        raw = str(calibration_data).strip()
        if not raw:
            return None
        if "\x00" in raw or ".." in Path(raw).parts:
            raise ValueError("Invalid calibration_data path")
        cand = Path(raw)
        if cand.is_symlink():
            raise ValueError("calibration_data must not be a symlink")
        allowed_roots = [self.models_dir.resolve()]
        env_cal_dir = (os.environ.get("SENTINEL_CALIBRATION_DIR") or "").strip()
        if env_cal_dir:
            allowed_roots.append(Path(env_cal_dir).resolve())
        try:
            st = os.lstat(cand)
        except OSError as exc:
            raise ValueError(f"calibration_data file is not accessible: {raw}") from exc
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise ValueError("calibration_data must be a regular non-symlink file")
        resolved = cand.resolve(strict=True)
        if not any(resolved.is_relative_to(root) for root in allowed_roots):
            raise ValueError("calibration_data must reside inside the allowed models/calibration directory")
        return str(resolved)

    def _job_log(self, job: EngineBuildJob, message: str) -> None:
        with self._lock:
            job.logs.append(message)

    def _job_log_extend(self, job: EngineBuildJob, lines: list[str]) -> None:
        with self._lock:
            job.logs.extend(lines)

    def _run_build_thread(
        self,
        job_id: str,
        model_name: str,
        precision: str,
        input_size: int,
        batch_size: int,
        calibration_data: str | None,
        workspace_mb: int,
    ) -> None:
        """Worker thread executing the compilation."""
        job = self.get_job(job_id)
        if not job:
            return

        start_time = time.time()
        with self._lock:
            job.status = "building"
            job.progress = 10
            job.logs.append(
                f"[{datetime.now(timezone.utc).isoformat()}] Starting TensorRT build for {model_name} ({precision})"
            )

        try:
            safe_calibration_data = self._validate_calibration_data(calibration_data)

            # 1. Resolve source PT or ONNX model
            pt_path = self.model_manager.get_pt_path(model_name)
            if not pt_path.is_file():
                self._job_log(job, f"Model {model_name}.pt not found locally. Provisioning...")
                pt_path = self.model_manager.download_model(model_name)
                self._job_log(job, f"Provisioned source weights: {pt_path}")

            with self._lock:
                job.progress = 30
            engine_target = self.model_manager.get_engine_path(model_name, precision)

            # 2. Check if trtexec or Ultralytics export is available
            trtexec = self.find_trtexec()
            if trtexec and pt_path.with_suffix(".onnx").is_file():
                onnx_path = pt_path.with_suffix(".onnx")
                self.model_manager.verify_checksum(onnx_path)
                self.model_manager.verify_provenance(onnx_path)
                self._job_log(job, f"Building via trtexec at {trtexec} from {onnx_path}")
                cmd = [
                    trtexec,
                    f"--onnx={onnx_path}",
                    f"--saveEngine={engine_target}",
                    f"--memPoolSize=workspace:{workspace_mb}",
                ]
                if precision == "fp16":
                    cmd.append("--fp16")
                elif precision == "int8":
                    cmd.append("--int8")
                    if safe_calibration_data:
                        cmd.append(f"--calib={safe_calibration_data}")

                with self._lock:
                    job.progress = 50
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                self._job_log_extend(job, res.stdout.splitlines()[-20:])
                if res.returncode != 0:
                    raise RuntimeError(f"trtexec failed: {res.stderr}")
            else:
                # Verify .pt integrity and provenance BEFORE invoking YOLO(...) (pickle/weights load)
                self.model_manager.verify_checksum(pt_path)
                self.model_manager.verify_provenance(pt_path)
                self._job_log(
                    job,
                    f"Exporting via Ultralytics YOLO TensorRT backend for {model_name}...",
                )
                with self._lock:
                    job.progress = 50
                from ultralytics import YOLO

                model = YOLO(str(pt_path))
                quantize = 16 if precision == "fp16" else 8 if precision == "int8" else None
                if quantize == 8 and not safe_calibration_data:
                    raise ValueError("INT8 export requires calibration data")

                model.export(
                    format="engine",
                    quantize=quantize,
                    data=safe_calibration_data,
                    imgsz=input_size,
                    batch=batch_size,
                    device=0,
                )

                exported = pt_path.with_suffix(".engine")
                if exported.exists() and exported != engine_target:
                    os.replace(exported, engine_target)

            if not engine_target.is_file():
                raise RuntimeError(f"Engine file was not generated: {engine_target}")

            with self._lock:
                job.progress = 90
            digest = self.model_manager.write_checksum(engine_target)
            source_model_path = (
                pt_path.with_suffix(".onnx")
                if pt_path.with_suffix(".onnx").is_file()
                else pt_path
            )
            parent_digest = self.model_manager.calculate_sha256(source_model_path)
            self.model_manager.write_provenance(
                engine_target,
                source=f"derived-from:{source_model_path.name}",
                acquisition="automated-tensorrt-builder",
                parent_sha256=parent_digest,
            )
            hmac_rec = self.seal_engine(
                engine_target,
                onnx_sha256=parent_digest,
            )

            with self._lock:
                job.engine_path = str(engine_target)
                job.sha256 = digest
                job.trt_hmac = str(hmac_rec["hmac_sha256"])
                job.progress = 100
                job.status = "completed"
                job.logs.append(
                    f"Successfully compiled and HMAC-sealed {engine_target.name} (SHA: {digest[:16]}...)"
                )

        except Exception as exc:
            logger.exception("TensorRT compilation failed for %s", model_name)
            with self._lock:
                job.status = "failed"
                job.error_message = str(exc)
                job.logs.append(f"ERROR: {exc}")
        finally:
            with self._lock:
                job.completed_at = datetime.now(timezone.utc).isoformat()
                job.build_duration_seconds = round(time.time() - start_time, 2)
