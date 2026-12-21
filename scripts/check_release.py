"""Fail when checked-in Sentinel release versions, deployment contracts, or package contracts drift apart."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sentinel.capability_contract import verify_capability_contract  # noqa: E402
from sentinel.version import API_VERSION, __version__  # noqa: E402


def _package_version(root: Path, path: str) -> str:
    data = json.loads((root / path).read_text(encoding="utf-8"))
    return str(data["version"])


def _package_lock_versions(root: Path, path: str) -> tuple[str, str]:
    data = json.loads((root / path).read_text(encoding="utf-8"))
    root_version = str(data.get("version", ""))
    packages = data.get("packages") or {}
    root_pkg = packages.get("") if isinstance(packages, dict) else None
    pkg_version = str(root_pkg.get("version", "")) if isinstance(root_pkg, dict) else ""
    return root_version, pkg_version


def _dockerfile_version(root: Path, path: str) -> str:
    text = (root / path).read_text(encoding="utf-8")
    match = re.search(r"^\s*ARG\s+SENTINEL_VERSION=([^\s]+)", text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"ARG SENTINEL_VERSION is missing from {path}")
    return match.group(1)


def _citation_version(root: Path, path: str = "CITATION.cff") -> str:
    text = (root / path).read_text(encoding="utf-8")
    match = re.search(r'^version:\s*["\']?([^"\'\s]+)["\']?', text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"version field is missing from {path}")
    return match.group(1)


def _claude_md_header_version(root: Path, path: str = "CLAUDE.md") -> str:
    text = (root / path).read_text(encoding="utf-8")
    match = re.search(r"^#\s+CLAUDE\.md\s+—\s+Sentinel\s+(\d+\.\d+)", text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Sentinel version header is missing from {path}")
    return match.group(1)


def _capability_matrix_header_version(root: Path, path: str = "docs/CAPABILITY_MATRIX.md") -> str:
    text = (root / path).read_text(encoding="utf-8")
    match = re.search(r"^#\s+Sentinel\s+(\d+\.\d+\.\d+)\s+Capability Matrix", text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Sentinel version title header is missing from {path}")
    return match.group(1)


def _troubleshooting_runbook_versions(
    root: Path, path: str = "docs/TROUBLESHOOTING_RUNBOOK.md"
) -> tuple[str, str, str]:
    text = (root / path).read_text(encoding="utf-8")
    title_match = re.search(
        r"^#\s+Sentinel\s+(\d+\.\d+)\s+Troubleshooting\s+&\s+Operator\s+Recovery\s+Runbook",
        text,
        re.MULTILINE,
    )
    if not title_match:
        raise RuntimeError(f"Sentinel version title header is missing from {path}")
    ver_match = re.search(
        r"\*\*Runbook Version:\*\*\s*`?([^\s`·]+)`?",
        text,
    )
    if not ver_match:
        raise RuntimeError(f"Runbook Version is missing from {path}")
    applies_match = re.search(
        r"\*\*Applies to:\*\*\s*Sentinel\s+(\d+\.\d+)\.x",
        text,
    )
    if not applies_match:
        raise RuntimeError(f"Applies to version is missing from {path}")
    return title_match.group(1), ver_match.group(1), applies_match.group(1)


def _run_deployment_surface_audit(root: Path) -> None:
    auditor = root / "scripts" / "audit_deployment_surface.py"
    if not auditor.is_file():
        auditor = ROOT / "scripts" / "audit_deployment_surface.py"
    proc = subprocess.run(
        [sys.executable, str(auditor), "--no-docker", "--compose-dir", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        details = (proc.stdout + "\n" + proc.stderr).strip()
        raise RuntimeError(
            f"Deployment surface audit failed (exit {proc.returncode}):\n{details}"
        )


def run_release_checks(
    root: Path = ROOT,
    *,
    expected_version: str | None = None,
    expected_api_version: str | None = None,
) -> str:
    """Validate all checked-in version strings, dist assets, and static deployment contracts."""
    if expected_version is None:
        version_py = (root / "sentinel" / "version.py").read_text(encoding="utf-8")
        ver_match = re.search(r'^__version__\s*=\s*"([^"]+)"', version_py, re.MULTILINE)
        api_match = re.search(r'^API_VERSION\s*=\s*"([^"]+)"', version_py, re.MULTILINE)
        ver = ver_match.group(1) if ver_match else __version__
        api_ver = api_match.group(1) if api_match else API_VERSION
    else:
        ver = expected_version
        api_ver = expected_api_version or ".".join(ver.split(".")[:2])

    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    jetson_compose = (root / "docker-compose.jetson.yml").read_text(encoding="utf-8")
    postgres_compose = (root / "docker-compose.postgres.yml").read_text(encoding="utf-8")
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    setup_text = (root / "setup.py").read_text(encoding="utf-8")
    expected_jetson = f"{ver}-jp61"

    fe_lock_root, fe_lock_pkg = _package_lock_versions(root, "frontend/package-lock.json")
    web_lock_root, web_lock_pkg = _package_lock_versions(root, "web/package-lock.json")

    versions: dict[str, tuple[str, str]] = {
        "backend": (ver, ver),
        "api-version": (api_ver, ".".join(ver.split(".")[:2])),
        "dashboard": (_package_version(root, "frontend/package.json"), ver),
        "dashboard-lock-root": (fe_lock_root, ver),
        "dashboard-lock-package": (fe_lock_pkg, ver),
        "marketing": (_package_version(root, "web/package.json"), ver),
        "marketing-lock-root": (web_lock_root, ver),
        "marketing-lock-package": (web_lock_pkg, ver),
        "citation-cff": (_citation_version(root), ver),
        "claude-md-header": (_claude_md_header_version(root), api_ver),
        "capability-matrix-header": (_capability_matrix_header_version(root), ver),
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

    runbook_path = root / "docs/TROUBLESHOOTING_RUNBOOK.md"
    if runbook_path.is_file() or root.resolve() == ROOT.resolve():
        rb_title, rb_version, rb_applies = _troubleshooting_runbook_versions(root)
        versions["runbook-header"] = (rb_title, api_ver)
        versions["runbook-version"] = (rb_version, ver)
        versions["runbook-applies-to"] = (rb_applies, api_ver)

    for df in ("Dockerfile", "Dockerfile.inference", "Dockerfile.jetson"):
        versions[df] = (_dockerfile_version(root, df), ver)

    for image in ("sentinel-core", "sentinel-inference"):
        matches = re.findall(rf"image:\s*(?:[^\s]+/)?{re.escape(image)}:([^\s]+)", compose)
        if not matches:
            raise RuntimeError(f"{image} release tag is missing from Compose")
        for idx, tag in enumerate(matches):
            key = image if idx == 0 else f"{image}[{idx}]"
            versions[key] = (tag, ver)

    pg_matches = re.findall(r"image:\s*(?:[^\s]+/)?sentinel-core:([^\s]+)", postgres_compose)
    if not pg_matches:
        raise RuntimeError("sentinel-core release tag is missing from docker-compose.postgres.yml")
    for idx, tag in enumerate(pg_matches):
        key = "postgres-sentinel-core" if idx == 0 else f"postgres-sentinel-core[{idx}]"
        versions[key] = (tag, ver)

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
    missing_files = [rel for rel in required_dist_files if not (root / rel).is_file()]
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
            f"Release version drift at {ver}: {details}"
        )

    _run_deployment_surface_audit(root)

    gate_root = root if (root / "tests").is_dir() else ROOT
    contract_violations = verify_capability_contract(root, gate_root=gate_root)
    if contract_violations:
        details = "\n  - ".join(contract_violations)
        raise RuntimeError(
            f"Capability contract verification failed ({len(contract_violations)} violation(s)):\n"
            f"  - {details}"
        )

    return ver


def main() -> int:
    ver = run_release_checks(ROOT)
    print(f"Sentinel release versions and deployment contracts synchronized at {ver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
