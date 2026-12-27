"""Safe tabular export helpers."""

from __future__ import annotations

from typing import Any


def csv_safe(value: Any) -> Any:
    """Prevent spreadsheet formula execution when a CSV is opened."""
    if isinstance(value, str):
        stripped = value.lstrip(" \t\r\n")
        if value.startswith(("=", "+", "-", "@", "\t", "\r", "\n")) or stripped.startswith(
            ("=", "+", "-", "@")
        ):
            return f"'{value}"
    return value
