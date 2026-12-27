"""Causal Spatial-Temporal Graph Convolutional Network (ST-GCN) precursor head (F4.05).

Operates strictly over anonymized COCO-17 keypoint coordinates and confidence scores.
Never imports face recognition modules, never emits track IDs, and uses strictly
left-padded causal temporal convolutions so frame ``t`` never sees ``t + k``.
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_RISK_FORENSIC_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
)
from sentinel.inference.gpu import GPUUnavailableError, require_gpu
from sentinel.inference.ort_cuda import create_cuda_session, ensure_gpu_session
from sentinel.patterns.manifest import (
    PAIR_FEATURE_DIM,
    PAIR_SCENE_PRECURSOR_CLASSES,
    PRECURSOR_CLASSES,
    SINGLE_PERSON_STGCN_CLASSES,
    STGCN_TEMPORAL_WINDOW,
    STGCNManifest,
    STGCNManifestError,
    verify_stgcn_artifact,
)
from sentinel.services.quiet_coalescer import QuietCoalescer

KEYPOINT_CONF_MIN = 0.3
_L_SHO, _R_SHO, _L_HIP, _R_HIP = 5, 6, 11, 12

COCO_EDGES: tuple[tuple[int, int], ...] = (
    (0, 1),
    (0, 2),
    (1, 3),
    (2, 4),
    (0, 5),
    (0, 6),
    (5, 6),
    (5, 7),
    (7, 9),
    (6, 8),
    (8, 10),
    (5, 11),
    (6, 12),
    (11, 12),
    (11, 13),
    (13, 15),
    (12, 14),
    (14, 16),
)


def build_coco_adjacency(num_joints: int = 17) -> np.ndarray:
    """Return symmetric normalized graph Laplacian ``D^-1/2 (A + I) D^-1/2``."""
    adj = np.eye(num_joints, dtype=np.float32)
    for u, v in COCO_EDGES:
        adj[u, v] = 1.0
        adj[v, u] = 1.0
    deg = np.sum(adj, axis=1)
    d_inv_sqrt = np.where(deg > 0, np.power(deg, -0.5), 0.0).astype(np.float32)
    return (d_inv_sqrt[:, None] * adj) * d_inv_sqrt[None, :]


def _causal_normalize_single(seq: np.ndarray, *, conf_min: float = KEYPOINT_CONF_MIN) -> np.ndarray:
    """Strictly causal hip-anchor + torso-length normalizer for one ``(T, 17, 3)`` sequence.

    Frame ``t`` reads exclusively from frames ``0..t`` so future frames can never leak.
    Joints with ``conf < conf_min`` or non-finite coordinates forward-fill their last
    valid normalized position instead of teleporting to ``(0, 0)``.
    """
    t_len = seq.shape[0]
    out = np.zeros((t_len, 17, 3), dtype=np.float32)
    if t_len == 0:
        return out

    held_raw = np.zeros((17, 2), dtype=np.float64)
    has_raw = np.zeros(17, dtype=bool)
    held_norm = np.zeros((17, 2), dtype=np.float64)
    has_norm = np.zeros(17, dtype=bool)
    has_hip_sho_offset = False
    last_hip_sho_offset = np.zeros(2, dtype=np.float64)
    last_sho_width = 0.0
    prev_anchor = np.zeros(2, dtype=np.float64)
    prev_torso = 1.0

    for t in range(t_len):
        raw_xy = seq[t, :, :2].astype(np.float64, copy=False)
        raw_c = seq[t, :, 2].astype(np.float64, copy=False)
        c_out = np.where(np.isfinite(raw_c), np.clip(raw_c, 0.0, 1.0), 0.0)
        valid = np.all(np.isfinite(raw_xy), axis=1) & (c_out >= conf_min)

        if np.any(valid):
            held_raw[valid] = raw_xy[valid]
            has_raw[valid] = True

        live_hips = bool(valid[_L_HIP] and valid[_R_HIP])
        live_shos = bool(valid[_L_SHO] and valid[_R_SHO])
        live_hip_mid = (raw_xy[_L_HIP] + raw_xy[_R_HIP]) * 0.5 if live_hips else None
        live_sho_mid = (raw_xy[_L_SHO] + raw_xy[_R_SHO]) * 0.5 if live_shos else None
        live_sho_width = float(np.hypot(*(raw_xy[_L_SHO] - raw_xy[_R_SHO]))) if live_shos else 0.0

        if live_hips and live_shos and live_hip_mid is not None and live_sho_mid is not None:
            last_hip_sho_offset = live_hip_mid - live_sho_mid
            last_sho_width = live_sho_width
            has_hip_sho_offset = True

        if live_hip_mid is not None:
            anchor = live_hip_mid
        elif live_sho_mid is not None:
            if has_hip_sho_offset:
                # Track live shoulders using last known hip-to-shoulder offset to avoid jumps or freezing.
                if last_sho_width > 1e-3 and live_sho_width > 1e-3:
                    scale_ratio = min(3.0, max(0.5, live_sho_width / last_sho_width))
                else:
                    scale_ratio = 1.0
                anchor = live_sho_mid + last_hip_sho_offset * scale_ratio
            else:
                anchor = live_sho_mid
        elif has_raw[_L_HIP] and has_raw[_R_HIP]:
            anchor = (held_raw[_L_HIP] + held_raw[_R_HIP]) * 0.5
        elif has_raw[_L_SHO] and has_raw[_R_SHO]:
            anchor = (held_raw[_L_SHO] + held_raw[_R_SHO]) * 0.5
        elif has_raw[_L_HIP]:
            anchor = held_raw[_L_HIP]
        elif has_raw[_R_HIP]:
            anchor = held_raw[_R_HIP]
        elif has_raw[_L_SHO]:
            anchor = held_raw[_L_SHO]
        elif has_raw[_R_SHO]:
            anchor = held_raw[_R_SHO]
        elif np.any(has_raw):
            anchor = held_raw[has_raw].mean(axis=0)
        else:
            anchor = prev_anchor
        prev_anchor = anchor

        if live_hip_mid is not None and live_sho_mid is not None:
            torso = float(np.hypot(*(live_sho_mid - live_hip_mid)))
        elif live_shos:
            # Prefer live shoulder-width scaling during mid-sequence hip occlusion or desk truncation.
            torso = live_sho_width * 1.6
        elif live_hips:
            torso = float(np.hypot(*(raw_xy[_L_HIP] - raw_xy[_R_HIP]))) * 2.0
        elif has_raw[_L_SHO] and has_raw[_R_SHO] and has_raw[_L_HIP] and has_raw[_R_HIP]:
            sho_mid = (held_raw[_L_SHO] + held_raw[_R_SHO]) * 0.5
            hip_mid = (held_raw[_L_HIP] + held_raw[_R_HIP]) * 0.5
            torso = float(np.hypot(*(sho_mid - hip_mid)))
        elif has_raw[_L_SHO] and has_raw[_R_SHO]:
            torso = float(np.hypot(*(held_raw[_L_SHO] - held_raw[_R_SHO]))) * 1.6
        elif has_raw[_L_HIP] and has_raw[_R_HIP]:
            torso = float(np.hypot(*(held_raw[_L_HIP] - held_raw[_R_HIP]))) * 2.0
        elif int(np.sum(has_raw)) >= 2:
            pts = held_raw[has_raw]
            torso = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) * 0.5
        else:
            torso = prev_torso

        if not math.isfinite(torso) or torso <= 1e-3:
            torso = prev_torso
        prev_torso = torso

        frame_xy = np.where(has_norm[:, None], held_norm, 0.0)
        if np.any(valid):
            norm_xy = (raw_xy[valid] - anchor[None, :]) / torso
            norm_xy = np.clip(np.where(np.isfinite(norm_xy), norm_xy, 0.0), -20.0, 20.0)
            frame_xy[valid] = norm_xy
            held_norm[valid] = norm_xy
            has_norm[valid] = True

        out[t, :, :2] = frame_xy.astype(np.float32)
        out[t, :, 2] = c_out.astype(np.float32)

    return out


def causal_normalize_skeleton_sequence(
    kps_xyc: np.ndarray,
    *,
    conf_min: float = KEYPOINT_CONF_MIN,
) -> np.ndarray:
    """Causally normalize ``(T, 17, 3)`` or ``(N, T, 17, 3)`` COCO-17 skeletons.

    Centers each frame on the causal hip midpoint (falling back to shoulders under
    lower-body/desk truncation), scales by causal torso length, and forward-fills
    low-confidence (``conf < conf_min``) or non-finite joints from the last valid
    normalized frame so occluded joints never spike to ``(0, 0)``.
    """
    arr = np.asarray(kps_xyc, dtype=np.float64)
    if arr.ndim == 3 and arr.shape[1:] == (17, 3):
        return _causal_normalize_single(arr, conf_min=conf_min)
    if arr.ndim == 4 and arr.shape[2:] == (17, 3):
        out = np.empty(arr.shape, dtype=np.float32)
        for idx in range(arr.shape[0]):
            out[idx] = _causal_normalize_single(arr[idx], conf_min=conf_min)
        return out
    raise ValueError(f"Expected (T, 17, 3) or (N, T, 17, 3) keypoints, got {tuple(arr.shape)}")


def build_causal_pair_features(
    raw_a: np.ndarray,
    raw_b: np.ndarray | None,
    timestamps: np.ndarray,
    *,
    group_size: float = 2.0,
    conf_min: float = KEYPOINT_CONF_MIN,
) -> np.ndarray:
    """Build strictly causal ``(T, 8)`` inter-actor relational features from raw pixel skeletons.

    Frame ``t`` reads exclusively from frames ``0..t`` so future frames can never leak.
    Features: ``[dx, dy, dist, closing_speed, speed_a, speed_b, vel_cosine, actor_norm]``.
    """
    a = np.asarray(raw_a, dtype=np.float64)
    if a.ndim != 3 or a.shape[1:] != (17, 3):
        raise ValueError(f"Expected raw_a shape (T, 17, 3), got {tuple(a.shape)}")
    t_len = a.shape[0]
    feats = np.zeros((t_len, PAIR_FEATURE_DIM), dtype=np.float32)
    actor_norm = float(min(1.0, max(0.0, float(group_size)) / 12.0))
    if raw_b is None or t_len == 0:
        feats[:, 7] = actor_norm
        return feats
    b = np.asarray(raw_b, dtype=np.float64)
    if b.shape != a.shape:
        raise ValueError(f"Expected raw_b shape {tuple(a.shape)}, got {tuple(b.shape)}")
    ts = np.asarray(timestamps, dtype=np.float64).reshape(-1)
    if ts.shape[0] != t_len:
        raise ValueError(f"Expected timestamps length {t_len}, got {ts.shape[0]}")

    def _root_and_scale(seq: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        roots = np.zeros((t_len, 2), dtype=np.float64)
        scales = np.ones(t_len, dtype=np.float64)
        prev_r = np.zeros(2, dtype=np.float64)
        prev_s = 1.0
        for t in range(t_len):
            xy = seq[t, :, :2]
            c = seq[t, :, 2]
            c_clean = np.where(np.isfinite(c), c, 0.0)
            v = np.all(np.isfinite(xy), axis=1) & (c_clean >= conf_min)
            if v[_L_HIP] and v[_R_HIP]:
                r = (xy[_L_HIP] + xy[_R_HIP]) * 0.5
            elif v[_L_SHO] and v[_R_SHO]:
                r = (xy[_L_SHO] + xy[_R_SHO]) * 0.5
            elif np.any(v):
                r = xy[v].mean(axis=0)
            else:
                r = prev_r
            prev_r = r
            roots[t] = r

            if v[_L_SHO] and v[_R_SHO] and v[_L_HIP] and v[_R_HIP]:
                s = float(np.hypot(*(((xy[_L_SHO] + xy[_R_SHO]) * 0.5) - ((xy[_L_HIP] + xy[_R_HIP]) * 0.5))))
            elif v[_L_SHO] and v[_R_SHO]:
                s = float(np.hypot(*(xy[_L_SHO] - xy[_R_SHO]))) * 1.6
            elif v[_L_HIP] and v[_R_HIP]:
                s = float(np.hypot(*(xy[_L_HIP] - xy[_R_HIP]))) * 2.0
            else:
                s = prev_s
            if not math.isfinite(s) or s <= 1e-3:
                s = prev_s
            prev_s = s
            scales[t] = s
        return roots, scales

    ra, sa = _root_and_scale(a)
    rb, sb = _root_and_scale(b)

    prev_dist = 0.0
    for t in range(t_len):
        scale = max(1e-3, 0.5 * (sa[t] + sb[t]))
        delta = (rb[t] - ra[t]) / scale
        dist = float(np.hypot(delta[0], delta[1]))
        if t == 0:
            closing = 0.0
            speed_a = 0.0
            speed_b = 0.0
            cos_sim = 0.0
        else:
            dt = max(1e-3, float(ts[t] - ts[t - 1]))
            closing = (prev_dist - dist) / dt
            va = (ra[t] - ra[t - 1]) / (scale * dt)
            vb = (rb[t] - rb[t - 1]) / (scale * dt)
            speed_a = float(np.hypot(va[0], va[1]))
            speed_b = float(np.hypot(vb[0], vb[1]))
            denom = speed_a * speed_b
            cos_sim = float(np.dot(va, vb) / denom) if denom > 1e-6 else 0.0
        prev_dist = dist
        vec = np.array([delta[0], delta[1], dist, closing, speed_a, speed_b, cos_sim, actor_norm], dtype=np.float64)
        feats[t] = np.clip(np.where(np.isfinite(vec), vec, 0.0), -20.0, 20.0).astype(np.float32)
    return feats


class _CausalTemporalConv1d(nn.Module):
    """Left-padded causal 1D convolution with zero future leakage."""

    def __init__(self, in_ch: int, out_ch: int, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.left_pad = (kernel_size - 1) * dilation
        self.conv = nn.Conv1d(in_ch, out_ch, kernel_size=kernel_size, dilation=dilation, padding=0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x shape: (B, C, T)
        if self.left_pad > 0:
            x = F.pad(x, (self.left_pad, 0))
        return self.conv(x)


class _CausalTemporalConv2d(nn.Module):
    """Left-padded causal temporal Conv2d along T for ``(B, C, T, V)`` with zero reshape ops."""

    def __init__(self, in_ch: int, out_ch: int, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.left_pad = (kernel_size - 1) * dilation
        self.conv = nn.Conv2d(
            in_ch,
            out_ch,
            kernel_size=(kernel_size, 1),
            dilation=(dilation, 1),
            padding=0,
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x shape: (B, C, T, V) — pad left on T (dim 2), zero on V (dim 3)
        if self.left_pad > 0:
            x = F.pad(x, (0, 0, self.left_pad, 0))
        return self.conv(x)


class _STGCNBlock(nn.Module):
    def __init__(self, in_ch: int, out_ch: int, adj: torch.Tensor, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.register_buffer("adj", adj)
        self.spatial = nn.Conv2d(in_ch, out_ch, kernel_size=1)
        self.temporal = _CausalTemporalConv2d(out_ch, out_ch, kernel_size=kernel_size, dilation=dilation)
        self.residual = nn.Conv2d(in_ch, out_ch, kernel_size=1) if in_ch != out_ch else nn.Identity()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x shape: (B, C, T, V)
        res = self.residual(x)
        # Symmetric adjacency graph propagation across joints V via pure MatMul
        g = torch.matmul(x, self.adj)
        s = F.relu(self.spatial(g))
        t_out = self.temporal(s)
        return F.relu(t_out + res)


class _CausalPairBlock(nn.Module):
    """Residual left-padded causal 1D block for ``(P, C, T)`` pairwise relational streams."""

    def __init__(self, in_ch: int, out_ch: int, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.temporal = _CausalTemporalConv1d(in_ch, out_ch, kernel_size=kernel_size, dilation=dilation)
        self.pointwise = nn.Conv1d(out_ch, out_ch, kernel_size=1)
        self.residual = nn.Conv1d(in_ch, out_ch, kernel_size=1) if in_ch != out_ch else nn.Identity()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        res = self.residual(x)
        h = F.relu(self.temporal(x))
        h = self.pointwise(h)
        return F.relu(h + res)


class CausalSTGCNNet(nn.Module):
    """Dual-stream causal ST-GCN with separate solo-skeleton and pair/scene relational heads.

    - Solo head (``solo_classes``): 3-block causal ST-GCN over causally normalized ``(N, T, 17, 3)`` skeletons.
    - Pair/scene head (``pair_classes``): 3-block causal TCN over inter-actor relational ``(P, T, 8)`` sequences.
    """

    solo_classes: tuple[str, ...] = SINGLE_PERSON_STGCN_CLASSES
    pair_classes: tuple[str, ...] = PAIR_SCENE_PRECURSOR_CLASSES

    def __init__(
        self,
        in_channels: int = 3,
        hidden_channels: int = 24,
        *,
        pair_in_channels: int = PAIR_FEATURE_DIM,
        pair_hidden_channels: int = 24,
        num_solo_classes: int | None = None,
        num_pair_classes: int | None = None,
        num_classes: int | None = None,
    ) -> None:
        super().__init__()
        n_solo = int(
            num_solo_classes
            if num_solo_classes is not None
            else (num_classes if num_classes is not None else len(SINGLE_PERSON_STGCN_CLASSES))
        )
        n_pair = int(num_pair_classes if num_pair_classes is not None else len(PAIR_SCENE_PRECURSOR_CLASSES))
        self.hidden_channels = int(hidden_channels)
        self.pair_hidden_channels = int(pair_hidden_channels)
        self.num_solo_classes = n_solo
        self.num_pair_classes = n_pair

        adj = torch.from_numpy(build_coco_adjacency(17))
        self.block1 = _STGCNBlock(in_channels, hidden_channels, adj, kernel_size=3, dilation=1)
        self.block2 = _STGCNBlock(hidden_channels, hidden_channels, adj, kernel_size=3, dilation=2)
        self.block3 = _STGCNBlock(hidden_channels, hidden_channels * 2, adj, kernel_size=3, dilation=4)
        self.dropout = nn.Dropout(p=0.15)
        self.solo_head = nn.Linear(hidden_channels * 2, n_solo)

        self.pair_block1 = _CausalPairBlock(pair_in_channels, pair_hidden_channels, kernel_size=3, dilation=1)
        self.pair_block2 = _CausalPairBlock(pair_hidden_channels, pair_hidden_channels, kernel_size=3, dilation=2)
        self.pair_block3 = _CausalPairBlock(pair_hidden_channels, pair_hidden_channels * 2, kernel_size=3, dilation=4)
        self.pair_dropout = nn.Dropout(p=0.15)
        self.pair_head = nn.Linear(pair_hidden_channels * 2, n_pair)

        # Calibrated temperature scaling buffers (pure Tensors saved in state_dict and baked into ONNX).
        self.register_buffer("solo_temperature", torch.tensor(1.0, dtype=torch.float32))
        self.register_buffer("pair_temperature", torch.tensor(1.0, dtype=torch.float32))

    def forward_solo_sequence(self, x: torch.Tensor) -> torch.Tensor:
        """Return causal solo logits per frame: ``(B, T, 17, 3)`` -> ``(B, T, num_solo_classes)``."""
        h = x.permute(0, 3, 1, 2).contiguous()  # (B, C, T, V)
        h = self.block1(h)
        h = self.block2(h)
        h = self.block3(h)
        joint_pooled = h.mean(dim=-1).permute(0, 2, 1)  # (B, T, C_out)
        logits = self.solo_head(self.dropout(joint_pooled))
        return logits / self.solo_temperature.clamp(min=0.05)

    def forward_solo(self, x: torch.Tensor) -> torch.Tensor:
        return self.forward_solo_sequence(x)[:, -1, :]

    def forward_pair_sequence(self, pair_x: torch.Tensor) -> torch.Tensor:
        """Return causal pair/scene logits per frame: ``(P, T, 8)`` -> ``(P, T, num_pair_classes)``."""
        h = pair_x.permute(0, 2, 1).contiguous()  # (P, F, T)
        h = self.pair_block1(h)
        h = self.pair_block2(h)
        h = self.pair_block3(h)
        h_seq = h.permute(0, 2, 1)  # (P, T, C_out)
        logits = self.pair_head(self.pair_dropout(h_seq))
        return logits / self.pair_temperature.clamp(min=0.05)

    def forward_pair(self, pair_x: torch.Tensor) -> torch.Tensor:
        return self.forward_pair_sequence(pair_x)[:, -1, :]

    def forward_sequence(
        self,
        x: torch.Tensor,
        pair_x: torch.Tensor | None = None,
    ) -> torch.Tensor | tuple[torch.Tensor, torch.Tensor]:
        """Return causal logits per frame for solo (and pair/scene when ``pair_x`` is provided)."""
        solo_seq = self.forward_solo_sequence(x)
        if pair_x is None:
            return solo_seq
        return solo_seq, self.forward_pair_sequence(pair_x)

    def forward(
        self,
        x: torch.Tensor,
        pair_x: torch.Tensor | None = None,
    ) -> torch.Tensor | tuple[torch.Tensor, torch.Tensor]:
        solo_logits = self.forward_solo(x)
        if pair_x is None:
            return solo_logits
        return solo_logits, self.forward_pair(pair_x)


class _STGCNOnnxWrapper(nn.Module):
    """Two-input / two-output wrapper for opset-17/18 ONNX export."""

    def __init__(self, net: CausalSTGCNNet) -> None:
        super().__init__()
        self.net = net

    def forward(self, skeletons: torch.Tensor, pair_features: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        return self.net.forward_solo(skeletons), self.net.forward_pair(pair_features)


def _sigmoid_np(x: np.ndarray) -> np.ndarray:
    clipped = np.clip(np.asarray(x, dtype=np.float64), -40.0, 40.0)
    return (1.0 / (1.0 + np.exp(-clipped))).astype(np.float32)


def _parse_device_index(device: str | None, fallback: int = 0) -> int:
    if device is None:
        return int(fallback)
    raw = str(device).strip()
    if raw.startswith("cuda:"):
        try:
            return int(raw.split(":", 1)[1])
        except ValueError:
            return int(fallback)
    return int(fallback)


@dataclass(frozen=True)
class PrecursorForecast:
    """Anonymized calm ST-GCN precursor summary for a camera scene."""

    camera_id: int
    scores: dict[str, float]
    epistemic_sd: float
    time_to_contact_s: float
    confirmed_precursor: str | None
    emit_alert: bool
    contributing_regions: tuple[str, ...] = field(default_factory=tuple)
    device: str = "cpu"


class CausalSTGCNForecaster:
    """GPU-ready dual-stream causal precursor forecaster with verified ORT-CUDA & PyTorch loaders."""

    def __init__(
        self,
        *,
        checkpoint_path: Path | str | None = None,
        manifest: STGCNManifest | None = None,
        device: str | None = None,
        device_id: int | None = None,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        require_cuda: bool = True,
        allow_untrained: bool = False,
        require_verified: bool = False,
        signing_public_key_pem: bytes | str | None = None,
        require_signature: bool = False,
        coalescer: QuietCoalescer | None = None,
        session_factory: Callable[[Path], Any] | None = None,
    ) -> None:
        if require_verified and checkpoint_path is None:
            raise STGCNManifestError("Verified ST-GCN checkpoint_path is required when require_verified=True")
        if checkpoint_path is None and not allow_untrained:
            raise STGCNManifestError(
                "Untrained ST-GCN weights are disallowed without checkpoint_path; "
                "pass allow_untrained=True explicitly only for architecture-only tests"
            )

        self.checkpoint_path: Path | None = Path(checkpoint_path) if checkpoint_path is not None else None
        self.manifest: STGCNManifest | None = None
        self.signature_verified: bool = False
        if self.checkpoint_path is not None:
            self.manifest = verify_stgcn_artifact(
                self.checkpoint_path,
                manifest,
                signing_public_key_pem=signing_public_key_pem,
                require_signature=require_signature,
            )
            self.signature_verified = signing_public_key_pem is not None

        self.backend: str = (
            "onnx"
            if (self.manifest is not None and self.manifest.format == "onnx")
            else "pytorch"
        )
        self._vram_slot: str = (
            SLOT_RISK_FORENSIC_ORT if self.backend == "onnx" else SLOT_YOLO_PYTORCH
        )

        active_env = (
            os.getenv("SENTINEL_ENVIRONMENT") or os.getenv("SENTINEL_ENV") or ""
        ).strip().lower()
        if active_env == "production" and (
            not require_cuda or (device is not None and str(device).strip().lower() == "cpu")
        ):
            raise GPUUnavailableError(
                "ST-GCN CPU execution is forbidden in production; CUDA GPU is required"
            )

        target_idx = _parse_device_index(device, 0 if device_id is None else int(device_id))
        if device is None:
            if require_cuda:
                gpu = require_gpu(target_idx)
                self.device = f"cuda:{gpu.device_index}"
                self.device_id = gpu.device_index
            else:
                self.device = "cpu"
                self.device_id = target_idx
        else:
            if require_cuda:
                gpu = require_gpu(target_idx)
                self.device = f"cuda:{gpu.device_index}" if not str(device).startswith("cuda") else str(device)
                self.device_id = gpu.device_index
            else:
                self.device = str(device)
                self.device_id = target_idx

        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self._reserved_tag = "stgcn_precursor"
        self._reserved_mb = 0
        self.net: CausalSTGCNNet | None = None
        self._ort_session: Any | None = None
        self._ort_input_names: tuple[str, str] = ("skeletons", "pair_features")
        self._ort_output_names: tuple[str, str] = ("solo_logits", "pair_logits")
        self._coalescer = coalescer or QuietCoalescer(hold_s=1.5, cooldown_s=90.0)
        self._infer_lock = threading.Lock()
        self._closed = False

        if self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(self._vram_slot, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb

        try:
            if self.backend == "onnx":
                assert self.checkpoint_path is not None
                self._init_ort_session(
                    self.checkpoint_path,
                    require_cuda=require_cuda,
                    session_factory=session_factory,
                )
            else:
                self._init_pytorch_model(self.checkpoint_path, self.manifest)
        except Exception:
            self.close()
            raise

    @property
    def vram_slot(self) -> str:
        return self._vram_slot

    def _init_ort_session(
        self,
        onnx_path: Path,
        *,
        require_cuda: bool,
        session_factory: Callable[[Path], Any] | None,
    ) -> None:
        if session_factory is not None:
            session = session_factory(onnx_path)
            if require_cuda:
                session = ensure_gpu_session(session, onnx_path)
        elif require_cuda:
            if self.vram_ledger is not None and self.vram_budget_mb > 0:
                provider_options = self.vram_ledger.ort_provider_options(
                    SLOT_RISK_FORENSIC_ORT,
                    limit_mb=self.vram_budget_mb,
                )
            else:
                provider_options = {
                    "device_id": str(self.device_id),
                    "gpu_mem_limit": str(max(1, self.vram_budget_mb) * 1024 * 1024),
                    "arena_extend_strategy": "kSameAsRequested",
                }
            session = create_cuda_session(
                onnx_path,
                device_id=self.device_id,
                provider_options=provider_options,
                allow_shape_ops_on_host=True,
            )
        else:
            try:
                import onnxruntime as ort  # noqa: PLC0415
            except ImportError as exc:  # pragma: no cover
                raise GPUUnavailableError("onnxruntime is not installed") from exc
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            opts.inter_op_num_threads = 1
            opts.log_severity_level = 3
            session = ort.InferenceSession(str(onnx_path), opts, providers=["CPUExecutionProvider"])

        inputs = list(session.get_inputs())
        outputs = list(session.get_outputs())
        if len(inputs) != 2 or len(outputs) != 2:
            raise STGCNManifestError(
                f"ST-GCN ONNX model must have 2 inputs and 2 outputs (got {len(inputs)} / {len(outputs)})"
            )
        self._ort_session = session
        self._ort_input_names = (str(inputs[0].name), str(inputs[1].name))
        self._ort_output_names = (str(outputs[0].name), str(outputs[1].name))

    def _init_pytorch_model(
        self,
        ckpt_path: Path | None,
        manifest: STGCNManifest | None,
    ) -> None:
        hidden = manifest.hidden_channels if manifest is not None else 24
        pair_hidden = manifest.pair_hidden_channels if manifest is not None else 24
        net = CausalSTGCNNet(
            hidden_channels=hidden,
            pair_hidden_channels=pair_hidden,
        )
        if ckpt_path is not None:
            try:
                raw_state = torch.load(ckpt_path, map_location="cpu", weights_only=True)
            except Exception as exc:
                raise STGCNManifestError(f"Failed safe weights_only load for {ckpt_path.name}: {exc}") from exc
            if not isinstance(raw_state, dict) or not raw_state:
                raise STGCNManifestError("ST-GCN checkpoint must be a non-empty flat Tensor state_dict")
            for k, v in raw_state.items():
                if not isinstance(k, str) or not isinstance(v, torch.Tensor):
                    raise STGCNManifestError(
                        f"ST-GCN checkpoint entry {k!r} is not a pure Tensor ({type(v).__name__})"
                    )
            try:
                net.load_state_dict(raw_state, strict=True)
            except Exception as exc:
                raise STGCNManifestError(f"ST-GCN state_dict schema mismatch: {exc}") from exc
        self.net = net.to(torch.device(self.device))
        self.net.eval()

    @staticmethod
    def _pad_temporal(arr: np.ndarray) -> np.ndarray:
        win = arr[:, -STGCN_TEMPORAL_WINDOW:]
        if win.shape[1] < STGCN_TEMPORAL_WINDOW:
            pad_t = STGCN_TEMPORAL_WINDOW - win.shape[1]
            pad_width = [(0, 0), (pad_t, 0)] + [(0, 0)] * (win.ndim - 2)
            win = np.pad(win, pad_width, mode="constant")
        return np.ascontiguousarray(win, dtype=np.float32)

    def _empty_forecast(self, camera_id: int) -> PrecursorForecast:
        return PrecursorForecast(
            camera_id=int(camera_id),
            scores={k: 0.0 for k in PRECURSOR_CLASSES},
            epistemic_sd=0.0,
            time_to_contact_s=6.0,
            confirmed_precursor=None,
            emit_alert=False,
            device=self.device,
        )

    def forecast(
        self,
        camera_id: int,
        keypoints_sequence: Any,
        *,
        pair_features: Any | None = None,
        ts: float | None = None,
    ) -> PrecursorForecast:
        arr = np.asarray(keypoints_sequence, dtype=np.float32)
        if arr.ndim != 4 or arr.shape[2:] != (17, 3):
            raise ValueError(f"Expected (N, T, 17, 3) keypoints, got {tuple(arr.shape)}")
        if arr.shape[0] == 0 or arr.shape[1] == 0:
            return self._empty_forecast(camera_id)

        win = self._pad_temporal(arr)

        pair_win: np.ndarray | None = None
        if pair_features is not None:
            p_arr = np.asarray(pair_features, dtype=np.float32)
            if p_arr.ndim == 2 and p_arr.shape[1] == PAIR_FEATURE_DIM:
                p_arr = p_arr[None, :, :]
            if p_arr.ndim != 3 or p_arr.shape[2] != PAIR_FEATURE_DIM:
                raise ValueError(f"Expected (P, T, {PAIR_FEATURE_DIM}) pair_features, got {tuple(p_arr.shape)}")
            if p_arr.shape[0] > 0 and p_arr.shape[1] > 0:
                pair_win = self._pad_temporal(p_arr)

        with self._infer_lock:
            if self._closed:
                return self._empty_forecast(camera_id)
            if self.backend == "onnx":
                session = self._ort_session
                if session is None:
                    return self._empty_forecast(camera_id)
                pair_feed = (
                    pair_win
                    if pair_win is not None
                    else np.zeros((1, STGCN_TEMPORAL_WINDOW, PAIR_FEATURE_DIM), dtype=np.float32)
                )
                raw_solo, raw_pair = session.run(
                    list(self._ort_output_names),
                    {
                        self._ort_input_names[0]: win,
                        self._ort_input_names[1]: pair_feed,
                    },
                )
                solo_pooled = _sigmoid_np(raw_solo).max(axis=0)
                pair_pooled = (
                    _sigmoid_np(raw_pair).max(axis=0)
                    if pair_win is not None
                    else np.zeros(len(PAIR_SCENE_PRECURSOR_CLASSES), dtype=np.float32)
                )
                epi_sd = 0.0
            else:
                net = self.net
                if net is None:
                    return self._empty_forecast(camera_id)
                dev = torch.device(self.device)
                skel_t = torch.from_numpy(win).to(device=dev)
                pair_t = torch.from_numpy(pair_win).to(device=dev) if pair_win is not None else None
                try:
                    with torch.no_grad():
                        net.eval()
                        solo_probs = torch.sigmoid(net.forward_solo(skel_t))  # (N, 5)
                        pair_probs_t = torch.sigmoid(net.forward_pair(pair_t)) if pair_t is not None else None

                        # Lightweight 3-pass MC dispersion without touching faces/track IDs
                        net.train()
                        solo_samples = torch.stack(
                            [torch.sigmoid(net.forward_solo(skel_t)) for _ in range(3)],
                            dim=0,
                        )
                        if pair_t is not None:
                            pair_samples = torch.stack(
                                [torch.sigmoid(net.forward_pair(pair_t)) for _ in range(3)],
                                dim=0,
                            )
                            epi_sd = float(
                                0.5 * (solo_samples.std(dim=0).mean().item() + pair_samples.std(dim=0).mean().item())
                            )
                        else:
                            epi_sd = float(solo_samples.std(dim=0).mean().item())
                finally:
                    net.eval()

                solo_pooled = solo_probs.max(dim=0).values.detach().cpu().numpy()
                pair_pooled = (
                    pair_probs_t.max(dim=0).values.detach().cpu().numpy()
                    if pair_probs_t is not None
                    else np.zeros(len(PAIR_SCENE_PRECURSOR_CLASSES), dtype=np.float32)
                )

            # Physical kinematic modulation from causal velocity magnitude (keeps priors calm & responsive)
            vel = float(np.linalg.norm(np.diff(win[:, :, :, :2], axis=1), axis=-1).max()) if win.shape[1] >= 2 else 0.0
            ttc = max(0.2, min(6.0, 6.0 / (1.0 + 4.0 * vel)))

            scores: dict[str, float] = {}
            for idx, name in enumerate(SINGLE_PERSON_STGCN_CLASSES):
                scores[name] = round(float(max(0.0, min(1.0, solo_pooled[idx]))), 4)
            for idx, name in enumerate(PAIR_SCENE_PRECURSOR_CLASSES):
                scores[name] = round(float(max(0.0, min(1.0, pair_pooled[idx]))), 4)

            top_name = max(scores, key=lambda k: scores[k])
            top_score = scores[top_name]

            # Anonymized spatial body regions active in latest frame (no PII)
            wrist_energy = float(np.linalg.norm(win[:, -1, 9:11, :2], axis=-1).mean())
            hip_energy = float(np.linalg.norm(win[:, -1, 11:13, :2], axis=-1).mean())
            regions = tuple(
                r
                for r, val in (("upper_limb", wrist_energy), ("torso", hip_energy))
                if math.isfinite(val) and val > 0.05
            )

            # Quiet hysteresis check before emitting any precursor state transition
            decision = self._coalescer.evaluate(
                int(camera_id),
                f"stgcn:{top_name}",
                active=(top_score >= 0.68 and epi_sd < 0.25),
                ts=ts,
                confidence=top_score,
            )
            return PrecursorForecast(
                camera_id=int(camera_id),
                scores=scores,
                epistemic_sd=round(epi_sd, 4),
                time_to_contact_s=round(ttc, 3),
                confirmed_precursor=top_name if decision.confirmed else None,
                emit_alert=decision.emit,
                contributing_regions=regions,
                device=self.device,
            )

    def close(self) -> None:
        with self._infer_lock:
            self._closed = True
            if self.vram_ledger is not None and self._reserved_mb > 0:
                self.vram_ledger.release(self._vram_slot, self._reserved_tag)
                self._reserved_mb = 0
            self._ort_session = None
            self.net = None
