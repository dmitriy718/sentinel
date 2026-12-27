"""Explicitly provision Sentinel model artifacts for offline runtime use."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import sys
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sentinel.config import load_config
from sentinel.faces.model_manifest import (
    FACE_MODELS,
    PAD_MODEL,
    PAD_MODELS,
    FaceModelError,
    FaceModelSpec,
    face_models_dir,
    verify_artifact,
    verify_pad_model,
)
from sentinel.patterns.manifest import (
    POSE_MODEL,
    PoseModelError,
    PoseModelSpec,
    pose_models_dir,
    verify_pose_model,
    verify_pose_zip,
)
from sentinel.inference.engine import ModelManager
from sentinel.inference.recommendation import (
    DETECTORS_BY_NAME,
    SUPPORTED_DETECTORS,
    probe_hardware,
    recommend_detector,
)
from sentinel.utils.config_file import update_config_file


_FACE_DOWNLOAD_TIMEOUT_S = 30
_ALLOWED_DOWNLOAD_HOSTS = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "download.openmmlab.com",
    }
)


class _HTTPSAllowlistRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Enforce HTTPS and allowlisted hosts on every redirect hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if parsed.scheme.lower() != "https" or (parsed.hostname or "").lower() not in _ALLOWED_DOWNLOAD_HOSTS:
            raise ValueError(f"Blocked unsafe model download redirect: {newurl!r}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_verified_https(request: urllib.request.Request, *, timeout: int):
    opener = urllib.request.build_opener(_HTTPSAllowlistRedirectHandler())
    return opener.open(request, timeout=timeout)


def _download_face_model(spec: FaceModelSpec, target_dir: Path) -> Path:
    """Download one pinned face model atomically, verifying size and SHA-256."""
    parsed = urlsplit(spec.url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("Face model URL must be an allow-listed GitHub HTTPS asset")
    target = target_dir / spec.filename
    staging = target_dir / f".{spec.filename}.{os.getpid()}.part"
    request = urllib.request.Request(
        spec.url, headers={"User-Agent": "Sentinel-model-provisioner/4.5"}
    )
    digest = hashlib.sha256()
    size = 0
    try:
        with _open_verified_https(request, timeout=_FACE_DOWNLOAD_TIMEOUT_S) as response:
            with staging.open("xb") as output:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > spec.size_bytes:
                        raise RuntimeError(f"{spec.name} download exceeded its pinned size")
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        if size != spec.size_bytes:
            raise RuntimeError(f"{spec.name} size verification failed")
        if not hmac.compare_digest(digest.hexdigest(), spec.sha256):
            raise RuntimeError(f"{spec.name} checksum verification failed")
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)
    return target


def provision_face_models(
    target_dir: Path,
    *,
    names: list[str] | None = None,
    downloader=_download_face_model,
) -> list[Path]:
    """Provision FACE_MODELS into *target_dir* with code-pinned verification.

    Existing files that match the manifest are kept; mismatching files are
    replaced by a verified download. Provenance JSON is (re)written per artifact.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    manager = ModelManager(str(target_dir))
    paths: list[Path] = []
    for name in names or list(FACE_MODELS):
        spec = FACE_MODELS[name]
        path = target_dir / spec.filename
        acquisition = "pinned-https-asset"
        try:
            verify_artifact(spec, path)
            acquisition = "pinned-https-asset-existing-verified"
        except FaceModelError:
            path = downloader(spec, target_dir)
        verify_artifact(spec, path)
        manager.write_provenance(
            path,
            source=spec.url,
            acquisition=acquisition,
            license_identifier=spec.spdx,
        )
        paths.append(path)
    return paths


def inspect_pad_model_status(
    target_dir: Path,
    *,
    name: str = PAD_MODEL,
    expected_sha256: str | None = None,
    allow_unpinned_dev: bool = False,
) -> dict[str, str | bool | None]:
    """Return structured provisioning/verification status for the PAD model."""
    spec = PAD_MODELS[name]
    path = target_dir / spec.filename
    try:
        verified_path = verify_pad_model(
            target_dir,
            name=name,
            expected_sha256=expected_sha256,
            allow_unpinned_dev=allow_unpinned_dev,
        )
        return {
            "name": spec.name,
            "filename": spec.filename,
            "path": str(verified_path),
            "ready": True,
            "sha256": ModelManager.calculate_sha256(verified_path),
            "reason": None,
        }
    except (FaceModelError, OSError) as exc:
        return {
            "name": spec.name,
            "filename": spec.filename,
            "path": str(path),
            "ready": False,
            "sha256": None,
            "reason": str(exc),
        }


def provision_pad_model(
    target_dir: Path,
    *,
    name: str = PAD_MODEL,
    expected_sha256: str | None = None,
    allow_unpinned_dev: bool = False,
    downloader=None,
) -> Path:
    """Download (when pinned URL is available), verify, and write provenance for the PAD model."""
    spec = PAD_MODELS[name]
    target_dir.mkdir(parents=True, exist_ok=True)
    manager = ModelManager(str(target_dir))
    path = target_dir / spec.filename
    acquisition = "pinned-pad-existing-verified"

    effective_downloader = downloader
    if effective_downloader is None and spec.url and spec.sha256 and spec.size_bytes > 0:
        override_sha = (expected_sha256 or "").strip().lower()
        if not override_sha or override_sha == spec.sha256.strip().lower():
            effective_downloader = _download_face_model

    try:
        path = verify_pad_model(
            target_dir,
            name=name,
            expected_sha256=expected_sha256,
            allow_unpinned_dev=allow_unpinned_dev,
        )
    except FaceModelError:
        if effective_downloader is not None:
            path = effective_downloader(spec, target_dir)
            acquisition = "pinned-https-asset"
            path = verify_pad_model(
                target_dir,
                name=name,
                expected_sha256=expected_sha256,
                allow_unpinned_dev=allow_unpinned_dev,
            )
        else:
            raise
    manager.write_provenance(
        path,
        source=spec.url or spec.source,
        acquisition=acquisition,
        license_identifier=spec.spdx,
    )
    return path


def _provision_faces_cli(face_dir: str | None) -> int:
    config = load_config()
    if face_dir:
        target = Path(face_dir)
    else:
        target = face_models_dir(config)
    for path in provision_face_models(target):
        print(f"Ready: {path}")
        print(f"SHA-256: {ModelManager.calculate_sha256(path)}")
        print(f"Provenance: {ModelManager._provenance_path(path)}")
    expected_pad_sha = getattr(config.faces, "pad_model_sha256", None)
    try:
        pad_path = provision_pad_model(target, expected_sha256=expected_pad_sha)
        print(f"PAD Ready: {pad_path}")
        print(f"PAD SHA-256: {ModelManager.calculate_sha256(pad_path)}")
        print(f"PAD Provenance: {ModelManager._provenance_path(pad_path)}")
    except (FaceModelError, OSError, RuntimeError, ValueError) as exc:
        print(
            f"PAD Status: NOT PROVISIONED ({exc}). "
            "Run `python scripts/download_models.py --pad` to download and verify minifasnet_v2_80x80.onnx."
        )
    print("Sentinel runtime will not contact the network to load these models.")
    return 0


def _provision_pad_cli(face_dir: str | None) -> int:
    config = load_config()
    target = Path(face_dir) if face_dir else face_models_dir(config)
    expected_sha = getattr(config.faces, "pad_model_sha256", None)
    try:
        path = provision_pad_model(target, expected_sha256=expected_sha)
    except (FaceModelError, OSError, RuntimeError, ValueError) as exc:
        print(f"PAD Provisioning Failed: {exc}", file=sys.stderr)
        return 1
    print(f"PAD Ready: {path}")
    print(f"PAD SHA-256: {ModelManager.calculate_sha256(path)}")
    print(f"PAD Provenance: {ModelManager._provenance_path(path)}")
    print("Sentinel runtime will not contact the network to load this model.")
    return 0


def _download_pose_model(spec: PoseModelSpec, target_dir: Path) -> Path:
    """Download the pinned OpenMMLab RTMPose zip atomically, verify zip + ONNX SHA-256."""
    parsed = urlsplit(spec.zip_url)
    if parsed.scheme != "https" or parsed.hostname != "download.openmmlab.com":
        raise ValueError("Pose model URL must be an allow-listed OpenMMLab HTTPS asset")
    target = target_dir / spec.filename
    zip_staging = target_dir / f".{spec.name}.{os.getpid()}.zip"
    onnx_staging = target_dir / f".{spec.filename}.{os.getpid()}.part"
    request = urllib.request.Request(
        spec.zip_url, headers={"User-Agent": "Sentinel-model-provisioner/4.5"}
    )
    size = 0
    try:
        with _open_verified_https(request, timeout=_FACE_DOWNLOAD_TIMEOUT_S * 2) as response:
            with zip_staging.open("xb") as output:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > spec.zip_size_bytes:
                        raise RuntimeError(f"{spec.name} archive exceeded its pinned size")
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        verify_pose_zip(zip_staging, spec)
        with zipfile.ZipFile(zip_staging, "r") as zf:
            with zf.open(spec.member) as member, onnx_staging.open("xb") as out:
                extracted = 0
                while True:
                    chunk = member.read(1024 * 1024)
                    if not chunk:
                        break
                    extracted += len(chunk)
                    if extracted > spec.size_bytes:
                        raise RuntimeError(f"{spec.name} ONNX exceeded its pinned size")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
        verify_pose_model(onnx_staging, spec)
        os.replace(onnx_staging, target)
    finally:
        zip_staging.unlink(missing_ok=True)
        onnx_staging.unlink(missing_ok=True)
    return target


def provision_pose_model(
    target_dir: Path,
    *,
    spec: PoseModelSpec = POSE_MODEL,
    downloader=_download_pose_model,
) -> Path:
    """Provision the pinned pose model into *target_dir* with SHA-256 verification."""
    target_dir.mkdir(parents=True, exist_ok=True)
    manager = ModelManager(str(target_dir))
    path = target_dir / spec.filename
    acquisition = "pinned-https-asset"
    try:
        verify_pose_model(path, spec)
        acquisition = "pinned-https-asset-existing-verified"
    except PoseModelError:
        path = downloader(spec, target_dir)
    verify_pose_model(path, spec)
    manager.write_provenance(
        path,
        source=spec.zip_url,
        acquisition=acquisition,
        license_identifier=f"{spec.spdx} (datasets: {', '.join(spec.datasets)}; {spec.provenance})",
    )
    return path


def _provision_pose_cli(pose_dir: str | None) -> int:
    config = load_config()
    target = Path(pose_dir) if pose_dir else pose_models_dir(config)
    path = provision_pose_model(target)
    print(f"Ready: {path}")
    print(f"SHA-256: {ModelManager.calculate_sha256(path)}")
    print(f"Provenance: {ModelManager._provenance_path(path)}")
    print("Sentinel runtime will not contact the network to load this model.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download and checksum portable Sentinel inference models."
    )
    parser.add_argument(
        "--model",
        choices=sorted(SUPPORTED_DETECTORS),
        help="Allow-listed Ultralytics model (defaults to inference.model_name).",
    )
    parser.add_argument(
        "--recommended",
        action="store_true",
        help="Select the strongest safe detector for this hardware.",
    )
    parser.add_argument(
        "--camera-count",
        type=int,
        default=1,
        help="Expected active cameras for --recommended (default: 1).",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist the recommended model and inference settings.",
    )
    parser.add_argument(
        "--trust-existing",
        action="store_true",
        help="Create a checksum for an existing artifact after you verify its origin.",
    )
    parser.add_argument(
        "--source-url",
        help=(
            "Recorded origin for the artifact. Required with --trust-existing; "
            "optional override for a registry download."
        ),
    )
    parser.add_argument(
        "--build-engine",
        action="store_true",
        help="Compile a high-performance TensorRT engine for this model after downloading.",
    )
    parser.add_argument(
        "--precision",
        choices=["fp32", "fp16", "int8"],
        default="fp16",
        help="TensorRT engine precision (default: fp16).",
    )
    parser.add_argument(
        "--workspace-mb",
        type=int,
        default=2048,
        help="TensorRT builder workspace pool in MB (default: 2048).",
    )
    parser.add_argument(
        "--face",
        action="store_true",
        help="Download and verify the pinned face models (YuNet, SFace, and MiniFASNet-V2 PAD).",
    )
    parser.add_argument(
        "--pad",
        action="store_true",
        help="Download and verify the pinned face PAD model (minifasnet_v2_80x80.onnx) and write provenance.",
    )
    parser.add_argument(
        "--face-dir",
        help="Target directory for --face/--pad (default: storage.face_models_dir or <models_dir>/face).",
    )
    parser.add_argument(
        "--pose",
        action="store_true",
        help="Download and verify the pinned pose model (RTMPose-t) only.",
    )
    parser.add_argument(
        "--pose-dir",
        help="Target directory for --pose (default: storage.pose_models_dir or <models_dir>/pose).",
    )
    args = parser.parse_args()
    if args.face_dir and not (args.face or args.pad):
        parser.error("--face-dir requires --face or --pad")
    if args.pose_dir and not args.pose:
        parser.error("--pose-dir requires --pose")
    if (args.face or args.pad) and args.pose:
        parser.error("--face/--pad and --pose cannot be combined in one invocation")
    if args.face and args.pad:
        parser.error("--face and --pad cannot be combined in one invocation")
    if args.face:
        if args.model or args.recommended or args.apply or args.trust_existing or args.build_engine:
            parser.error("--face cannot be combined with detector options")
        return _provision_faces_cli(args.face_dir)
    if args.pad:
        if args.model or args.recommended or args.apply or args.trust_existing or args.build_engine:
            parser.error("--pad cannot be combined with detector options")
        return _provision_pad_cli(args.face_dir)
    if args.pose:
        if args.model or args.recommended or args.apply or args.trust_existing or args.build_engine:
            parser.error("--pose cannot be combined with detector options")
        return _provision_pose_cli(args.pose_dir)
    if args.recommended and args.model:
        parser.error("--recommended and --model cannot be combined")
    if args.apply and not args.recommended:
        parser.error("--apply requires --recommended")
    if not 1 <= args.camera_count <= 10_000:
        parser.error("--camera-count must be between 1 and 10000")
    if args.trust_existing and not args.source_url:
        parser.error("--trust-existing requires --source-url")

    config = load_config()
    recommendation = (
        recommend_detector(probe_hardware(), args.camera_count)
        if args.recommended
        else None
    )
    model_name = (
        recommendation.detector.name
        if recommendation
        else args.model or config.inference.model_name
    )
    manager = ModelManager(config.storage.models_dir)
    spec = DETECTORS_BY_NAME.get(model_name)
    path = manager.download_model(
        model_name,
        trust_existing=args.trust_existing,
        source=args.source_url or (spec.download_url if spec else None),
        download_url=spec.download_url if spec else None,
        expected_sha256=spec.sha256 if spec else None,
        expected_size=spec.artifact_size_bytes if spec else None,
    )
    if recommendation and args.apply:
        update_config_file(
            {
                "inference": {
                    "model_name": model_name,
                    "precision": recommendation.precision,
                    "input_size": recommendation.input_size,
                    "resource_mode": recommendation.resource_mode,
                }
            }
        )
        print(
            "Applied: "
            f"{model_name}, {recommendation.precision}, "
            f"{recommendation.input_size}px, {recommendation.resource_mode}"
        )
    print(f"Ready: {path}")
    print(f"SHA-256: {manager.calculate_sha256(path)}")
    print(f"Provenance: {manager._provenance_path(path)}")

    if args.build_engine:
        print(f"\nInitiating TensorRT compilation for {model_name} ({args.precision})...")
        try:
            engine_path = manager.export_to_engine(
                model_name=model_name,
                precision=args.precision,
                imgsz=recommendation.input_size if recommendation else config.inference.input_size,
                workspace_mb=args.workspace_mb,
            )
            print(f"TensorRT Engine Built: {engine_path}")
            print(f"Engine SHA-256: {manager.calculate_sha256(engine_path)}")
        except Exception as exc:
            print(f"ERROR: TensorRT engine build failed: {exc}", file=sys.stderr)
            return 1

    print("Sentinel runtime will not contact the network to load this model.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
