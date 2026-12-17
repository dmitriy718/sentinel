"""TensorRT model loader and manager."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger("sentinel.inference.engine")

_MODEL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
_VALID_PRECISIONS = {"fp32", "fp16", "int8"}


class ModelNotProvisionedError(FileNotFoundError):
    """Raised when runtime weights were not explicitly installed."""


class ModelManager:
    """Manage explicitly provisioned YOLO artifacts and provenance."""

    def __init__(self, models_dir: str = "/mnt/sentinel-data/models"):
        self.models_dir = Path(models_dir)
        self.models_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_model_name(model_name: str) -> str:
        if not _MODEL_NAME_RE.fullmatch(model_name):
            raise ValueError("Model name contains unsupported characters")
        return model_name

    @staticmethod
    def _validate_precision(precision: str) -> str:
        if precision not in _VALID_PRECISIONS:
            raise ValueError(f"Precision must be one of {sorted(_VALID_PRECISIONS)}")
        return precision

    def get_engine_path(self, model_name: str = "yolov8s", precision: str = "fp16") -> Path:
        return self.models_dir / (
            f"{self._validate_model_name(model_name)}_"
            f"{self._validate_precision(precision)}.engine"
        )

    def get_onnx_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{self._validate_model_name(model_name)}.onnx"

    def get_pt_path(self, model_name: str = "yolov8s") -> Path:
        return self.models_dir / f"{self._validate_model_name(model_name)}.pt"

    def engine_exists(self, model_name: str = "yolov8s", precision: str = "fp16") -> bool:
        return self.get_engine_path(model_name, precision).exists()

    @staticmethod
    def _checksum_path(artifact: Path) -> Path:
        return artifact.with_suffix(f"{artifact.suffix}.sha256")

    @staticmethod
    def _provenance_path(artifact: Path) -> Path:
        return artifact.with_suffix(f"{artifact.suffix}.provenance.json")

    @staticmethod
    def calculate_sha256(artifact: Path) -> str:
        digest = hashlib.sha256()
        with artifact.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def write_checksum(self, artifact: Path) -> str:
        digest = self.calculate_sha256(artifact)
        checksum = self._checksum_path(artifact)
        temporary = checksum.with_suffix(f"{checksum.suffix}.tmp")
        temporary.write_text(f"{digest}  {artifact.name}\n", encoding="ascii")
        os.replace(temporary, checksum)
        return digest

    def verify_checksum(self, artifact: Path) -> None:
        checksum = self._checksum_path(artifact)
        if not checksum.is_file():
            raise ModelNotProvisionedError(
                f"Model checksum is missing for {artifact}. "
                "Run scripts/download_models.py to provision it."
            )
        expected = checksum.read_text(encoding="ascii").split()[0].lower()
        actual = self.calculate_sha256(artifact)
        if not expected or not hmac.compare_digest(expected, actual):
            raise RuntimeError(f"Model checksum verification failed: {artifact}")

    def write_provenance(
        self,
        artifact: Path,
        *,
        source: str,
        acquisition: str,
        license_identifier: str = "AGPL-3.0-or-later",
        parent_sha256: str | None = None,
    ) -> dict[str, str | int | None]:
        """Atomically record the artifact origin and the verified content hash."""
        if not source.strip():
            raise ValueError("Model provenance source cannot be empty")
        record: dict[str, str | int | None] = {
            "schema_version": 1,
            "artifact": artifact.name,
            "sha256": self.calculate_sha256(artifact),
            "source": source.strip(),
            "acquisition": acquisition,
            "license": license_identifier,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "parent_sha256": parent_sha256,
        }
        provenance = self._provenance_path(artifact)
        temporary = provenance.with_suffix(f"{provenance.suffix}.tmp")
        temporary.write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, provenance)
        return record

    def verify_provenance(self, artifact: Path) -> dict:
        """Verify the bounded provenance record against the artifact."""
        provenance = self._provenance_path(artifact)
        if not provenance.is_file():
            raise ModelNotProvisionedError(
                f"Model provenance is missing for {artifact}. "
                "Run scripts/download_models.py to provision it."
            )
        if provenance.stat().st_size > 16 * 1024:
            raise RuntimeError(f"Model provenance is unexpectedly large: {provenance}")
        try:
            record = json.loads(provenance.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Model provenance is unreadable: {provenance}") from exc
        required = {"schema_version", "artifact", "sha256", "source", "license"}
        if not isinstance(record, dict) or not required.issubset(record):
            raise RuntimeError(f"Model provenance is incomplete: {provenance}")
        if record["schema_version"] != 1 or record["artifact"] != artifact.name:
            raise RuntimeError(f"Model provenance does not match: {artifact}")
        actual = self.calculate_sha256(artifact)
        if not hmac.compare_digest(str(record["sha256"]).lower(), actual):
            raise RuntimeError(f"Model provenance hash mismatch: {artifact}")
        if not str(record["source"]).strip() or not str(record["license"]).strip():
            raise RuntimeError(f"Model provenance origin is incomplete: {provenance}")
        return record

    def resolve_runtime_model(
        self,
        model_name: str,
        precision: str,
    ) -> Path:
        """Resolve a verified engine or portable weight file without downloading."""
        engine_path = self.get_engine_path(model_name, precision)
        pt_path = self.get_pt_path(model_name)
        if precision == "int8" and not engine_path.is_file():
            raise ModelNotProvisionedError(
                f"INT8 requires a calibrated TensorRT engine for {model_name}; "
                "portable weights cannot provide INT8 inference."
            )
        selected = engine_path if engine_path.is_file() else pt_path
        if not selected.is_file():
            raise ModelNotProvisionedError(
                f"No model artifact is installed for {model_name}. "
                "Run scripts/download_models.py before starting inference."
            )
        self.verify_checksum(selected)
        self.verify_provenance(selected)
        return selected

    def download_model(
        self,
        model_name: str = "yolov8s",
        *,
        trust_existing: bool = False,
        source: str | None = None,
        download_url: str | None = None,
        expected_sha256: str | None = None,
        expected_size: int | None = None,
    ) -> Path:
        """Explicitly download YOLO weights and install them atomically."""
        model_name = self._validate_model_name(model_name)
        if expected_sha256 is not None and not re.fullmatch(
            r"[0-9a-fA-F]{64}", expected_sha256
        ):
            raise ValueError("Expected model SHA-256 is invalid")
        if expected_size is not None and not 1024 <= expected_size <= 2 * 1024**3:
            raise ValueError("Expected model size is outside the supported range")
        if download_url is not None:
            parsed = urlsplit(download_url)
            if parsed.scheme != "https" or parsed.hostname != "github.com":
                raise ValueError("Model download URL must be an allow-listed GitHub HTTPS asset")
        pt_path = self.get_pt_path(model_name)
        if pt_path.exists():
            checksum = self._checksum_path(pt_path)
            if checksum.exists():
                self.verify_checksum(pt_path)
            elif trust_existing:
                self.write_checksum(pt_path)
            else:
                raise ModelNotProvisionedError(
                    f"{pt_path} has no checksum. Re-run with --trust-existing "
                    "only if its origin has been verified."
                )
            provenance = self._provenance_path(pt_path)
            if provenance.exists():
                self.verify_provenance(pt_path)
            elif trust_existing and source:
                self.write_provenance(
                    pt_path,
                    source=source,
                    acquisition="operator-attested-existing",
                )
            else:
                raise ModelNotProvisionedError(
                    f"{pt_path} has no provenance record. Re-run with "
                    "--trust-existing and --source-url only after verifying origin."
                )
            actual = self.calculate_sha256(pt_path)
            if expected_sha256 and not hmac.compare_digest(
                expected_sha256.lower(), actual
            ):
                raise RuntimeError(f"Pinned model checksum mismatch: {pt_path}")
            if expected_size and pt_path.stat().st_size != expected_size:
                raise RuntimeError(f"Pinned model size mismatch: {pt_path}")
            logger.info("Verified existing model: %s", pt_path)
            return pt_path

        lock_path = self.models_dir / f".{model_name}.download.lock"
        try:
            lock_fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            age = time.time() - lock_path.stat().st_mtime
            if age > 1800:
                raise RuntimeError(
                    f"Stale model download lock found at {lock_path}; inspect and remove it."
                ) from exc
            raise RuntimeError(f"Model download already in progress: {lock_path}") from exc

        os.close(lock_fd)
        staging = self.models_dir / f".{model_name}.{os.getpid()}.part"
        try:
            if download_url:
                logger.info("Downloading pinned model asset %s", model_name)
                request = urllib.request.Request(
                    download_url,
                    headers={"User-Agent": "Sentinel-model-provisioner/2.2"},
                )
                digest = hashlib.sha256()
                size = 0
                maximum = expected_size or 2 * 1024**3
                with urllib.request.urlopen(request, timeout=30) as response:
                    with staging.open("xb") as output:
                        while True:
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > maximum:
                                raise RuntimeError(
                                    "Model download exceeded its pinned size"
                                )
                            digest.update(chunk)
                            output.write(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                if expected_size is not None and size != expected_size:
                    raise RuntimeError(
                        f"Model size verification failed for {model_name}"
                    )
                if expected_sha256 and not hmac.compare_digest(
                    digest.hexdigest(), expected_sha256.lower()
                ):
                    raise RuntimeError(
                        f"Model checksum verification failed for {model_name}"
                    )
            else:
                logger.info(
                    "Downloading %s through Ultralytics asset registry",
                    model_name,
                )
                from ultralytics.utils.downloads import attempt_download_asset

                downloaded = Path(
                    attempt_download_asset(f"{model_name}.pt")
                ).resolve()
                if not downloaded.is_file() or downloaded.stat().st_size < 1024:
                    raise RuntimeError(f"Downloaded model is invalid: {downloaded}")
                shutil.copyfile(downloaded, staging)
            os.replace(staging, pt_path)
            self.write_checksum(pt_path)
            self.write_provenance(
                pt_path,
                source=(
                    source
                    or download_url
                    or "https://github.com/ultralytics/assets/releases"
                ),
                acquisition=(
                    "pinned-https-asset"
                    if download_url
                    else "ultralytics-attempt-download-asset"
                ),
            )
            logger.info("Model saved and verified: %s", pt_path)
            return pt_path
        finally:
            staging.unlink(missing_ok=True)
            lock_path.unlink(missing_ok=True)

    def export_to_engine(
        self,
        model_name: str = "yolov8s",
        precision: str = "fp16",
        imgsz: int = 640,
        calibration_data: str | None = None,
        workspace_mb: int | None = None,
    ) -> Path:
        """Export YOLO model to a host-specific TensorRT engine (CUDA / Jetson)."""
        engine_path = self.get_engine_path(model_name, precision)
        if engine_path.exists():
            self.verify_checksum(engine_path)
            logger.info("Verified existing engine: %s", engine_path)
            return engine_path

        pt_path = self.resolve_runtime_model(model_name, "fp32")
        logger.info("Exporting %s to TensorRT %s", model_name, precision)

        from ultralytics import YOLO

        model = YOLO(str(pt_path))
        quantize = 16 if precision == "fp16" else 8 if precision == "int8" else None
        if quantize == 8 and not calibration_data:
            raise ValueError(
                "INT8 export requires a representative calibration dataset"
            )
        export_kwargs: dict[str, object] = {
            "format": "engine",
            "quantize": quantize,
            "data": calibration_data,
            "imgsz": imgsz,
            "device": 0,
        }
        if workspace_mb is not None:
            export_kwargs["workspace"] = max(float(workspace_mb) / 1024.0, 0.25)
        model.export(**export_kwargs)

        exported = pt_path.with_suffix(".engine")
        if exported.exists() and exported != engine_path:
            os.replace(exported, engine_path)
        if not engine_path.is_file():
            raise RuntimeError("Ultralytics did not produce the expected TensorRT engine")

        digest = self.write_checksum(engine_path)
        parent_digest = self.calculate_sha256(pt_path)
        self.write_provenance(
            engine_path,
            source=f"derived-from:{pt_path.name}",
            acquisition="local-tensorrt-export",
            parent_sha256=parent_digest,
        )
        from sentinel.inference.tensorrt_builder import seal_engine_hmac  # noqa: PLC0415

        hmac_record = seal_engine_hmac(engine_path, onnx_sha256=parent_digest)
        meta = {
            "model_name": model_name,
            "precision": precision,
            "imgsz": imgsz,
            "sha256": digest,
            "trt_hmac": hmac_record["hmac_sha256"],
            "portable": False,
        }
        meta_path = engine_path.with_suffix(".json")
        temporary = meta_path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, meta_path)

        logger.info("Engine saved and verified: %s", engine_path)
        return engine_path
