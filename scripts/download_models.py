"""Explicitly provision Sentinel model artifacts for offline runtime use."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sentinel.config import load_config
from sentinel.inference.engine import ModelManager


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download and checksum portable Sentinel inference models."
    )
    parser.add_argument(
        "--model",
        help="Ultralytics model name (defaults to inference.model_name).",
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
    args = parser.parse_args()
    if args.trust_existing and not args.source_url:
        parser.error("--trust-existing requires --source-url")

    config = load_config()
    model_name = args.model or config.inference.model_name
    manager = ModelManager(config.storage.models_dir)
    path = manager.download_model(
        model_name,
        trust_existing=args.trust_existing,
        source=args.source_url,
    )
    print(f"Ready: {path}")
    print(f"SHA-256: {manager.calculate_sha256(path)}")
    print(f"Provenance: {manager._provenance_path(path)}")
    print("Sentinel runtime will not contact the network to load this model.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
