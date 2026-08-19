"""Explicitly provision Sentinel model artifacts for offline runtime use."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sentinel.config import load_config
from sentinel.inference.engine import ModelManager
from sentinel.inference.recommendation import (
    DETECTORS_BY_NAME,
    SUPPORTED_DETECTORS,
    probe_hardware,
    recommend_detector,
)
from sentinel.utils.config_file import update_config_file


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
    args = parser.parse_args()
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
