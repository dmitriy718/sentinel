"""Face engine: YuNet detection, Umeyama alignment, quality gates, SFace embedding.

Runtime inference uses **onnxruntime-gpu with the CUDA execution provider only**
(product-owner requirement: inference never runs on CPU).  Sessions are created
with ``session.disable_cpu_ep_fallback=1`` so ORT refuses to build a session
that would silently place graph nodes on the CPU EP, and the provider list is
verified after creation.  If CUDA is not usable, :class:`GPUUnavailableError`
is raised; there is no CPU fallback anywhere.

OpenCV is used only for image operations available in 4.6+ (``resize``,
``warpAffine``, ``Laplacian``, ``imdecode``, ``dnn.NMSBoxes``); the
``cv2.FaceDetectorYN`` / ``cv2.FaceRecognizerSF`` classes are only used by the
golden-parity tests.

Active detector path: YuNet ``2026may`` (symbolic ``height``/``width`` input
dims, verified with ORT 1.32.0 on CUDA 13) run at a fixed 160x160 letterboxed input.  The
640x640 sixteen-tile mosaic fallback with ``2023mar`` described in the design is
**not** needed and therefore not implemented.

Thread safety: :class:`FaceDetector`, :class:`FaceEmbedder` and
:class:`FaceEngine` each own one ORT session and scratch state.  They are **not
thread-safe; use one instance per thread.**
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence

import cv2
import numpy as np

from sentinel.faces.model_manifest import (
    DETECTOR_MODEL,
    EMBEDDER_MODEL,
    resolve_face_models,
)

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class GPUUnavailableError(RuntimeError):
    """CUDA execution is required for face inference but is not available."""


class ImageDecodeError(ValueError):
    """Image bytes are unsupported, malformed, or exceed decode limits."""


# --------------------------------------------------------------------------
# ORT session creation (CUDA only)
# --------------------------------------------------------------------------

CUDA_PROVIDER = "CUDAExecutionProvider"


class SessionLike(Protocol):  # pragma: no cover - typing only
    def get_inputs(self) -> Sequence[Any]: ...

    def get_outputs(self) -> Sequence[Any]: ...

    def get_providers(self) -> list[str]: ...

    def run(self, output_names: Any, input_feed: Mapping[str, np.ndarray]) -> list: ...


SessionFactory = Callable[[Path], SessionLike]


def ensure_gpu_session(session: SessionLike, model_path: Path | str = "") -> SessionLike:
    """Raise :class:`GPUUnavailableError` unless CUDA is the primary provider."""
    providers = list(session.get_providers() or [])
    if not providers or providers[0] != CUDA_PROVIDER:
        raise GPUUnavailableError(
            f"Face model {Path(model_path).name or '<session>'} is not running on "
            f"{CUDA_PROVIDER} (active providers: {providers}). CPU inference is not "
            "permitted."
        )
    return session


def create_cuda_session(
    model_path: Path | str,
    *,
    device_id: int = 0,
    provider_options: dict | None = None,
    allow_shape_ops_on_host: bool = False,
) -> SessionLike:
    """Create a CUDA-only ORT session (1 intra/inter thread, no spinning).

    ``provider_options`` are merged into the CUDA provider options (for example
    ``gpu_mem_limit`` / ``arena_extend_strategy`` for the pose model); the face
    defaults are unchanged when it is ``None``.

    Dynamic-batch models such as RTMPose contain scalar int64 ``Shape``/``Concat``
    dimension-metadata ops that ORT intentionally keeps on host memory while
    running all neural operators on ``CUDAExecutionProvider``. Passing
    ``allow_shape_ops_on_host=True`` enables that ORT partitioning while still
    verifying an active CUDA device and asserting ``CUDAExecutionProvider`` is
    the primary active provider (never permitting CPU neural fallback).
    """
    try:
        import onnxruntime as ort  # noqa: PLC0415 - optional inference dependency
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise GPUUnavailableError(
            "onnxruntime-gpu is not installed; face inference requires CUDA"
        ) from exc

    available = ort.get_available_providers()
    if CUDA_PROVIDER not in available:
        raise GPUUnavailableError(
            f"{CUDA_PROVIDER} is not available in this onnxruntime build "
            f"(available: {available}); install onnxruntime-gpu"
        )
    # The CUDA/cuDNN libraries ship as nvidia-* wheels (shared with torch), not
    # on the system loader path; load them before building a CUDA session.
    preload = getattr(ort, "preload_dlls", None)
    if preload is not None:
        try:
            preload()
        except Exception:  # pragma: no cover - session creation reports the real error
            pass
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    if not allow_shape_ops_on_host:
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
    options.log_severity_level = 3
    cuda_options: dict[str, Any] = {"device_id": int(device_id), "cudnn_conv_algo_search": "HEURISTIC"}
    if provider_options:
        cuda_options.update(provider_options)
        if "device_id" not in provider_options:
            cuda_options["device_id"] = int(device_id)
    providers = [(CUDA_PROVIDER, cuda_options)]
    try:
        session = ort.InferenceSession(str(model_path), options, providers=providers)
    except Exception as exc:  # ORT raises a variety of runtime errors
        raise GPUUnavailableError(
            f"Could not create a CUDA session for {Path(model_path).name}: {exc}"
        ) from exc
    return ensure_gpu_session(session, model_path)


def face_ort_provider_options(
    device_id: int = 0,
    *,
    gpu_mem_limit_mb: int = 384,
    vram_ledger: Any | None = None,
) -> dict[str, str]:
    """Return deterministic P2 VRAM ledger ORT provider options for face models."""
    from sentinel.gpu_runtime.vram_ledger import (  # noqa: PLC0415
        SLOT_FACE_ORT_P2,
        get_default_vram_ledger,
    )

    ledger = vram_ledger or get_default_vram_ledger(device_index=int(device_id))
    effective_mb = min(int(gpu_mem_limit_mb), ledger.slot_cap_mb(SLOT_FACE_ORT_P2))
    return ledger.ort_provider_options(SLOT_FACE_ORT_P2, limit_mb=effective_mb)


# --------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Face:
    """One detection in the pixel coordinates of the image given to ``detect``."""

    box: tuple[float, float, float, float]  # x, y, w, h
    landmarks: np.ndarray  # (5, 2) float32: r-eye, l-eye, nose, r-mouth, l-mouth
    score: float


@dataclass(frozen=True)
class QualityReport:
    score: float
    iod_px: float
    sharpness: float
    yaw_deg: float
    roll_deg: float
    pitch_proxy: float
    passed_live: bool
    passed_enrollment: bool
    reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FaceResult:
    face: Face
    quality: QualityReport
    aligned: np.ndarray  # 112x112x3 BGR uint8
    embedding: np.ndarray | None  # 128-d L2-normalized float32, None if gated out


# --------------------------------------------------------------------------
# YuNet decode (pure numpy; mirrors OpenCV 4.8+ face_detect.cpp postProcess)
# --------------------------------------------------------------------------

YUNET_STRIDES: tuple[int, ...] = (8, 16, 32)
YUNET_OUTPUT_NAMES: tuple[str, ...] = tuple(
    f"{kind}_{stride}"
    for kind in ("cls", "obj", "bbox", "kps")
    for stride in YUNET_STRIDES
)
PAD_DIVISOR = 32
DEFAULT_INPUT_SIZE = 160
DEFAULT_SCORE_THRESHOLD = 0.6
DEFAULT_NMS_THRESHOLD = 0.3
DEFAULT_TOP_K = 5000


def padded_size(width: int, height: int, divisor: int = PAD_DIVISOR) -> tuple[int, int]:
    """OpenCV ``padWithDivisor``: round each dim up to a multiple of *divisor*."""
    pad_w = ((int(width) - 1) // divisor + 1) * divisor
    pad_h = ((int(height) - 1) // divisor + 1) * divisor
    return pad_w, pad_h


def decode_yunet(
    outputs: Mapping[str, np.ndarray],
    pad_w: int,
    pad_h: int,
    *,
    score_threshold: float = DEFAULT_SCORE_THRESHOLD,
    nms_threshold: float = DEFAULT_NMS_THRESHOLD,
    top_k: int = DEFAULT_TOP_K,
) -> np.ndarray:
    """Decode named YuNet outputs into an ``(N, 15)`` float32 array.

    Columns: ``x, y, w, h, 5 x (lx, ly), score`` in padded-input pixels,
    sorted by descending score after NMS (IoU ``nms_threshold``) and top-k.
    """
    missing = [name for name in YUNET_OUTPUT_NAMES if name not in outputs]
    if missing:
        raise ValueError(f"YuNet outputs missing: {missing}")
    rows_out: list[np.ndarray] = []
    for stride in YUNET_STRIDES:
        cols = pad_w // stride
        rows = pad_h // stride
        count = rows * cols
        cls = np.asarray(outputs[f"cls_{stride}"], dtype=np.float32).reshape(-1)
        obj = np.asarray(outputs[f"obj_{stride}"], dtype=np.float32).reshape(-1)
        bbox = np.asarray(outputs[f"bbox_{stride}"], dtype=np.float32).reshape(-1, 4)
        kps = np.asarray(outputs[f"kps_{stride}"], dtype=np.float32).reshape(-1, 10)
        if not (cls.size == obj.size == bbox.shape[0] == kps.shape[0] == count):
            raise ValueError(
                f"YuNet stride {stride} output size mismatch for a {pad_w}x{pad_h} input"
            )
        score = np.sqrt(np.clip(cls, 0.0, 1.0) * np.clip(obj, 0.0, 1.0))
        keep = np.nonzero(score >= score_threshold)[0]
        if keep.size == 0:
            continue
        col = (keep % cols).astype(np.float32)
        row = (keep // cols).astype(np.float32)
        b = bbox[keep]
        s = np.float32(stride)
        cx = (col + b[:, 0]) * s
        cy = (row + b[:, 1]) * s
        w = np.exp(b[:, 2]) * s
        h = np.exp(b[:, 3]) * s
        k = kps[keep].copy()
        k[:, 0::2] = (k[:, 0::2] + col[:, None]) * s
        k[:, 1::2] = (k[:, 1::2] + row[:, None]) * s
        block = np.empty((keep.size, 15), dtype=np.float32)
        block[:, 0] = cx - w / 2
        block[:, 1] = cy - h / 2
        block[:, 2] = w
        block[:, 3] = h
        block[:, 4:14] = k
        block[:, 14] = score[keep]
        rows_out.append(block)
    if not rows_out:
        return np.zeros((0, 15), dtype=np.float32)
    faces = np.concatenate(rows_out, axis=0)
    # OpenCV runs NMS on int-truncated Rect2i boxes.
    int_boxes = [
        [int(x), int(y), int(w), int(h)] for x, y, w, h in faces[:, :4].tolist()
    ]
    keep_idx = cv2.dnn.NMSBoxes(
        int_boxes,
        faces[:, 14].tolist(),
        float(score_threshold),
        float(nms_threshold),
        1.0,
        int(top_k),
    )
    keep_idx = np.asarray(keep_idx, dtype=np.int64).reshape(-1)
    return faces[keep_idx]


def letterbox(image_bgr: np.ndarray, size: int) -> tuple[np.ndarray, float]:
    """Resize keeping aspect into a ``size``x``size`` canvas (top-left anchored)."""
    if image_bgr.ndim != 3 or image_bgr.shape[2] != 3:
        raise ValueError("Expected an HxWx3 BGR image")
    h, w = image_bgr.shape[:2]
    if h < 1 or w < 1:
        raise ValueError("Empty image")
    scale = min(size / w, size / h)
    new_w = max(1, min(size, int(round(w * scale))))
    new_h = max(1, min(size, int(round(h * scale))))
    canvas = np.zeros((size, size, 3), dtype=np.uint8)
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_LINEAR
    canvas[:new_h, :new_w] = cv2.resize(image_bgr, (new_w, new_h), interpolation=interp)
    return canvas, scale


def make_blob(image_bgr: np.ndarray) -> tuple[np.ndarray, int, int]:
    """BGR uint8 HxWx3 -> zero-padded float32 NCHW (0-255, no normalization)."""
    h, w = image_bgr.shape[:2]
    pad_w, pad_h = padded_size(w, h)
    blob = np.zeros((1, 3, pad_h, pad_w), dtype=np.float32)
    blob[0, :, :h, :w] = image_bgr.transpose(2, 0, 1)
    return blob, pad_w, pad_h


def _faces_from_rows(rows: np.ndarray, scale: float = 1.0) -> list[Face]:
    out: list[Face] = []
    inv = 1.0 / scale
    for r in rows:
        x, y, w, h = (float(v) * inv for v in r[:4])
        lms = (r[4:14].reshape(5, 2).astype(np.float64) * inv).astype(np.float32)
        out.append(Face(box=(x, y, w, h), landmarks=lms, score=float(r[14])))
    return out


# --------------------------------------------------------------------------
# Detector
# --------------------------------------------------------------------------


class FaceDetector:
    """YuNet detector over a CUDA ORT session. Not thread-safe; one per thread."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        input_size: int = DEFAULT_INPUT_SIZE,
        score_threshold: float = DEFAULT_SCORE_THRESHOLD,
        nms_threshold: float = DEFAULT_NMS_THRESHOLD,
        top_k: int = DEFAULT_TOP_K,
        device_id: int = 0,
        gpu_mem_limit_mb: int = 192,
        vram_ledger: Any | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        if not 32 <= int(input_size) <= 1280 or int(input_size) % PAD_DIVISOR:
            raise ValueError("input_size must be a multiple of 32 in [32, 1280]")
        self.input_size = int(input_size)
        self.score_threshold = float(score_threshold)
        self.nms_threshold = float(nms_threshold)
        self.top_k = int(top_k)
        self.provider_options = face_ort_provider_options(
            device_id=device_id,
            gpu_mem_limit_mb=gpu_mem_limit_mb,
            vram_ledger=vram_ledger,
        )
        if session_factory is None:
            raw_session = create_cuda_session(
                Path(model_path),
                device_id=device_id,
                provider_options=self.provider_options,
            )
        else:
            raw_session = session_factory(Path(model_path))
        self._session = ensure_gpu_session(raw_session, model_path)
        inputs = self._session.get_inputs()
        if len(inputs) != 1:
            raise ValueError("YuNet model must have exactly one input")
        self._input_name = inputs[0].name
        self.input_shape = list(inputs[0].shape)
        self.dynamic_input = not all(isinstance(d, int) for d in self.input_shape[2:4])
        if not self.accepts(self.input_size, self.input_size):
            raise ValueError(
                f"Model input shape {self.input_shape} cannot accept "
                f"{self.input_size}x{self.input_size}"
            )
        names = {o.name for o in self._session.get_outputs()}
        missing = [n for n in YUNET_OUTPUT_NAMES if n not in names]
        if missing:
            raise ValueError(f"YuNet model is missing outputs: {missing}")

    def accepts(self, pad_w: int, pad_h: int) -> bool:
        shape = self.input_shape
        if len(shape) != 4:
            return False
        fixed_h, fixed_w = shape[2], shape[3]
        ok_h = not isinstance(fixed_h, int) or fixed_h == pad_h
        ok_w = not isinstance(fixed_w, int) or fixed_w == pad_w
        return ok_h and ok_w

    def infer(self, blob: np.ndarray) -> dict[str, np.ndarray]:
        """Run the session; return outputs bound by name."""
        values = self._session.run(list(YUNET_OUTPUT_NAMES), {self._input_name: blob})
        return dict(zip(YUNET_OUTPUT_NAMES, values))

    def detect_raw(self, image_bgr: np.ndarray) -> np.ndarray:
        """Detect on *image_bgr* as-is (padded to /32). Returns ``(N, 15)`` rows."""
        blob, pad_w, pad_h = make_blob(image_bgr)
        if not self.accepts(pad_w, pad_h):
            raise ValueError(f"Model input shape {self.input_shape} rejects {pad_w}x{pad_h}")
        return decode_yunet(
            self.infer(blob),
            pad_w,
            pad_h,
            score_threshold=self.score_threshold,
            nms_threshold=self.nms_threshold,
            top_k=self.top_k,
        )

    def detect(self, image_bgr: np.ndarray) -> list[Face]:
        """Letterbox to ``input_size`` and return faces in *image_bgr* pixels."""
        canvas, scale = letterbox(image_bgr, self.input_size)
        return _faces_from_rows(self.detect_raw(canvas), scale)


# --------------------------------------------------------------------------
# Alignment (numpy Umeyama similarity, no RANSAC)
# --------------------------------------------------------------------------

ARCFACE_112_TEMPLATE = np.array(
    [
        [38.2946, 51.6963],
        [73.5318, 51.5014],
        [56.0252, 71.7366],
        [41.5493, 92.3655],
        [70.7299, 92.2041],
    ],
    dtype=np.float64,
)
ALIGNED_SIZE = 112


def umeyama_similarity(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Least-squares similarity transform mapping *src* to *dst* (2x3)."""
    src = np.asarray(src, dtype=np.float64).reshape(-1, 2)
    dst = np.asarray(dst, dtype=np.float64).reshape(-1, 2)
    if src.shape != dst.shape or src.shape[0] < 2:
        raise ValueError("Need matching point sets with at least two points")
    if not (np.all(np.isfinite(src)) and np.all(np.isfinite(dst))):
        raise ValueError("Landmarks must be finite")
    n = src.shape[0]
    mu_s = src.mean(axis=0)
    mu_d = dst.mean(axis=0)
    sc = src - mu_s
    dc = dst - mu_d
    var_s = float((sc**2).sum() / n)
    if var_s < 1e-12:
        raise ValueError("Degenerate landmarks")
    cov = dc.T @ sc / n
    u, s, vt = np.linalg.svd(cov)
    d = np.ones(2)
    if np.linalg.det(cov) < 0:
        d[1] = -1.0
    rank = np.linalg.matrix_rank(cov)
    if rank == 0:
        raise ValueError("Degenerate landmarks")
    if rank == 1:
        if np.linalg.det(u) * np.linalg.det(vt) > 0:
            r = u @ vt
        else:
            saved = d[1]
            d[1] = -1.0
            r = u @ np.diag(d) @ vt
            d[1] = saved
    else:
        r = u @ np.diag(d) @ vt
    scale = float(s @ d) / var_s
    t = mu_d - scale * (r @ mu_s)
    m = np.empty((2, 3), dtype=np.float64)
    m[:, :2] = scale * r
    m[:, 2] = t
    return m


def align_face(image_bgr: np.ndarray, landmarks5: np.ndarray) -> np.ndarray:
    """Warp to the ArcFace 112x112 template; YuNet landmark order maps 1:1."""
    m = umeyama_similarity(np.asarray(landmarks5).reshape(5, 2), ARCFACE_112_TEMPLATE)
    return cv2.warpAffine(
        image_bgr,
        m,
        (ALIGNED_SIZE, ALIGNED_SIZE),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(0, 0, 0),
    )


# --------------------------------------------------------------------------
# Embedder
# --------------------------------------------------------------------------

EMBEDDING_DIM = 128


class FaceEmbedder:
    """SFace embedder over a CUDA ORT session. Not thread-safe; one per thread."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        device_id: int = 0,
        gpu_mem_limit_mb: int = 192,
        vram_ledger: Any | None = None,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self.provider_options = face_ort_provider_options(
            device_id=device_id,
            gpu_mem_limit_mb=gpu_mem_limit_mb,
            vram_ledger=vram_ledger,
        )
        if session_factory is None:
            raw_session = create_cuda_session(
                Path(model_path),
                device_id=device_id,
                provider_options=self.provider_options,
            )
        else:
            raw_session = session_factory(Path(model_path))
        self._session = ensure_gpu_session(raw_session, model_path)
        inputs = self._session.get_inputs()
        if len(inputs) != 1:
            raise ValueError("SFace model must have exactly one input")
        self._input_name = inputs[0].name
        shape = list(inputs[0].shape)
        fixed = [d for d in shape[2:4] if isinstance(d, int)]
        if len(shape) != 4 or any(d != ALIGNED_SIZE for d in fixed):
            raise ValueError(f"Unexpected SFace input shape {shape}")
        self._output_name = self._session.get_outputs()[0].name

    def embed(self, aligned_bgr: np.ndarray) -> np.ndarray:
        if aligned_bgr.shape != (ALIGNED_SIZE, ALIGNED_SIZE, 3):
            raise ValueError("Expected a 112x112x3 aligned BGR crop")
        rgb = aligned_bgr[:, :, ::-1].astype(np.float32)
        blob = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None])
        (out,) = self._session.run([self._output_name], {self._input_name: blob})
        vec = np.asarray(out, dtype=np.float32).reshape(-1)
        if vec.size != EMBEDDING_DIM:
            raise ValueError(f"Expected a {EMBEDDING_DIM}-d embedding, got {vec.size}")
        return l2_normalize(vec)


def l2_normalize(vec: np.ndarray) -> np.ndarray:
    vec = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vec))
    if not math.isfinite(norm) or norm < 1e-6:
        raise ValueError("Embedding has zero or non-finite norm")
    return (vec / norm).astype(np.float32)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float64).reshape(-1)
    b = np.asarray(b, dtype=np.float64).reshape(-1)
    if a.shape != b.shape:
        raise ValueError("Embedding dimensions differ")
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom == 0.0:
        return 0.0
    return float(a @ b) / denom


# --------------------------------------------------------------------------
# Quality gates (heuristic geometry; thresholds pending calibration)
# --------------------------------------------------------------------------

LIVE_MIN_SCORE = 0.80
LIVE_MIN_IOD_PX = 24.0
LIVE_MIN_SHARPNESS = 30.0
LIVE_MAX_YAW_DEG = 25.0
LIVE_MAX_ROLL_DEG = 25.0
LIVE_PITCH_RANGE = (0.30, 0.80)

ENROLL_MIN_SCORE = 0.90
ENROLL_MIN_IOD_PX = 60.0
ENROLL_MIN_SHARPNESS = 60.0
ENROLL_MAX_YAW_DEG = 15.0
ENROLL_MAX_ROLL_DEG = 15.0
ENROLL_PITCH_RANGE = (0.40, 0.72)

#: Nose-tip protrusion in front of the eye plane, as a fraction of the IOD.
#: Used for the yaw estimate ``yaw = atan(nose_offset / IOD / k)``.
NOSE_DEPTH_RATIO = 0.5


def pose_from_landmarks(landmarks5: np.ndarray) -> tuple[float, float, float, float]:
    """Return ``(iod_px, yaw_deg, roll_deg, pitch_proxy)`` from 5 landmarks.

    * roll: angle of the eye line (image-left eye -> image-right eye).
    * yaw: nose offset from the eye midpoint along the eye axis, relative to the
      IOD, through a fixed nose-depth model; positive = nose toward image right.
    * pitch proxy: ``a / (a + b)`` with ``a`` = eye-mid -> nose and ``b`` =
      nose -> mouth-mid distances perpendicular to the eye line (~0.49 frontal
      on the ArcFace template; increases looking down, decreases looking up).
    """
    lm = np.asarray(landmarks5, dtype=np.float64).reshape(5, 2)
    eye_r, eye_l, nose, mouth_r, mouth_l = lm
    eye_vec = eye_l - eye_r
    iod = float(np.hypot(*eye_vec))
    if not math.isfinite(iod) or iod < 1e-6:
        return 0.0, float("nan"), float("nan"), float("nan")
    ex = eye_vec / iod
    ey = np.array([-ex[1], ex[0]])
    roll = math.degrees(math.atan2(eye_vec[1], eye_vec[0]))
    eye_mid = (eye_r + eye_l) / 2.0
    mouth_mid = (mouth_r + mouth_l) / 2.0
    along = float((nose - eye_mid) @ ex)
    yaw = math.degrees(math.atan((along / iod) / NOSE_DEPTH_RATIO))
    a = float((nose - eye_mid) @ ey)
    b = float((mouth_mid - nose) @ ey)
    pitch = a / (a + b) if (a + b) > 1e-6 else float("nan")
    return iod, yaw, roll, pitch


def laplacian_sharpness(aligned_bgr: np.ndarray) -> float:
    gray = cv2.cvtColor(aligned_bgr, cv2.COLOR_BGR2GRAY) if aligned_bgr.ndim == 3 else aligned_bgr
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _gate(
    prefix: str,
    score: float,
    iod: float,
    sharp: float,
    yaw: float,
    roll: float,
    pitch: float,
    *,
    min_score: float,
    min_iod: float,
    min_sharp: float,
    max_yaw: float,
    max_roll: float,
    pitch_range: tuple[float, float],
) -> list[str]:
    reasons: list[str] = []
    if not score >= min_score:
        reasons.append(f"{prefix}:score<{min_score:.2f}")
    if not iod >= min_iod:
        reasons.append(f"{prefix}:iod<{min_iod:g}")
    if not sharp >= min_sharp:
        reasons.append(f"{prefix}:sharpness<{min_sharp:g}")
    if not abs(yaw) <= max_yaw:
        reasons.append(f"{prefix}:yaw>{max_yaw:g}")
    if not abs(roll) <= max_roll:
        reasons.append(f"{prefix}:roll>{max_roll:g}")
    if not pitch_range[0] <= pitch <= pitch_range[1]:
        reasons.append(f"{prefix}:pitch")
    return reasons


def assess_quality(face: Face, aligned: np.ndarray, *, pixel_scale: float = 1.0) -> QualityReport:
    """Evaluate the live and enrollment gates.

    ``face`` landmarks are in transmitted-crop pixels; ``pixel_scale`` converts
    them to source pixels for the IOD check (1.0 = crop is at source scale).
    """
    iod, yaw, roll, pitch = pose_from_landmarks(face.landmarks)
    iod *= float(pixel_scale)
    sharp = laplacian_sharpness(aligned)
    score = float(face.score)
    live = _gate(
        "live", score, iod, sharp, yaw, roll, pitch,
        min_score=LIVE_MIN_SCORE, min_iod=LIVE_MIN_IOD_PX, min_sharp=LIVE_MIN_SHARPNESS,
        max_yaw=LIVE_MAX_YAW_DEG, max_roll=LIVE_MAX_ROLL_DEG, pitch_range=LIVE_PITCH_RANGE,
    )
    enroll = _gate(
        "enrollment", score, iod, sharp, yaw, roll, pitch,
        min_score=ENROLL_MIN_SCORE, min_iod=ENROLL_MIN_IOD_PX,
        min_sharp=ENROLL_MIN_SHARPNESS, max_yaw=ENROLL_MAX_YAW_DEG,
        max_roll=ENROLL_MAX_ROLL_DEG, pitch_range=ENROLL_PITCH_RANGE,
    )
    return QualityReport(
        score=score,
        iod_px=iod,
        sharpness=sharp,
        yaw_deg=yaw,
        roll_deg=roll,
        pitch_proxy=pitch,
        passed_live=not live,
        passed_enrollment=not enroll,
        reasons=live + enroll,
    )


# --------------------------------------------------------------------------
# Engine facade
# --------------------------------------------------------------------------


class FaceEngine:
    """Detector + embedder. Not thread-safe; one instance per thread."""

    def __init__(self, detector: FaceDetector, embedder: FaceEmbedder) -> None:
        self.detector = detector
        self.embedder = embedder

    @classmethod
    def from_models_dir(
        cls,
        models_dir: Path | str,
        *,
        device_id: int = 0,
        vram_ledger: Any | None = None,
        session_factory: SessionFactory | None = None,
        input_size: int = DEFAULT_INPUT_SIZE,
    ) -> "FaceEngine":
        paths = resolve_face_models(models_dir)
        return cls(
            FaceDetector(
                paths[DETECTOR_MODEL],
                input_size=input_size,
                device_id=device_id,
                gpu_mem_limit_mb=192,
                vram_ledger=vram_ledger,
                session_factory=session_factory,
            ),
            FaceEmbedder(
                paths[EMBEDDER_MODEL],
                device_id=device_id,
                gpu_mem_limit_mb=192,
                vram_ledger=vram_ledger,
                session_factory=session_factory,
            ),
        )

    def detect_and_embed(
        self,
        image_bgr: np.ndarray,
        *,
        purpose: Literal["live", "enrollment"],
        pixel_scale: float = 1.0,
    ) -> list[FaceResult]:
        """Detect, align, gate, and embed faces passing the *purpose* gate.

        Enrollment additionally requires exactly one detected face.
        """
        if purpose not in ("live", "enrollment"):
            raise ValueError("purpose must be 'live' or 'enrollment'")
        faces = self.detector.detect(image_bgr)
        results: list[FaceResult] = []
        for face in faces:
            try:
                aligned = align_face(image_bgr, face.landmarks)
            except ValueError:
                continue
            quality = assess_quality(face, aligned, pixel_scale=pixel_scale)
            if purpose == "enrollment" and len(faces) != 1:
                quality = replace(
                    quality,
                    passed_enrollment=False,
                    reasons=[*quality.reasons, "enrollment:face_count!=1"],
                )
            passed = quality.passed_live if purpose == "live" else quality.passed_enrollment
            embedding = self.embedder.embed(aligned) if passed else None
            results.append(FaceResult(face, quality, aligned, embedding))
        return results


# --------------------------------------------------------------------------
# Decode-bomb guard
# --------------------------------------------------------------------------

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def image_dimensions(data: bytes) -> tuple[int, int]:
    """Return ``(width, height)`` from a PNG or JPEG header without decoding."""
    if data.startswith(_PNG_SIG):
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise ImageDecodeError("Malformed PNG header")
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    if data.startswith(b"\xff\xd8"):
        pos = 2
        n = len(data)
        while pos < n:
            if data[pos] != 0xFF:
                raise ImageDecodeError("Malformed JPEG marker stream")
            while pos < n and data[pos] == 0xFF:
                pos += 1
            if pos >= n:
                break
            marker = data[pos]
            pos += 1
            if marker == 0x01 or 0xD0 <= marker <= 0xD8:
                continue
            if marker in (0xD9, 0xDA):
                break
            if pos + 2 > n:
                break
            (length,) = struct.unpack(">H", data[pos:pos + 2])
            if length < 2:
                raise ImageDecodeError("Malformed JPEG segment")
            if marker in _JPEG_SOF:
                if pos + 7 > n:
                    break
                height, width = struct.unpack(">HH", data[pos + 3:pos + 7])
                return width, height
            pos += length
        raise ImageDecodeError("JPEG frame header not found")
    raise ImageDecodeError("Unsupported image format (JPEG or PNG required)")


def safe_decode_image(
    data: bytes,
    max_pixels: int = 40_000_000,
    max_side: int = 8000,
    *,
    max_bytes: int = 20 * 1024 * 1024,
) -> np.ndarray:
    """Decode JPEG/PNG bytes to BGR after checking header dimensions."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ImageDecodeError("Image data must be bytes")
    data = bytes(data)
    if not data:
        raise ImageDecodeError("Empty image data")
    if len(data) > max_bytes:
        raise ImageDecodeError("Image data exceeds the byte limit")
    width, height = image_dimensions(data)
    if width < 1 or height < 1:
        raise ImageDecodeError("Image has zero dimensions")
    if width > max_side or height > max_side:
        raise ImageDecodeError("Image side exceeds the limit")
    if width * height > max_pixels:
        raise ImageDecodeError("Image pixel count exceeds the limit")
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ImageDecodeError("Image could not be decoded")
    if image.shape[:2] not in ((height, width), (width, height)):
        raise ImageDecodeError("Decoded dimensions do not match the header")
    return image
