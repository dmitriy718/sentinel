"""Rank 4 release automation tests: version bumper, release gates, CI/release workflows, and signed SBOM manifests."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from scripts import bump_version, check_release, generate_release_manifest
from sentinel.provenance.c2pa_tsa import build_c2pa_manifest
from sentinel.version import API_VERSION, __version__

ROOT = Path(__file__).resolve().parent.parent

_TEMP_REPO_FILES: tuple[str, ...] = (
    *bump_version.VERSION_TRACKED_FILES,
    "docker-compose.camera.yml",
    "pyproject.toml",
    "setup.py",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "MANIFEST.in",
    "sentinel/web/static/index.html",
)

_PINNED_SHA_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")


def _copy_release_skeleton(dst: Path) -> Path:
    for rel in _TEMP_REPO_FILES:
        src = ROOT / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
    return dst


def _workflow_triggers(doc: dict) -> dict:
    # PyYAML 1.1 parses bare YAML key `on:` as boolean True.
    triggers = doc.get("on") if "on" in doc else doc.get(True)
    assert isinstance(triggers, dict), "Workflow triggers block missing"
    return triggers


def _iter_uses(doc: dict) -> list[str]:
    uses: list[str] = []
    for job in (doc.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            if "uses" in step:
                uses.append(str(step["uses"]))
    return uses


def test_check_release_passes_on_repository():
    assert check_release.main() == 0


def test_bump_version_check_passes_on_repository():
    assert bump_version.main(["--check"]) == 0


def test_bump_version_rejects_invalid_semver():
    with pytest.raises(ValueError):
        bump_version.parse_semver("4.1")
    with pytest.raises(ValueError):
        bump_version.parse_semver("v4.1.0")


def test_bump_version_dry_run_and_full_round_trip(tmp_path: Path):
    repo = _copy_release_skeleton(tmp_path / "repo")

    # Dry run reports changes without touching disk.
    before_version = (repo / "sentinel/version.py").read_text(encoding="utf-8")
    before_fe_lock = (repo / "frontend/package-lock.json").read_text(encoding="utf-8")
    assert bump_version.main(["--root", str(repo), "--dry-run", "4.2.5"]) == 0
    assert (repo / "sentinel/version.py").read_text(encoding="utf-8") == before_version
    assert (repo / "frontend/package-lock.json").read_text(encoding="utf-8") == before_fe_lock

    # Apply bump to 4.2.5 and verify every tracked file and check_release pass.
    assert bump_version.main(["--root", str(repo), "4.2.5"]) == 0
    assert bump_version.main(["--root", str(repo), "--check", "4.2.5"]) == 0
    assert check_release.run_release_checks(repo) == "4.2.5"

    ver_py = (repo / "sentinel/version.py").read_text(encoding="utf-8")
    assert '__version__ = "4.2.5"' in ver_py
    assert 'API_VERSION = "4.2"' in ver_py

    for lock_rel in ("frontend/package-lock.json", "web/package-lock.json"):
        lock_data = json.loads((repo / lock_rel).read_text(encoding="utf-8"))
        assert lock_data["version"] == "4.2.5"
        assert lock_data["packages"][""]["version"] == "4.2.5"

    for pkg_rel in ("frontend/package.json", "web/package.json"):
        pkg_data = json.loads((repo / pkg_rel).read_text(encoding="utf-8"))
        assert pkg_data["version"] == "4.2.5"

    for df in ("Dockerfile", "Dockerfile.inference", "Dockerfile.jetson"):
        assert "ARG SENTINEL_VERSION=4.2.5" in (repo / df).read_text(encoding="utf-8")

    compose_main = (repo / "docker-compose.yml").read_text(encoding="utf-8")
    assert "image: sentinel-core:4.2.5" in compose_main
    assert "image: sentinel-inference:4.2.5" in compose_main
    assert "4.0.0" not in compose_main

    compose_pg = (repo / "docker-compose.postgres.yml").read_text(encoding="utf-8")
    assert "image: sentinel-core:4.2.5" in compose_pg

    compose_jetson = (repo / "docker-compose.jetson.yml").read_text(encoding="utf-8")
    assert "image: sentinel-inference-jetson:4.2.5-jp61" in compose_jetson

    assert 'version: "4.2.5"' in (repo / "CITATION.cff").read_text(encoding="utf-8")
    assert "# CLAUDE.md — Sentinel 4.2" in (repo / "CLAUDE.md").read_text(encoding="utf-8")
    assert "# Sentinel 4.2.5 Capability Matrix" in (
        repo / "docs/CAPABILITY_MATRIX.md"
    ).read_text(encoding="utf-8")

    # Round-trip back to 4.0.0.
    assert bump_version.main(["--root", str(repo), "4.0.0"]) == 0
    assert bump_version.main(["--root", str(repo), "--check", "4.0.0"]) == 0
    assert check_release.run_release_checks(repo) == "4.0.0"


def test_check_release_catches_lockfile_doc_and_surface_drift(tmp_path: Path):
    # 1. Catch frontend/package-lock.json packages[""] drift.
    repo_lock = _copy_release_skeleton(tmp_path / "lock_drift")
    fe_lock_path = repo_lock / "frontend/package-lock.json"
    fe_lock = json.loads(fe_lock_path.read_text(encoding="utf-8"))
    fe_lock["packages"][""]["version"] = "3.0.0"
    fe_lock_path.write_text(json.dumps(fe_lock, indent=2) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="dashboard-lock-package"):
        check_release.run_release_checks(repo_lock)
    assert bump_version.main(["--root", str(repo_lock), "--check"]) == 1

    # 2. Catch CITATION.cff and CLAUDE.md drift.
    repo_docs = _copy_release_skeleton(tmp_path / "doc_drift")
    (repo_docs / "CITATION.cff").write_text(
        (repo_docs / "CITATION.cff").read_text(encoding="utf-8").replace(f'"{__version__}"', '"3.9.9"'),
        encoding="utf-8",
    )
    (repo_docs / "CLAUDE.md").write_text(
        (repo_docs / "CLAUDE.md").read_text(encoding="utf-8").replace(f"Sentinel {API_VERSION}", "Sentinel 3.0"),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="citation-cff.*claude-md-header"):
        check_release.run_release_checks(repo_docs)

    # 3. Catch deployment surface regression via audit_deployment_surface.py --no-docker.
    repo_surface = _copy_release_skeleton(tmp_path / "surface_drift")
    compose_path = repo_surface / "docker-compose.yml"
    compose_text = compose_path.read_text(encoding="utf-8")
    compose_path.write_text(
        compose_text.replace("    read_only: true", "    privileged: true\n    read_only: true", 1),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="Deployment surface audit failed"):
        check_release.run_release_checks(repo_surface)


def test_c2pa_manifest_uses_dynamic_sentinel_version():
    manifest = build_c2pa_manifest(asset_sha256="a" * 64, camera_id=1)
    assert manifest["claim"]["claim_generator"] == f"Sentinel/{__version__}"


def test_ci_workflow_valid_yaml_and_required_lanes():
    ci_path = ROOT / ".github/workflows/ci.yml"
    doc = yaml.safe_load(ci_path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)

    triggers = _workflow_triggers(doc)
    assert "workflow_dispatch" in triggers
    assert "run_gpu_lane" in triggers["workflow_dispatch"]["inputs"]

    # Every third-party action must be pinned to a full 40-char commit SHA.
    uses_list = _iter_uses(doc)
    assert uses_list
    for ref in uses_list:
        assert _PINNED_SHA_RE.match(ref), f"Unpinned action reference in ci.yml: {ref}"

    jobs = doc["jobs"]
    assert "deployment-contracts" in jobs
    deploy_runs = "\n".join(str(s.get("run", "")) for s in jobs["deployment-contracts"]["steps"])
    assert "docker-compose.postgres.yml config --quiet" in deploy_runs
    assert "scripts/audit_deployment_surface.py --json" in deploy_runs

    assert "integration-hardening" in jobs
    hardening_runs = "\n".join(str(s.get("run", "")) for s in jobs["integration-hardening"]["steps"])
    for expected in (
        "tests/test_migration_runner.py",
        "tests/test_migrations_4_0.py",
        "tests/test_migration_012.py",
        "tests/test_footage_integrity.py",
        "tests/test_footage_executor.py",
        "tests/test_auth_adversarial_integration.py",
        "tests/test_cross_tenant_mutations.py",
        "tests/test_vram_ledger_4_0.py",
        "tests/test_gpu_runtime_ledger_and_voi.py",
        "tests/test_whep_nvenc_gateway.py",
        "playwright test",
    ):
        assert expected in hardening_runs, f"integration-hardening missing {expected}"

    assert "gpu-hardware-integration" in jobs
    gpu_job = jobs["gpu-hardware-integration"]
    assert gpu_job["runs-on"] == ["self-hosted", "linux", "gpu"]
    assert "run_gpu_lane" in str(gpu_job.get("if", ""))
    gpu_runs = "\n".join(str(s.get("run", "")) for s in gpu_job["steps"])
    assert "pytest -m real_model" in gpu_runs


def test_release_workflow_valid_yaml_and_attestation_signing():
    release_path = ROOT / ".github/workflows/release.yml"
    doc = yaml.safe_load(release_path.read_text(encoding="utf-8"))
    assert isinstance(doc, dict)

    triggers = _workflow_triggers(doc)
    assert "v*" in triggers["push"]["tags"]
    assert "workflow_dispatch" in triggers

    perms = doc.get("permissions") or {}
    assert perms.get("id-token") == "write"
    assert perms.get("attestations") == "write"

    uses_list = _iter_uses(doc)
    assert any(ref.startswith("actions/attest-build-provenance@") for ref in uses_list)
    assert any(ref.startswith("actions/upload-artifact@") for ref in uses_list)
    for ref in uses_list:
        assert _PINNED_SHA_RE.match(ref), f"Unpinned action reference in release.yml: {ref}"

    release_job = doc["jobs"]["release"]
    all_runs = "\n".join(str(s.get("run", "")) for s in release_job["steps"])
    assert "scripts/check_release.py" in all_runs
    assert "SOURCE_DATE_EPOCH" in all_runs
    assert "scripts/generate_release_manifest.py" in all_runs
    assert "SHA256SUMS.txt" in all_runs


def test_generate_release_manifest_deterministic_sbom_checksums_and_ed25519(tmp_path: Path):
    dist_a = tmp_path / "dist_a"
    dist_b = tmp_path / "dist_b"
    dist_a.mkdir()
    dist_b.mkdir()

    # Seed identical synthetic wheel & tarball artifacts in both dirs.
    for dist_dir in (dist_a, dist_b):
        (dist_dir / f"sentinel-{__version__}-py3-none-any.whl").write_bytes(b"deterministic-wheel-payload")
        (dist_dir / f"sentinel-{__version__}-source.tar.gz").write_bytes(b"deterministic-source-tarball")

    priv_pem, _ = generate_release_manifest.generate_ed25519_keypair_pem()
    key_path = tmp_path / "release_signing_key.pem"
    key_path.write_bytes(priv_pem)

    fixed_epoch = 1766000000
    assert (
        generate_release_manifest.main(
            [
                "--dist-dir",
                str(dist_a),
                "--version",
                __version__,
                "--source-date-epoch",
                str(fixed_epoch),
                "--signing-key",
                str(key_path),
            ]
        )
        == 0
    )
    assert (
        generate_release_manifest.main(
            [
                "--dist-dir",
                str(dist_b),
                "--version",
                __version__,
                "--source-date-epoch",
                str(fixed_epoch),
                "--signing-key",
                str(key_path),
            ]
        )
        == 0
    )

    sbom_name = f"sentinel-{__version__}-sbom.cdx.json"
    sbom_a = (dist_a / sbom_name).read_bytes()
    sbom_b = (dist_b / sbom_name).read_bytes()
    assert sbom_a == sbom_b, "CycloneDX SBOM must be byte-for-byte deterministic"

    sbom_doc = json.loads(sbom_a.decode("utf-8"))
    assert sbom_doc["bomFormat"] == "CycloneDX"
    assert sbom_doc["specVersion"] == "1.5"
    assert sbom_doc["metadata"]["component"]["version"] == __version__
    purls = [c["purl"] for c in sbom_doc["components"]]
    assert any(p.startswith("pkg:pypi/") for p in purls)
    assert any(p.startswith("pkg:npm/") for p in purls)
    assert purls == sorted(purls), "SBOM components must be canonically sorted"

    sums_a = (dist_a / "SHA256SUMS.txt").read_text(encoding="utf-8")
    sums_b = (dist_b / "SHA256SUMS.txt").read_text(encoding="utf-8")
    assert sums_a == sums_b, "SHA256SUMS.txt must be deterministic"
    lines = [line for line in sums_a.splitlines() if line.strip()]
    assert len(lines) == 3  # wheel, source tarball, sbom
    for line in lines:
        digest, fname = line.split("  ", 1)
        assert len(digest) == 64
        assert digest == generate_release_manifest.sha256_file(dist_a / fname)

    # Ed25519 signature is deterministic and verifies cleanly via CLI and API.
    assert (dist_a / "SHA256SUMS.txt.sig").read_bytes() == (dist_b / "SHA256SUMS.txt.sig").read_bytes()
    assert generate_release_manifest.main(["--dist-dir", str(dist_a), "--verify"]) == 0

    # Tampering with SHA256SUMS.txt breaks Ed25519 verification.
    (dist_a / "SHA256SUMS.txt").write_text(sums_a + "# tampered\n", encoding="utf-8")
    assert generate_release_manifest.main(["--dist-dir", str(dist_a), "--verify"]) == 1


def test_generate_release_manifest_require_signature_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    dist_dir = tmp_path / "dist_req_sig"
    dist_dir.mkdir()
    (dist_dir / f"sentinel-{__version__}-py3-none-any.whl").write_bytes(b"wheel-bytes")
    monkeypatch.delenv("SENTINEL_RELEASE_SIGNING_KEY_PEM", raising=False)

    # CLI fails closed with non-zero exit status when --require-signature is passed without a key
    rc = generate_release_manifest.main(
        [
            "--dist-dir",
            str(dist_dir),
            "--version",
            __version__,
            "--require-signature",
        ]
    )
    assert rc != 0
    assert not (dist_dir / "SHA256SUMS.txt").exists()

    # Programmatic API also raises RuntimeError when require_signature=True and signing_key_pem is None
    with pytest.raises(RuntimeError, match="require-signature"):
        generate_release_manifest.generate_release_manifest(
            dist_dir,
            version=__version__,
            signing_key_pem=None,
            require_signature=True,
        )

    # Setting SENTINEL_RELEASE_SIGNING_KEY_PEM allows --require-signature to succeed and produce .sig
    priv_pem, _ = generate_release_manifest.generate_ed25519_keypair_pem()
    monkeypatch.setenv("SENTINEL_RELEASE_SIGNING_KEY_PEM", priv_pem.decode("utf-8"))
    rc_ok = generate_release_manifest.main(
        [
            "--dist-dir",
            str(dist_dir),
            "--version",
            __version__,
            "--require-signature",
        ]
    )
    assert rc_ok == 0
    assert (dist_dir / "SHA256SUMS.txt.sig").is_file()
    assert generate_release_manifest.main(["--dist-dir", str(dist_dir), "--verify"]) == 0

    # Release workflow enforces --require-signature on tag push events
    release_text = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    assert "--require-signature" in release_text
    assert 'GITHUB_EVENT_NAME' in release_text


def test_check_release_catches_troubleshooting_runbook_version_drift(tmp_path: Path):
    repo = _copy_release_skeleton(tmp_path / "runbook_drift")
    rb_dst = repo / "docs/TROUBLESHOOTING_RUNBOOK.md"
    rb_dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "docs/TROUBLESHOOTING_RUNBOOK.md", rb_dst)

    # Synchronized runbook passes
    assert check_release.run_release_checks(repo) == __version__

    # Drifted runbook version fails check_release
    rb_dst.write_text(
        rb_dst.read_text(encoding="utf-8").replace(f"`{__version__}`", "`4.0.0-r6`", 1),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="runbook-version"):
        check_release.run_release_checks(repo)
