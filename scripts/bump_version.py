#!/usr/bin/env python3
"""Atomically synchronize version strings across all Sentinel release-tracked files."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

VERSION_TRACKED_FILES: tuple[str, ...] = (
    "sentinel/version.py",
    "frontend/package.json",
    "frontend/package-lock.json",
    "web/package.json",
    "web/package-lock.json",
    "Dockerfile",
    "Dockerfile.inference",
    "Dockerfile.jetson",
    "docker-compose.yml",
    "docker-compose.postgres.yml",
    "docker-compose.jetson.yml",
    "CITATION.cff",
    "CLAUDE.md",
    "docs/CAPABILITY_MATRIX.md",
)


@dataclass(frozen=True)
class FileUpdate:
    rel_path: str
    path: Path
    original: str
    updated: str

    @property
    def changed(self) -> bool:
        return self.original != self.updated


def parse_semver(version: str) -> tuple[int, int, int]:
    """Parse strict ``X.Y.Z`` semantic version string."""
    match = SEMVER_RE.fullmatch(version.strip())
    if not match:
        raise ValueError(
            f"Invalid semantic version {version!r}; expected strict X.Y.Z (e.g. 4.1.0)"
        )
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def api_version_for(version: str) -> str:
    """Return ``X.Y`` API version corresponding to ``X.Y.Z``."""
    major, minor, _ = parse_semver(version)
    return f"{major}.{minor}"


def read_current_version(root: Path = ROOT) -> str:
    """Extract ``__version__`` from ``sentinel/version.py`` without importing."""
    version_file = root / "sentinel" / "version.py"
    text = version_file.read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Could not locate __version__ in {version_file}")
    return match.group(1)


def _sub_required(
    pattern: str,
    replacement: str,
    text: str,
    *,
    rel_path: str,
    label: str,
    flags: int = re.MULTILINE,
) -> str:
    updated, count = re.subn(pattern, replacement, text, flags=flags)
    if count == 0:
        raise RuntimeError(f"Expected version anchor ({label}) not found in {rel_path}")
    return updated


def _update_version_py(text: str, version: str, api_ver: str, rel_path: str) -> str:
    text = _sub_required(
        r'^(__version__\s*=\s*")[^"]+(")',
        rf"\g<1>{version}\g<2>",
        text,
        rel_path=rel_path,
        label="__version__",
    )
    text = _sub_required(
        r'^(API_VERSION\s*=\s*")[^"]+(")',
        rf"\g<1>{api_ver}\g<2>",
        text,
        rel_path=rel_path,
        label="API_VERSION",
    )
    return text


def _update_package_json(text: str, version: str, rel_path: str, *, is_lockfile: bool) -> str:
    data = json.loads(text)
    if not isinstance(data, dict) or "version" not in data:
        raise RuntimeError(f"Root 'version' field missing in {rel_path}")
    data["version"] = version
    if is_lockfile:
        packages = data.get("packages")
        if not isinstance(packages, dict) or "" not in packages or not isinstance(packages[""], dict):
            raise RuntimeError(f"packages[''] entry missing in {rel_path}")
        if "version" not in packages[""]:
            raise RuntimeError(f"packages['']['version'] field missing in {rel_path}")
        packages[""]["version"] = version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def _update_dockerfile(text: str, version: str, rel_path: str) -> str:
    return _sub_required(
        r"^(\s*ARG\s+SENTINEL_VERSION=)[^\s]+",
        rf"\g<1>{version}",
        text,
        rel_path=rel_path,
        label="ARG SENTINEL_VERSION",
    )


def _update_compose_main(text: str, version: str, rel_path: str) -> str:
    for image in ("sentinel-core", "sentinel-inference"):
        text = _sub_required(
            rf"(image:\s*(?:[^\s]+/)?{re.escape(image)}:)[^\s]+",
            rf"\g<1>{version}",
            text,
            rel_path=rel_path,
            label=f"image {image}",
        )
    return text


def _update_compose_postgres(text: str, version: str, rel_path: str) -> str:
    return _sub_required(
        r"(image:\s*(?:[^\s]+/)?sentinel-core:)[^\s]+",
        rf"\g<1>{version}",
        text,
        rel_path=rel_path,
        label="image sentinel-core",
    )


def _update_compose_jetson(text: str, version: str, rel_path: str) -> str:
    return _sub_required(
        r"(image:\s*sentinel-inference-jetson:)[^\s]+",
        rf"\g<1>{version}-jp61",
        text,
        rel_path=rel_path,
        label="image sentinel-inference-jetson",
    )


def _update_citation(text: str, version: str, rel_path: str) -> str:
    return _sub_required(
        r'^(version:\s*")[^"]+(")',
        rf"\g<1>{version}\g<2>",
        text,
        rel_path=rel_path,
        label="CITATION.cff version",
    )


def _update_claude_md(text: str, api_ver: str, rel_path: str) -> str:
    text = _sub_required(
        r"^(#\s+CLAUDE\.md\s+—\s+Sentinel\s+)\d+\.\d+",
        rf"\g<1>{api_ver}",
        text,
        rel_path=rel_path,
        label="CLAUDE.md title header",
    )
    text = re.sub(
        r"^(Sentinel\s+)\d+\.\d+(\s+is a local-first)",
        rf"\g<1>{api_ver}\g<2>",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    return text


def _update_capability_matrix(text: str, version: str, rel_path: str) -> str:
    text = _sub_required(
        r"^(#\s+Sentinel\s+)\d+\.\d+\.\d+(\s+Capability Matrix)",
        rf"\g<1>{version}\g<2>",
        text,
        rel_path=rel_path,
        label="CAPABILITY_MATRIX title header",
    )
    text = re.sub(
        r"^(\|\s*Capability\s*\|\s*Sentinel\s+)\d+\.\d+\.\d+(\s*\|)",
        rf"\g<1>{version}\g<2>",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    return text


def plan_updates(target_version: str, *, root: Path = ROOT) -> list[FileUpdate]:
    """Compute all version updates in memory, validating every tracked file exists and matches."""
    parse_semver(target_version)
    api_ver = api_version_for(target_version)

    updaters = {
        "sentinel/version.py": lambda t, r: _update_version_py(t, target_version, api_ver, r),
        "frontend/package.json": lambda t, r: _update_package_json(t, target_version, r, is_lockfile=False),
        "frontend/package-lock.json": lambda t, r: _update_package_json(t, target_version, r, is_lockfile=True),
        "web/package.json": lambda t, r: _update_package_json(t, target_version, r, is_lockfile=False),
        "web/package-lock.json": lambda t, r: _update_package_json(t, target_version, r, is_lockfile=True),
        "Dockerfile": lambda t, r: _update_dockerfile(t, target_version, r),
        "Dockerfile.inference": lambda t, r: _update_dockerfile(t, target_version, r),
        "Dockerfile.jetson": lambda t, r: _update_dockerfile(t, target_version, r),
        "docker-compose.yml": lambda t, r: _update_compose_main(t, target_version, r),
        "docker-compose.postgres.yml": lambda t, r: _update_compose_postgres(t, target_version, r),
        "docker-compose.jetson.yml": lambda t, r: _update_compose_jetson(t, target_version, r),
        "CITATION.cff": lambda t, r: _update_citation(t, target_version, r),
        "CLAUDE.md": lambda t, r: _update_claude_md(t, api_ver, r),
        "docs/CAPABILITY_MATRIX.md": lambda t, r: _update_capability_matrix(t, target_version, r),
    }

    updates: list[FileUpdate] = []
    for rel_path in VERSION_TRACKED_FILES:
        file_path = root / rel_path
        if not file_path.is_file():
            raise FileNotFoundError(f"Version-tracked file is missing: {rel_path}")
        original = file_path.read_text(encoding="utf-8")
        updated = updaters[rel_path](original, rel_path)
        updates.append(
            FileUpdate(
                rel_path=rel_path,
                path=file_path,
                original=original,
                updated=updated,
            )
        )
    return updates


def _atomic_write_text(path: Path, content: str) -> None:
    """Atomically replace ``path`` preserving existing file permissions."""
    mode = path.stat().st_mode & 0o777
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        os.chmod(tmp_path, mode)
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def apply_updates(
    target_version: str,
    *,
    root: Path = ROOT,
    dry_run: bool = False,
) -> list[FileUpdate]:
    """Apply planned version updates atomically with rollback on write failure."""
    updates = plan_updates(target_version, root=root)
    if dry_run:
        return updates

    applied: list[FileUpdate] = []
    try:
        for upd in updates:
            if not upd.changed:
                continue
            _atomic_write_text(upd.path, upd.updated)
            applied.append(upd)
    except Exception:
        for prev in reversed(applied):
            try:
                _atomic_write_text(prev.path, prev.original)
            except OSError:
                pass
        raise
    return updates


def check_versions(expected_version: str | None = None, *, root: Path = ROOT) -> list[str]:
    """Return list of relative file paths whose version strings drift from ``expected_version``."""
    target = expected_version if expected_version is not None else read_current_version(root)
    updates = plan_updates(target, root=root)
    return [upd.rel_path for upd in updates if upd.changed]


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "version",
        nargs="?",
        default=None,
        help="Target semantic version X.Y.Z (optional with --check; defaults to sentinel/version.py).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which files would be modified without writing to disk.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify all tracked files match the target (or current) version; exit non-zero on drift.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=ROOT,
        help="Repository root directory (defaults to this repository).",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    root = args.root.resolve()

    if args.check:
        target = args.version or read_current_version(root)
        drifted = check_versions(target, root=root)
        if drifted:
            print(
                f"Version drift detected against {target} in {len(drifted)} file(s): "
                + ", ".join(drifted),
                file=sys.stderr,
            )
            return 1
        print(f"All {len(VERSION_TRACKED_FILES)} version-tracked files match {target}")
        return 0

    if not args.version:
        print("Target version X.Y.Z is required unless --check is specified.", file=sys.stderr)
        return 2

    updates = apply_updates(args.version, root=root, dry_run=args.dry_run)
    changed = [u for u in updates if u.changed]
    prefix = "[DRY-RUN] " if args.dry_run else ""
    if not changed:
        print(f"{prefix}All {len(updates)} version-tracked files already at {args.version}")
    else:
        print(f"{prefix}Synchronized {len(changed)}/{len(updates)} file(s) to {args.version}:")
        for upd in changed:
            print(f"  - {upd.rel_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
