"""Tests for Sentinel 3.0 release checks, packaging contracts, and deploy bundle hygiene."""

from __future__ import annotations

import tarfile
from pathlib import Path

from scripts import check_release, package_release
from sentinel.version import __version__


def test_check_release_passes_on_repository():
    assert check_release.main() == 0


def test_deploy_tarball_contains_required_ops_files_and_no_secrets(tmp_path: Path):
    archive = package_release.build_deploy_tarball(tmp_path)
    assert archive.is_file()
    with tarfile.open(archive, "r:gz") as tar:
        names = tar.getnames()
    prefix = f"sentinel-deploy-{__version__}/"
    assert f"{prefix}LICENSE" in names
    assert f"{prefix}THIRD_PARTY_NOTICES.md" in names
    assert f"{prefix}docker-compose.yml" in names
    assert f"{prefix}docker-compose.jetson.yml" in names
    assert f"{prefix}.env.example" in names
    assert f"{prefix}config/sentinel.yaml.example" in names
    assert f"{prefix}docs/CAPABILITY_MATRIX.md" in names
    assert f"{prefix}scripts/download_models.py" in names
    for name in names:
        leaf = Path(name).name
        assert leaf not in {".env", "sentinel.yaml", "license.key"}, f"Secret/local file leaked: {name}"
        assert not leaf.endswith((".key", ".pem", ".db", ".pyc")), f"Forbidden file extension: {name}"
        assert "/docs/internal/" not in name and "/docs/superpowers/" not in name

    sums = package_release.write_sha256sums(tmp_path, [archive])
    text = sums.read_text(encoding="utf-8")
    assert archive.name in text
    assert len(text.split()[0]) == 64
