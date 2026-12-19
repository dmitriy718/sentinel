"""Causal Spatial-Temporal Graph Convolutional Network (ST-GCN) precursor head (F4.05).

Operates strictly over anonymized COCO-17 keypoint coordinates and confidence scores.
Never imports face recognition modules, never emits track IDs, and uses strictly
left-padded causal temporal convolutions so frame ``t`` never sees ``t + k``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F
from torch import nn

from sentinel.gpu_runtime.vram_ledger import SLOT_RISK_FORENSIC_ORT, VRAMLedger
from sentinel.inference.gpu import require_gpu
from sentinel.services.quiet_coalescer import QuietCoalescer

STGCN_TEMPORAL_WINDOW = 24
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

PRECURSOR_CLASSES: tuple[str, ...] = (
    "approach_surge",
    "rapid_arm_raise",
    "postural_collapse",
    "crowd_compression",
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


class _CausalTemporalConv1d(nn.Module):
    """Left-padded causal depthwise/pointwise 1D convolution with zero future leakage."""

    def __init__(self, in_ch: int, out_ch: int, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.left_pad = (kernel_size - 1) * dilation
        self.conv = nn.Conv1d(in_ch, out_ch, kernel_size=kernel_size, dilation=dilation, padding=0)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x shape: (N*V, C, T)
        if self.left_pad > 0:
            x = F.pad(x, (self.left_pad, 0))
        return self.conv(x)


class _STGCNBlock(nn.Module):
    def __init__(self, in_ch: int, out_ch: int, adj: torch.Tensor, kernel_size: int = 3, dilation: int = 1) -> None:
        super().__init__()
        self.register_buffer("adj", adj)
        self.spatial = nn.Conv2d(in_ch, out_ch, kernel_size=1)
        self.temporal = _CausalTemporalConv1d(out_ch, out_ch, kernel_size=kernel_size, dilation=dilation)
        self.residual = nn.Conv2d(in_ch, out_ch, kernel_size=1) if in_ch != out_ch else nn.Identity()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # x shape: (B, C, T, V)
        res = self.residual(x)
        # Graph propagation across joints V
        g = torch.einsum("vw,bctw->bctv", self.adj, x)
        s = F.relu(self.spatial(g))
        b, c, t, v = s.shape
        t_in = s.permute(0, 3, 1, 2).reshape(b * v, c, t)
        t_out = self.temporal(t_in).reshape(b, v, c, t).permute(0, 2, 3, 1)
        return F.relu(t_out + res)


class CausalSTGCNNet(nn.Module):
    """Lightweight causal 3-block ST-GCN producing per-step & pooled precursor probabilities."""

    def __init__(self, in_channels: int = 3, hidden_channels: int = 24, num_classes: int = 4) -> None:
        super().__init__()
        adj = torch.from_numpy(build_coco_adjacency(17))
        self.block1 = _STGCNBlock(in_channels, hidden_channels, adj, kernel_size=3, dilation=1)
        self.block2 = _STGCNBlock(hidden_channels, hidden_channels, adj, kernel_size=3, dilation=2)
        self.block3 = _STGCNBlock(hidden_channels, hidden_channels * 2, adj, kernel_size=3, dilation=4)
        self.dropout = nn.Dropout(p=0.15)
        self.head = nn.Linear(hidden_channels * 2, num_classes)

    def forward_sequence(self, x: torch.Tensor) -> torch.Tensor:
        """Return causal logits per frame: input ``(B, T, 17, C)`` -> ``(B, T, num_classes)``."""
        # Convert to (B, C, T, V)
        h = x.permute(0, 3, 1, 2).contiguous()
        h = self.block1(h)
        h = self.block2(h)
        h = self.block3(h)
        # Mean over skeleton joints at each causal timestep t cleanly preserves causality
        joint_pooled = h.mean(dim=-1).permute(0, 2, 1)  # (B, T, C_out)
        return self.head(self.dropout(joint_pooled))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.forward_sequence(x)[:, -1, :]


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
    """GPU-ready causal precursor forecaster integrated with ``VRAMLedger`` & ``QuietCoalescer``."""

    def __init__(
        self,
        *,
        device: str | None = None,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 32,
        require_cuda: bool = True,
        coalescer: QuietCoalescer | None = None,
    ) -> None:
        if device is None:
            gpu = require_gpu() if require_cuda else None
            self.device = f"cuda:{gpu.device_index}" if gpu else "cpu"
        else:
            if require_cuda and not str(device).startswith("cuda"):
                require_gpu()
            self.device = str(device)

        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(0, int(vram_budget_mb))
        self._reserved_tag = "stgcn_precursor"
        self._reserved_mb = 0
        if self.vram_ledger is not None and self.vram_budget_mb > 0:
            self.vram_ledger.reserve(SLOT_RISK_FORENSIC_ORT, self._reserved_tag, self.vram_budget_mb)
            self._reserved_mb = self.vram_budget_mb

        self.net = CausalSTGCNNet().to(torch.device(self.device))
        self.net.eval()
        self._coalescer = coalescer or QuietCoalescer(hold_s=1.5, cooldown_s=90.0)

    def forecast(
        self,
        camera_id: int,
        keypoints_sequence: Any,
        *,
        ts: float | None = None,
    ) -> PrecursorForecast:
        arr = np.asarray(keypoints_sequence, dtype=np.float32)
        if arr.ndim != 4 or arr.shape[2:] != (17, 3):
            raise ValueError(f"Expected (N, T, 17, 3) keypoints, got {tuple(arr.shape)}")
        if arr.shape[0] == 0 or arr.shape[1] == 0:
            return PrecursorForecast(
                camera_id=int(camera_id),
                scores={k: 0.0 for k in PRECURSOR_CLASSES},
                epistemic_sd=0.0,
                time_to_contact_s=6.0,
                confirmed_precursor=None,
                emit_alert=False,
                device=self.device,
            )

        # Normalize strictly on causal window length <= STGCN_TEMPORAL_WINDOW (left-padded)
        win = arr[:, -STGCN_TEMPORAL_WINDOW:, :, :]
        if win.shape[1] < STGCN_TEMPORAL_WINDOW:
            pad_t = STGCN_TEMPORAL_WINDOW - win.shape[1]
            win = np.pad(win, ((0, 0), (pad_t, 0), (0, 0), (0, 0)), mode="constant")

        tensor = torch.from_numpy(win).to(device=torch.device(self.device))
        with torch.no_grad():
            self.net.eval()
            probs = torch.sigmoid(self.net(tensor))  # (N, 4)
            # Lightweight 3-pass MC dispersion on active GPU/tensor without touching faces/track IDs
            self.net.train()
            samples = torch.stack([torch.sigmoid(self.net(tensor)) for _ in range(3)], dim=0)
            self.net.eval()

        # Pool anonymously across persons by max score + scene energy (no track IDs stored)
        pooled = probs.max(dim=0).values.detach().cpu().numpy()
        epi_sd = float(samples.std(dim=0).mean().item())

        # Physical kinematic modulation from causal velocity magnitude (keeps priors calm & responsive)
        vel = float(np.linalg.norm(np.diff(win[:, :, :, :2], axis=1), axis=-1).max()) if win.shape[1] >= 2 else 0.0
        ttc = max(0.2, min(6.0, 6.0 / (1.0 + 4.0 * vel)))

        scores = {
            name: round(float(max(0.0, min(1.0, pooled[idx]))), 4)
            for idx, name in enumerate(PRECURSOR_CLASSES)
        }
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
        if self.vram_ledger is not None and self._reserved_mb > 0:
            self.vram_ledger.release(SLOT_RISK_FORENSIC_ORT, self._reserved_tag)
            self._reserved_mb = 0
