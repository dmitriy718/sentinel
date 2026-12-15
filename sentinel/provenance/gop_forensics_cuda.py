"""ORT-CUDA 8x8 DCT Double-Quantization & Splice Forensic Head.

Executes 100% on GPU (`cuda:0`, optional `P3` CUDA stream):
1. Extracts BT.601 luma plane ``Y`` on GPU and computes 64-bit perceptual ``dHash64(Y)``.
2. Applies batched orthonormal 8x8 2D DCT ``D = C_8 @ Y_8x8 @ C_8^T`` via ``torch.matmul`` on CUDA.
3. Extracts a ``(B, 96)`` FP16 forensic feature vector combining 64 subband quantization-comb
   energies, Benford-law first-digit divergence histograms, spatial quadrant splice divergence,
   inter-GOP ``delta_QP``, and ``CLOCK_MONOTONIC_RAW`` PTS clock-skew residuals.
4. Evaluates ``gop_forensics_fp16.onnx`` on ONNX Runtime ``CUDAExecutionProvider``
   (``gpu_mem_limit = 25 MB``, ``kSameAsRequested``, ``session.disable_cpu_ep_fallback = "1"``).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import hashlib
import hmac
import json
import logging
import math
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from sentinel.inference.gpu import GPUInfo, require_gpu

logger = logging.getLogger("sentinel.provenance.gop_forensics_cuda")

FEATURE_DIM = 96
MODEL_FILENAME = "gop_forensics_fp16.onnx"
MANIFEST_FILENAME = "gop_forensics_manifest.json"
DEFAULT_ORT_MEM_LIMIT_MB = 25
MAX_SAMPLED_BLOCKS = 1024
BUCKETS: tuple[int, ...] = (1, 2, 4, 8, 16)


class GOPForensicsError(RuntimeError):
    """Raised when the ORT-CUDA GOP forensic engine cannot initialize or verify."""


@dataclass(frozen=True)
class GOPForensicScore:
    """Per-GOP forensic splice / double-quantization verdict."""

    splice_probability: float
    dhash64: int
    qp_hint: float
    delta_qp: float
    pts_skew_ms: float
    provider: str = "CUDAExecutionProvider"


def bucket_batch_size(n: int) -> int:
    for b in BUCKETS:
        if n <= b:
            return b
    return BUCKETS[-1]


def build_orthonormal_dct8_matrix(
    device: torch.device,
    dtype: torch.dtype = torch.float32,
) -> torch.Tensor:
    """Construct exact 8x8 orthonormal DCT-II matrix ``C_8`` (``C_8 @ C_8^T = I_8``)."""
    u = torch.arange(8, device=device, dtype=torch.float64).unsqueeze(1)
    x = torch.arange(8, device=device, dtype=torch.float64).unsqueeze(0)
    alpha = torch.full((8, 1), math.sqrt(2.0 / 8.0), device=device, dtype=torch.float64)
    alpha[0, 0] = math.sqrt(1.0 / 8.0)
    c8 = alpha * torch.cos((math.pi * (2.0 * x + 1.0) * u) / 16.0)
    return c8.to(dtype=dtype).contiguous()


def qp_to_quant_step(qp_hint: float) -> float:
    """Approximate H.264/HEVC DCT luma quantization step size from slice ``QP``."""
    clamped_qp = max(4.0, min(51.0, float(qp_hint)))
    return max(0.75, 0.625 * (2.0 ** ((clamped_qp - 4.0) / 6.0)))


class _CUDAWorkspace:
    """Cached constant basis tensors (<4 KB VRAM) on a specific CUDA device."""

    def __init__(self, device: torch.device) -> None:
        self.device = device
        self.c8 = build_orthonormal_dct8_matrix(device, torch.float32)
        self.c8_t = self.c8.transpose(0, 1).contiguous()
        digits = torch.arange(1, 10, device=device, dtype=torch.float32)
        self.benford_prior = torch.log10(1.0 + 1.0 / digits)
        self.comb_periods = torch.tensor(
            [1.5, 2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0],
            device=device,
            dtype=torch.float32,
        )
        self.bit_weights32 = (
            torch.tensor(1, device=device, dtype=torch.int64)
            << torch.arange(32, device=device, dtype=torch.int64)
        )
        self.digit_bins = torch.arange(9, device=device, dtype=torch.int64).unsqueeze(0)
        self.quad_bins = torch.arange(4, device=device, dtype=torch.int64).unsqueeze(1)
        self.quad_scales = torch.tensor([1.0, 4.0, 2.0, 2.0], device=device, dtype=torch.float32)
        self.zeros8 = torch.zeros((8,), device=device, dtype=torch.float32)
        self.zeros4 = torch.zeros((4,), device=device, dtype=torch.float32)
        self.zero_scalar = torch.zeros((), device=device, dtype=torch.float32)


def _to_luma_tensor(
    frame_or_luma: np.ndarray | torch.Tensor,
    device: torch.device,
) -> torch.Tensor:
    """Convert BGR ``(H, W, 3)`` or grayscale ``(H, W)`` input into ``float32`` luma ``[0, 255]`` on ``device``."""
    if isinstance(frame_or_luma, np.ndarray):
        t = torch.as_tensor(frame_or_luma, device=device)
    else:
        t = frame_or_luma.to(device=device)

    if t.ndim == 3 and t.shape[-1] == 3:
        tf = t.to(dtype=torch.float32)
        # BGR -> ITU-R BT.601 luma Y
        return 0.114 * tf[..., 0] + 0.587 * tf[..., 1] + 0.299 * tf[..., 2]
    if t.ndim == 2:
        return t.to(dtype=torch.float32)
    raise ValueError(f"Expected (H, W) or (H, W, 3) frame, got shape {tuple(t.shape)}")


def _compute_dhash64_words(
    luma_2d: torch.Tensor,
    workspace: _CUDAWorkspace,
) -> torch.Tensor:
    """Compute packed ``(2,)`` int64 ``[lo32, hi32]`` dHash tensor on GPU without host sync."""
    small = F.interpolate(
        luma_2d.unsqueeze(0).unsqueeze(0),
        size=(8, 9),
        mode="bilinear",
        align_corners=False,
    )[0, 0]
    bits = (small[:, 1:] > small[:, :-1]).reshape(2, 32).to(dtype=torch.int64)
    return (bits * workspace.bit_weights32.unsqueeze(0)).sum(dim=1)


def _unpack_dhash64_words(words: Sequence[int]) -> int:
    lo = int(words[0]) & 0xFFFFFFFF
    hi = int(words[1]) & 0xFFFFFFFF
    return ((hi << 32) | lo) & ((1 << 64) - 1)


def compute_dhash64_tensor(
    luma_2d: torch.Tensor,
    workspace: _CUDAWorkspace,
) -> int:
    """Compute 64-bit unsigned horizontal gradient perceptual hash ``dHash64(Y)``."""
    return _unpack_dhash64_words(_compute_dhash64_words(luma_2d, workspace).tolist())


def _extract_single_gop_features_nosync(
    frame_or_luma: np.ndarray | torch.Tensor,
    *,
    qp_hint: float = 26.0,
    prev_qp_hint: float | None = None,
    pts_s: float = 0.0,
    prev_pts_s: float | None = None,
    monotonic_pts_ns: int = 0,
    prev_monotonic_pts_ns: int | None = None,
    workspace: _CUDAWorkspace,
) -> tuple[torch.Tensor, torch.Tensor, float, float]:
    """Sync-free GPU feature extraction returning ``(vec96, dhash_words2, delta_qp, skew_ms)``."""
    dev = workspace.device
    y = _to_luma_tensor(frame_or_luma, dev)
    h, w = int(y.shape[0]), int(y.shape[1])
    if h < 16 or w < 16:
        y = F.interpolate(
            y.unsqueeze(0).unsqueeze(0),
            size=(max(16, h), max(16, w)),
            mode="bilinear",
            align_corners=False,
        )[0, 0]
        h, w = int(y.shape[0]), int(y.shape[1])

    dhash_words = _compute_dhash64_words(y, workspace)

    h8 = (h // 8) * 8
    w8 = (w // 8) * 8
    y_crop = y[:h8, :w8]
    bh = h8 // 8
    bw = w8 // 8

    # 8x8 aligned vs (4,4) interior shifted-grid discontinuity ratio
    b_h = (
        (y_crop[:, 7 : w8 - 1 : 8] - y_crop[:, 8:w8:8]).abs().mean()
        if bw > 1
        else workspace.zero_scalar
    )
    b_v = (
        (y_crop[7 : h8 - 1 : 8, :] - y_crop[8:h8:8, :]).abs().mean()
        if bh > 1
        else workspace.zero_scalar
    )
    in_h = (y_crop[:, 3:w8:8] - y_crop[:, 4:w8:8]).abs().mean()
    in_v = (y_crop[3:h8:8, :] - y_crop[4:h8:8, :]).abs().mean()
    grid_ratio = (b_h + b_v) / (in_h + in_v + 1e-3)
    shifted_ratio = (in_h + in_v) / (b_h + b_v + 1e-3)

    # Partition into (bh, bw, 8, 8) centered macroblocks
    grid_blocks = (y_crop - 128.0).reshape(bh, 8, bw, 8).permute(0, 2, 1, 3).contiguous()

    # Assign quadrant labels 0..3 so localized regional splices are captured
    mid_r = max(1, bh // 2)
    mid_c = max(1, bw // 2)
    row_q = (torch.arange(bh, device=dev) >= mid_r).to(torch.int64).unsqueeze(1)
    col_q = (torch.arange(bw, device=dev) >= mid_c).to(torch.int64).unsqueeze(0)
    quad_ids = (row_q * 2 + col_q).reshape(-1)
    flat_blocks = grid_blocks.reshape(bh * bw, 8, 8)

    total_blocks = flat_blocks.shape[0]
    if total_blocks > MAX_SAMPLED_BLOCKS:
        idx = torch.linspace(
            0, total_blocks - 1, steps=MAX_SAMPLED_BLOCKS, device=dev
        ).to(torch.int64)
        flat_blocks = flat_blocks.index_select(0, idx)
        quad_ids = quad_ids.index_select(0, idx)

    # Batched orthonormal 2D 8x8 DCT: D = C_8 @ Y_8x8 @ C_8^T
    dct = torch.matmul(torch.matmul(workspace.c8, flat_blocks), workspace.c8_t)
    ac = dct.reshape(-1, 64)[:, 1:].abs()  # (N_blocks, 63)
    flat_ac = ac.reshape(-1)

    q_exp = qp_to_quant_step(qp_hint)
    active_mask = (ac > 0.5).to(torch.float32)
    active_counts = active_mask.sum(dim=0) + 1.0

    # Dims 0..63: blockiness excess + 63 AC-subband sub-harmonic quantization comb energies
    subband_comb = (torch.cos((math.pi / q_exp) * ac) * active_mask).sum(dim=0) / active_counts
    f_0_63 = torch.cat([(grid_ratio - 1.0).unsqueeze(0), subband_comb], dim=0)

    # Dims 64..75: Benford's law first-digit divergence (9) + KL + L1 + sparsity (3) — zero host sync
    nz_mask = (flat_ac >= 1.0).to(torch.float32)
    nz_count = nz_mask.sum()
    denom_nz = nz_count + 1e-6
    safe_ac = torch.clamp(flat_ac, min=1.0)
    log10_nz = torch.log10(safe_ac)
    mantissa = torch.pow(10.0, log10_nz - torch.floor(log10_nz + 1e-6))
    digits = torch.clamp(torch.floor(mantissa).to(torch.int64), 1, 9) - 1
    hist = ((digits.unsqueeze(1) == workspace.digit_bins).to(torch.float32) * nz_mask.unsqueeze(1)).sum(dim=0)
    emp_p = torch.where(nz_count >= 8.0, hist / denom_nz, workspace.benford_prior)
    benford_diff = (emp_p - workspace.benford_prior) * 5.0
    kl_div = (emp_p * torch.log((emp_p + 1e-6) / workspace.benford_prior)).sum().unsqueeze(0)
    l1_div = (emp_p - workspace.benford_prior).abs().sum().unsqueeze(0)
    sparsity = (ac < 0.5).to(torch.float32).mean().unsqueeze(0)
    f_64_75 = torch.cat([benford_diff, kl_div, l1_div, sparsity], dim=0)

    # Dims 76..83: Multi-scale Fourier comb spectrum across 8 canonical step periods — zero host sync
    comb_mask = (flat_ac > 0.75).to(torch.float32)
    comb_count = comb_mask.sum()
    phases = (2.0 * math.pi) * flat_ac.unsqueeze(1) / workspace.comb_periods.unsqueeze(0)
    comb_mean = (torch.cos(phases) * comb_mask.unsqueeze(1)).sum(dim=0) / (comb_count + 1e-6)
    f_76_83 = torch.where(comb_count >= 4.0, comb_mean, workspace.zeros8)

    # Dims 84..87: Expected-QP lattice coherence, fractional residual mean/std, shifted-grid excess
    scaled_ac = flat_ac / q_exp
    frac_err = (scaled_ac - torch.round(scaled_ac)).abs()
    lat_coh_raw = (torch.cos((2.0 * math.pi) * scaled_ac) * nz_mask).sum() / denom_nz
    f_mean_scalar = (frac_err * nz_mask).sum() / denom_nz
    f_std_raw = (
        (((frac_err - f_mean_scalar).square() * nz_mask).sum() / denom_nz)
        .clamp_min(0.0)
        .sqrt()
        * 4.0
    )
    use_nz4 = nz_count >= 4.0
    lat_coh = torch.where(use_nz4, lat_coh_raw, workspace.zero_scalar)
    frac_mean = torch.where(use_nz4, f_mean_scalar * 4.0, workspace.zero_scalar)
    frac_std = torch.where(use_nz4, f_std_raw, workspace.zero_scalar)
    f_84_87 = torch.stack([lat_coh, frac_mean, frac_std, shifted_ratio - 1.0])

    # Dims 88..91: Spatial quadrant splice divergence via single (4, N) @ (N, 4) GEMM — zero host sync
    block_active_denom = active_mask.sum(dim=1) + 1.0
    block_log_e = torch.log1p(ac).mean(dim=1)
    block_sparse = (ac < 0.5).to(torch.float32).mean(dim=1)
    block_lat = (torch.cos((2.0 * math.pi / q_exp) * ac) * active_mask).sum(dim=1) / block_active_denom
    block_beat = (torch.cos((math.pi / q_exp) * ac) * active_mask).sum(dim=1) / block_active_denom
    block_stats = torch.stack([block_log_e, block_sparse, block_lat, block_beat], dim=0)  # (4, N)
    q_masks = (quad_ids.unsqueeze(0) == workspace.quad_bins).to(torch.float32)  # (4, N)
    q_counts = q_masks.sum(dim=1)  # (4,)
    q_valid = q_counts > 0.0
    q_means = torch.matmul(block_stats, q_masks.transpose(0, 1)) / (q_counts.unsqueeze(0) + 1e-6)
    neg_inf = torch.full_like(q_means, -1e9)
    pos_inf = torch.full_like(q_means, 1e9)
    q_max = torch.where(q_valid.unsqueeze(0), q_means, neg_inf).max(dim=1).values
    q_min = torch.where(q_valid.unsqueeze(0), q_means, pos_inf).min(dim=1).values
    f_88_91 = torch.where(
        q_valid.sum() >= 2,
        (q_max - q_min) * workspace.quad_scales,
        workspace.zeros4,
    )

    # Dims 92..95: QP level, |delta_QP|, signed delta_QP, CLOCK_MONOTONIC_RAW PTS-jitter skew
    delta_qp = float(qp_hint - prev_qp_hint) if prev_qp_hint is not None else 0.0
    if prev_pts_s is not None and prev_monotonic_pts_ns is not None:
        stream_dt = float(pts_s) - float(prev_pts_s)
        mono_dt = (int(monotonic_pts_ns) - int(prev_monotonic_pts_ns)) * 1e-9
        skew_ms = abs(stream_dt - mono_dt) * 1000.0
    else:
        skew_ms = 0.0

    f_92_95 = torch.tensor(
        [
            (float(qp_hint) - 26.0) / 15.0,
            abs(delta_qp) / 12.0,
            delta_qp / 12.0,
            math.log1p(skew_ms) / 5.0,
        ],
        device=dev,
        dtype=torch.float32,
    )

    vec = torch.cat([f_0_63, f_64_75, f_76_83, f_84_87, f_88_91, f_92_95], dim=0)
    vec = torch.nan_to_num(vec, nan=0.0, posinf=5.0, neginf=-5.0)
    vec = torch.clamp(vec, -10.0, 10.0)
    assert vec.shape == (FEATURE_DIM,)
    return vec, dhash_words, delta_qp, skew_ms


def extract_single_gop_features_tensor(
    frame_or_luma: np.ndarray | torch.Tensor,
    *,
    qp_hint: float = 26.0,
    prev_qp_hint: float | None = None,
    pts_s: float = 0.0,
    prev_pts_s: float | None = None,
    monotonic_pts_ns: int = 0,
    prev_monotonic_pts_ns: int | None = None,
    workspace: _CUDAWorkspace,
) -> tuple[torch.Tensor, int, float, float]:
    """Extract ``(96,)`` FP32 forensic feature vector + ``(dhash64, delta_qp, skew_ms)`` on ``workspace.device``."""
    vec, dhash_words, delta_qp, skew_ms = _extract_single_gop_features_nosync(
        frame_or_luma,
        qp_hint=qp_hint,
        prev_qp_hint=prev_qp_hint,
        pts_s=pts_s,
        prev_pts_s=prev_pts_s,
        monotonic_pts_ns=monotonic_pts_ns,
        prev_monotonic_pts_ns=prev_monotonic_pts_ns,
        workspace=workspace,
    )
    return vec, _unpack_dhash64_words(dhash_words.tolist()), delta_qp, skew_ms


class GOPForensicsResidualMLP(nn.Module):
    """96-dim -> FP16 Residual MLP forensic classifier (exports pure 2D Gemm/Relu/Add/Sigmoid ONNX)."""

    def __init__(self, in_features: int = FEATURE_DIM, hidden_dim: int = 64) -> None:
        super().__init__()
        self.stem = nn.Linear(in_features, hidden_dim)
        self.res1 = nn.Linear(hidden_dim, hidden_dim)
        self.res2 = nn.Linear(hidden_dim, hidden_dim)
        self.head = nn.Linear(hidden_dim, 1)

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        h = torch.relu(self.stem(features))
        r = torch.relu(self.res1(h))
        h = torch.relu(h + self.res2(r))
        return torch.sigmoid(self.head(h))


def verify_gop_forensics_artifact(model_path: str | Path) -> str:
    """Verify pinned SHA-256 sidecar or JSON manifest for ``gop_forensics_fp16.onnx``."""
    target = Path(model_path)
    if not target.is_file():
        raise GOPForensicsError(f"GOP forensics ONNX model not found: {target}")

    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    sha_sidecar = target.with_suffix(f"{target.suffix}.sha256")
    manifest_file = target.parent / MANIFEST_FILENAME

    expected: str | None = None
    if sha_sidecar.is_file():
        parts = sha_sidecar.read_text(encoding="ascii").strip().split()
        if parts:
            expected = parts[0].lower()
    elif manifest_file.is_file():
        data = json.loads(manifest_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("sha256"):
            expected = str(data["sha256"]).lower()

    if not expected:
        raise GOPForensicsError(f"Missing SHA-256 manifest for GOP forensics model: {target}")
    if not hmac.compare_digest(expected, actual):
        raise GOPForensicsError(
            f"GOP forensics ONNX SHA-256 mismatch (expected {expected}, got {actual})"
        )
    return actual


class GOPForensicsCUDA:
    """GPU-only 8x8 DCT + ORT ``CUDAExecutionProvider`` GOP double-quantization & splice scorer."""

    def __init__(
        self,
        model_path: str | Path,
        *,
        device_id: int = 0,
        gpu_mem_limit_mb: int = DEFAULT_ORT_MEM_LIMIT_MB,
        cuda_stream: torch.cuda.Stream | None = None,
        verify_manifest: bool = True,
        session_factory: Callable[[Path], Any] | None = None,
        vram_ledger: Any | None = None,
    ) -> None:
        self.model_path = Path(model_path)
        self.device_id = int(device_id)
        self.gpu_mem_limit_mb = int(gpu_mem_limit_mb)
        self._vram_ledger = vram_ledger
        if vram_ledger is not None:
            from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT  # noqa: PLC0415

            vram_ledger.reserve(SLOT_RISK_FORENSIC_ORT, "gop_forensics", self.gpu_mem_limit_mb)

        try:
            # Enforce GPU-only execution unless a unit-test mock session_factory is injected
            if session_factory is None:
                self.gpu: GPUInfo | None = require_gpu(self.device_id)
                self.device = torch.device(f"cuda:{self.device_id}")
            else:
                self.gpu = None
                self.device = (
                    torch.device(f"cuda:{self.device_id}")
                    if torch.cuda.is_available()
                    else torch.device("cpu")
                )

            if verify_manifest:
                self.model_sha256 = verify_gop_forensics_artifact(self.model_path)
            else:
                self.model_sha256 = (
                    hashlib.sha256(self.model_path.read_bytes()).hexdigest()
                    if self.model_path.is_file()
                    else "0" * 64
                )

            self._stream = cuda_stream
            if self._stream is None and self.device.type == "cuda":
                self._stream = torch.cuda.Stream(device=self.device)
            self._workspace = _CUDAWorkspace(self.device)

            if session_factory is not None:
                self.session = session_factory(self.model_path)
            else:
                try:
                    import onnxruntime as ort  # noqa: PLC0415
                except ImportError as exc:
                    raise GOPForensicsError(
                        "onnxruntime-gpu is not installed in the inference runtime"
                    ) from exc

                sess_options = ort.SessionOptions()
                sess_options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
                sess_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                provider_options = {
                    "device_id": str(self.device_id),
                    "gpu_mem_limit": str(self.gpu_mem_limit_mb * 1024 * 1024),
                    "arena_extend_strategy": "kSameAsRequested",
                }
                try:
                    self.session = ort.InferenceSession(
                        str(self.model_path),
                        sess_options=sess_options,
                        providers=[("CUDAExecutionProvider", provider_options)],
                    )
                except Exception as exc:
                    raise GOPForensicsError(
                        f"Failed to initialize ORT CUDAExecutionProvider session: {exc}"
                    ) from exc

            providers = list(self.session.get_providers())
            if not providers or providers[0] != "CUDAExecutionProvider":
                raise GOPForensicsError(
                    f"GOPForensicsCUDA requires CUDAExecutionProvider, got {providers!r}"
                )
            self.provider = providers[0]
            self.input_name = self.session.get_inputs()[0].name
            self.output_name = self.session.get_outputs()[0].name

            # Pre-allocate static bucketed FP16 device buffers (<6 KB total VRAM) for zero-copy IOBinding
            self._input_buffers: dict[int, torch.Tensor] = {
                b: torch.zeros((b, FEATURE_DIM), device=self.device, dtype=torch.float16)
                for b in BUCKETS
            }
            self._output_buffers: dict[int, torch.Tensor] = {
                b: torch.zeros((b, 1), device=self.device, dtype=torch.float16)
                for b in BUCKETS
            }
            self._supports_iobinding = (
                self.device.type == "cuda" and hasattr(self.session, "io_binding")
            )
            self._io_bindings: dict[int, Any] = {}
            if self._supports_iobinding:
                for b in BUCKETS:
                    binding = self.session.io_binding()
                    binding.bind_input(
                        name=self.input_name,
                        device_type="cuda",
                        device_id=self.device_id,
                        element_type=np.float16,
                        shape=(b, FEATURE_DIM),
                        buffer_ptr=self._input_buffers[b].data_ptr(),
                    )
                    binding.bind_output(
                        name=self.output_name,
                        device_type="cuda",
                        device_id=self.device_id,
                        element_type=np.float16,
                        shape=(b, 1),
                        buffer_ptr=self._output_buffers[b].data_ptr(),
                    )
                    self._io_bindings[b] = binding
            self._probe_session()
        except Exception:
            if vram_ledger is not None:
                from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT  # noqa: PLC0415

                vram_ledger.release(SLOT_RISK_FORENSIC_ORT, "gop_forensics")
            raise

    def _probe_session(self) -> None:
        probe_out = self.score_feature_batch(
            torch.zeros((1, FEATURE_DIM), device=self.device, dtype=torch.float16)
        )
        if probe_out.shape != (1,):
            raise GOPForensicsError(f"Unexpected GOPForensicsCUDA probe output shape: {probe_out.shape}")

    def score_feature_batch(
        self,
        features: torch.Tensor | np.ndarray,
    ) -> np.ndarray:
        """Score ``(N, 96)`` forensic feature vectors on ORT ``CUDAExecutionProvider`` in FP16."""
        if isinstance(features, np.ndarray):
            feat_t = torch.as_tensor(features, device=self.device, dtype=torch.float16)
        else:
            feat_t = features.to(device=self.device, dtype=torch.float16)

        if feat_t.ndim == 1:
            feat_t = feat_t.unsqueeze(0)
        if feat_t.shape[1] != FEATURE_DIM:
            raise ValueError(f"Expected (*, {FEATURE_DIM}) features, got {tuple(feat_t.shape)}")

        total_n = int(feat_t.shape[0])
        scores: list[np.ndarray] = []

        for start in range(0, total_n, BUCKETS[-1]):
            chunk = feat_t[start : start + BUCKETS[-1]]
            chunk_n = int(chunk.shape[0])
            b_size = bucket_batch_size(chunk_n)
            in_buf = self._input_buffers[b_size]
            in_buf.zero_()
            in_buf[:chunk_n].copy_(chunk)

            if self._supports_iobinding:
                out_buf = self._output_buffers[b_size]
                torch.cuda.current_stream(self.device).synchronize()
                self.session.run_with_iobinding(self._io_bindings[b_size])
                scores.append(out_buf[:chunk_n, 0].to(torch.float32).cpu().numpy())
            else:
                host_in = in_buf.cpu().numpy()
                raw_out = np.asarray(
                    self.session.run([self.output_name], {self.input_name: host_in})[0],
                    dtype=np.float32,
                )
                scores.append(raw_out[:chunk_n].reshape(-1))

        return np.concatenate(scores, axis=0) if scores else np.zeros((0,), dtype=np.float32)

    def analyze_gop(
        self,
        idr_frame: np.ndarray | torch.Tensor,
        *,
        qp_hint: float = 26.0,
        prev_qp_hint: float | None = None,
        pts_s: float = 0.0,
        prev_pts_s: float | None = None,
        monotonic_pts_ns: int = 0,
        prev_monotonic_pts_ns: int | None = None,
    ) -> GOPForensicScore:
        """Extract 8x8 DCT + perceptual dHash64 on ``P3`` CUDA stream and run ORT-CUDA head."""
        if self._stream is not None and self.device.type == "cuda":
            with torch.cuda.stream(self._stream):
                vec, dhash_words, delta_qp, skew_ms = _extract_single_gop_features_nosync(
                    idr_frame,
                    qp_hint=qp_hint,
                    prev_qp_hint=prev_qp_hint,
                    pts_s=pts_s,
                    prev_pts_s=prev_pts_s,
                    monotonic_pts_ns=monotonic_pts_ns,
                    prev_monotonic_pts_ns=prev_monotonic_pts_ns,
                    workspace=self._workspace,
                )
                if self._supports_iobinding:
                    self._input_buffers[1][0].copy_(vec.to(dtype=torch.float16))
                else:
                    feat_fp16 = vec.to(dtype=torch.float16).unsqueeze(0)
            self._stream.synchronize()
        else:
            vec, dhash_words, delta_qp, skew_ms = _extract_single_gop_features_nosync(
                idr_frame,
                qp_hint=qp_hint,
                prev_qp_hint=prev_qp_hint,
                pts_s=pts_s,
                prev_pts_s=prev_pts_s,
                monotonic_pts_ns=monotonic_pts_ns,
                prev_monotonic_pts_ns=prev_monotonic_pts_ns,
                workspace=self._workspace,
            )
            if self._supports_iobinding:
                self._input_buffers[1][0].copy_(vec.to(dtype=torch.float16))
                torch.cuda.current_stream(self.device).synchronize()
            else:
                feat_fp16 = vec.to(dtype=torch.float16).unsqueeze(0)

        if self._supports_iobinding:
            self.session.run_with_iobinding(self._io_bindings[1])
            prob = float(self._output_buffers[1][0, 0].item())
        else:
            prob = float(self.score_feature_batch(feat_fp16)[0])
        dhash64 = _unpack_dhash64_words(dhash_words.tolist())
        return GOPForensicScore(
            splice_probability=max(0.0, min(1.0, prob)),
            dhash64=dhash64,
            qp_hint=float(qp_hint),
            delta_qp=delta_qp,
            pts_skew_ms=skew_ms,
            provider=self.provider,
        )

    def analyze_gop_batch(
        self,
        idr_frames: Sequence[np.ndarray | torch.Tensor],
        *,
        qp_hints: Sequence[float] | None = None,
    ) -> list[GOPForensicScore]:
        """Batch-extract 8x8 DCT features on GPU and evaluate in a single bucketed ORT pass."""
        if not idr_frames:
            return []
        vecs: list[torch.Tensor] = []
        metas: list[tuple[int, float, float, float]] = []
        prev_qp: float | None = None

        ctx = (
            torch.cuda.stream(self._stream)
            if (self._stream is not None and self.device.type == "cuda")
            else None
        )
        if ctx is not None:
            ctx.__enter__()
        try:
            for idx, frame in enumerate(idr_frames):
                qp = float(qp_hints[idx]) if qp_hints is not None else 26.0
                vec, dhash64, delta_qp, skew_ms = extract_single_gop_features_tensor(
                    frame,
                    qp_hint=qp,
                    prev_qp_hint=prev_qp,
                    workspace=self._workspace,
                )
                vecs.append(vec)
                metas.append((dhash64, qp, delta_qp, skew_ms))
                prev_qp = qp
            stacked = torch.stack(vecs, dim=0).to(dtype=torch.float16)
        finally:
            if ctx is not None:
                ctx.__exit__(None, None, None)
        if self._stream is not None and self.device.type == "cuda":
            self._stream.synchronize()

        probs = self.score_feature_batch(stacked)
        return [
            GOPForensicScore(
                splice_probability=max(0.0, min(1.0, float(probs[i]))),
                dhash64=metas[i][0],
                qp_hint=metas[i][1],
                delta_qp=metas[i][2],
                pts_skew_ms=metas[i][3],
                provider=self.provider,
            )
            for i in range(len(idr_frames))
        ]
