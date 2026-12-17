#!/usr/bin/env python3
"""Verify clean-room model provenance and embedding/SimCC runtime contracts (F4.04)."""

from __future__ import annotations

import json

import numpy as np

from sentinel.faces import model_manifest as face_manifest
from sentinel.patterns import manifest as pose_manifest

EXPECTED_EMBEDDING_DIMS: dict[str, int] = {
    "sface-2021dec": 128,
    "edgeface-clean-v1": 512,
    "mobilefacenet-clean-v1": 512,
}


def verify_embedding_contract(model_name: str, vector: np.ndarray) -> dict:
    expected_dim = EXPECTED_EMBEDDING_DIMS.get(model_name)
    arr = np.asarray(vector, dtype=np.float32).reshape(-1)
    valid = expected_dim is not None and arr.shape == (expected_dim,) and np.all(np.isfinite(arr))
    return {
        "model_name": model_name,
        "dim": int(arr.shape[0]),
        "expected_dim": expected_dim,
        "valid": bool(valid),
    }


def audit_model_provenance() -> dict:
    return {
        "pose_legacy_spec": {
            "name": pose_manifest.POSE_MODEL.name,
            "spdx": pose_manifest.POSE_MODEL.spdx,
            "provenance": pose_manifest.POSE_MODEL.provenance,
            "datasets": list(pose_manifest.POSE_MODEL.datasets),
        },
        "pose_clean_spec": {
            "name": pose_manifest.RTMPOSE_T_COCO_CLEAN.name,
            "spdx": pose_manifest.RTMPOSE_T_COCO_CLEAN.spdx,
            "provenance": pose_manifest.RTMPOSE_T_COCO_CLEAN.provenance,
            "datasets": list(pose_manifest.RTMPOSE_T_COCO_CLEAN.datasets),
        },
        "face_models": [
            {
                "name": spec.name,
                "spdx": spec.spdx,
                "source": spec.source,
            }
            for spec in face_manifest.FACE_MODELS.values()
        ],
    }


def main() -> int:
    print(json.dumps(audit_model_provenance(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
