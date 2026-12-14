"""Golden-parity tests for the ORT face engine (design v3 §B and §I).

Environment:
  SENTINEL_FACE_MODELS_DIR   directory holding the FACE_MODELS files (verified).
  SENTINEL_FACE_TEST_IMAGES  directory of synthetic face images (*.jpg/*.png).
  SENTINEL_REAL_MODEL_STRICT=1  fail instead of skip when anything is missing
                                (release gate behavior).

Requires onnxruntime-gpu with a working CUDA execution provider.  The cv2
FaceDetectorYN / FaceRecognizerSF objects here are reference implementations
used only for comparison.
"""

from __future__ import annotations

import os
from pathlib import Path

import cv2
import numpy as np
import pytest

from sentinel.faces import engine as fe
from sentinel.faces.model_manifest import FACE_MODELS, resolve_face_models

pytestmark = pytest.mark.real_model

STRICT = os.environ.get("SENTINEL_REAL_MODEL_STRICT") == "1"
SCORE_THRESHOLD = 0.6


def _unavailable(message: str) -> None:
    if STRICT:
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def ort():
    try:
        import onnxruntime  # noqa: PLC0415
    except ImportError:
        _unavailable("onnxruntime-gpu is not installed")
    return onnxruntime


@pytest.fixture(scope="module")
def model_paths(ort):
    root = os.environ.get("SENTINEL_FACE_MODELS_DIR")
    if not root:
        _unavailable("SENTINEL_FACE_MODELS_DIR is not set")
    return resolve_face_models(root, list(FACE_MODELS))


@pytest.fixture(scope="module")
def images():
    root = os.environ.get("SENTINEL_FACE_TEST_IMAGES")
    if not root:
        _unavailable("SENTINEL_FACE_TEST_IMAGES is not set (point it at synthetic faces)")
    files = sorted(
        p for p in Path(root).iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"}
    )
    if not files:
        _unavailable(f"No images in {root}")
    loaded = []
    for p in files:
        img = fe.safe_decode_image(p.read_bytes())
        loaded.append((p.name, img))
    return loaded


def _detector(model_paths, name, size, ort):
    try:
        return fe.FaceDetector(
            model_paths[name], input_size=size, score_threshold=SCORE_THRESHOLD
        )
    except fe.GPUUnavailableError as exc:
        _unavailable(f"CUDA execution provider unavailable: {exc}")


def _match(ref: np.ndarray, ours: np.ndarray, tol_px: float):
    """Pair rows by nearest box (x, y, w, h); returns list of (ref_row, our_row)."""
    pairs = []
    used: set[int] = set()
    for r in ref:
        if ours.shape[0] == 0:
            break
        d = np.abs(ours[:, :4] - r[:4]).max(axis=1)
        d[list(used)] = np.inf
        j = int(np.argmin(d))
        if d[j] <= max(tol_px * 4, 8):
            used.add(j)
            pairs.append((r, ours[j]))
    return pairs


def test_cuda_provider_and_input_shape(model_paths, ort):
    det = _detector(model_paths, "yunet-2026may", fe.DEFAULT_INPUT_SIZE, ort)
    assert det._session.get_providers()[0] == fe.CUDA_PROVIDER
    assert det.dynamic_input, f"2026may input is not dynamic: {det.input_shape}"
    assert det.accepts(fe.DEFAULT_INPUT_SIZE, fe.DEFAULT_INPUT_SIZE)
    emb = fe.FaceEmbedder(model_paths["sface-2021dec"])
    assert emb._session.get_providers()[0] == fe.CUDA_PROVIDER


@pytest.mark.parametrize(
    "model_name,size",
    [("yunet-2026may", 160), ("yunet-2026may", 640), ("yunet-2023mar", 640)],
)
def test_decode_parity_vs_cv2_face_detector_yn(model_paths, images, ort, model_name, size):
    det = _detector(model_paths, model_name, size, ort)
    ref_det = cv2.FaceDetectorYN.create(
        str(model_paths[model_name]), "", (size, size), SCORE_THRESHOLD, 0.3, 5000
    )
    total = 0
    worst_box = worst_lm = worst_score = 0.0
    for name, img in images:
        canvas, _ = fe.letterbox(img, size)
        ours = det.detect_raw(canvas)
        _, ref = ref_det.detect(canvas)
        ref = np.zeros((0, 15), np.float32) if ref is None else ref
        # Faces near the threshold may legitimately flip between backends;
        # require identical sets for anything comfortably above it.
        strong_ref = ref[ref[:, 14] >= SCORE_THRESHOLD + 0.02]
        strong_ours = ours[ours[:, 14] >= SCORE_THRESHOLD + 0.02]
        assert len(strong_ref) == len(strong_ours), (name, ref[:, 14], ours[:, 14])
        for r, o in _match(strong_ref, ours, 1.0):
            worst_box = max(worst_box, float(np.abs(r[:4] - o[:4]).max()))
            worst_lm = max(worst_lm, float(np.abs(r[4:14] - o[4:14]).max()))
            worst_score = max(worst_score, float(abs(r[14] - o[14])))
            total += 1
    print(
        f"PARITY decode {model_name}@{size}: faces={total} max|box|={worst_box:.4f}px "
        f"max|lm|={worst_lm:.4f}px max|score|={worst_score:.2e}"
    )
    assert total > 0, "no faces detected in the test images"
    assert worst_box <= 1.0 and worst_lm <= 1.0 and worst_score <= 1e-3


def test_ort_2026may_matches_2023mar(model_paths, images, ort):
    new = _detector(model_paths, "yunet-2026may", 640, ort)
    old = _detector(model_paths, "yunet-2023mar", 640, ort)
    total = 0
    worst = 0.0
    for name, img in images:
        canvas, _ = fe.letterbox(img, 640)
        a = new.detect_raw(canvas)
        b = old.detect_raw(canvas)
        assert len(a) == len(b), name
        for r, o in _match(b, a, 2.0):
            worst = max(worst, float(np.abs(r[:14] - o[:14]).max()))
            total += 1
    print(f"PARITY ort 2026may vs 2023mar @640: faces={total} max|box/lm|={worst:.4f}px")
    assert total > 0
    assert worst <= 2.0


def test_alignment_and_embedding_parity_vs_cv2(model_paths, images, ort):
    det = _detector(model_paths, "yunet-2026may", fe.DEFAULT_INPUT_SIZE, ort)
    emb = fe.FaceEmbedder(model_paths["sface-2021dec"])
    rec = cv2.FaceRecognizerSF.create(str(model_paths["sface-2021dec"]), "")
    cosines = []
    align_diffs = []
    for name, img in images:
        for face in det.detect(img):
            row = np.zeros((1, 15), np.float32)
            row[0, :4] = face.box
            row[0, 4:14] = face.landmarks.reshape(-1)
            row[0, 14] = face.score
            ref_aligned = rec.alignCrop(img, row)
            ref_feat = rec.feature(ref_aligned).reshape(-1)
            ours_aligned = fe.align_face(img, face.landmarks)
            align_diffs.append(
                float(np.abs(ref_aligned.astype(np.int16) - ours_aligned.astype(np.int16)).mean())
            )
            cosines.append(fe.cosine(emb.embed(ours_aligned), ref_feat))
    print(
        f"PARITY sface: faces={len(cosines)} min cos={min(cosines, default=float('nan')):.5f} "
        f"mean|aligned diff|={np.mean(align_diffs) if align_diffs else float('nan'):.3f}"
    )
    assert cosines, "no faces detected in the test images"
    assert min(cosines) >= 0.995


def test_engine_end_to_end_summary(model_paths, images, ort):
    engine = fe.FaceEngine.from_models_dir(os.environ["SENTINEL_FACE_MODELS_DIR"])
    for name, img in images:
        results = engine.detect_and_embed(img, purpose="live")
        for r in results:
            q = r.quality
            print(
                f"PARITY e2e {name}: score={q.score:.3f} iod={q.iod_px:.1f} "
                f"sharp={q.sharpness:.0f} yaw={q.yaw_deg:.1f} roll={q.roll_deg:.1f} "
                f"pitch={q.pitch_proxy:.3f} live={q.passed_live} "
                f"enroll={q.passed_enrollment} reasons={q.reasons}"
            )
            if r.embedding is not None:
                assert r.embedding.shape == (fe.EMBEDDING_DIM,)
                assert abs(float(np.linalg.norm(r.embedding)) - 1.0) < 1e-4
