"""Safe attachment resolution for outbound notification channels."""

from __future__ import annotations

from pathlib import Path

from sentinel.config import load_config


def resolve_attachment(
    selected: str | None,
    *,
    max_bytes: int,
    suffixes: set[str],
) -> Path | None:
    if not selected:
        return None
    root = Path(load_config().storage.clips_dir).resolve()
    path = Path(selected).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return None
    if path.suffix.lower() not in suffixes:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0 or size > max_bytes:
        return None
    return path
