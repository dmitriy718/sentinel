"""Offline model integrity and provenance contracts."""

import hashlib
import io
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

    engine_path = manager.export_to_engine("test-model", "fp16", workspace_mb=2048)

    assert engine_path.name == "test-model_fp16.engine"
    assert export_options["quantize"] == 16
    assert export_options["workspace"] == 2.0
    assert "half" not in export_options
    assert "int8" not in export_options
    assert manager.verify_provenance(engine_path)["parent_sha256"]


def test_pinned_download_verifies_size_and_sha256(tmp_path, monkeypatch):
    from sentinel.inference import engine as engine_module

    payload = b"pinned-sentinel-model" * 128
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(
        engine_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(payload),
    )
    manager = ModelManager(str(tmp_path))

    artifact = manager.download_model(
        "pinned-model",
        source="https://github.com/example/assets/releases/download/v1/model.pt",
        download_url=(
            "https://github.com/example/assets/releases/download/v1/model.pt"
        ),
        expected_sha256=digest,
        expected_size=len(payload),
    )

    assert artifact.read_bytes() == payload
    assert manager.resolve_runtime_model("pinned-model", "fp32") == artifact
    assert manager.verify_provenance(artifact)["acquisition"] == "pinned-https-asset"


def test_pinned_download_rejects_substituted_bytes(tmp_path, monkeypatch):
    from sentinel.inference import engine as engine_module

    payload = b"substituted-model" * 128
    monkeypatch.setattr(
        engine_module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: io.BytesIO(payload),
    )
    manager = ModelManager(str(tmp_path))

    with pytest.raises(RuntimeError, match="checksum verification failed"):
        manager.download_model(
            "pinned-model",
            download_url=(
                "https://github.com/example/assets/releases/download/v1/model.pt"
            ),
            expected_sha256="0" * 64,
            expected_size=len(payload),
        )

    assert not manager.get_pt_path("pinned-model").exists()
    assert not list(tmp_path.glob("*.part"))
