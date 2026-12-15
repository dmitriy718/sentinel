"""Where Early Warning files live (outside every static/served root)."""

from __future__ import annotations

from pathlib import Path

from sentinel.config import load_config


def dpia_root() -> Path:
    """``<data>/pattern-dpia/<tenant>/<random>.pdf`` (sibling of the faces store)."""
    return Path(load_config().storage.faces_dir).resolve().parent / "pattern-dpia"
