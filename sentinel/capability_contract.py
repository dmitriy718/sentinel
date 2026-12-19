"""Canonical machine-checkable capability contract for Sentinel.

Maps every documented capability row in ``docs/CAPABILITY_MATRIX.md`` to:
- its canonical ``capability_id`` and ``doc_anchor``,
- its truthful ``maturity`` tier (``production_ready``, ``hardware_gated``,
  ``experimental``, or ``contract_only``),
- its runtime ``capability_manifest()`` key where applicable, and
- an executable ``verification_gate`` test/script path verified to exist on disk.

``scripts/check_release.py`` executes :func:`verify_capability_contract` so any
drift between documentation, runtime capability reporting, and executable test
gates fails CI immediately.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sentinel.capabilities import capability_manifest
from sentinel.config import load_config
from sentinel.version import __version__

MaturityTier = Literal[
    "production_ready",
    "hardware_gated",
    "experimental",
    "contract_only",
]

VALID_MATURITY_TIERS: tuple[str, ...] = (
    "production_ready",
    "hardware_gated",
    "experimental",
    "contract_only",
)

_SEPARATOR_CELL_RE = re.compile(r"^:?-{3,}:?$")
_STALE_MAJOR_RE = re.compile(r"\bSentinel\s+[123]\.\d+(?:\.\d+)?\b", re.IGNORECASE)
_SEMVER_MENTION_RE = re.compile(r"\bSentinel\s+(\d+\.\d+\.\d+)\b")


@dataclass(frozen=True)
class CapabilityContractEntry:
    """Single documented capability bound to a maturity tier and verification gate."""

    capability_id: str
    maturity: MaturityTier
    runtime_key: str | None
    verification_gate: str
    doc_anchor: str


CAPABILITY_CONTRACT: tuple[CapabilityContractEntry, ...] = (
    # Core production-ready platform capabilities
    CapabilityContractEntry(
        capability_id="control_plane_api",
        maturity="production_ready",
        runtime_key="smart_search",
        verification_gate="tests/test_auth_adversarial_integration.py",
        doc_anchor="control_plane_api",
    ),
    CapabilityContractEntry(
        capability_id="camera_onboarding_bridge",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_gpu_and_camera_bridge.py",
        doc_anchor="camera_onboarding_bridge",
    ),
    CapabilityContractEntry(
        capability_id="core_detection",
        maturity="production_ready",
        runtime_key="alerts",
        verification_gate="tests/test_bytetrack.py",
        doc_anchor="core_detection",
    ),
    CapabilityContractEntry(
        capability_id="ai_live_view",
        maturity="production_ready",
        runtime_key="live_view",
        verification_gate="tests/test_live_ws.py",
        doc_anchor="ai_live_view",
    ),
    CapabilityContractEntry(
        capability_id="alerts_zones_analytics",
        maturity="production_ready",
        runtime_key="analytics",
        verification_gate="tests/test_alert_worker.py",
        doc_anchor="alerts_zones_analytics",
    ),
    CapabilityContractEntry(
        capability_id="heatmaps_digests_schedules",
        maturity="production_ready",
        runtime_key="heatmap",
        verification_gate="tests/test_heatmap_service.py",
        doc_anchor="heatmaps_digests_schedules",
    ),
    CapabilityContractEntry(
        capability_id="face_recognition",
        maturity="production_ready",
        runtime_key="face_recognition",
        verification_gate="tests/test_faces_live.py",
        doc_anchor="face_recognition",
    ),
    CapabilityContractEntry(
        capability_id="early_warning_patterns",
        maturity="production_ready",
        runtime_key="early_warning",
        verification_gate="tests/test_patterns_engine.py",
        doc_anchor="early_warning_patterns",
    ),
    CapabilityContractEntry(
        capability_id="eprocess_risk_voi_bus",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_gpu_runtime_ledger_and_voi.py",
        doc_anchor="eprocess_risk_voi_bus",
    ),
    CapabilityContractEntry(
        capability_id="footage_quorum",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_footage_integrity.py",
        doc_anchor="footage_quorum",
    ),
    CapabilityContractEntry(
        capability_id="merkle_audit",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_merkle_audit.py",
        doc_anchor="merkle_audit",
    ),
    CapabilityContractEntry(
        capability_id="outbound_notifications",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_notifications.py",
        doc_anchor="outbound_notifications",
    ),
    CapabilityContractEntry(
        capability_id="host_license_enforcement",
        maturity="production_ready",
        runtime_key=None,
        verification_gate="tests/test_license_device_id.py",
        doc_anchor="host_license_enforcement",
    ),
    CapabilityContractEntry(
        capability_id="watchdog_readiness",
        maturity="production_ready",
        runtime_key="watchdog_readiness",
        verification_gate="tests/test_watchdog_and_readiness.py",
        doc_anchor="watchdog_readiness",
    ),
    CapabilityContractEntry(
        capability_id="optical_tamper",
        maturity="production_ready",
        runtime_key="optical_tamper",
        verification_gate="tests/test_tamper_forensics_pipeline.py",
        doc_anchor="optical_tamper",
    ),
    # Hardware-gated capabilities (require specific NVIDIA/TPM/weight provisioning)
    CapabilityContractEntry(
        capability_id="tensorrt_export",
        maturity="hardware_gated",
        runtime_key=None,
        verification_gate="tests/test_tensorrt_builder.py",
        doc_anchor="tensorrt_export",
    ),
    CapabilityContractEntry(
        capability_id="jetson_orin_edge",
        maturity="hardware_gated",
        runtime_key=None,
        verification_gate="tests/test_deepstream_pipeline.py",
        doc_anchor="jetson_orin_edge",
    ),
    CapabilityContractEntry(
        capability_id="zero_copy_decode",
        maturity="hardware_gated",
        runtime_key="zero_copy_decode",
        verification_gate="tests/test_zero_copy_decode.py",
        doc_anchor="zero_copy_decode",
    ),
    CapabilityContractEntry(
        capability_id="whep_live",
        maturity="hardware_gated",
        runtime_key="whep_live",
        verification_gate="tests/test_whep_nvenc_gateway.py",
        doc_anchor="whep_live",
    ),
    CapabilityContractEntry(
        capability_id="nl_search",
        maturity="hardware_gated",
        runtime_key="nl_search",
        verification_gate="tests/test_nl_search_api.py",
        doc_anchor="nl_search",
    ),
    CapabilityContractEntry(
        capability_id="c2pa_pq_tpm_provenance",
        maturity="hardware_gated",
        runtime_key=None,
        verification_gate="tests/test_pq_tpm_quote.py",
        doc_anchor="c2pa_pq_tpm_provenance",
    ),
    CapabilityContractEntry(
        capability_id="face_pad",
        maturity="hardware_gated",
        runtime_key="face_pad",
        verification_gate="tests/test_face_pad_policy.py",
        doc_anchor="face_pad",
    ),
    CapabilityContractEntry(
        capability_id="privacy_redactor_3d_twin",
        maturity="hardware_gated",
        runtime_key=None,
        verification_gate="tests/test_privacy_redactor.py",
        doc_anchor="privacy_redactor_3d_twin",
    ),
    # Experimental capabilities (tested modules awaiting full live pipeline hardening)
    CapabilityContractEntry(
        capability_id="postgres_ha",
        maturity="experimental",
        runtime_key="postgres_ha",
        verification_gate="tests/test_pg_ha_and_sdk_v4.py",
        doc_anchor="postgres_ha",
    ),
    CapabilityContractEntry(
        capability_id="stgcn_causal_forecasting",
        maturity="experimental",
        runtime_key=None,
        verification_gate="tests/test_stgcn_causal.py",
        doc_anchor="stgcn_causal_forecasting",
    ),
    CapabilityContractEntry(
        capability_id="depth_3d_zones",
        maturity="experimental",
        runtime_key=None,
        verification_gate="tests/test_depth_3d_zones.py",
        doc_anchor="depth_3d_zones",
    ),
    CapabilityContractEntry(
        capability_id="crosscam_handover",
        maturity="experimental",
        runtime_key=None,
        verification_gate="tests/test_crosscam_predictor.py",
        doc_anchor="crosscam_handover",
    ),
    CapabilityContractEntry(
        capability_id="vlm_triage",
        maturity="experimental",
        runtime_key="vlm_triage",
        verification_gate="tests/test_edge_vlm_triage.py",
        doc_anchor="vlm_triage",
    ),
    # Contract-only capabilities (verified API/schema/crypto contracts, not live-wired)
    CapabilityContractEntry(
        capability_id="multi_modal_sensors",
        maturity="contract_only",
        runtime_key="multi_modal_sensors",
        verification_gate="tests/test_radar_mmwave.py",
        doc_anchor="multi_modal_sensors",
    ),
    CapabilityContractEntry(
        capability_id="federated_dp",
        maturity="contract_only",
        runtime_key=None,
        verification_gate="tests/test_federated_dp.py",
        doc_anchor="federated_dp",
    ),
    CapabilityContractEntry(
        capability_id="mesh_orchestration",
        maturity="contract_only",
        runtime_key="mesh",
        verification_gate="tests/test_mesh_cluster.py",
        doc_anchor="mesh_orchestration",
    ),
    CapabilityContractEntry(
        capability_id="fleet_ota",
        maturity="contract_only",
        runtime_key="ota",
        verification_gate="tests/test_fleet_ota.py",
        doc_anchor="fleet_ota",
    ),
    CapabilityContractEntry(
        capability_id="plugins",
        maturity="contract_only",
        runtime_key="plugins",
        verification_gate="tests/test_plugin_registry.py",
        doc_anchor="plugins",
    ),
    CapabilityContractEntry(
        capability_id="parking_alpr_specialists",
        maturity="contract_only",
        runtime_key="parking",
        verification_gate="tests/test_optional_capability_gates.py",
        doc_anchor="parking_alpr_specialists",
    ),
)


def _split_markdown_row(line: str) -> list[str]:
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(_SEPARATOR_CELL_RE.match(cell.replace(" ", "")) for cell in cells)


def _clean_code_cell(cell: str) -> str:
    return cell.strip().strip("`").strip()


def _expected_repo_version(repo_root: Path) -> str:
    version_file = repo_root / "sentinel" / "version.py"
    if version_file.is_file():
        text = version_file.read_text(encoding="utf-8")
        match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
        if match:
            return match.group(1)
    return __version__


def parse_capability_matrix(
    markdown_text: str,
) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """Parse ``docs/CAPABILITY_MATRIX.md`` capability table and flag structural issues.

    Returns ``(rows_by_anchor, violations)`` where ``rows_by_anchor`` maps each
    ``Capability ID`` anchor to ``(maturity_tier, verification_gate)``.
    """
    violations: list[str] = []
    rows_by_anchor: dict[str, tuple[str, str]] = {}

    lines = markdown_text.splitlines()
    table_blocks: list[list[tuple[int, list[str]]]] = []
    current_block: list[tuple[int, list[str]]] = []

    for lineno, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            current_block.append((lineno, _split_markdown_row(stripped)))
        else:
            if current_block:
                table_blocks.append(current_block)
                current_block = []
    if current_block:
        table_blocks.append(current_block)

    found_capability_table = False

    for block in table_blocks:
        sep_lines = [lineno for lineno, cells in block if _is_separator_row(cells)]
        if len(sep_lines) > 1:
            violations.append(
                f"docs/CAPABILITY_MATRIX.md contains duplicate table separator rows at lines {sep_lines}"
            )
        if not sep_lines:
            continue
        first_sep_idx = next(idx for idx, (_, cells) in enumerate(block) if _is_separator_row(cells))
        if first_sep_idx != 1:
            violations.append(
                f"docs/CAPABILITY_MATRIX.md has misplaced table separator at line {block[first_sep_idx][0]}"
            )
            continue

        headers = [cell.strip().lower() for cell in block[0][1]]
        if "capability id" not in headers:
            continue

        found_capability_table = True
        try:
            id_idx = headers.index("capability id")
            maturity_idx = headers.index("maturity tier")
            gate_idx = headers.index("verification gate")
        except ValueError as exc:
            violations.append(
                f"docs/CAPABILITY_MATRIX.md capability table missing required column: {exc}"
            )
            continue

        for lineno, cells in block[2:]:
            if _is_separator_row(cells):
                continue
            if len(cells) <= max(id_idx, maturity_idx, gate_idx):
                violations.append(
                    f"docs/CAPABILITY_MATRIX.md line {lineno} has too few columns ({len(cells)})"
                )
                continue
            anchor = _clean_code_cell(cells[id_idx])
            maturity = _clean_code_cell(cells[maturity_idx])
            gate = _clean_code_cell(cells[gate_idx])
            if not anchor:
                violations.append(
                    f"docs/CAPABILITY_MATRIX.md line {lineno} has an empty Capability ID"
                )
                continue
            if anchor in rows_by_anchor:
                violations.append(
                    f"docs/CAPABILITY_MATRIX.md has duplicate Capability ID row {anchor!r} at line {lineno}"
                )
                continue
            rows_by_anchor[anchor] = (maturity, gate)

    if not found_capability_table:
        violations.append(
            "docs/CAPABILITY_MATRIX.md is missing the capability table with 'Capability ID', "
            "'Maturity Tier', and 'Verification Gate' columns"
        )

    return rows_by_anchor, violations


def verify_capability_contract(
    repo_root: Path,
    *,
    entries: Sequence[CapabilityContractEntry] = CAPABILITY_CONTRACT,
    gate_root: Path | None = None,
    runtime_keys: Collection[str] | None = None,
) -> list[str]:
    """Verify ``CAPABILITY_CONTRACT`` against docs, test gates on disk, and runtime manifest.

    Returns an empty list when all checks pass, or a list of concrete violation
    messages describing every mismatch or missing artifact.
    """
    violations: list[str] = []
    root = Path(repo_root).resolve()
    effective_gate_root = Path(gate_root).resolve() if gate_root is not None else root

    matrix_path = root / "docs" / "CAPABILITY_MATRIX.md"
    if not matrix_path.is_file():
        return [f"Missing capability matrix document: {matrix_path}"]

    matrix_text = matrix_path.read_text(encoding="utf-8")
    expected_version = _expected_repo_version(root)

    # 1. Stale version string checks in docs/CAPABILITY_MATRIX.md
    for stale_match in _STALE_MAJOR_RE.finditer(matrix_text):
        violations.append(
            f"docs/CAPABILITY_MATRIX.md contains stale version reference {stale_match.group(0)!r}"
        )

    title_match = re.search(
        r"^#\s+Sentinel\s+(\d+\.\d+\.\d+)\s+Capability Matrix",
        matrix_text,
        re.MULTILINE,
    )
    if not title_match:
        violations.append(
            f"docs/CAPABILITY_MATRIX.md is missing '# Sentinel {expected_version} Capability Matrix' header"
        )
    elif title_match.group(1) != expected_version:
        violations.append(
            f"docs/CAPABILITY_MATRIX.md title version {title_match.group(1)!r} "
            f"does not match sentinel/version.py ({expected_version!r})"
        )

    for semver_match in _SEMVER_MENTION_RE.finditer(matrix_text):
        found_ver = semver_match.group(1)
        if found_ver != expected_version:
            violations.append(
                f"docs/CAPABILITY_MATRIX.md contains mismatched version string "
                f"'Sentinel {found_ver}' (expected {expected_version!r})"
            )

    # 2. Parse markdown table and check structural integrity
    doc_rows, parse_violations = parse_capability_matrix(matrix_text)
    violations.extend(parse_violations)

    # 3. Resolve runtime capability keys once
    if runtime_keys is None:
        manifest = capability_manifest(load_config())
        known_runtime_keys = {
            str(item["key"])
            for item in manifest.get("capabilities", [])
            if isinstance(item, dict) and "key" in item
        }
    else:
        known_runtime_keys = set(runtime_keys)

    # 4. Validate every entry in CAPABILITY_CONTRACT
    seen_ids: set[str] = set()
    seen_anchors: set[str] = set()

    for entry in entries:
        if entry.capability_id in seen_ids:
            violations.append(
                f"Duplicate capability_id in CAPABILITY_CONTRACT: {entry.capability_id!r}"
            )
        seen_ids.add(entry.capability_id)

        if entry.doc_anchor in seen_anchors:
            violations.append(
                f"Duplicate doc_anchor in CAPABILITY_CONTRACT: {entry.doc_anchor!r}"
            )
        seen_anchors.add(entry.doc_anchor)

        if entry.maturity not in VALID_MATURITY_TIERS:
            violations.append(
                f"Capability {entry.capability_id!r} has invalid maturity tier {entry.maturity!r}"
            )

        # Runtime key parity
        if entry.runtime_key is not None and entry.runtime_key not in known_runtime_keys:
            violations.append(
                f"Capability {entry.capability_id!r} references unknown runtime_key "
                f"{entry.runtime_key!r} (not in capability_manifest())"
            )

        # Executable verification gate file existence
        gate_path = effective_gate_root / entry.verification_gate
        if not gate_path.is_file():
            violations.append(
                f"Verification gate file missing for {entry.capability_id!r}: "
                f"{entry.verification_gate}"
            )

        # Markdown matrix row presence, maturity tier, and verification gate parity
        doc_row = doc_rows.get(entry.doc_anchor)
        if doc_row is None:
            violations.append(
                f"Capability {entry.capability_id!r} (anchor {entry.doc_anchor!r}) "
                f"is missing from docs/CAPABILITY_MATRIX.md"
            )
            continue

        doc_maturity, doc_gate = doc_row
        if doc_maturity != entry.maturity:
            violations.append(
                f"Maturity tier drift for {entry.capability_id!r}: "
                f"docs/CAPABILITY_MATRIX.md has {doc_maturity!r}, "
                f"CAPABILITY_CONTRACT requires {entry.maturity!r}"
            )
        if doc_gate != entry.verification_gate:
            violations.append(
                f"Verification gate drift for {entry.capability_id!r}: "
                f"docs/CAPABILITY_MATRIX.md has {doc_gate!r}, "
                f"CAPABILITY_CONTRACT requires {entry.verification_gate!r}"
            )
            if not (effective_gate_root / doc_gate).is_file():
                violations.append(
                    f"Documented verification gate path does not exist for "
                    f"{entry.capability_id!r}: {doc_gate}"
                )

    # 5. Detect undocumented / un-contracted rows in docs/CAPABILITY_MATRIX.md
    for anchor in sorted(doc_rows):
        if anchor not in seen_anchors:
            violations.append(
                f"docs/CAPABILITY_MATRIX.md row {anchor!r} has no matching entry "
                f"in CAPABILITY_CONTRACT"
            )

    return violations
