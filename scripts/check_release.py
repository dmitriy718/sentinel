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
    jetson_compose = (ROOT / "docker-compose.jetson.yml").read_text(encoding="utf-8")
    expected_jetson = f"{__version__}-jp61"

    versions: dict[str, tuple[str, str]] = {
        "backend": (__version__, __version__),
        "dashboard": (_package_version("frontend/package.json"), __version__),
        "marketing": (_package_version("web/package.json"), __version__),
    }
    for image in ("sentinel-core", "sentinel-inference"):
        matches = re.findall(rf"image:\s*{re.escape(image)}:([^\s]+)", compose)
        if not matches:
            raise RuntimeError(f"{image} release tag is missing from Compose")
        for idx, tag in enumerate(matches):
            key = image if idx == 0 else f"{image}[{idx}]"
            versions[key] = (tag, __version__)

    jetson_matches = re.findall(
        r"image:\s*sentinel-inference-jetson:([^\s]+)", jetson_compose
    )
    if not jetson_matches:
        raise RuntimeError(
            "sentinel-inference-jetson release tag is missing from docker-compose.jetson.yml"
        )
    for idx, tag in enumerate(jetson_matches):
        key = (
            "sentinel-inference-jetson"
            if idx == 0
            else f"sentinel-inference-jetson[{idx}]"
        )
        versions[key] = (tag, expected_jetson)

    mismatches = {
        component: f"{actual} (expected {expected})"
        for component, (actual, expected) in versions.items()
        if actual != expected
    }
    if mismatches:
        details = ", ".join(
            f"{component}={detail}"
            for component, detail in sorted(mismatches.items())
        )
        raise RuntimeError(
            f"Release version drift at {__version__}: {details}"
        )
    print(f"Sentinel release versions synchronized at {__version__}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
