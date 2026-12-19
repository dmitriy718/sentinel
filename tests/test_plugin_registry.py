"""Unit tests for Plugin Architecture and Declarative Model Registry."""

from __future__ import annotations

import numpy as np
import pytest

from sentinel.gpu_runtime.vram_ledger import SLOT_PLUGIN_SANDBOX, VRAMLedger
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import (
    PluginCapabilityError,
    PluginNotExecutableError,
    PluginRegistry,
)


def test_builtin_plugins_and_execution() -> None:
    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    loaded = registry.list_loaded_plugins()
    assert len(loaded) >= 1

    ppe = next(p for p in loaded if p["plugin_id"] == "sentinel-ppe-compliance")
    assert ppe["execution_mode"] == "builtin"
    assert ppe["is_active"] is True
    assert ppe["reserved_vram_mb"] == 128
    assert set(ppe["capabilities"]) == {"vision_detect", "read_frame_readonly"}

    # Execute built-in PPE detector
    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    detections = registry.execute_detector(
        plugin_id="sentinel-ppe-compliance",
        frame=dummy_frame,
        confidence_threshold=0.5,
    )
    assert len(detections) == 2
    assert any(d["class_name"] == "hard_hat" for d in detections)
    assert any(d["class_name"] == "safety_vest" for d in detections)


def test_custom_plugin_registration_is_honest_metadata_only() -> None:
    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    base_vram = ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    custom_manifest = PluginManifest(
        plugin_id="custom-thermal-gas-v1",
        name="Thermal Hydrocarbon Gas Leak Detector",
        version="2.1.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["gas_plume", "fugitive_emission"],
        runtime_config={"sensitivity": "high"},
    )
    inst = registry.register_manifest(custom_manifest)
    assert inst is None

    # Metadata-only registrations reserve 0 MB in VRAMLedger and stay inactive.
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram
    state = registry.get_plugin_state("custom-thermal-gas-v1")
    assert state is not None
    assert state.execution_mode == "metadata_only"
    assert state.is_active is False
    assert state.reserved_vram_mb == 0

    # Executing a metadata-only plugin must fail honestly instead of faking detections.
    dummy_frame = np.zeros((512, 512, 3), dtype=np.uint8)
    with pytest.raises(PluginNotExecutableError, match="plugin_not_executable_metadata_only"):
        registry.execute_detector(
            plugin_id="custom-thermal-gas-v1",
            frame=dummy_frame,
        )

    assert registry.unregister_plugin("custom-thermal-gas-v1") is True
    assert registry.get_plugin_state("custom-thermal-gas-v1") is None


def test_forbidden_capabilities_rejected_before_registration() -> None:
    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    base_vram = ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    for forbidden in ("faces", "network", "filesystem_write", "shell"):
        manifest = PluginManifest(
            plugin_id=f"bad-cap-{forbidden}",
            name="Forbidden Cap Plugin",
            version="1.0.0",
            plugin_type=PluginType.VISION_DETECTOR,
            runtime_config={"capabilities": ["vision_detect", forbidden]},
        )
        with pytest.raises(PluginCapabilityError):
            registry.register_manifest(manifest)

    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram
