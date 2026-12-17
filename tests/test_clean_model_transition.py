"""Sentinel 4.0 Task 6 tests (F4.04): Clean-room model transition, partitioned gallery & suppression shadow."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest

from sentinel.faces.matching import Gallery, Identity
from sentinel.patterns import manifest

ROOT = Path(__file__).resolve().parent.parent


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_clean_pose_manifest_and_coco_trainer_rejects_banned_datasets(tmp_path):
    assert manifest.RTMPOSE_T_COCO_CLEAN.provenance == "clean_commercial"
    assert manifest.RTMPOSE_T_COCO_CLEAN.datasets == ("COCO-2017",)
    # Still selects POSE_MODEL if clean file not yet provisioned
    assert manifest.select_pose_manifest(tmp_path).name == manifest.POSE_MODEL.name

    trainer = _load_script("train_coco_rtmpose")
    # Must reject research-only datasets like AIC / CrowdPose / MPII / Halpe
    with pytest.raises(ValueError, match="non-commercial"):
        trainer.validate_clean_datasets(["COCO-2017", "CrowdPose"])
    trainer.validate_clean_datasets(["COCO-2017"])

    out_onnx = tmp_path / "rtmpose_t_coco_clean.onnx"
    report = trainer.run_dry_export(out_onnx)
    assert out_onnx.exists()
    assert report["provenance"] == "clean_commercial"
    assert report["simcc_shapes"] == [[1, 17, 384], [1, 17, 512]]


def test_clean_embedder_verifier_audits_manifests():
    verifier = _load_script("verify_clean_embedder")
    audit = verifier.audit_model_provenance()
    assert audit["pose_clean_spec"]["provenance"] == "clean_commercial"
    assert "face_models" in audit
    # Clean-room embedding check accepts 128-d and 512-d unit vectors cleanly
    vec512 = np.ones(512, dtype=np.float32)
    res = verifier.verify_embedding_contract("edgeface-clean-v1", vec512)
    assert res["valid"] is True and res["dim"] == 512


def test_gallery_partitions_by_model_and_preserves_legacy_suppression_shadow():
    rng = np.random.default_rng(7)
    sface_v = rng.normal(size=128).astype(np.float32)
    clean_v = rng.normal(size=512).astype(np.float32)
    other_clean = rng.normal(size=512).astype(np.float32)
    supp_legacy = sface_v.copy()
    supp_clean = other_clean.copy()

    gallery = Gallery(
        identities=[
            Identity(1, [sface_v], model_name="sface-2021dec"),
            Identity(2, [clean_v], model_name="edgeface-clean-v1"),
        ],
        suppression=[supp_clean],
        version=5,
        model_name="edgeface-clean-v1",
        suppression_by_model={"edgeface-clean-v1": [supp_clean], "sface-2021dec": [supp_legacy]},
    )

    # Matching under clean 512-d model NEVER collides with 128-d SFace vectors
    m_clean = gallery.match(clean_v, model_name="edgeface-clean-v1")
    assert m_clean.kind == "candidate" and m_clean.identity_id == 2

    m_sface = gallery.match(sface_v, model_name="sface-2021dec")
    assert m_sface.kind == "candidate" and m_sface.identity_id == 1

    # Shadow retention blocks enrolled suppression even across dual-model transition
    assert gallery.is_suppressed(supp_clean, model_name="edgeface-clean-v1") is True
    assert gallery.is_suppressed(supp_legacy, model_name="sface-2021dec") is True
    # Query with new vector + legacy shadow vector catches withdrawn legacy users!
    assert (
        gallery.is_suppressed(clean_v, model_name="edgeface-clean-v1", legacy_emb=supp_legacy)
        is True
    )
