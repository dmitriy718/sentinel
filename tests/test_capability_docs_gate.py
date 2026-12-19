"""Rank 6 tests: executable capability contract gate, CLAUDE.md/OpenAPI sync, and operator runbook."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from scripts import bump_version, check_release
from sentinel.capability_contract import (
    CAPABILITY_CONTRACT,
    VALID_MATURITY_TIERS,
    verify_capability_contract,
)
from sentinel.main import app, tags_metadata

ROOT = Path(__file__).resolve().parent.parent


def _build_temp_contract_repo(dst: Path) -> Path:
    """Create a minimal repository copy with version.py, CAPABILITY_MATRIX.md, and all gate files."""
    for rel in ("sentinel/version.py", "docs/CAPABILITY_MATRIX.md"):
        src = ROOT / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    for entry in CAPABILITY_CONTRACT:
        gate_target = dst / entry.verification_gate
        gate_target.parent.mkdir(parents=True, exist_ok=True)
        gate_target.write_text("# test stub\n", encoding="utf-8")

    return dst


def test_verify_capability_contract_passes_on_repository():
    violations = verify_capability_contract(ROOT)
    assert violations == [], f"Unexpected capability contract violations: {violations}"
    assert len(CAPABILITY_CONTRACT) >= 16
    for entry in CAPABILITY_CONTRACT:
        assert entry.maturity in VALID_MATURITY_TIERS


def test_drift_detection_catches_mutated_maturity_tier(tmp_path: Path):
    repo = _build_temp_contract_repo(tmp_path / "maturity_drift")
    matrix = repo / "docs/CAPABILITY_MATRIX.md"
    original = matrix.read_text(encoding="utf-8")

    # Promote contract_only 'plugins' row fraudulently to production_ready in docs.
    mutated = original.replace(
        "| `plugins` | `contract_only` |",
        "| `plugins` | `production_ready` |",
        1,
    )
    assert mutated != original
    matrix.write_text(mutated, encoding="utf-8")

    violations = verify_capability_contract(repo)
    assert any("Maturity tier drift for 'plugins'" in v for v in violations), violations


def test_drift_detection_catches_removed_row(tmp_path: Path):
    repo = _build_temp_contract_repo(tmp_path / "missing_row")
    matrix = repo / "docs/CAPABILITY_MATRIX.md"
    lines = matrix.read_text(encoding="utf-8").splitlines()
    filtered = [line for line in lines if "`whep_live`" not in line]
    assert len(filtered) == len(lines) - 1
    matrix.write_text("\n".join(filtered) + "\n", encoding="utf-8")

    violations = verify_capability_contract(repo)
    assert any("'whep_live'" in v and "missing from docs/CAPABILITY_MATRIX.md" in v for v in violations), violations


def test_drift_detection_catches_nonexistent_verification_gate_file(tmp_path: Path):
    repo = _build_temp_contract_repo(tmp_path / "missing_gate")
    # Remove one real verification gate file from the temp repo.
    target_entry = next(e for e in CAPABILITY_CONTRACT if e.capability_id == "merkle_audit")
    (repo / target_entry.verification_gate).unlink()

    violations = verify_capability_contract(repo)
    assert any(
        "Verification gate file missing for 'merkle_audit'" in v
        and target_entry.verification_gate in v
        for v in violations
    ), violations

    # Also verify a custom contract entry pointing to a nonexistent test file fails.
    bad_entries = (
        replace(CAPABILITY_CONTRACT[0], verification_gate="tests/test_nonexistent_gate_xyz.py"),
        *CAPABILITY_CONTRACT[1:],
    )
    violations_bad = verify_capability_contract(ROOT, entries=bad_entries)
    assert any("tests/test_nonexistent_gate_xyz.py" in v for v in violations_bad), violations_bad


def test_drift_detection_catches_duplicate_separator_and_stale_version(tmp_path: Path):
    repo = _build_temp_contract_repo(tmp_path / "dup_sep_and_stale")
    matrix = repo / "docs/CAPABILITY_MATRIX.md"
    text = matrix.read_text(encoding="utf-8")
    # Re-introduce a duplicated separator row and a stale Sentinel 3.0 claim.
    text = text.replace(
        "|---|---|---|---|---|---|",
        "|---|---|---|---|---|---|\n|---|---|---|---|---|---|",
        1,
    )
    text += "\nLegacy note: Sentinel 3.0 refuses CPU inference.\n"
    matrix.write_text(text, encoding="utf-8")

    violations = verify_capability_contract(repo)
    assert any("duplicate table separator" in v for v in violations), violations
    assert any("stale version reference 'Sentinel 3.0'" in v for v in violations), violations


def test_drift_detection_catches_unknown_runtime_key():
    bad_entries = (
        replace(CAPABILITY_CONTRACT[0], runtime_key="nonexistent_runtime_cap_key"),
        *CAPABILITY_CONTRACT[1:],
    )
    violations = verify_capability_contract(ROOT, entries=bad_entries)
    assert any("unknown runtime_key 'nonexistent_runtime_cap_key'" in v for v in violations), violations


def test_check_release_fails_on_capability_matrix_drift(tmp_path: Path):
    skeleton_files = (
        *bump_version.VERSION_TRACKED_FILES,
        "docker-compose.camera.yml",
        "pyproject.toml",
        "setup.py",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "MANIFEST.in",
        "sentinel/web/static/index.html",
    )
    repo = tmp_path / "release_contract_drift"
    for rel in skeleton_files:
        src = ROOT / rel
        dst = repo / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    matrix = repo / "docs/CAPABILITY_MATRIX.md"
    matrix.write_text(
        matrix.read_text(encoding="utf-8").replace(
            "| `fleet_ota` | `contract_only` |",
            "| `fleet_ota` | `production_ready` |",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="Capability contract verification failed"):
        check_release.run_release_checks(repo)


def test_claude_md_synced_and_has_no_stale_claims():
    from sentinel.migrations.runner import MIGRATION_VERSIONS

    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "Sentinel 3.0" not in text
    assert "through migration 013" not in text
    assert "002 through 013" not in text
    assert MIGRATION_VERSIONS[-1] in text
    assert "capability_contract.py" in text
    assert "startup_validation.py" in text
    assert "rotate_secrets.py" in text
    assert "gpu_runtime/" in text


def test_openapi_tags_accurately_describe_faces_and_nl_search():
    tags_by_name = {tag["name"]: tag["description"] for tag in tags_metadata}
    assert app.openapi_tags == tags_metadata
    assert "faces" in tags_by_name
    assert "nl-search" in tags_by_name

    faces_desc = tags_by_name["faces"].lower()
    assert "not enabled in this release" not in faces_desc
    assert "reserved" not in faces_desc
    assert "consent" in faces_desc
    assert "default" in faces_desc

    nl_desc = tags_by_name["nl-search"].lower()
    assert "not enabled in this release" not in nl_desc
    assert "siglip" in nl_desc or "clip" in nl_desc
    assert "pattern:*" in nl_desc


def test_troubleshooting_runbook_is_versioned_and_covers_all_7_recovery_sections():
    text = (ROOT / "docs/TROUBLESHOOTING_RUNBOOK.md").read_text(encoding="utf-8")
    assert "Sentinel 3.0" not in text
    assert "Runbook Version:" in text

    required_markers = (
        # 1. Startup validation refusal
        "startup_validation",
        "/api/ready",
        # 2. Database migration & credential repair (006 & 007)
        "006",
        "007",
        "protect_camera_uri",
        # 3. Cleanup outbox / biometric purge failures & dead-letter replay
        "dead-letter",
        "cleanup_outbox_items",
        "run_due_footage_changes",
        # 4. Merkle audit append / chain verification failures
        "/api/audit/chain/verify",
        "merkle_audit_blocks",
        # 5. Stale GPU VRAM leases, faces-1 memory watcher & camera-bridge USB recovery
        "sentinel:gpu:ledger:",
        "faces_mem_watcher.py",
        "sentinel-camera-bridge",
        # 6. PAD model degradation & face catalog funnel diagnostics
        "minifasnet_v2_80x80.onnx",
        "/api/faces/auto-enroll/diagnostics",
        # 7. Secret & encrypted volume rotation and rollback
        "scripts/rotate_secrets.py",
        "rollback_volume",
    )
    for marker in required_markers:
        assert marker in text, f"docs/TROUBLESHOOTING_RUNBOOK.md missing required recovery detail: {marker!r}"
