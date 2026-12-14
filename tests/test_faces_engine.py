"""Unit tests for sentinel.faces (no onnxruntime or GPU required)."""

from __future__ import annotations

import json
import math
import struct
import zlib
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from sentinel.faces import engine as fe
from sentinel.faces.model_manifest import (
    FACE_MODELS,
    OPENCV_ZOO_COMMIT,
    REQUIRED_FACE_MODELS,
    FaceModelError,
    FaceModelSpec,
    resolve_face_models,
    sha256_file,
    verify_artifact,
)

# ---------------------------------------------------------------- manifest


def test_manifest_consistency():
    assert set(REQUIRED_FACE_MODELS) <= set(FACE_MODELS)
    assert {"yunet-2026may", "yunet-2023mar", "sface-2021dec"} == set(FACE_MODELS)
    filenames = set()
    for key, spec in FACE_MODELS.items():
        assert spec.name == key
        assert len(spec.sha256) == 64 and int(spec.sha256, 16) >= 0
        assert spec.sha256 == spec.sha256.lower()
        assert spec.size_bytes > 100_000
        assert spec.url.startswith(
            f"https://github.com/opencv/opencv_zoo/raw/{OPENCV_ZOO_COMMIT}/models/"
        )
        assert spec.url.endswith("/" + spec.filename)
        assert spec.spdx in {"MIT", "Apache-2.0"}
        assert spec.filename not in filenames
        filenames.add(spec.filename)
    assert FACE_MODELS["sface-2021dec"].spdx == "Apache-2.0"
    assert FACE_MODELS["yunet-2026may"].spdx == "MIT"


def _spec_for(path: Path) -> FaceModelSpec:
    return FaceModelSpec(
        name="t", filename=path.name, url="https://github.com/x/y/raw/abc/t.onnx",
        sha256=sha256_file(path), size_bytes=path.stat().st_size, spdx="MIT",
        source="test", purpose="test",
    )


def test_verify_artifact_accepts_matching_file(tmp_path):
    p = tmp_path / "m.onnx"
    p.write_bytes(b"x" * 3_000_000)
    verify_artifact(_spec_for(p), p)


def test_verify_artifact_refuses_tamper_even_with_matching_sidecars(tmp_path):
    p = tmp_path / "m.onnx"
    p.write_bytes(b"a" * 4096)
    spec = _spec_for(p)
    p.write_bytes(b"b" * 4096)  # same size, different content
    tampered = sha256_file(p)
    (tmp_path / "m.onnx.sha256").write_text(f"{tampered}  m.onnx\n")
    (tmp_path / "m.onnx.provenance.json").write_text(
        json.dumps({"artifact": "m.onnx", "sha256": tampered})
    )
    with pytest.raises(FaceModelError, match="SHA-256"):
        verify_artifact(spec, p)


def test_verify_artifact_size_and_missing(tmp_path):
    p = tmp_path / "m.onnx"
    p.write_bytes(b"a" * 10)
    spec = _spec_for(p)
    p.write_bytes(b"a" * 11)
    with pytest.raises(FaceModelError, match="size"):
        verify_artifact(spec, p)
    with pytest.raises(FaceModelError, match="missing"):
        verify_artifact(spec, tmp_path / "nope.onnx")


def test_resolve_face_models(tmp_path):
    a = tmp_path / "a.onnx"
    a.write_bytes(b"1" * 2000)
    manifest = {"a": _spec_for(a)}
    assert resolve_face_models(tmp_path, ["a"], manifest=manifest) == {"a": a}
    with pytest.raises(FaceModelError):
        resolve_face_models(tmp_path, ["missing"], manifest=manifest)
    with pytest.raises(FaceModelError):
        resolve_face_models(tmp_path)  # real manifest files absent


# ---------------------------------------------------------------- decode


def _empty_outputs(pad_w: int, pad_h: int) -> dict[str, np.ndarray]:
    out = {}
    for s in fe.YUNET_STRIDES:
        n = (pad_w // s) * (pad_h // s)
        out[f"cls_{s}"] = np.zeros((1, n, 1), np.float32)
        out[f"obj_{s}"] = np.zeros((1, n, 1), np.float32)
        out[f"bbox_{s}"] = np.zeros((1, n, 4), np.float32)
        out[f"kps_{s}"] = np.zeros((1, n, 10), np.float32)
    return out


def test_padded_size():
    assert fe.padded_size(160, 160) == (160, 160)
    assert fe.padded_size(161, 100) == (192, 128)
    assert fe.padded_size(1, 1) == (32, 32)


def test_decode_single_anchor_math():
    out = _empty_outputs(160, 160)
    cols = 160 // 16
    row, col = 3, 4
    idx = row * cols + col
    out["cls_16"][0, idx, 0] = 0.81
    out["obj_16"][0, idx, 0] = 1.5  # clipped to 1
    out["bbox_16"][0, idx] = [0.25, 0.5, math.log(2.0), math.log(3.0)]
    kps = np.arange(10, dtype=np.float32) * 0.1
    out["kps_16"][0, idx] = kps
    rows = fe.decode_yunet(out, 160, 160, score_threshold=0.5)
    assert rows.shape == (1, 15)
    r = rows[0]
    cx, cy, w, h = (4 + 0.25) * 16, (3 + 0.5) * 16, 2.0 * 16, 3.0 * 16
    np.testing.assert_allclose(r[:4], [cx - w / 2, cy - h / 2, w, h], atol=1e-4)
    exp = []
    for n in range(5):
        exp += [(kps[2 * n] + col) * 16, (kps[2 * n + 1] + row) * 16]
    np.testing.assert_allclose(r[4:14], exp, atol=1e-4)
    assert r[14] == pytest.approx(math.sqrt(0.81 * 1.0), abs=1e-6)


def test_decode_threshold_negative_clip_and_nms_and_topk():
    out = _empty_outputs(160, 160)
    cols8 = 20
    # two overlapping strong boxes on stride 8 (adjacent cells), one far box
    for (r, c, sc) in [(10, 10, 0.95), (10, 11, 0.90), (2, 2, 0.85)]:
        i = r * cols8 + c
        out["cls_8"][0, i, 0] = sc * sc
        out["obj_8"][0, i, 0] = 1.0
        out["bbox_8"][0, i] = [0.5, 0.5, math.log(4.0), math.log(4.0)]
    # negative cls must clip to 0 -> no detection
    out["cls_32"][0, 0, 0] = -5.0
    out["obj_32"][0, 0, 0] = 1.0
    rows = fe.decode_yunet(out, 160, 160, score_threshold=0.5, nms_threshold=0.3)
    np.testing.assert_allclose(rows[:, 14], [0.95, 0.85], atol=1e-6)
    rows_k = fe.decode_yunet(out, 160, 160, score_threshold=0.5, top_k=1)
    assert rows_k.shape[0] == 1 and rows_k[0, 14] == pytest.approx(0.95)
    rows_hi = fe.decode_yunet(out, 160, 160, score_threshold=0.9)
    assert rows_hi.shape[0] == 1  # 0.90 survives threshold but is NMS-suppressed


def test_decode_validates_names_and_shapes():
    out = _empty_outputs(160, 160)
    del out["kps_32"]
    with pytest.raises(ValueError, match="missing"):
        fe.decode_yunet(out, 160, 160)
    with pytest.raises(ValueError, match="mismatch"):
        fe.decode_yunet(_empty_outputs(160, 160), 192, 160)
    assert fe.decode_yunet(_empty_outputs(160, 160), 160, 160).shape == (0, 15)


def test_letterbox_and_blob():
    img = np.full((50, 100, 3), 200, np.uint8)
    canvas, scale = fe.letterbox(img, 160)
    assert canvas.shape == (160, 160, 3) and scale == pytest.approx(1.6)
    assert canvas[0:80, 0:160].min() == 200 and canvas[80:].max() == 0
    blob, pw, ph = fe.make_blob(np.zeros((100, 70, 3), np.uint8))
    assert blob.shape == (1, 3, 128, 96) and (pw, ph) == (96, 128)
    assert blob.dtype == np.float32
    bgr = np.zeros((32, 32, 3), np.uint8)
    bgr[..., 0] = 10
    bgr[..., 2] = 250
    b, _, _ = fe.make_blob(bgr)
    assert b[0, 0].max() == 10 and b[0, 2].max() == 250  # BGR order, 0-255


# ------------------------------------------------- fake sessions / detector


class FakeSession:
    def __init__(self, inputs, outputs, providers=("CUDAExecutionProvider",), fn=None):
        self._inputs = [SimpleNamespace(name=n, shape=s) for n, s in inputs]
        self._outputs = [SimpleNamespace(name=n, shape=None) for n in outputs]
        self._providers = list(providers)
        self.fn = fn
        self.calls = []

    def get_inputs(self):
        return self._inputs

    def get_outputs(self):
        return self._outputs

    def get_providers(self):
        return self._providers

    def run(self, names, feed):
        self.calls.append((names, feed))
        return self.fn(names, feed)


def _yunet_session(shape=(1, 3, "height", "width"), providers=("CUDAExecutionProvider",)):
    def fn(names, feed):
        blob = feed["input"]
        _, _, ph, pw = blob.shape
        out = _empty_outputs(pw, ph)
        # one face at stride-16 cell (row 4, col 5), box 48x48
        cols = pw // 16
        i = 4 * cols + 5
        out["cls_16"][0, i, 0] = 0.9
        out["obj_16"][0, i, 0] = 0.9
        out["bbox_16"][0, i] = [0.5, 0.5, math.log(3.0), math.log(3.0)]
        out["kps_16"][0, i] = [-0.4, -0.3, 1.4, -0.3, 0.5, 0.2, -0.2, 0.8, 1.2, 0.8]
        return [out[n] for n in names]

    return FakeSession([("input", list(shape))], list(fe.YUNET_OUTPUT_NAMES), providers, fn)


def test_detector_maps_back_to_source_pixels():
    sess = _yunet_session()
    det = fe.FaceDetector("x.onnx", session_factory=lambda p: sess)
    assert det.dynamic_input
    img = np.zeros((320, 200, 3), np.uint8)  # scale = 0.5
    faces = det.detect(img)
    names, feed = sess.calls[0]
    assert list(names) == list(fe.YUNET_OUTPUT_NAMES)
    assert feed["input"].shape == (1, 3, 160, 160)  # engine feeds fixed 160
    assert len(faces) == 1
    f = faces[0]
    cx, cy, w = (5.5 * 16) / 0.5, (4.5 * 16) / 0.5, 48 / 0.5
    np.testing.assert_allclose(f.box, [cx - w / 2, cy - w / 2, w, w], atol=1e-3)
    np.testing.assert_allclose(f.landmarks[0], [(5 - 0.4) * 32, (4 - 0.3) * 32], atol=1e-3)
    assert f.score == pytest.approx(0.9, abs=1e-6)


def test_detector_input_shape_checks():
    sess = _yunet_session(shape=(1, 3, 640, 640))
    with pytest.raises(ValueError, match="cannot accept"):
        fe.FaceDetector("x.onnx", session_factory=lambda p: sess)
    det = fe.FaceDetector("x.onnx", input_size=640, session_factory=lambda p: sess)
    assert not det.dynamic_input
    bad = FakeSession([("input", [1, 3, "h", "w"])], ["cls_8"])
    with pytest.raises(ValueError, match="missing outputs"):
        fe.FaceDetector("x.onnx", session_factory=lambda p: bad)
    with pytest.raises(ValueError):
        fe.FaceDetector("x.onnx", input_size=150, session_factory=lambda p: sess)


def test_cpu_session_is_refused():
    sess = _yunet_session(providers=("CPUExecutionProvider",))
    with pytest.raises(fe.GPUUnavailableError):
        fe.FaceDetector("x.onnx", session_factory=lambda p: sess)
    emb = FakeSession([("data", [1, 3, 112, 112])], ["fc1"], ("CPUExecutionProvider", "CUDAExecutionProvider"))
    with pytest.raises(fe.GPUUnavailableError):
        fe.FaceEmbedder("s.onnx", session_factory=lambda p: emb)
    empty = FakeSession([("data", [1, 3, 112, 112])], ["fc1"], ())
    with pytest.raises(fe.GPUUnavailableError):
        fe.ensure_gpu_session(empty)


def test_create_cuda_session_without_cuda_provider(monkeypatch):
    fake_ort = SimpleNamespace(get_available_providers=lambda: ["CPUExecutionProvider"])
    monkeypatch.setitem(__import__("sys").modules, "onnxruntime", fake_ort)
    with pytest.raises(fe.GPUUnavailableError, match="not available"):
        fe.create_cuda_session("x.onnx")


def test_create_cuda_session_options(monkeypatch):
    captured = {}

    class Opts:
        def __init__(self):
            self.entries = {}

        def add_session_config_entry(self, k, v):
            self.entries[k] = v

    def make_session(path, options, providers):
        captured.update(path=path, options=options, providers=providers)
        return FakeSession([], [], ("CUDAExecutionProvider", "CPUExecutionProvider"))

    fake_ort = SimpleNamespace(
        get_available_providers=lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"],
        SessionOptions=Opts,
        InferenceSession=make_session,
    )
    monkeypatch.setitem(__import__("sys").modules, "onnxruntime", fake_ort)
    fe.create_cuda_session("m.onnx")
    o = captured["options"]
    assert o.intra_op_num_threads == 1 and o.inter_op_num_threads == 1
    assert o.entries["session.intra_op.allow_spinning"] == "0"
    assert o.entries["session.disable_cpu_ep_fallback"] == "1"
    assert captured["providers"] == [
        ("CUDAExecutionProvider", {"device_id": 0, "cudnn_conv_algo_search": "HEURISTIC"})
    ]

    def boom(*a, **k):
        raise RuntimeError("no kernel image")

    fake_ort.InferenceSession = boom
    with pytest.raises(fe.GPUUnavailableError, match="no kernel image"):
        fe.create_cuda_session("m.onnx")


# ---------------------------------------------------------------- embedder


def test_embedder_rgb_order_and_normalization():
    seen = {}

    def fn(names, feed):
        seen["blob"] = feed["data"]
        return [np.full((1, 128), 3.0, np.float32)]

    sess = FakeSession([("data", [1, 3, 112, 112])], ["fc1"], fn=fn)
    emb = fe.FaceEmbedder("s.onnx", session_factory=lambda p: sess)
    img = np.zeros((112, 112, 3), np.uint8)
    img[..., 0] = 7  # blue
    img[..., 2] = 200  # red
    v = emb.embed(img)
    assert v.dtype == np.float32 and v.shape == (128,)
    assert np.linalg.norm(v) == pytest.approx(1.0, abs=1e-6)
    blob = seen["blob"]
    assert blob.shape == (1, 3, 112, 112) and blob.dtype == np.float32
    assert blob[0, 0].max() == 200 and blob[0, 2].max() == 7  # RGB, 0-255
    with pytest.raises(ValueError):
        emb.embed(np.zeros((100, 100, 3), np.uint8))


def test_embedder_rejects_bad_shapes():
    sess = FakeSession([("data", [1, 3, 96, 96])], ["fc1"])
    with pytest.raises(ValueError):
        fe.FaceEmbedder("s.onnx", session_factory=lambda p: sess)


def test_cosine_and_l2():
    a = np.array([1.0, 0.0])
    assert fe.cosine(a, np.array([2.0, 0.0])) == pytest.approx(1.0)
    assert fe.cosine(a, np.array([0.0, 3.0])) == pytest.approx(0.0)
    assert fe.cosine(a, np.zeros(2)) == 0.0
    with pytest.raises(ValueError):
        fe.cosine(a, np.ones(3))
    with pytest.raises(ValueError):
        fe.l2_normalize(np.zeros(4))


# ---------------------------------------------------------------- alignment


def _similarity(points, scale, theta_deg, tx, ty):
    t = math.radians(theta_deg)
    r = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    return (scale * (r @ np.asarray(points).T)).T + [tx, ty]


def test_umeyama_recovers_template():
    src = _similarity(fe.ARCFACE_112_TEMPLATE, 2.7, 17.0, 300.0, 120.0)
    m = fe.umeyama_similarity(src, fe.ARCFACE_112_TEMPLATE)
    mapped = (m[:, :2] @ src.T).T + m[:, 2]
    np.testing.assert_allclose(mapped, fe.ARCFACE_112_TEMPLATE, atol=1e-3)


def test_umeyama_degenerate():
    with pytest.raises(ValueError):
        fe.umeyama_similarity(np.zeros((5, 2)), fe.ARCFACE_112_TEMPLATE)
    with pytest.raises(ValueError):
        fe.umeyama_similarity(np.full((5, 2), np.nan), fe.ARCFACE_112_TEMPLATE)


def test_align_face_warps_landmarks_to_template():
    img = np.zeros((600, 600, 3), np.uint8)
    lms = _similarity(fe.ARCFACE_112_TEMPLATE, 3.0, -10.0, 150.0, 200.0)
    for i, (x, y) in enumerate(lms):
        cv2.circle(img, (int(round(x)), int(round(y))), 6, (40 * (i + 1), 255, 255), -1)
    aligned = fe.align_face(img, lms.astype(np.float32))
    assert aligned.shape == (112, 112, 3)
    for i, (x, y) in enumerate(fe.ARCFACE_112_TEMPLATE):
        px = aligned[int(round(y)), int(round(x))]
        assert px[0] == pytest.approx(40 * (i + 1), abs=25)


# ---------------------------------------------------------------- quality


def _face(lms, score=0.95):
    lms = np.asarray(lms, np.float32)
    return fe.Face(box=(0.0, 0.0, 1.0, 1.0), landmarks=lms, score=score)


def _sharp_crop():
    rng = np.random.default_rng(0)
    return rng.integers(0, 255, (112, 112, 3), dtype=np.uint8)


def test_pose_frontal_template():
    iod, yaw, roll, pitch = fe.pose_from_landmarks(fe.ARCFACE_112_TEMPLATE)
    assert iod == pytest.approx(35.24, abs=0.01)
    assert abs(yaw) < 1.0 and abs(roll) < 1.0
    assert pitch == pytest.approx(0.494, abs=0.01)


def test_pose_roll_and_yaw_signs():
    rolled = _similarity(fe.ARCFACE_112_TEMPLATE, 1.0, 20.0, 0, 0)
    _, yaw, roll, pitch = fe.pose_from_landmarks(rolled)
    assert roll == pytest.approx(20.0, abs=0.5) and abs(yaw) < 1.0
    turned = fe.ARCFACE_112_TEMPLATE.copy()
    turned[2, 0] += 0.5 * math.tan(math.radians(30)) * 35.24  # nose moves right
    _, yaw, _, _ = fe.pose_from_landmarks(turned)
    assert yaw == pytest.approx(30.0, abs=1.0)
    down = fe.ARCFACE_112_TEMPLATE.copy()
    down[2, 1] += 12
    assert fe.pose_from_landmarks(down)[3] > 0.75


def test_quality_gates():
    big = fe.ARCFACE_112_TEMPLATE * 2.5  # IOD ~88 px
    q = fe.assess_quality(_face(big, 0.95), _sharp_crop())
    assert q.passed_live and q.passed_enrollment and q.reasons == []
    q = fe.assess_quality(_face(fe.ARCFACE_112_TEMPLATE, 0.95), _sharp_crop())
    assert q.passed_live and not q.passed_enrollment  # IOD 35 < 60
    assert "enrollment:iod<60" in q.reasons
    q = fe.assess_quality(_face(big, 0.85), _sharp_crop())
    assert q.passed_live and "enrollment:score<0.90" in q.reasons
    q = fe.assess_quality(_face(big, 0.95), np.full((112, 112, 3), 128, np.uint8))
    assert not q.passed_live and "live:sharpness<30" in q.reasons
    small = fe.ARCFACE_112_TEMPLATE * 0.5  # IOD ~17.6
    q = fe.assess_quality(_face(small), _sharp_crop())
    assert "live:iod<24" in q.reasons
    q = fe.assess_quality(_face(small), _sharp_crop(), pixel_scale=2.0)
    assert "live:iod<24" not in q.reasons
    rolled = _similarity(big, 1.0, 30.0, 100, 100)
    q = fe.assess_quality(_face(rolled), _sharp_crop())
    assert "live:roll>25" in q.reasons
    turned = big.copy()
    turned[2, 0] += 0.5 * math.tan(math.radians(20)) * np.hypot(*(big[1] - big[0]))
    q = fe.assess_quality(_face(turned), _sharp_crop())
    assert q.passed_live and "enrollment:yaw>15" in q.reasons
    degenerate = np.zeros((5, 2))
    q = fe.assess_quality(_face(degenerate), _sharp_crop())
    assert not q.passed_live


def test_engine_detect_and_embed_gating():
    det = fe.FaceDetector("x.onnx", session_factory=lambda p: _yunet_session())
    calls = []

    def fn(names, feed):
        calls.append(1)
        return [np.ones((1, 128), np.float32)]

    emb = fe.FaceEmbedder(
        "s.onnx", session_factory=lambda p: FakeSession([("data", [1, 3, 112, 112])], ["fc1"], fn=fn)
    )
    engine = fe.FaceEngine(det, emb)
    rng = np.random.default_rng(1)
    img = rng.integers(0, 255, (640, 640, 3), dtype=np.uint8)
    res = engine.detect_and_embed(img, purpose="live")
    assert len(res) == 1 and res[0].aligned.shape == (112, 112, 3)
    assert (res[0].embedding is not None) == res[0].quality.passed_live
    with pytest.raises(ValueError):
        engine.detect_and_embed(img, purpose="other")


# ---------------------------------------------------------------- decode guard


def _png_header(w, h):
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr
        + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    )


def _jpeg_header(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def test_image_dimensions_headers():
    assert fe.image_dimensions(_png_header(123, 45)) == (123, 45)
    assert fe.image_dimensions(_jpeg_header(640, 480)) == (640, 480)
    ok, buf = cv2.imencode(".jpg", np.zeros((37, 53, 3), np.uint8))
    assert fe.image_dimensions(buf.tobytes()) == (53, 37)
    with pytest.raises(fe.ImageDecodeError):
        fe.image_dimensions(b"GIF89a....")
    with pytest.raises(fe.ImageDecodeError):
        fe.image_dimensions(b"\xff\xd8\xff\xda")


def test_safe_decode_limits():
    with pytest.raises(fe.ImageDecodeError, match="side"):
        fe.safe_decode_image(_png_header(9000, 10))
    with pytest.raises(fe.ImageDecodeError, match="pixel"):
        fe.safe_decode_image(_jpeg_header(7000, 7000))
    with pytest.raises(fe.ImageDecodeError, match="zero"):
        fe.safe_decode_image(_png_header(0, 10))
    with pytest.raises(fe.ImageDecodeError):
        fe.safe_decode_image(b"")
    with pytest.raises(fe.ImageDecodeError, match="byte"):
        fe.safe_decode_image(b"\xff\xd8" + b"\x00" * 100, max_bytes=50)
    with pytest.raises(fe.ImageDecodeError, match="decoded"):
        fe.safe_decode_image(_png_header(10, 10))  # header only, no data


def test_safe_decode_roundtrip():
    img = np.zeros((40, 60, 3), np.uint8)
    img[:, :30] = (255, 0, 0)
    for ext in (".png", ".jpg"):
        ok, buf = cv2.imencode(ext, img)
        out = fe.safe_decode_image(buf.tobytes())
        assert out.shape == (40, 60, 3)
    ok, buf = cv2.imencode(".png", img)
    with pytest.raises(fe.ImageDecodeError):
        fe.safe_decode_image(buf.tobytes(), max_pixels=100)


def _load_download_script():
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "scripts" / "download_models.py"
    spec = importlib.util.spec_from_file_location("_sentinel_download_models", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_provision_face_models_verifies_and_writes_provenance(tmp_path, monkeypatch):
    dm = _load_download_script()
    payload = b"model-bytes" * 300
    fake = FaceModelSpec(
        name="yunet-2026may", filename="fake.onnx",
        url="https://github.com/opencv/opencv_zoo/raw/abc/fake.onnx",
        sha256=__import__("hashlib").sha256(payload).hexdigest(),
        size_bytes=len(payload), spdx="MIT", source="test", purpose="test",
    )
    monkeypatch.setitem(dm.FACE_MODELS, "yunet-2026may", fake)
    downloads = []

    def downloader(spec, target_dir):
        downloads.append(spec.name)
        p = target_dir / spec.filename
        p.write_bytes(payload)
        return p

    (path,) = dm.provision_face_models(tmp_path, names=["yunet-2026may"], downloader=downloader)
    record = json.loads((tmp_path / "fake.onnx.provenance.json").read_text())
    assert record["sha256"] == fake.sha256 and record["license"] == "MIT"
    assert record["source"] == fake.url and record["acquisition"] == "pinned-https-asset"
    assert {"artifact", "recorded_at"} <= set(record)
    # existing verified file is not re-downloaded
    dm.provision_face_models(tmp_path, names=["yunet-2026may"], downloader=downloader)
    assert downloads == ["yunet-2026may"]
    # a downloader returning tampered bytes is refused
    path.write_bytes(b"x" * len(payload))

    def bad(spec, target_dir):
        p = target_dir / spec.filename
        p.write_bytes(b"y" * len(payload))
        return p

    with pytest.raises(FaceModelError):
        dm.provision_face_models(tmp_path, names=["yunet-2026may"], downloader=bad)


def test_download_face_model_rejects_non_allowlisted_url(tmp_path):
    dm = _load_download_script()
    spec = FaceModelSpec(
        name="x", filename="x.onnx", url="https://evil.example/x.onnx", sha256="0" * 64,
        size_bytes=10, spdx="MIT", source="t", purpose="t",
    )
    with pytest.raises(ValueError, match="allow-listed"):
        dm._download_face_model(spec, tmp_path)


def test_real_onnxruntime_import_is_lazy():
    """Importing the engine must not require onnxruntime."""
    import importlib
    import sys

    assert "onnxruntime" not in getattr(fe, "__dict__", {})
    importlib.reload(fe)
    assert hasattr(fe, "create_cuda_session")
    assert sys.modules.get("sentinel.faces.engine") is fe
