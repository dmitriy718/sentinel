"""Atomic, validated updates to the appliance YAML configuration."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import yaml

from sentinel.config import SentinelConfig

_CONFIG_LOCK = threading.Lock()


def get_config_path() -> Path:
    return Path(
        os.getenv("SENTINEL_CONFIG_PATH", "/opt/sentinel/config/sentinel.yaml")
    )


def update_config_file(changes: dict[str, dict[str, object]]) -> Path:
    """Merge section changes, validate the result, and atomically replace YAML."""
    path = get_config_path()
    if not path.is_file():
        raise FileNotFoundError(f"Sentinel config file not found: {path}")

    with _CONFIG_LOCK:
        with path.open(encoding="utf-8") as source:
            data = yaml.safe_load(source) or {}
        if not isinstance(data, dict):
            raise ValueError("Sentinel config root must be a mapping")
        for section, values in changes.items():
            current = data.setdefault(section, {})
            if not isinstance(current, dict):
                raise ValueError(f"Sentinel config section is invalid: {section}")
            current.update(values)

        SentinelConfig(**data)
        rendered = yaml.safe_dump(data, sort_keys=False)
        temporary = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as output:
                output.write(rendered)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path
