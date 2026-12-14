"""Explicitly provision Sentinel model artifacts for offline runtime use."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sentinel.config import load_config
from sentinel.faces.model_manifest import (
    FACE_MODELS,
    FaceModelError,
    FaceModelSpec,
    verify_artifact,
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


def _download_face_model(spec: FaceModelSpec, target_dir: Path) -> Path:
    """Download one pinned face model atomically, verifying size and SHA-256."""
    parsed = urlsplit(spec.url)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        raise ValueError("Face model URL must be an allow-listed GitHub HTTPS asset")
    target = target_dir / spec.filename
    staging = target_dir / f".{spec.filename}.{os.getpid()}.part"
    request = urllib.request.Request(
        spec.url, headers={"User-Agent": "Sentinel-model-provisioner/2.2"}
    )
    digest = hashlib.sha256()
    size = 0
    try:
        with urllib.request.urlopen(request, timeout=_FACE_DOWNLOAD_TIMEOUT_S) as response:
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


def _provision_faces_cli(face_dir: str | None) -> int:
    config = load_config()
    if face_dir:
        target = Path(face_dir)
    else:
        configured = getattr(config.storage, "face_models_dir", None)
        target = Path(configured) if configured else Path(config.storage.models_dir) / "face"
    for path in provision_face_models(target):
        print(f"Ready: {path}")
        print(f"SHA-256: {ModelManager.calculate_sha256(path)}")
        print(f"Provenance: {ModelManager._provenance_path(path)}")
    print("Sentinel runtime will not contact the network to load these models.")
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
        help="Download and verify the pinned face models (YuNet, SFace) only.",
    )
    parser.add_argument(
        "--face-dir",
        help="Target directory for --face (default: storage.face_models_dir or <models_dir>/face).",
    )
    args = parser.parse_args()
    if args.face_dir and not args.face:
        parser.error("--face-dir requires --face")
    if args.face:
        if args.model or args.recommended or args.apply or args.trust_existing or args.build_engine:
            parser.error("--face cannot be combined with detector options")
        return _provision_faces_cli(args.face_dir)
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
            )
            print(f"TensorRT Engine Built: {engine_path}")
            print(f"Engine SHA-256: {manager.calculate_sha256(engine_path)}")
        except Exception as exc:
            print(f"WARNING: TensorRT engine build was skipped or failed: {exc}", file=sys.stderr)

    print("Sentinel runtime will not contact the network to load this model.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
