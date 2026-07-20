"""Offline model integrity and provenance contracts."""

import sys
import types
from pathlib import Path

import pytest

from sentinel.inference.engine import ModelManager, ModelNotProvisionedError


def _provision_test_model(tmp_path: Path) -> tuple[ModelManager, Path]:
    manager = ModelManager(str(tmp_path))
    artifact = manager.get_pt_path("test-model")
    artifact.write_bytes(b"sentinel-test-model")
    manager.write_checksum(artifact)
    manager.write_provenance(
        artifact,
        source="https://models.example.invalid/test-model.pt",
        acquisition="test-fixture",
    )
    return manager, artifact


def test_resolve_requires_checksum_and_provenance(tmp_path):
    manager = ModelManager(str(tmp_path))
    artifact = manager.get_pt_path("test-model")
    artifact.write_bytes(b"sentinel-test-model")
    manager.write_checksum(artifact)

    with pytest.raises(ModelNotProvisionedError, match="provenance"):
        manager.resolve_runtime_model("test-model", "fp32")


def test_resolve_verified_offline_model(tmp_path):
    manager, artifact = _provision_test_model(tmp_path)

    assert manager.resolve_runtime_model("test-model", "fp32") == artifact
    record = manager.verify_provenance(artifact)
    assert record["artifact"] == "test-model.pt"
    assert record["license"] == "AGPL-3.0-or-later"


def test_provenance_detects_artifact_tampering(tmp_path):
    manager, artifact = _provision_test_model(tmp_path)
    artifact.write_bytes(b"tampered")
    manager.write_checksum(artifact)

    with pytest.raises(RuntimeError, match="provenance hash mismatch"):
        manager.resolve_runtime_model("test-model", "fp32")


def test_trusted_existing_artifact_records_operator_source(tmp_path):
    manager = ModelManager(str(tmp_path))
    artifact = manager.get_pt_path("test-model")
    artifact.write_bytes(b"operator-model")

    resolved = manager.download_model(
        "test-model",
        trust_existing=True,
        source="https://registry.example.invalid/test-model.pt",
    )

    assert resolved == artifact
    record = manager.verify_provenance(artifact)
    assert record["acquisition"] == "operator-attested-existing"


def test_tensorrt_export_uses_unified_precision_option(tmp_path, monkeypatch):
    manager, artifact = _provision_test_model(tmp_path)
    export_options = {}

    class FakeYOLO:
        def __init__(self, model_path):
            assert Path(model_path) == artifact

        def export(self, **kwargs):
            export_options.update(kwargs)
            artifact.with_suffix(".engine").write_bytes(b"test-engine")

    ultralytics = types.ModuleType("ultralytics")
    ultralytics.YOLO = FakeYOLO
    monkeypatch.setitem(sys.modules, "ultralytics", ultralytics)

    engine_path = manager.export_to_engine("test-model", "fp16")

    assert engine_path.name == "test-model_fp16.engine"
    assert export_options["quantize"] == 16
    assert "half" not in export_options
    assert "int8" not in export_options
    assert manager.verify_provenance(engine_path)["parent_sha256"]
