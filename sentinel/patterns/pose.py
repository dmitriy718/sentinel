"""RTMPose-t pose engine on ONNX Runtime **CUDA only**, plus its worker thread.

Preprocessing and decoding follow rtmlib 0.0.16 exactly (verified by the
golden fixture in ``tests/fixtures/pose``):

* box → centre/scale with padding 1.25, aspect fixed to 192:256;
* affine warp (``cv2.getAffineTransform`` on the rtmlib 3-point construction)
  to 192×256, **RGB**, ``(x - mean) / std`` with ImageNet mean/std (0–255);
* SimCC decode: argmax over x (384 bins) and y (512 bins), divided by the split
  ratio 2.0, confidence = ``min(max_x, max_y)``; keypoints with confidence <
  0.3 are masked; inverse affine back to frame pixels.

Runtime (plan R1/F2): crops are batched per frame and padded to fixed buckets
1/2/4/8/16 (more than 16 crops are chunked). The ORT session comes from
:func:`sentinel.inference.ort_cuda.create_cuda_session` with ``gpu_mem_limit`` and
``arena_extend_strategy=kSameAsRequested``; the CPU fallback is disabled and
CUDA is asserted. At load the file hash is checked against the manifest and
the output shapes must be (N,17,384)/(N,17,512); otherwise the stage refuses to
run (YOLO and faces are unaffected).

Pose runs on one worker thread, off the main loop: a queue of at most two
frame batches, drop-oldest (``crops_dropped{queue}``). A circuit breaker opens
after 5 errors in 60 s and backs off 30 s → 10 min.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np

from sentinel.patterns.manifest import POSE_MODEL, PoseModelError, verify_pose_model

logger = logging.getLogger(__name__)

INPUT_W, INPUT_H = POSE_MODEL.input_size
BBOX_PADDING = 1.25
MEAN = np.array([123.675, 116.28, 103.53], dtype=np.float32)
STD = np.array([58.395, 57.12, 57.375], dtype=np.float32)
SIMCC_SPLIT = POSE_MODEL.simcc_split_ratio
CONF_MASK = 0.3
BUCKETS = (1, 2, 4, 8, 16)
MAX_BATCH = BUCKETS[-1]
QUEUE_BATCHES = 2
BREAKER_ERRORS = 5
BREAKER_WINDOW_S = 60.0
BREAKER_BACKOFF_S = 30.0
BREAKER_MAX_BACKOFF_S = 600.0


class PoseEngineError(RuntimeError):
    """The pose engine cannot run (no CUDA, bad model, wrong outputs)."""


# ── pre/post-processing (pure numpy + cv2, CPU image prep; no inference) ──


def bbox_center_scale(box, padding: float = BBOX_PADDING) -> tuple[np.ndarray, np.ndarray]:
    """rtmlib ``bbox_xyxy2cs`` followed by ``_fix_aspect_ratio`` (192:256)."""
    x1, y1, x2, y2 = (float(v) for v in box)
    center = np.array([(x1 + x2) * 0.5, (y1 + y2) * 0.5])
    w, h = (x2 - x1) * padding, (y2 - y1) * padding
    aspect = INPUT_W / INPUT_H
    if w > h * aspect:
        scale = np.array([w, w / aspect])
    else:
        scale = np.array([h * aspect, h])
    return center, scale


def _third_point(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    direction = a - b
    return b + np.array([-direction[1], direction[0]])


def warp_matrix(center: np.ndarray, scale: np.ndarray) -> np.ndarray:
    """rtmlib ``get_warp_matrix`` (rotation 0, no shift) → 2×3 float64."""
    import cv2  # noqa: PLC0415

    src_w = scale[0]
    src = np.zeros((3, 2), dtype=np.float32)
    dst = np.zeros((3, 2), dtype=np.float32)
    src[0] = center
    src[1] = center + np.array([0.0, src_w * -0.5])
    src[2] = _third_point(src[0], src[1])
    dst[0] = [INPUT_W * 0.5, INPUT_H * 0.5]
    dst[1] = np.array([INPUT_W * 0.5, INPUT_H * 0.5]) + np.array([0.0, INPUT_W * -0.5])
    dst[2] = _third_point(dst[0], dst[1])
    return cv2.getAffineTransform(np.float32(src), np.float32(dst)).astype(np.float64)


def crop_input(frame_bgr: np.ndarray, box) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Normalized RGB HWC float32 crop (256×192×3), centre, scale (copies the pixels)."""
    import cv2  # noqa: PLC0415

    center, scale = bbox_center_scale(box)
    matrix = warp_matrix(center, scale)
    warped = cv2.warpAffine(frame_bgr, matrix, (INPUT_W, INPUT_H), flags=cv2.INTER_LINEAR)
    rgb = warped[..., ::-1].astype(np.float32)
    return (rgb - MEAN) / STD, center, scale


def decode_simcc(
    simcc_x: np.ndarray,
    simcc_y: np.ndarray,
    centers: np.ndarray,
    scales: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """SimCC → frame-pixel keypoints (N,17,2) and confidences (N,17) (rtmlib-exact)."""
    simcc_x = np.asarray(simcc_x)
    simcc_y = np.asarray(simcc_y)
    n, k, _wx = simcc_x.shape
    flat_x = simcc_x.reshape(n * k, -1)
    flat_y = simcc_y.reshape(n * k, -1)
    locs = np.stack([np.argmax(flat_x, axis=1), np.argmax(flat_y, axis=1)], axis=-1).astype(np.float32)
    max_x = np.amax(flat_x, axis=1)
    max_y = np.amax(flat_y, axis=1)
    vals = np.minimum(max_x, max_y)
    locs[vals <= 0.0] = -1
    locs = locs.reshape(n, k, 2) / SIMCC_SPLIT
    vals = vals.reshape(n, k)
    size = np.array([INPUT_W, INPUT_H], dtype=np.float64)
    centers = np.asarray(centers, dtype=np.float64).reshape(n, 1, 2)
    scales = np.asarray(scales, dtype=np.float64).reshape(n, 1, 2)
    keypoints = locs / size * scales + centers - scales / 2.0
    return keypoints, vals


def bucket_size(n: int) -> int:
    for bucket in BUCKETS:
        if n <= bucket:
            return bucket
    return MAX_BATCH


# ── engine ───────────────────────────────────────────────────────────────


class PoseEngine:
    """One CUDA ORT session for RTMPose-t. Not thread-safe (used by one worker)."""

    def __init__(
        self,
        model_path: Path | str,
        *,
        device_id: int = 0,
        gpu_mem_limit_mb: int = 512,
        vram_ledger: Any | None = None,
        session_factory: Callable[[Path], Any] | None = None,
        verify: bool = True,
    ) -> None:
        model_path = Path(model_path)
        self.device_id = int(device_id)
        try:
            if verify:
                verify_pose_model(model_path)
        except PoseModelError as exc:
            raise PoseEngineError(str(exc)) from exc
        from sentinel.gpu_runtime.vram_ledger import (  # noqa: PLC0415
            SLOT_RTMPOSE_ORT,
            get_default_vram_ledger,
        )
        from sentinel.inference.ort_cuda import (  # noqa: PLC0415
            create_cuda_session,
            ensure_gpu_session,
        )

        ledger = vram_ledger or get_default_vram_ledger(device_index=self.device_id)
        slot = ledger.slot(SLOT_RTMPOSE_ORT)
        reserved_on_ledger = vram_ledger is not None and session_factory is None
        if reserved_on_ledger:
            avail_mb = slot.free_mb + slot.allocations.get("rtmpose_ort", 0)
            effective_mb = min(int(gpu_mem_limit_mb), max(1, avail_mb))
            vram_ledger.reserve(SLOT_RTMPOSE_ORT, "rtmpose_ort", effective_mb)
        else:
            effective_mb = min(int(gpu_mem_limit_mb), ledger.slot_cap_mb(SLOT_RTMPOSE_ORT))
        options = ledger.ort_provider_options(SLOT_RTMPOSE_ORT, limit_mb=effective_mb)
        self.provider_options = dict(options)
        try:
            if session_factory is None:
                self.session = create_cuda_session(
                    model_path,
                    device_id=self.device_id,
                    provider_options=options,
                    allow_shape_ops_on_host=True,
                )
            else:
                self.session = session_factory(model_path)
            ensure_gpu_session(self.session, model_path)
            self.provider = list(self.session.get_providers())[0]
            self.input_name = self.session.get_inputs()[0].name
            self.output_names = [o.name for o in self.session.get_outputs()][:2]
            self._check_outputs()
        except PoseEngineError:
            if reserved_on_ledger and vram_ledger is not None:
                vram_ledger.release(SLOT_RTMPOSE_ORT, "rtmpose_ort")
            raise
        except Exception as exc:
            if reserved_on_ledger and vram_ledger is not None:
                vram_ledger.release(SLOT_RTMPOSE_ORT, "rtmpose_ort")
            raise PoseEngineError(f"pose model is not running on CUDA: {str(exc).splitlines()[0][:200]}") from exc

    def _check_outputs(self) -> None:
        if len(self.output_names) < 2:
            raise PoseEngineError("pose model must have two SimCC outputs")
        probe = np.zeros((1, 3, INPUT_H, INPUT_W), dtype=np.float32)
        try:
            outs = self.session.run(self.output_names, {self.input_name: probe})
        except Exception as exc:
            raise PoseEngineError(f"pose model probe failed: {str(exc).splitlines()[0][:200]}") from exc
        expected_x, expected_y = POSE_MODEL.output_shapes
        if tuple(outs[0].shape) != (1, *expected_x) or tuple(outs[1].shape) != (1, *expected_y):
            raise PoseEngineError(
                f"pose model output shapes {tuple(outs[0].shape)}/{tuple(outs[1].shape)} "
                f"do not match (N,{expected_x[0]},{expected_x[1]})/(N,{expected_y[0]},{expected_y[1]})"
            )

    def infer(self, inputs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Run N normalized HWC crops; returns SimCC x (N,17,384) and y (N,17,512)."""
        n = inputs.shape[0]
        expected_x, expected_y = POSE_MODEL.output_shapes
        if n == 0:
            return (
                np.zeros((0, *expected_x), dtype=np.float32),
                np.zeros((0, *expected_y), dtype=np.float32),
            )
        xs, ys = [], []
        for start in range(0, n, MAX_BATCH):
            chunk = inputs[start : start + MAX_BATCH]
            size = bucket_size(len(chunk))
            batch = np.zeros((size, 3, INPUT_H, INPUT_W), dtype=np.float32)
            batch[: len(chunk)] = np.transpose(chunk, (0, 3, 1, 2))
            out_x, out_y = self.session.run(self.output_names, {self.input_name: batch})[:2]
            xs.append(np.asarray(out_x)[: len(chunk)])
            ys.append(np.asarray(out_y)[: len(chunk)])
        return np.concatenate(xs), np.concatenate(ys)

    def infer_gpu_tensor(
        self,
        inputs_nchw_cuda: Any,
        *,
        producer_stream: Any = None,
    ) -> tuple[Any, Any]:
        """Zero-copy ORT ``IOBinding`` execution for ``(N, 3, 256, 192)`` FP32 CUDA tensors."""
        import torch  # noqa: PLC0415

        from sentinel.gpu_runtime.tensor_bus import run_ort_iobinding_cuda  # noqa: PLC0415
        from sentinel.inference.gpu import require_gpu  # noqa: PLC0415

        require_gpu(self.device_id)
        if not getattr(inputs_nchw_cuda, "is_cuda", False):
            raise PoseEngineError("PoseEngine.infer_gpu_tensor requires a CUDA tensor")
        if inputs_nchw_cuda.ndim != 4 or tuple(inputs_nchw_cuda.shape[1:]) != (3, INPUT_H, INPUT_W):
            raise PoseEngineError(
                f"Expected (N, 3, {INPUT_H}, {INPUT_W}) CUDA tensor, got {tuple(inputs_nchw_cuda.shape)}"
            )

        n = int(inputs_nchw_cuda.shape[0])
        dev = inputs_nchw_cuda.device
        expected_x, expected_y = POSE_MODEL.output_shapes
        xs_gpu, ys_gpu = [], []
        for start in range(0, n, MAX_BATCH):
            chunk = inputs_nchw_cuda[start : start + MAX_BATCH]
            c_len = int(chunk.shape[0])
            size = bucket_size(c_len)
            if c_len == size and chunk.is_contiguous() and chunk.dtype == torch.float32:
                batch_cuda = chunk
            else:
                batch_cuda = torch.zeros(
                    (size, 3, INPUT_H, INPUT_W), dtype=torch.float32, device=dev
                )
                batch_cuda[:c_len].copy_(chunk.to(dtype=torch.float32))
            out_x = torch.empty((size, *expected_x), dtype=torch.float32, device=dev)
            out_y = torch.empty((size, *expected_y), dtype=torch.float32, device=dev)
            run_ort_iobinding_cuda(
                self.session,
                self.input_name,
                self.output_names,
                batch_cuda,
                (out_x, out_y),
                device_id=self.device_id,
                producer_stream=producer_stream,
            )
            xs_gpu.append(out_x[:c_len])
            ys_gpu.append(out_y[:c_len])
        return torch.cat(xs_gpu, dim=0), torch.cat(ys_gpu, dim=0)


# ── circuit breaker ──────────────────────────────────────────────────────


class CircuitBreaker:
    """5 errors in 60 s → open; back-off 30 s doubling to 10 min; half-open probe."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._errors: deque[float] = deque()
        self.state = "closed"
        self.backoff_s = BREAKER_BACKOFF_S
        self.retry_at: float | None = None
        self.last_error: str | None = None
        self.opened = 0

    def allow(self) -> bool:
        if self.state == "open":
            if self.retry_at is not None and self._clock() >= self.retry_at:
                self.state = "half_open"
                return True
            return False
        return True

    def record_success(self) -> None:
        if self.state == "half_open":
            self.state = "closed"
            self.backoff_s = BREAKER_BACKOFF_S
            self._errors.clear()

    def record_error(self, message: str) -> None:
        now = self._clock()
        self.last_error = message[:300]
        if self.state == "half_open":
            self.backoff_s = min(self.backoff_s * 2, BREAKER_MAX_BACKOFF_S)
            self._open(now)
            return
        self._errors.append(now)
        while self._errors and now - self._errors[0] > BREAKER_WINDOW_S:
            self._errors.popleft()
        if len(self._errors) >= BREAKER_ERRORS:
            self._open(now)

    def _open(self, now: float) -> None:
        self.state = "open"
        self.opened += 1
        self.retry_at = now + self.backoff_s
        self._errors.clear()

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "backoff_s": self.backoff_s,
            "retry_in_s": None if self.retry_at is None or self.state != "open"
            else max(0.0, round(self.retry_at - self._clock(), 1)),
            "opened": self.opened,
        }


# ── worker ───────────────────────────────────────────────────────────────


@dataclass
class PoseJob:
    camera_id: int
    seq: int
    capture_ts: float
    keys: list[int]
    boxes: list[tuple[float, float, float, float]]
    inputs: np.ndarray  # (N, 256, 192, 3) float32 (empty when dispatched via GPURoiTensorBus)
    centers: np.ndarray  # (N, 2)
    scales: np.ndarray  # (N, 2)
    frame_bgr: np.ndarray | None = None


@dataclass
class PoseResult:
    camera_id: int
    seq: int
    capture_ts: float
    keys: list[int]
    boxes: list[tuple[float, float, float, float]]
    keypoints: np.ndarray  # (N, 17, 2)
    scores: np.ndarray  # (N, 17)
    pose_ms: float


@dataclass
class PoseCounters:
    crops_posed: int = 0
    dropped: dict[str, int] = field(default_factory=lambda: {"queue": 0, "error": 0, "budget": 0, "thermal": 0,
                                                             "stale": 0})
    pose_ms: deque = field(default_factory=lambda: deque(maxlen=256))
    posed_at: deque = field(default_factory=lambda: deque(maxlen=4096))


def build_job(
    camera_id: int,
    seq: int,
    capture_ts: float,
    frame_bgr: np.ndarray | None,
    items,
    *,
    use_gpu_bus: bool = False,
) -> PoseJob | None:
    """Build a PoseJob; skips CPU ``crop_input`` (``cv2.warpAffine``) when ``use_gpu_bus=True``."""
    keys, boxes, inputs, centers, scales = [], [], [], [], []
    for key, box in items:
        x1, y1, x2, y2 = box
        if x2 - x1 < 4 or y2 - y1 < 4:
            continue
        keys.append(key)
        boxes.append((float(x1), float(y1), float(x2), float(y2)))
        if use_gpu_bus:
            center, scale = bbox_center_scale(box)
            centers.append(center)
            scales.append(scale)
        else:
            if frame_bgr is None:
                raise ValueError("frame_bgr is required when use_gpu_bus=False")
            crop, center, scale = crop_input(frame_bgr, box)
            inputs.append(crop)
            centers.append(center)
            scales.append(scale)
    if not keys:
        return None
    if use_gpu_bus:
        empty_inputs = np.empty((0, INPUT_H, INPUT_W, 3), dtype=np.float32)
        return PoseJob(
            camera_id,
            int(seq),
            float(capture_ts),
            keys,
            boxes,
            empty_inputs,
            np.stack(centers),
            np.stack(scales),
            frame_bgr=frame_bgr,
        )
    return PoseJob(
        camera_id,
        int(seq),
        float(capture_ts),
        keys,
        boxes,
        np.stack(inputs),
        np.stack(centers),
        np.stack(scales),
    )


class PoseWorker:
    """Runs pose jobs on one thread; queue ≤ 2 batches with drop-oldest."""

    def __init__(
        self,
        engine: PoseEngine,
        *,
        gpu_bus: Any | None = None,
        clock: Callable[[], float] = time.monotonic,
        start: bool = True,
    ) -> None:
        self.engine = engine
        self.gpu_bus = gpu_bus
        self.breaker = CircuitBreaker(clock=clock)
        self.counters = PoseCounters()
        self._clock = clock
        self._queue: deque[PoseJob] = deque()
        self._results: dict[int, deque[PoseResult]] = {}
        self._lock = threading.Condition()
        self._stop = False
        self._thread: threading.Thread | None = None
        if start:
            self._thread = threading.Thread(target=self._run, name="pose-worker", daemon=True)
            self._thread.start()

    @property
    def running(self) -> bool:
        return self.breaker.state != "open"

    def submit(self, job: PoseJob) -> bool:
        with self._lock:
            dropped = False
            while len(self._queue) >= QUEUE_BATCHES:
                old = self._queue.popleft()
                self.counters.dropped["queue"] += len(old.keys)
                dropped = True
            self._queue.append(job)
            self._lock.notify()
        return not dropped

    def poll(self, camera_id: int) -> list[PoseResult]:
        with self._lock:
            results = self._results.pop(camera_id, None)
        return list(results) if results else []

    def run_once(self) -> bool:
        """Process one queued job synchronously (tests / start=False)."""
        with self._lock:
            if not self._queue:
                return False
            job = self._queue.popleft()
        self._process(job)
        return True

    def _run(self) -> None:
        while True:
            with self._lock:
                while not self._queue and not self._stop:
                    self._lock.wait(timeout=1.0)
                if self._stop:
                    return
                job = self._queue.popleft()
            self._process(job)

    def _process(self, job: PoseJob) -> None:
        if not self.breaker.allow():
            self.counters.dropped["error"] += len(job.keys)
            return
        started = time.perf_counter()
        try:
            gpu_frame = None
            if self.gpu_bus is not None and job.frame_bgr is None:
                try:
                    gpu_frame = self.gpu_bus.get_frame_rgb_gpu(
                        job.camera_id, expected_seq=job.seq
                    )
                except TypeError:
                    gpu_frame = self.gpu_bus.get_frame_rgb_gpu(job.camera_id)

            if self.gpu_bus is not None and (job.frame_bgr is not None or gpu_frame is not None):
                try:
                    keypoints, scores, _ = self.gpu_bus.run_pose_iobinding(
                        job.camera_id,
                        job.boxes,
                        self.engine,
                        frame_bgr=job.frame_bgr,
                        expected_seq=job.seq,
                    )
                except TypeError:
                    keypoints, scores, _ = self.gpu_bus.run_pose_iobinding(
                        job.camera_id,
                        job.boxes,
                        self.engine,
                        frame_bgr=job.frame_bgr,
                    )
            elif job.frame_bgr is None and job.inputs.shape[0] == 0:
                # Stale GPU-bus job whose camera was removed or whose frame slot rotated before execution.
                self.counters.dropped["queue"] += len(job.keys)
                return
            else:
                simcc_x, simcc_y = self.engine.infer(job.inputs)
                keypoints, scores = decode_simcc(simcc_x, simcc_y, job.centers, job.scales)
        except Exception as exc:  # ORT/CUDA runtime errors
            if (
                job.frame_bgr is None
                and job.inputs.shape[0] == 0
                and "ring slot" in str(exc).lower()
            ):
                self.counters.dropped["queue"] += len(job.keys)
                return
            self.counters.dropped["error"] += len(job.keys)
            self.breaker.record_error(str(exc).splitlines()[0] if str(exc) else exc.__class__.__name__)
            logger.warning("Pose inference failed: %s", self.breaker.last_error)
            return
        self.breaker.record_success()
        ms = (time.perf_counter() - started) * 1000.0
        now = self._clock()
        self.counters.crops_posed += len(job.keys)
        self.counters.pose_ms.append(ms)
        self.counters.posed_at.extend([now] * len(job.keys))
        result = PoseResult(job.camera_id, job.seq, job.capture_ts, job.keys, job.boxes, keypoints, scores, ms)
        with self._lock:
            queue = self._results.setdefault(job.camera_id, deque(maxlen=4))
            queue.append(result)

    def stop(self) -> None:
        with self._lock:
            self._stop = True
            self._lock.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=3)
