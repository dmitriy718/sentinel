"""Fail when checked-in Sentinel release versions drift apart."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sentinel.version import __version__  # noqa: E402


def _package_version(path: str) -> str:
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    return str(data["version"])


def main() -> int:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    versions = {
        "backend": __version__,
        "dashboard": _package_version("frontend/package.json"),
        "marketing": _package_version("web/package.json"),
    }
    for image in ("sentinel-core", "sentinel-inference"):
        match = re.search(rf"image:\s*{re.escape(image)}:([^\s]+)", compose)
        if match is None:
            raise RuntimeError(f"{image} release tag is missing from Compose")
        versions[image] = match.group(1)

    mismatches = {
        component: version
        for component, version in versions.items()
        if version != __version__
    }
    if mismatches:
        details = ", ".join(
            f"{component}={version}"
            for component, version in sorted(mismatches.items())
        )
        raise RuntimeError(
            f"Release version drift: expected {__version__}; {details}"
        )
    print(f"Sentinel release versions synchronized at {__version__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
