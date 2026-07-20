"""Bounds for user-controlled JSON stored on an edge appliance."""

from __future__ import annotations

import json
from typing import Any


def validate_json_data(
    value: Any,
    *,
    max_bytes: int = 16_384,
    max_depth: int = 8,
    max_items: int = 500,
) -> Any:
    """Return *value* after enforcing serializability and structural bounds."""
    try:
        encoded = json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("config must contain valid JSON values") from exc
    if len(encoded) > max_bytes:
        raise ValueError(f"config must not exceed {max_bytes // 1024} KiB")

    total_items = 0
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        current, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"config nesting must not exceed {max_depth} levels")
        if isinstance(current, dict):
            total_items += len(current)
            if any(not isinstance(key, str) for key in current):
                raise ValueError("config object keys must be strings")
            stack.extend((item, depth + 1) for item in current.values())
        elif isinstance(current, list):
            total_items += len(current)
            stack.extend((item, depth + 1) for item in current)
        if total_items > max_items:
            raise ValueError(f"config must not exceed {max_items} items")
    return value
