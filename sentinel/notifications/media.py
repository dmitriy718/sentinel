"""Safe attachment resolution for outbound notification channels."""

from __future__ import annotations

from pathlib import Path

from sentinel.config import load_config


def resolve_attachment(
    selected: str | None,
    *,
    tenant_id: int,
    max_bytes: int,
    suffixes: set[str],
) -> Path | None:
    if (
        not selected
        or isinstance(tenant_id, bool)
        or not isinstance(tenant_id, int)
        or tenant_id < 1
    ):
        return None
    raw = Path(selected)
    if raw.is_symlink():
        return None
    root = (Path(load_config().storage.clips_dir).resolve() / str(tenant_id)).resolve()
    try:
        path = raw.resolve()
    except OSError:
        return None
    if path == root or not path.is_relative_to(root) or not path.is_file():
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
