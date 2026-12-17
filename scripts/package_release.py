"""Build and verify Sentinel release distribution artifacts (wheel, sdist, deploy bundle, SHA256SUMS)."""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.check_release import main as check_release_main  # noqa: E402
from sentinel.version import __version__  # noqa: E402

_DEPLOY_EXACT_FILES = (
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "README.md",
    "CHANGELOG.md",
    "ROADMAP.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "CITATION.cff",
    ".env.example",
    "pyproject.toml",
    "setup.py",
    "MANIFEST.in",
    "pytest.ini",
    "requirements-core.txt",
    "requirements-core.lock",
    "requirements-inference.txt",
    "requirements-inference-amd64.lock",
    "requirements-jetson.txt",
    "requirements-jetson.lock",
    "docker-compose.yml",
    "docker-compose.camera.yml",
    "docker-compose.jetson.yml",
    "docker-compose.postgres.yml",
    "Dockerfile",
    "Dockerfile.inference",
    "Dockerfile.jetson",
    "nginx/sentinel.conf",
    "nginx/mediamtx.yml",
    "config/sentinel.yaml.example",
    "config/camera-1.env.example",
    "config/camera-2.env.example",
    "bin/sentinelctl",
)

_DEPLOY_DIRS = (
    "config/templates",
    "systemd",
    "scripts",
    "docs",
    "grafana",
)

_FORBIDDEN_REL_PARTS = {"__pycache__", ".git", ".venv", "venv", "node_modules", ".sentinel-data"}
_FORBIDDEN_FILENAMES = {".env", "sentinel.yaml", "license.key"}
_FORBIDDEN_SUFFIXES = (".pyc", ".pyo", ".key", ".pem", ".p12", ".pfx", ".db", ".db-wal", ".db-shm")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_safe_deploy_member(rel_path: str) -> bool:
    pure = Path(rel_path)
    if any(part in _FORBIDDEN_REL_PARTS for part in pure.parts):
        return False
    if pure.name in _FORBIDDEN_FILENAMES:
        return False
    if pure.suffix.lower() in _FORBIDDEN_SUFFIXES:
        return False
    return True


def collect_deploy_files(root: Path = ROOT) -> list[Path]:
    """Return the sorted list of sanitized deployment/documentation files for the deploy tarball."""
    selected: dict[str, Path] = {}
    for rel in _DEPLOY_EXACT_FILES:
        candidate = root / rel
        if candidate.is_file() and _is_safe_deploy_member(rel):
            selected[rel] = candidate
    for rel_dir in _DEPLOY_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for file_path in base.rglob("*"):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(root).as_posix()
            if rel.startswith("docs/superpowers/") or rel.startswith("docs/internal/"):
                continue
            if _is_safe_deploy_member(rel):
                selected[rel] = file_path
    return [selected[k] for k in sorted(selected)]


def build_deploy_tarball(out_dir: Path, *, version: str = __version__, root: Path = ROOT) -> Path:
    """Create sentinel-deploy-<version>.tar.gz containing only sanitized ops, scripts, and docs."""
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / f"sentinel-deploy-{version}.tar.gz"
    prefix = f"sentinel-deploy-{version}"
    files = collect_deploy_files(root)
    with tarfile.open(archive_path, "w:gz") as tar:
        for file_path in files:
            rel = file_path.relative_to(root).as_posix()
            tar.add(file_path, arcname=f"{prefix}/{rel}", recursive=False)
    return archive_path


def verify_wheel_contents(wheel_path: Path) -> None:
    """Verify the built wheel ships sentinelctl, migrations, and compiled SPA assets without secrets."""
    with zipfile.ZipFile(wheel_path, "r") as zf:
        names = set(zf.namelist())
    required_suffixes = (
        "sentinel/version.py",
        "sentinel/main.py",
        "sentinel/cli/sentinelctl.py",
        "sentinel/web/static/index.html",
        "sentinel/migrations/runner.py",
    )
    for req in required_suffixes:
        if req not in names:
            raise RuntimeError(f"Built wheel {wheel_path.name} is missing required file: {req}")
    entry_points = [n for n in names if n.endswith(".dist-info/entry_points.txt")]
    if not entry_points:
        raise RuntimeError(f"Built wheel {wheel_path.name} is missing dist-info/entry_points.txt")
    with zipfile.ZipFile(wheel_path, "r") as zf:
        ep_text = zf.read(entry_points[0]).decode("utf-8")
    if "sentinelctl = sentinel.cli.sentinelctl:main" not in ep_text:
        raise RuntimeError("Built wheel entry_points.txt does not expose sentinelctl CLI")
    for name in names:
        if Path(name).name in _FORBIDDEN_FILENAMES or Path(name).suffix.lower() in _FORBIDDEN_SUFFIXES:
            raise RuntimeError(f"Built wheel {wheel_path.name} leaked forbidden file: {name}")


def write_sha256sums(out_dir: Path, artifacts: list[Path]) -> Path:
    """Write GNU sha256sum-compatible manifest for all built release artifacts."""
    lines = [f"{_sha256_file(p)}  {p.name}" for p in sorted(artifacts, key=lambda x: x.name)]
    sums_path = out_dir / f"sentinel-{__version__}-SHA256SUMS"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out-dir",
        default=str(ROOT / "dist" / f"release-{__version__}"),
        help="Output directory for wheel, sdist, deploy bundle, and SHA256SUMS.",
    )
    parser.add_argument(
        "--deploy-only",
        action="store_true",
        help="Only build the sanitized deploy tarball + SHA256SUMS (skip Python wheel/sdist).",
    )
    args = parser.parse_args(argv)

    check_release_main()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts: list[Path] = []

    if not args.deploy_only:
        cmd = [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(out_dir), str(ROOT)]
        subprocess.run(cmd, check=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        wheels = sorted(out_dir.glob(f"sentinel-{__version__}-*.whl"))
        sdists = sorted(out_dir.glob(f"sentinel-{__version__}.tar.gz"))
        if not wheels or not sdists:
            raise RuntimeError(f"Missing expected wheel or sdist in {out_dir}")
        for whl in wheels:
            verify_wheel_contents(whl)
        artifacts.extend(wheels)
        artifacts.extend(sdists)

    deploy_tar = build_deploy_tarball(out_dir, version=__version__, root=ROOT)
    artifacts.append(deploy_tar)
    sums_path = write_sha256sums(out_dir, artifacts)
    print(f"Packaged Sentinel {__version__} release artifacts in {out_dir}:")
    for p in [*artifacts, sums_path]:
        print(f"  - {p.name} ({p.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
