"""Entry point for the GPU faces service (identity matching; never runs on CPU)."""

from __future__ import annotations

import logging

from sentinel.config import load_config
from sentinel.faces.service import main as _faces_service_main
from sentinel.startup_validation import validate_startup_config

logger = logging.getLogger("sentinel.faces.service")


def validate_faces_startup() -> None:
    """Run startup validation for the faces role, logging warnings and failing closed in production."""
    config = load_config()
    report = validate_startup_config(config, role="faces")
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
    if config.environment == "production" and not report.ok:
        summary = "; ".join(f"{f.code}: {f.message}" for f in report.errors)
        raise RuntimeError(
            f"Refusing to start Sentinel faces service in production with fatal configuration errors: {summary}"
        )


def main() -> None:
    validate_faces_startup()
    _faces_service_main()


if __name__ == "__main__":
    main()
