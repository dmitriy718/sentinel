"""Automated TensorRT Engine Builder for Sentinel AI.

Executes asynchronous background compilation of YOLO and custom vision models
into optimized TensorRT execution engines (.engine) using either `trtexec`
or the Ultralytics TensorRT export backend with FP16/INT8 quantization and calibration.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from sentinel.inference.engine import ModelManager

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
    error_message: str | None = None
    logs: list[str] = field(default_factory=list)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: str | None = None
    build_duration_seconds: float | None = None


class TensorRTBuilder:
    """Asynchronous manager for TensorRT engine builds."""

    _jobs: dict[str, EngineBuildJob] = {}
    _lock = threading.Lock()

    def __init__(self, models_dir: str | Path):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.model_manager = ModelManager(self.models_dir)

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

            sha256 = None
            if sha_file.is_file():
                try:
                    sha256 = sha_file.read_text(encoding="ascii").split()[0]
                except OSError:
                    pass

            engines.append(
                {
                    "filename": engine_file.name,
                    "path": str(engine_file),
                    "size_bytes": engine_file.stat().st_size,
                    "sha256": sha256,
                    "has_provenance": provenance_file.is_file(),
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

        # Spawn background build thread
        thread = threading.Thread(
            target=self._run_build_thread,
            args=(job_id, model_name, precision, input_size, batch_size, calibration_data, workspace_mb),
            daemon=True,
        )
        thread.start()
        return job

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
        job.status = "building"
        job.progress = 10
        job.logs.append(f"[{datetime.now(timezone.utc).isoformat()}] Starting TensorRT build for {model_name} ({precision})")

        try:
            # 1. Resolve source PT or ONNX model
            pt_path = self.model_manager.get_pt_path(model_name)
            if not pt_path.is_file():
                job.logs.append(f"Model {model_name}.pt not found locally. Provisioning...")
                pt_path = self.model_manager.download_model(model_name)
                job.logs.append(f"Provisioned source weights: {pt_path}")

            job.progress = 30
            engine_target = self.model_manager.get_engine_path(model_name, precision)

            # 2. Check if trtexec or Ultralytics export is available
            trtexec = self.find_trtexec()
            if trtexec and pt_path.with_suffix(".onnx").is_file():
                onnx_path = pt_path.with_suffix(".onnx")
                job.logs.append(f"Building via trtexec at {trtexec} from {onnx_path}")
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
                    if calibration_data:
                        cmd.append(f"--calib={calibration_data}")

                job.progress = 50
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                job.logs.extend(res.stdout.splitlines()[-20:])
                if res.returncode != 0:
                    raise RuntimeError(f"trtexec failed: {res.stderr}")
            else:
                # Use Ultralytics export engine
                job.logs.append(f"Exporting via Ultralytics YOLO TensorRT backend for {model_name}...")
                job.progress = 50
                from ultralytics import YOLO

                model = YOLO(str(pt_path))
                quantize = 16 if precision == "fp16" else 8 if precision == "int8" else None
                if quantize == 8 and not calibration_data:
                    raise ValueError("INT8 export requires calibration data")

                model.export(
                    format="engine",
                    quantize=quantize,
                    data=calibration_data,
                    imgsz=input_size,
                    batch=batch_size,
                    device=0,
                )

                exported = pt_path.with_suffix(".engine")
                if exported.exists() and exported != engine_target:
                    os.replace(exported, engine_target)

            if not engine_target.is_file():
                raise RuntimeError(f"Engine file was not generated: {engine_target}")

            job.progress = 90
            digest = self.model_manager.write_checksum(engine_target)
            parent_digest = self.model_manager.calculate_sha256(pt_path)
            self.model_manager.write_provenance(
                engine_target,
                source=f"derived-from:{pt_path.name}",
                acquisition="automated-tensorrt-builder",
                parent_sha256=parent_digest,
            )

            job.engine_path = str(engine_target)
            job.sha256 = digest
            job.progress = 100
            job.status = "completed"
            job.logs.append(f"Successfully compiled and verified {engine_target.name} (SHA: {digest[:16]}...)")

        except Exception as exc:
            logger.exception("TensorRT compilation failed for %s", model_name)
            job.status = "failed"
            job.error_message = str(exc)
            job.logs.append(f"ERROR: {exc}")
        finally:
            job.completed_at = datetime.now(timezone.utc).isoformat()
            job.build_duration_seconds = round(time.time() - start_time, 2)
