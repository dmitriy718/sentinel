"""Zero-Copy GPU ROI Tensor Bus, Prioritized CUDA Streams, and ORT ``IOBinding``.

Eliminates per-person CPU ``cv2.warpAffine`` crop loops and host-to-device ORT
copies on the inference hot path:

1. Requires a proven CUDA GPU (:func:`sentinel.inference.gpu.require_gpu`) on
   instantiation — never runs neural inference on CPU.
2. Allocates four prioritized CUDA streams:
   * ``P0``: critical YOLO detection & pinned host-to-device frame staging
   * ``P1``: ``RTMPose-t`` batched ``grid_sample`` ROI warp, ORT ``IOBinding``,
     and GPU SimCC keypoint decode
   * ``P2``: compliance-gate-checked ``FaceEngine`` ``160x160`` / ``112x112``
     ROI warps (registered with :class:`~.vram_ledger.VRAMLedger` for instant
     ``cudaMemsetAsync`` zeroization when a camera's face gate closes)
   * ``P3``: background forensics, shadow pilots, and online bandit updates
3. Implements ``rtmlib``-exact ``192x256`` pose affine ROI warping via
   ``torch.nn.functional.grid_sample(..., mode="bilinear", padding_mode="zeros",
   align_corners=False)`` with exact pixel-center alignment matching OpenCV
   ``cv2.warpAffine(..., cv2.INTER_LINEAR)`` and ImageNet normalization into
   contiguous FP32 CUDA bucket tensors ``(1, 2, 4, 8, 16)``.
4. Binds raw CUDA device pointers (``tensor.data_ptr()``) directly to ONNX
   Runtime ``session.io_binding()`` on ``"cuda"`` and decodes SimCC ``(B,17,384)``
   and ``(B,17,512)`` on GPU, transferring only ``(N, 17, 3)`` float32 scalars
   (204 bytes/person) back to host.
5. Exposes :func:`tap_yolo_neck` for zero-copy specialist GPU micro-heads.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Sequence

import numpy as np

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_FACE_ORT_P2,
    SLOT_RTMPOSE_ORT,
    VRAMLedger,
    get_default_vram_ledger,
)
from sentinel.inference.gpu import GPUInfo, require_gpu
from sentinel.patterns.pose import (
    BBOX_PADDING,
    BUCKETS,
    INPUT_H,
    INPUT_W,
    MAX_BATCH,
    MEAN,
    SIMCC_SPLIT,
    STD,
    bbox_center_scale,
    bucket_size,
)

logger = logging.getLogger("sentinel.gpu_runtime.tensor_bus")

STREAM_PRIORITIES = ("P0", "P1", "P2", "P3")
FACE_DET_SIZE = 160
FACE_ALIGN_SIZE = 112


# ── Pure PyTorch tensor geometry (device-agnostic; runs on cuda:0 in bus) ──


def build_pose_affine_theta(
    centers: Any,
    scales: Any,
    *,
    src_h: int,
    src_w: int,
    dst_h: int = INPUT_H,
    dst_w: int = INPUT_W,
    device: Any = None,
) -> Any:
    """Construct ``(B, 2, 3)`` ``affine_grid`` matrices matching ``cv2.warpAffine``.

    In ``sentinel.patterns.pose.warp_matrix``, destination pixel ``(u, v)`` maps
    to source pixel ``x = c_x + s_x * (u / W_out - 0.5)``. Under PyTorch
    ``align_corners=False``, target grid coordinate ``u_tilde in [-1, 1]``
    corresponds to ``u = ((u_tilde + 1) * W_out - 1) / 2`` and source normalized
    coordinate ``x_norm = (2 * x + 1) / W_in - 1``, yielding:

        x_norm(u_tilde) = (s_x / W_in) * u_tilde + (2 * c_x - s_x / W_out + 1) / W_in - 1
    """
    import torch  # noqa: PLC0415

    c_t = torch.as_tensor(centers, dtype=torch.float32, device=device).reshape(-1, 2)
    s_t = torch.as_tensor(scales, dtype=torch.float32, device=device).reshape(-1, 2)
    b = c_t.shape[0]
    w_in = float(src_w)
    h_in = float(src_h)
    w_out = float(dst_w)
    h_out = float(dst_h)

    cx, cy = c_t[:, 0], c_t[:, 1]
    sx, sy = s_t[:, 0], s_t[:, 1]

    theta = torch.zeros((b, 2, 3), dtype=torch.float32, device=c_t.device)
    theta[:, 0, 0] = sx / w_in
    theta[:, 0, 2] = (2.0 * cx - sx / w_out + 1.0) / w_in - 1.0
    theta[:, 1, 1] = sy / h_in
    theta[:, 1, 2] = (2.0 * cy - sy / h_out + 1.0) / h_in - 1.0
    return theta


def cv2_affine_to_grid_theta(
    matrices_2x3: Any,
    *,
    src_h: int,
    src_w: int,
    dst_h: int,
    dst_w: int,
    device: Any = None,
) -> Any:
    """Convert ``(B, 2, 3)`` forward OpenCV ``warpAffine`` matrices to ``affine_grid`` Theta."""
    import torch  # noqa: PLC0415

    m_np = np.asarray(matrices_2x3, dtype=np.float64).reshape(-1, 2, 3)
    b = m_np.shape[0]
    hom = np.zeros((b, 3, 3), dtype=np.float64)
    hom[:, :2, :] = m_np
    hom[:, 2, 2] = 1.0
    m_inv = np.linalg.inv(hom)

    t_dst = np.array(
        [
            [dst_w * 0.5, 0.0, (dst_w - 1.0) * 0.5],
            [0.0, dst_h * 0.5, (dst_h - 1.0) * 0.5],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    t_src_inv = np.array(
        [
            [2.0 / src_w, 0.0, 1.0 / src_w - 1.0],
            [0.0, 2.0 / src_h, 1.0 / src_h - 1.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    theta_hom = np.einsum("ij,bjk,kl->bil", t_src_inv, m_inv, t_dst)
    return torch.as_tensor(theta_hom[:, :2, :], dtype=torch.float32, device=device).contiguous()


def warp_pose_rois_tensor(
    frame_rgb_chw: Any,
    boxes: Sequence[Sequence[float]],
    *,
    bucket: int | None = None,
    out_buffer: Any = None,
    padding: float = BBOX_PADDING,
) -> tuple[Any, np.ndarray, np.ndarray, int]:
    """Warp ``N <= 16`` person boxes from RGB ``(3, H, W)`` tensor into bucketed NCHW FP32."""
    import torch  # noqa: PLC0415
    import torch.nn.functional as F  # noqa: PLC0415

    n = len(boxes)
    if n == 0:
        raise ValueError("warp_pose_rois_tensor requires at least one bounding box")
    if n > MAX_BATCH:
        raise ValueError(f"Single bucket call accepts at most {MAX_BATCH} boxes, got {n}")

    b_size = bucket_size(n) if bucket is None else int(bucket)
    if b_size not in BUCKETS or b_size < n:
        raise ValueError(f"Invalid bucket size {b_size} for {n} boxes")

    if frame_rgb_chw.ndim != 3 or frame_rgb_chw.shape[0] != 3:
        raise ValueError(f"Expected (3, H, W) RGB tensor, got {tuple(frame_rgb_chw.shape)}")

    dev = frame_rgb_chw.device
    _, src_h, src_w = frame_rgb_chw.shape
    frame_f32 = (
        frame_rgb_chw
        if frame_rgb_chw.dtype == torch.float32
        else frame_rgb_chw.to(dtype=torch.float32)
    )

    centers_list = []
    scales_list = []
    for box in boxes:
        c, s = bbox_center_scale(box, padding=padding)
        centers_list.append(c)
        scales_list.append(s)
    centers_np = np.stack(centers_list, axis=0).astype(np.float64)
    scales_np = np.stack(scales_list, axis=0).astype(np.float64)

    theta = build_pose_affine_theta(
        centers_np,
        scales_np,
        src_h=int(src_h),
        src_w=int(src_w),
        dst_h=INPUT_H,
        dst_w=INPUT_W,
        device=dev,
    )
    grid = F.affine_grid(theta, size=(n, 3, INPUT_H, INPUT_W), align_corners=False)
    expanded = frame_f32.unsqueeze(0).expand(n, -1, -1, -1)
    warped = F.grid_sample(
        expanded,
        grid,
        mode="bilinear",
        padding_mode="zeros",
        align_corners=False,
    )
    mean_t = torch.tensor(MEAN, dtype=torch.float32, device=dev).view(1, 3, 1, 1)
    std_t = torch.tensor(STD, dtype=torch.float32, device=dev).view(1, 3, 1, 1)
    normalized = (warped - mean_t) / std_t

    if out_buffer is not None:
        if tuple(out_buffer.shape) != (b_size, 3, INPUT_H, INPUT_W):
            raise ValueError(
                f"out_buffer shape {tuple(out_buffer.shape)} != ({b_size}, 3, {INPUT_H}, {INPUT_W})"
            )
        out_buffer.zero_()
        out_buffer[:n].copy_(normalized)
        return out_buffer, centers_np, scales_np, n

    if b_size == n:
        return normalized.contiguous(), centers_np, scales_np, n

    padded = torch.zeros((b_size, 3, INPUT_H, INPUT_W), dtype=torch.float32, device=dev)
    padded[:n].copy_(normalized)
    return padded, centers_np, scales_np, n


def decode_simcc_tensor(
    simcc_x: Any,
    simcc_y: Any,
    centers: np.ndarray,
    scales: np.ndarray,
    *,
    valid_n: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Decode SimCC ``(B, 17, 384)`` and ``(B, 17, 512)`` on GPU; copy only ``(N, 17, 3)``."""
    import torch  # noqa: PLC0415

    n = int(centers.shape[0] if valid_n is None else valid_n)
    sx = simcc_x[:n]
    sy = simcc_y[:n]
    _, k, _ = sx.shape
    dev = sx.device

    flat_x = sx.reshape(n * k, -1)
    flat_y = sy.reshape(n * k, -1)
    max_x, idx_x = torch.max(flat_x, dim=1)
    max_y, idx_y = torch.max(flat_y, dim=1)
    locs = torch.stack([idx_x, idx_y], dim=-1).to(dtype=torch.float32)
    vals = torch.minimum(max_x, max_y).to(dtype=torch.float32)
    neg_one = torch.full_like(locs, -1.0)
    locs = torch.where((vals <= 0.0).unsqueeze(-1), neg_one, locs)
    locs = locs.reshape(n, k, 2) / float(SIMCC_SPLIT)
    vals = vals.reshape(n, k)

    size_t = torch.tensor([float(INPUT_W), float(INPUT_H)], dtype=torch.float32, device=dev).view(
        1, 1, 2
    )
    c_t = torch.as_tensor(centers[:n], dtype=torch.float32, device=dev).view(n, 1, 2)
    s_t = torch.as_tensor(scales[:n], dtype=torch.float32, device=dev).view(n, 1, 2)
    kps = (locs / size_t) * s_t + c_t - 0.5 * s_t

    # Single compact D2H transfer: (N, 17, 3) = 204 bytes per person!
    packed_host = torch.cat([kps, vals.unsqueeze(-1)], dim=-1).detach().cpu().numpy()
    keypoints = packed_host[..., :2].astype(np.float64)
    scores = packed_host[..., 2].astype(np.float32)
    return keypoints, scores


def run_ort_iobinding_cuda(
    session: Any,
    input_name: str,
    output_names: Sequence[str],
    input_cuda: Any,
    output_cudas: Sequence[Any],
    *,
    device_id: int = 0,
    producer_stream: Any = None,
) -> Sequence[Any]:
    """Bind raw CUDA tensor pointers directly to ORT ``io_binding()`` with zero host copies."""
    import torch  # noqa: PLC0415

    if not getattr(input_cuda, "is_cuda", False):
        raise RuntimeError("ORT CUDA IOBinding requires a CUDA input tensor")
    if not input_cuda.is_contiguous():
        input_cuda = input_cuda.contiguous()

    # Ensure upstream CUDA stream writes are visible before ORT's compute stream reads them.
    if producer_stream is not None and hasattr(producer_stream, "synchronize"):
        producer_stream.synchronize()

    if not hasattr(session, "io_binding") or not hasattr(session, "run_with_iobinding"):
        raise RuntimeError("ORT session does not support CUDA io_binding()")

    binding = session.io_binding()
    np_in_dtype = np.float16 if input_cuda.dtype == torch.float16 else np.float32
    binding.bind_input(
        name=str(input_name),
        device_type="cuda",
        device_id=int(device_id),
        element_type=np_in_dtype,
        shape=tuple(int(d) for d in input_cuda.shape),
        buffer_ptr=int(input_cuda.data_ptr()),
    )
    for out_name, out_tensor in zip(output_names, output_cudas, strict=True):
        if not getattr(out_tensor, "is_cuda", False) or not out_tensor.is_contiguous():
            raise RuntimeError(f"Output buffer for {out_name!r} must be a contiguous CUDA tensor")
        np_out_dtype = np.float16 if out_tensor.dtype == torch.float16 else np.float32
        binding.bind_output(
            name=str(out_name),
            device_type="cuda",
            device_id=int(device_id),
            element_type=np_out_dtype,
            shape=tuple(int(d) for d in out_tensor.shape),
            buffer_ptr=int(out_tensor.data_ptr()),
        )

    if hasattr(binding, "synchronize_inputs"):
        binding.synchronize_inputs()
    session.run_with_iobinding(binding)
    if hasattr(binding, "synchronize_outputs"):
        binding.synchronize_outputs()
    else:
        torch.cuda.synchronize(int(device_id))
    return output_cudas


# ── Zero-Copy YOLO Neck Feature-Map Tap ───────────────────────────────────


@dataclass
class YoloNeckTap:
    """Zero-copy forward-hook handle exposing YOLO neck feature maps on GPU."""

    layer_ids: tuple[int, ...]
    features: dict[int, Any] = field(default_factory=dict)
    _handles: list[Any] = field(default_factory=list, repr=False)

    def clear(self) -> None:
        self.features.clear()

    def remove(self) -> None:
        for h in self._handles:
            try:
                h.remove()
            except Exception:
                pass
        self._handles.clear()
        self.features.clear()

    def __enter__(self) -> "YoloNeckTap":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.remove()


def _resolve_yolo_layers(model: Any) -> Any:
    """Locate the sequential layer container inside an Ultralytics YOLO or PyTorch module."""
    inner = getattr(model, "model", None)
    if inner is not None and hasattr(inner, "model"):
        return inner.model
    if inner is not None and hasattr(inner, "__getitem__"):
        return inner
    if hasattr(model, "__getitem__"):
        return model
    if hasattr(model, "children"):
        return list(model.children())
    raise TypeError(f"Cannot resolve indexed layers on model of type {type(model).__name__}")


def tap_yolo_neck(
    model: Any,
    layer_ids: Sequence[int] = (15, 18),
) -> YoloNeckTap:
    """Attach zero-copy forward hooks to YOLO neck layers (default ``(15, 18)``).

    Captured tensors are ``output.detach()`` views sharing the exact underlying
    CUDA ``data_ptr()`` with zero tensor cloning or host transfer.
    """
    layers = _resolve_yolo_layers(model)
    ids = tuple(int(i) for i in layer_ids)
    tap = YoloNeckTap(layer_ids=ids)
    for lid in ids:
        if lid < 0 or lid >= len(layers):
            tap.remove()
            raise IndexError(f"Layer index {lid} out of range for model with {len(layers)} layers")
        target = layers[lid]
        if not hasattr(target, "register_forward_hook"):
            tap.remove()
            raise TypeError(f"Layer {lid} ({type(target).__name__}) does not support forward hooks")

        def _make_hook(layer_idx: int):
            def _hook(_module: Any, _inputs: Any, output: Any) -> None:
                tensor = output[0] if isinstance(output, (tuple, list)) else output
                tap.features[layer_idx] = tensor.detach() if hasattr(tensor, "detach") else tensor

            return _hook

        tap._handles.append(target.register_forward_hook(_make_hook(lid)))
    return tap


# ── GPURoiTensorBus ───────────────────────────────────────────────────────


class GPURoiTensorBus:
    """GPU-only zero-copy frame ring, ``grid_sample`` ROI bus, and ORT ``IOBinding`` runner."""

    def __init__(
        self,
        *,
        device_index: int = 0,
        vram_ledger: VRAMLedger | None = None,
        max_cameras: int = 16,
    ) -> None:
        # Strict GPU-only contract: raises GPUUnavailableError when no CUDA GPU is usable.
        self.gpu_info: GPUInfo = require_gpu(int(device_index))
        self.device_index = int(device_index)
        self.max_cameras = max(1, int(max_cameras))
        self.vram_ledger = vram_ledger or get_default_vram_ledger(device_index=self.device_index)

        import torch  # noqa: PLC0415

        self._torch = torch
        self.device = torch.device(f"cuda:{self.device_index}")
        self.streams = self._allocate_prioritized_streams()

        # Thread safety across main inference loop and async PoseWorker thread.
        self._lock = threading.RLock()

        # Per-camera pinned host upload buffers & bounded 2-slot GPU RGB uint8 ring (seq, (3,H,W)).
        self._pinned_staging: OrderedDict[tuple[int, int, int], tuple[Any, Any]] = OrderedDict()
        self._gpu_frame_ring: dict[int, deque[tuple[int, Any]]] = {}
        self._mono_seq: dict[int, int] = {}
        # Pre-inference GPU privacy masks: camera_id -> ((H, W), uint8 tensor (1, H, W) in {0, 1})
        self._privacy_masks: dict[int, tuple[tuple[int, int], Any]] = {}

        # Static pre-allocated FP32 CUDA buckets for RTMPose-t (1, 2, 4, 8, 16)
        expected_x, expected_y = (17, 384), (17, 512)
        self._pose_in_buckets: dict[int, Any] = {}
        self._pose_out_x_buckets: dict[int, Any] = {}
        self._pose_out_y_buckets: dict[int, Any] = {}
        for b in BUCKETS:
            self._pose_in_buckets[b] = torch.zeros(
                (b, 3, INPUT_H, INPUT_W), dtype=torch.float32, device=self.device
            )
            self._pose_out_x_buckets[b] = torch.zeros(
                (b, *expected_x), dtype=torch.float32, device=self.device
            )
            self._pose_out_y_buckets[b] = torch.zeros(
                (b, *expected_y), dtype=torch.float32, device=self.device
            )
        # Reserve static pose bus arena (~22 MB) in ledger if not yet reserved.
        self.vram_ledger.reserve(SLOT_RTMPOSE_ORT, "tensor_bus_pose_buckets", 24)

        # Per-camera P2 face scratch buffers (allocated lazily on open gate & registered for wipe).
        self._p2_det_buffers: dict[int, Any] = {}
        self._p2_align_buffers: dict[int, Any] = {}
        self.vram_ledger.reserve(SLOT_FACE_ORT_P2, "tensor_bus_p2_ring", 24)

        self.last_pose_iobind_ms = 0.0
        self.last_bucket = 0
        self.frames_uploaded = 0
        self.pose_batches_bound = 0

    def _allocate_prioritized_streams(self) -> dict[str, Any]:
        torch = self._torch
        desired = {"P0": -3, "P1": -2, "P2": -1, "P3": 0}
        streams: dict[str, Any] = {}
        for name, prio in desired.items():
            try:
                streams[name] = torch.cuda.Stream(device=self.device, priority=prio)
            except Exception:
                fallback_prio = -1 if prio < 0 else 0
                try:
                    streams[name] = torch.cuda.Stream(device=self.device, priority=fallback_prio)
                except Exception:
                    streams[name] = torch.cuda.Stream(device=self.device)
        return streams

    @property
    def p0_stream(self) -> Any:
        return self.streams["P0"]

    @property
    def p1_stream(self) -> Any:
        return self.streams["P1"]

    @property
    def p2_stream(self) -> Any:
        return self.streams["P2"]

    @property
    def p3_stream(self) -> Any:
        return self.streams["P3"]

    def upload_frame_bgr(
        self, camera_id: int, frame_bgr: np.ndarray, *, seq: int | None = None
    ) -> Any:
        """Upload BGR ``uint8`` frame once via pinned DMA memory and permute to RGB ``(3,H,W)`` on GPU."""
        if frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3:
            raise ValueError(f"Expected HxWx3 BGR frame, got {frame_bgr.shape}")
        torch = self._torch
        cam = int(camera_id)
        h, w, _ = frame_bgr.shape
        key = (cam, h, w)
        src = np.ascontiguousarray(frame_bgr, dtype=np.uint8)
        with self._lock:
            entry = self._pinned_staging.get(key)
            if entry is None:
                while len(self._pinned_staging) >= self.max_cameras * 2:
                    _, (_, old_ev) = self._pinned_staging.popitem(last=False)
                    if old_ev is not None:
                        old_ev.synchronize()
                staging = torch.empty((h, w, 3), dtype=torch.uint8, pin_memory=True)
                dma_event = torch.cuda.Event()
                self._pinned_staging[key] = (staging, dma_event)
            else:
                staging, dma_event = entry
                self._pinned_staging.move_to_end(key)
                if dma_event is not None:
                    dma_event.synchronize()

            staging.numpy()[:] = src
            with torch.cuda.stream(self.p0_stream):
                gpu_bgr = staging.to(device=self.device, non_blocking=True)
                if dma_event is not None:
                    dma_event.record(self.p0_stream)
                # BGR -> RGB permutation completely on GPU.
                rgb_chw = gpu_bgr.permute(2, 0, 1)[[2, 1, 0]].contiguous()
                rgb_chw = self._apply_privacy_mask_unlocked(cam, rgb_chw)
            next_seq = (
                int(seq)
                if seq is not None
                else int(self._mono_seq.get(cam, 0)) + 1
            )
            self._mono_seq[cam] = max(next_seq, int(self._mono_seq.get(cam, 0)))
            slots = self._gpu_frame_ring.setdefault(cam, deque(maxlen=2))
            slots.append((next_seq, rgb_chw))
            self.frames_uploaded += 1
            return rgb_chw

    def set_camera_privacy_mask(
        self,
        camera_id: int,
        polygons: Sequence[Sequence[tuple[float, float]]],
        frame_hw: tuple[int, int],
    ) -> None:
        """Upload a rasterized GPU polygon mask zeroing masked pixels before inference/live."""
        import cv2

        torch = self._torch
        cam = int(camera_id)
        h, w = max(1, int(frame_hw[0])), max(1, int(frame_hw[1]))
        with self._lock:
            if not polygons:
                self._privacy_masks.pop(cam, None)
                return
            keep = np.ones((h, w), dtype=np.uint8)
            for poly in polygons:
                if len(poly) < 3:
                    continue
                pts = np.asarray(
                    [
                        [
                            int(round(px * w)) if 0.0 <= px <= 1.0 and 0.0 <= py <= 1.0 else int(round(px)),
                            int(round(py * h)) if 0.0 <= px <= 1.0 and 0.0 <= py <= 1.0 else int(round(py)),
                        ]
                        for px, py in poly
                    ],
                    dtype=np.int32,
                )
                cv2.fillPoly(keep, [pts], 0)
            mask_gpu = torch.from_numpy(keep).unsqueeze(0).to(device=self.device)
            if self.p0_stream is not None and hasattr(torch.cuda, "current_stream"):
                caller_stream = torch.cuda.current_stream(self.device)
                if caller_stream != self.p0_stream:
                    self.p0_stream.wait_stream(caller_stream)
            if hasattr(mask_gpu, "record_stream") and self.p0_stream is not None:
                mask_gpu.record_stream(self.p0_stream)
            self._privacy_masks[cam] = ((h, w), mask_gpu)

    def _apply_privacy_mask_unlocked(self, cam: int, rgb_chw: Any) -> Any:
        entry = self._privacy_masks.get(cam)
        if entry is None:
            return rgb_chw
        mask_hw, mask_gpu = entry
        _, fh, fw = rgb_chw.shape
        if mask_hw != (int(fh), int(fw)):
            torch = self._torch
            mask_resized = torch.nn.functional.interpolate(
                mask_gpu.unsqueeze(0).float(),
                size=(int(fh), int(fw)),
                mode="nearest",
            ).squeeze(0).to(dtype=rgb_chw.dtype)
            mask_gpu = mask_resized
        return (rgb_chw * mask_gpu).contiguous()

    def ingest_dlpack(
        self,
        camera_id: int,
        dlpack_surface: Any,
        *,
        pix_fmt: str = "nv12",
        height: int | None = None,
        width: int | None = None,
        seq: int | None = None,
    ) -> Any:
        """Convert a decoded CUDA DLPack surface to RGB uint8 and apply privacy masks on P0."""
        from sentinel.inference.zero_copy_decode import dlpack_surface_to_rgb_chw

        torch = self._torch
        cam = int(camera_id)
        with self._lock:
            caller_stream = (
                torch.cuda.current_stream(self.device)
                if self.p0_stream is not None and hasattr(torch.cuda, "current_stream")
                else None
            )
            if caller_stream is not None and caller_stream != self.p0_stream:
                self.p0_stream.wait_stream(caller_stream)
            if hasattr(dlpack_surface, "record_stream") and self.p0_stream is not None:
                dlpack_surface.record_stream(self.p0_stream)
            with torch.cuda.stream(self.p0_stream):
                rgb_chw = dlpack_surface_to_rgb_chw(
                    dlpack_surface, pix_fmt=pix_fmt, height=height, width=width
                )
                if rgb_chw.device != self.device:
                    rgb_chw = rgb_chw.to(device=self.device, non_blocking=True)
                rgb_chw = self._apply_privacy_mask_unlocked(cam, rgb_chw)
                if hasattr(rgb_chw, "record_stream") and self.p0_stream is not None:
                    rgb_chw.record_stream(self.p0_stream)
            if (
                not hasattr(dlpack_surface, "record_stream")
                and self.p0_stream is not None
                and hasattr(self.p0_stream, "synchronize")
            ):
                # Keep external DLPack producer surface valid until P0 finishes reading it.
                self.p0_stream.synchronize()
            next_seq = (
                int(seq)
                if seq is not None
                else int(self._mono_seq.get(cam, 0)) + 1
            )
            self._mono_seq[cam] = max(next_seq, int(self._mono_seq.get(cam, 0)))
            slots = self._gpu_frame_ring.setdefault(cam, deque(maxlen=2))
            slots.append((next_seq, rgb_chw))
            self.frames_uploaded += 1
            return rgb_chw

    def prepare_yolo_batch(
        self,
        camera_ids: Sequence[int],
        imgsz: int = 640,
        *,
        fp16: bool = False,
    ) -> Any:
        """Letterbox-resize the latest GPU frames for ``camera_ids`` into an NCHW batch."""
        torch = self._torch
        f_nn = torch.nn.functional
        size = int(imgsz)
        dtype = torch.float16 if fp16 else torch.float32
        with self._lock:
            out: list[Any] = []
            with torch.cuda.stream(self.p0_stream):
                for cam in camera_ids:
                    rgb_chw = self.get_frame_rgb_gpu(int(cam))
                    if rgb_chw is None:
                        raise RuntimeError(f"No GPU frame available for camera {cam}")
                    _, h, w = rgb_chw.shape
                    scale = min(size / max(1, int(h)), size / max(1, int(w)))
                    nh = max(1, int(round(h * scale)))
                    nw = max(1, int(round(w * scale)))
                    resized = f_nn.interpolate(
                        rgb_chw.unsqueeze(0).to(dtype=torch.float32),
                        size=(nh, nw),
                        mode="bilinear",
                        align_corners=False,
                    ).squeeze(0)
                    canvas = torch.full((3, size, size), 114.0, dtype=torch.float32, device=self.device)
                    pad_y = (size - nh) // 2
                    pad_x = (size - nw) // 2
                    canvas[:, pad_y : pad_y + nh, pad_x : pad_x + nw] = resized
                    out.append((canvas / 255.0).clamp_(0.0, 1.0).to(dtype=dtype))
                batch = torch.stack(out, dim=0).contiguous()
            if self.p0_stream is not None and hasattr(torch.cuda, "current_stream"):
                caller_stream = torch.cuda.current_stream(self.device)
                if caller_stream != self.p0_stream:
                    caller_stream.wait_stream(self.p0_stream)
                    if hasattr(batch, "record_stream"):
                        batch.record_stream(caller_stream)
            return batch

    def get_frame_rgb_gpu(
        self, camera_id: int, *, expected_seq: int | None = None
    ) -> Any | None:
        with self._lock:
            slots = self._gpu_frame_ring.get(int(camera_id))
            if not slots:
                return None
            if expected_seq is None:
                return slots[-1][1]
            target = int(expected_seq)
            for slot_seq, rgb_chw in reversed(slots):
                if slot_seq == target:
                    return rgb_chw
            return None

    def warp_pose_rois(
        self,
        camera_id: int,
        boxes: Sequence[Sequence[float]],
        *,
        frame_bgr: np.ndarray | None = None,
        expected_seq: int | None = None,
    ) -> tuple[Any, np.ndarray, np.ndarray, int]:
        """Warp ``N <= 16`` person ROIs on ``P1`` stream into a contiguous CUDA bucket tensor."""
        torch = self._torch
        cam = int(camera_id)
        with self._lock:
            if frame_bgr is not None:
                rgb_chw = self.upload_frame_bgr(cam, frame_bgr, seq=expected_seq)
            else:
                rgb_chw = self.get_frame_rgb_gpu(cam, expected_seq=expected_seq)
                if rgb_chw is None:
                    raise RuntimeError(f"No uploaded GPU frame in ring slot for camera {cam}")

            b_size = bucket_size(len(boxes))
            out_buf = self._pose_in_buckets[b_size]
            self.p1_stream.wait_stream(self.p0_stream)
            with torch.cuda.stream(self.p1_stream):
                batch_cuda, centers, scales, valid_n = warp_pose_rois_tensor(
                    rgb_chw,
                    boxes,
                    bucket=b_size,
                    out_buffer=out_buf,
                )
            self.last_bucket = b_size
            return batch_cuda, centers, scales, valid_n

    def run_pose_iobinding(
        self,
        camera_id: int,
        boxes: Sequence[Sequence[float]],
        pose_engine: Any,
        *,
        frame_bgr: np.ndarray | None = None,
        expected_seq: int | None = None,
    ) -> tuple[np.ndarray, np.ndarray, float]:
        """End-to-end GPU pose pipeline: upload -> ``grid_sample`` -> ORT ``IOBinding`` -> GPU SimCC decode."""
        if not boxes:
            return (
                np.zeros((0, 17, 2), dtype=np.float64),
                np.zeros((0, 17), dtype=np.float32),
                0.0,
            )
        torch = self._torch
        started = time.perf_counter()
        cam = int(camera_id)

        session = getattr(pose_engine, "session", pose_engine)
        input_name = getattr(pose_engine, "input_name", None) or session.get_inputs()[0].name
        output_names = getattr(pose_engine, "output_names", None) or [
            o.name for o in session.get_outputs()[:2]
        ]

        all_kps: list[np.ndarray] = []
        all_scores: list[np.ndarray] = []
        with self._lock:
            if frame_bgr is not None:
                self.upload_frame_bgr(cam, frame_bgr, seq=expected_seq)
            for start in range(0, len(boxes), MAX_BATCH):
                chunk = boxes[start : start + MAX_BATCH]
                batch_cuda, centers, scales, valid_n = self.warp_pose_rois(
                    cam, chunk, expected_seq=expected_seq
                )
                b_size = int(batch_cuda.shape[0])
                out_x = self._pose_out_x_buckets[b_size]
                out_y = self._pose_out_y_buckets[b_size]

                run_ort_iobinding_cuda(
                    session,
                    input_name,
                    output_names,
                    batch_cuda,
                    (out_x, out_y),
                    device_id=self.device_index,
                    producer_stream=self.p1_stream,
                )
                with torch.cuda.stream(self.p1_stream):
                    kps, scores = decode_simcc_tensor(
                        out_x,
                        out_y,
                        centers,
                        scales,
                        valid_n=valid_n,
                    )
                self.p1_stream.synchronize()
                all_kps.append(kps)
                all_scores.append(scores)
                self.pose_batches_bound += 1

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        self.last_pose_iobind_ms = elapsed_ms
        return np.concatenate(all_kps, axis=0), np.concatenate(all_scores, axis=0), elapsed_ms

    # ── P2 consent-gated face ROI warps (160x160 & 112x112) ───────────────

    def register_p2_scratch(
        self, camera_id: int, slot_label: str, array_or_tensor: Any
    ) -> None:
        """Register an active P2 biometric staging buffer so gate close zeroizes it."""
        with self._lock:
            self.vram_ledger.register_p2_buffer(int(camera_id), slot_label, array_or_tensor)

    def _ensure_p2_buffers(self, camera_id: int) -> tuple[Any, Any]:
        with self._lock:
            torch = self._torch
            cam = int(camera_id)
            det_buf = self._p2_det_buffers.get(cam)
            align_buf = self._p2_align_buffers.get(cam)
            if det_buf is None:
                det_buf = torch.zeros(
                    (MAX_BATCH, 3, FACE_DET_SIZE, FACE_DET_SIZE),
                    dtype=torch.float32,
                    device=self.device,
                )
                self._p2_det_buffers[cam] = det_buf
                self.vram_ledger.register_p2_buffer(cam, "p2_yunet_160", det_buf)
            if align_buf is None:
                align_buf = torch.zeros(
                    (MAX_BATCH, 3, FACE_ALIGN_SIZE, FACE_ALIGN_SIZE),
                    dtype=torch.float32,
                    device=self.device,
                )
                self._p2_align_buffers[cam] = align_buf
                self.vram_ledger.register_p2_buffer(cam, "p2_sface_112", align_buf)
            return det_buf, align_buf

    def warp_face_p2_head_rois(
        self,
        camera_id: int,
        head_regions: Sequence[tuple[int, int, int, int]],
        *,
        frame_bgr: np.ndarray | None = None,
    ) -> Any:
        """Consent-gated ``160x160`` BGR letterbox warp on ``P2`` stream for YuNet."""
        cam = int(camera_id)

        torch = self._torch
        import torch.nn.functional as F  # noqa: PLC0415

        with self._lock:
            if not self.vram_ledger.is_p2_gate_open(cam):
                self.vram_ledger.record_p2_kernel(cam, count=1)
            if frame_bgr is not None:
                rgb_chw = self.upload_frame_bgr(cam, frame_bgr)
            else:
                rgb_chw = self.get_frame_rgb_gpu(cam)
                if rgb_chw is None:
                    raise RuntimeError(f"No uploaded GPU frame in ring slot for camera {cam}")

            # Enforces fail-closed compliance gate and records kernel ONLY when a frame is ready.
            self.vram_ledger.record_p2_kernel(cam, count=1)
            det_buf, _ = self._ensure_p2_buffers(cam)
            n = min(len(head_regions), MAX_BATCH)
            if n == 0:
                return det_buf[:0]

            _, src_h, src_w = rgb_chw.shape
            matrices = []
            for x1, y1, x2, y2 in head_regions[:n]:
                rw = max(1.0, float(x2 - x1))
                rh = max(1.0, float(y2 - y1))
                scale = min(FACE_DET_SIZE / rw, FACE_DET_SIZE / rh)
                matrices.append(
                    [
                        [scale, 0.0, -float(x1) * scale],
                        [0.0, scale, -float(y1) * scale],
                    ]
                )
            self.p2_stream.wait_stream(self.p0_stream)
            with torch.cuda.stream(self.p2_stream):
                theta = cv2_affine_to_grid_theta(
                    matrices,
                    src_h=int(src_h),
                    src_w=int(src_w),
                    dst_h=FACE_DET_SIZE,
                    dst_w=FACE_DET_SIZE,
                    device=self.device,
                )
                grid = F.affine_grid(
                    theta, size=(n, 3, FACE_DET_SIZE, FACE_DET_SIZE), align_corners=False
                )
                # YuNet expects BGR 0..255 float32
                bgr_f32 = rgb_chw[[2, 1, 0]].to(dtype=torch.float32).unsqueeze(0).expand(n, -1, -1, -1)
                warped = F.grid_sample(
                    bgr_f32, grid, mode="bilinear", padding_mode="zeros", align_corners=False
                )
                det_buf.zero_()
                det_buf[:n].copy_(warped)
            return det_buf[:n]

    def warp_face_p2_aligned_112(
        self,
        camera_id: int,
        umeyama_matrices_2x3: Sequence[np.ndarray],
        *,
        frame_bgr: np.ndarray | None = None,
    ) -> Any:
        """Consent-gated ``112x112`` RGB ArcFace similarity warp on ``P2`` stream for SFace."""
        cam = int(camera_id)

        torch = self._torch
        import torch.nn.functional as F  # noqa: PLC0415

        with self._lock:
            if not self.vram_ledger.is_p2_gate_open(cam):
                self.vram_ledger.record_p2_kernel(cam, count=1)
            if frame_bgr is not None:
                rgb_chw = self.upload_frame_bgr(cam, frame_bgr)
            else:
                rgb_chw = self.get_frame_rgb_gpu(cam)
                if rgb_chw is None:
                    raise RuntimeError(f"No uploaded GPU frame in ring slot for camera {cam}")

            # Enforces fail-closed compliance gate and records kernel ONLY when a frame is ready.
            self.vram_ledger.record_p2_kernel(cam, count=1)
            _, align_buf = self._ensure_p2_buffers(cam)
            n = min(len(umeyama_matrices_2x3), MAX_BATCH)
            if n == 0:
                return align_buf[:0]

            _, src_h, src_w = rgb_chw.shape
            self.p2_stream.wait_stream(self.p0_stream)
            with torch.cuda.stream(self.p2_stream):
                theta = cv2_affine_to_grid_theta(
                    umeyama_matrices_2x3[:n],
                    src_h=int(src_h),
                    src_w=int(src_w),
                    dst_h=FACE_ALIGN_SIZE,
                    dst_w=FACE_ALIGN_SIZE,
                    device=self.device,
                )
                grid = F.affine_grid(
                    theta, size=(n, 3, FACE_ALIGN_SIZE, FACE_ALIGN_SIZE), align_corners=False
                )
                rgb_f32 = rgb_chw.to(dtype=torch.float32).unsqueeze(0).expand(n, -1, -1, -1)
                warped = F.grid_sample(
                    rgb_f32, grid, mode="bilinear", padding_mode="zeros", align_corners=False
                )
                align_buf.zero_()
                align_buf[:n].copy_(warped)
            return align_buf[:n]

    def on_face_gate_decision(self, camera_id: int, gate_open: bool):
        """Propagate gate state to ledger, triggering ``cudaMemsetAsync`` wipe on ``P2`` stream."""
        with self._lock:
            return self.vram_ledger.on_face_gate_decision(
                int(camera_id),
                bool(gate_open),
                p2_stream=self.p2_stream,
            )

    def forget_camera(self, camera_id: int) -> None:
        cam = int(camera_id)
        with self._lock:
            self._gpu_frame_ring.pop(cam, None)
            self._mono_seq.pop(cam, None)
            for key in [k for k in self._pinned_staging if k[0] == cam]:
                _, ev = self._pinned_staging.pop(key)
                if ev is not None:
                    ev.synchronize()
            self.vram_ledger.unregister_p2_camera(cam, p2_stream=self.p2_stream)
            self._p2_det_buffers.pop(cam, None)
            self._p2_align_buffers.pop(cam, None)

    def shutdown(self) -> None:
        with self._lock:
            self.vram_ledger.zeroize_all_p2(reason="bus_shutdown", p2_stream=self.p2_stream)
            self._gpu_frame_ring.clear()
            self._mono_seq.clear()
            for _, ev in self._pinned_staging.values():
                if ev is not None:
                    ev.synchronize()
            self._pinned_staging.clear()
            self._p2_det_buffers.clear()
            self._p2_align_buffers.clear()
            self.vram_ledger.release(SLOT_RTMPOSE_ORT, "tensor_bus_pose_buckets")
            self.vram_ledger.release(SLOT_FACE_ORT_P2, "tensor_bus_p2_ring")
