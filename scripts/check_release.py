"""Fail when checked-in Sentinel release versions or package contracts drift apart."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sentinel.version import __version__  # noqa: E402


def _package_version(path: str) -> str:
    data = json.loads((ROOT / path).read_text(encoding="utf-8"))
    return str(data["version"])


def _dockerfile_version(path: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    match = re.search(r"^\s*ARG\s+SENTINEL_VERSION=([^\s]+)", text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"ARG SENTINEL_VERSION is missing from {path}")
    return match.group(1)


def main() -> int:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    jetson_compose = (ROOT / "docker-compose.jetson.yml").read_text(encoding="utf-8")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    setup_text = (ROOT / "setup.py").read_text(encoding="utf-8")
    expected_jetson = f"{__version__}-jp61"

    versions: dict[str, tuple[str, str]] = {
        "backend": (__version__, __version__),
        "dashboard": (_package_version("frontend/package.json"), __version__),
        "marketing": (_package_version("web/package.json"), __version__),
        "pyproject-python": (
            str(pyproject.get("project", {}).get("requires-python", "")),
            ">=3.12",
        ),
        "pyproject-dynamic-version": (
            str(
                pyproject.get("tool", {})
                .get("setuptools", {})
                .get("dynamic", {})
                .get("version", {})
                .get("attr", "")
            ),
            "sentinel.version.__version__",
        ),
    }

    setup_py_match = re.search(r'python_requires\s*=\s*"([^"]+)"', setup_text)
    if not setup_py_match:
        raise RuntimeError("python_requires is missing from setup.py")
    versions["setup-python"] = (setup_py_match.group(1), ">=3.12")

    for df in ("Dockerfile", "Dockerfile.inference", "Dockerfile.jetson"):
        versions[df] = (_dockerfile_version(df), __version__)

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

    required_dist_files = (
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "MANIFEST.in",
        "sentinel/web/static/index.html",
    )
    missing_files = [rel for rel in required_dist_files if not (ROOT / rel).is_file()]
    if missing_files:
        raise RuntimeError(
            f"Missing required release distribution assets: {', '.join(missing_files)}"
        )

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
