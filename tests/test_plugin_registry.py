"""Unit tests for Plugin Architecture and Custom Model Registry."""

import numpy as np
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import PluginRegistry


def test_builtin_plugins_and_execution():
    registry = PluginRegistry()
    loaded = registry.list_loaded_plugins()
    assert len(loaded) >= 1
    assert any(p["plugin_id"] == "sentinel-ppe-compliance" for p in loaded)

    # Execute PPE detector
    dummy_frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    detections = registry.execute_detector(
        plugin_id="sentinel-ppe-compliance",
        frame=dummy_frame,
        confidence_threshold=0.5,
    )
    assert len(detections) == 2
    assert any(d["class_name"] == "hard_hat" for d in detections)
    assert any(d["class_name"] == "safety_vest" for d in detections)


def test_custom_plugin_registration_and_execution():
    registry = PluginRegistry()

    custom_manifest = PluginManifest(
        plugin_id="custom-thermal-gas-v1",
        name="Thermal Hydrocarbon Gas Leak Detector",
        version="2.1.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["gas_plume", "fugitive_emission"],
        runtime_config={"sensitivity": "high"},
    )
    registry.register_manifest(custom_manifest)

    dummy_frame = np.zeros((512, 512, 3), dtype=np.uint8)
    detections = registry.execute_detector(
        plugin_id="custom-thermal-gas-v1",
        frame=dummy_frame,
    )
    assert len(detections) >= 1
    assert detections[0]["class_name"] == "gas_plume"
    assert detections[0]["confidence"] > 0.8
