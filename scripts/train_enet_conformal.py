#!/usr/bin/env python3
"""Train custom FP16 Temporal-MLP E-Net on PyTorch CUDA and export opset-18 FP16 ONNX.

GPU-only invariant:
- Calls :func:`sentinel.inference.gpu.require_gpu` before allocating any model or
  dataset tensors. Never trains or exports on CPU.
- Trains a 3-layer Temporal-MLP over propensity-weighted ``(B, T=8, D=25)``
  ``FEATURE_ALLOWLIST`` sequences minimizing composite Pinball + Brier + log-wealth
  regret (Kelly/GRO) loss across all 10 Early Warning patterns.
- Exports a pure FP16 opset-18 ONNX graph (``enet_fp16.onnx``) using exclusively
  ``MatMul``, ``Add``, ``Relu``, ``Tanh``, and ``Mul`` operators (zero ``int64``
  host shape tensors so ONNX Runtime initializes cleanly with
  ``session.disable_cpu_ep_fallback = "1"`` on CUDA 13 / ORT 1.32+).
- Writes SHA-256 manifest ``enet_fp16.manifest.json`` via :mod:`sentinel.risk.manifest`
  and optionally triggers :func:`sentinel.patterns.calibration.invalidate_stale_calibrations`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sentinel.inference.gpu import require_gpu  # noqa: E402
from sentinel.patterns import calibration as cal  # noqa: E402
from sentinel.patterns import catalog  # noqa: E402
from sentinel.risk.conformal import validate_allowlisted_features  # noqa: E402
from sentinel.risk.debiased_calibrator import clamp_propensity  # noqa: E402
from sentinel.risk.eprocess import standardize_allowlist_window  # noqa: E402
from sentinel.risk.manifest import (  # noqa: E402
    ENET_DEFAULT_DELTA_BOUND,
    ENET_FEATURES,
    ENET_FILENAME,
    ENET_OPSET_VERSION,
    ENET_PATTERNS,
    ENET_WINDOW_T,
    ENetManifest,
    write_enet_manifest,
)

# ONNX Protobuf wire constants (verified against ONNX IR v8 / opset 18 spec).
_ONNX_IR_VERSION = 8
_TENSOR_FLOAT16 = 10


def _varint(value: int) -> bytes:
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field_varint(field_num: int, value: int) -> bytes:
    return _varint((field_num << 3) | 0) + _varint(value)


def _field_bytes(field_num: int, payload: bytes | str) -> bytes:
    raw = payload.encode("utf-8") if isinstance(payload, str) else payload
    return _varint((field_num << 3) | 2) + _varint(len(raw)) + raw


def _onnx_tensor_fp16(name: str, array: np.ndarray) -> bytes:
    arr = np.ascontiguousarray(array, dtype="<f2")
    parts = [_field_varint(1, int(d)) for d in arr.shape]
    parts.append(_field_varint(2, _TENSOR_FLOAT16))
    parts.append(_field_bytes(8, name))
    parts.append(_field_bytes(9, arr.tobytes()))
    return b"".join(parts)


def _onnx_value_info_fp16(name: str, dims: tuple[int | str, ...]) -> bytes:
    dim_msgs = []
    for d in dims:
        if isinstance(d, str):
            dim_msgs.append(_field_bytes(1, _field_bytes(2, d)))
        else:
            dim_msgs.append(_field_bytes(1, _field_varint(1, int(d))))
    shape_msg = b"".join(dim_msgs)
    tensor_type_msg = _field_varint(1, _TENSOR_FLOAT16) + _field_bytes(2, shape_msg)
    type_msg = _field_bytes(1, tensor_type_msg)
    return _field_bytes(1, name) + _field_bytes(2, type_msg)


def _onnx_node(op_type: str, inputs: list[str], outputs: list[str], name: str) -> bytes:
    parts = [_field_bytes(1, inp) for inp in inputs]
    parts.extend(_field_bytes(2, out) for out in outputs)
    parts.append(_field_bytes(3, name))
    parts.append(_field_bytes(4, op_type))
    return b"".join(parts)


class TemporalENetMLP(nn.Module):
    """3-layer spatio-temporal MLP over ``(B, T=8, D=25)`` with zero shape/index ops."""

    def __init__(
        self,
        *,
        window_t: int = ENET_WINDOW_T,
        in_features: int = len(ENET_FEATURES),
        hidden1: int = 48,
        hidden2: int = 24,
        out_patterns: int = len(ENET_PATTERNS),
        delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
    ) -> None:
        super().__init__()
        self.window_t = int(window_t)
        self.in_features = int(in_features)
        self.hidden1 = int(hidden1)
        self.hidden2 = int(hidden2)
        self.out_patterns = int(out_patterns)
        self.delta_bound = float(delta_bound)

        self.w1 = nn.Parameter(torch.empty(self.in_features, self.hidden1))
        self.b1 = nn.Parameter(torch.zeros(1, 1, self.hidden1))
        self.w_time = nn.Parameter(torch.empty(1, self.window_t, self.window_t))
        self.b_time = nn.Parameter(torch.zeros(1, self.window_t, self.hidden1))
        self.w2 = nn.Parameter(torch.empty(self.hidden1, self.hidden2))
        self.b2 = nn.Parameter(torch.zeros(1, 1, self.hidden2))
        self.w_pool = nn.Parameter(torch.empty(1, 1, self.window_t))
        self.b_pool = nn.Parameter(torch.zeros(1, 1, self.hidden2))
        self.w3 = nn.Parameter(torch.empty(self.hidden2, self.out_patterns))
        self.b3 = nn.Parameter(torch.zeros(1, 1, self.out_patterns))
        self._reset_parameters()

    def _reset_parameters(self) -> None:
        nn.init.xavier_uniform_(self.w1, gain=0.8)
        nn.init.xavier_uniform_(self.w2, gain=0.8)
        nn.init.xavier_uniform_(self.w3, gain=0.25)
        with torch.no_grad():
            eye_t = torch.eye(self.window_t) * 0.6 + (1.0 / self.window_t) * 0.4
            self.w_time.copy_(eye_t.unsqueeze(0))
            # Causal recency-weighted readout across T=8 steps
            weights = torch.linspace(0.4, 1.6, steps=self.window_t)
            self.w_pool.copy_((weights / weights.sum()).view(1, 1, self.window_t))

    def forward(self, features: torch.Tensor) -> torch.Tensor:
        scale = torch.tensor(self.delta_bound, dtype=features.dtype, device=features.device)
        h1 = torch.relu(torch.matmul(features, self.w1) + self.b1)
        ht = torch.relu(torch.matmul(self.w_time, h1) + self.b_time)
        h2 = torch.relu(torch.matmul(ht, self.w2) + self.b2)
        hp = torch.relu(torch.matmul(self.w_pool, h2) + self.b_pool)
        raw = torch.matmul(hp, self.w3) + self.b3
        return torch.tanh(raw) * scale


def serialize_enet_fp16_onnx(model: TemporalENetMLP) -> bytes:
    """Serialize *model* directly into an opset-18 FP16 ``ModelProto`` with zero host shape ops."""
    with torch.no_grad():
        fp16_state = {
            name: param.detach().to(device="cpu", dtype=torch.float16).numpy()
            for name, param in model.named_parameters()
        }
    delta_scale = np.full((1, 1, model.out_patterns), model.delta_bound, dtype=np.float16)

    initializers = [
        _onnx_tensor_fp16("w1", fp16_state["w1"]),
        _onnx_tensor_fp16("b1", fp16_state["b1"]),
        _onnx_tensor_fp16("w_time", fp16_state["w_time"]),
        _onnx_tensor_fp16("b_time", fp16_state["b_time"]),
        _onnx_tensor_fp16("w2", fp16_state["w2"]),
        _onnx_tensor_fp16("b2", fp16_state["b2"]),
        _onnx_tensor_fp16("w_pool", fp16_state["w_pool"]),
        _onnx_tensor_fp16("b_pool", fp16_state["b_pool"]),
        _onnx_tensor_fp16("w3", fp16_state["w3"]),
        _onnx_tensor_fp16("b3", fp16_state["b3"]),
        _onnx_tensor_fp16("delta_scale", delta_scale),
    ]

    nodes = [
        _onnx_node("MatMul", ["features", "w1"], ["mm1"], "MatMul_1"),
        _onnx_node("Add", ["mm1", "b1"], ["add1"], "Add_1"),
        _onnx_node("Relu", ["add1"], ["h1"], "Relu_1"),
        _onnx_node("MatMul", ["w_time", "h1"], ["mm_time"], "MatMul_Time"),
        _onnx_node("Add", ["mm_time", "b_time"], ["add_time"], "Add_Time"),
        _onnx_node("Relu", ["add_time"], ["ht"], "Relu_Time"),
        _onnx_node("MatMul", ["ht", "w2"], ["mm2"], "MatMul_2"),
        _onnx_node("Add", ["mm2", "b2"], ["add2"], "Add_2"),
        _onnx_node("Relu", ["add2"], ["h2"], "Relu_2"),
        _onnx_node("MatMul", ["w_pool", "h2"], ["mm_pool"], "MatMul_Pool"),
        _onnx_node("Add", ["mm_pool", "b_pool"], ["add_pool"], "Add_Pool"),
        _onnx_node("Relu", ["add_pool"], ["hp"], "Relu_Pool"),
        _onnx_node("MatMul", ["hp", "w3"], ["mm3"], "MatMul_3"),
        _onnx_node("Add", ["mm3", "b3"], ["add3"], "Add_3"),
        _onnx_node("Tanh", ["add3"], ["tanh3"], "Tanh_Out"),
        _onnx_node("Mul", ["tanh3", "delta_scale"], ["delta_log_e"], "Mul_Scale"),
    ]

    inp_vi = _onnx_value_info_fp16("features", ("batch", model.window_t, model.in_features))
    out_vi = _onnx_value_info_fp16("delta_log_e", ("batch", 1, model.out_patterns))

    graph_parts = [_field_bytes(1, n) for n in nodes]
    graph_parts.append(_field_bytes(2, "sentinel_enet_fp16_graph"))
    graph_parts.extend(_field_bytes(5, init) for init in initializers)
    graph_parts.append(_field_bytes(11, inp_vi))
    graph_parts.append(_field_bytes(12, out_vi))
    graph_msg = b"".join(graph_parts)

    opset_msg = _field_bytes(1, "") + _field_varint(2, ENET_OPSET_VERSION)
    model_msg = b"".join(
        [
            _field_varint(1, _ONNX_IR_VERSION),
            _field_bytes(2, "sentinel.risk.train_enet_conformal"),
            _field_bytes(3, "1.0"),
            _field_bytes(7, graph_msg),
            _field_bytes(8, opset_msg),
        ]
    )
    return model_msg


@dataclass(frozen=True)
class TrainingDataset:
    sequences: np.ndarray  # (N, 8, 25) float16
    pattern_idx: np.ndarray  # (N,) int64
    labels: np.ndarray  # (N,) float32
    base_logits: np.ndarray  # (N,) float32
    ht_weights: np.ndarray  # (N,) float32
    group_id: np.ndarray | None = None  # (N,) int64 physical-window source ID

    def resolved_group_ids(self) -> np.ndarray:
        if self.group_id is not None:
            return np.asarray(self.group_id, dtype=np.int64)
        return np.arange(self.sequences.shape[0], dtype=np.int64)


PROVENANCE_CLEAN = "clean_commercial"

_NONNEG_FEATURES: frozenset[str] = frozenset(
    {
        "min_distance",
        "object_wrist_distance",
        "dwell_s",
        "overlap_low_velocity_s",
        "post_fall_stillness_s",
        "wrist_torso_dwell_s",
        "egress_accel",
        "follow_distance",
        "pacing_reversals",
    }
)
_UNIT_INTERVAL_FEATURES: frozenset[str] = frozenset(
    {
        "pocket_tuck_ratio",
        "crouch_shield_ratio",
    }
)
_CORR_INTERVAL_FEATURES: frozenset[str] = frozenset({"tandem_speed_corr"})

_CORPUS_CLASS_TO_PATTERN: dict[str, str] = {
    "rapid_arm_raise": "contact_impulse",
    "postural_collapse": "person_down",
    "concealment_tuck": "concealment_egress",
    "grab_and_egress": "concealment_egress",
    "evasive_loiter": "evasive_shielding",
    "approach_surge": "rapid_approach",
    "crowd_compression": "crowd_convergence",
    "tandem_tailgate": "tailgating_bypass",
}


def _clamp_synthetic_feature(fname: str, val: float) -> float:
    """Enforce physical positivity and domain bounds on synthetic allowlisted features."""
    if fname in _NONNEG_FEATURES:
        return max(0.0, float(val))
    if fname in _UNIT_INTERVAL_FEATURES:
        return min(1.0, max(0.0, float(val)))
    if fname in _CORR_INTERVAL_FEATURES:
        return min(1.0, max(-1.0, float(val)))
    if fname == "group_size":
        return max(1.0, float(val))
    return float(val)


def build_synthetic_bootstrap_dataset(
    *,
    samples_per_pattern: int = 80,
    seed: int = 42,
    sibling_negatives_per_sample: int = 4,
) -> TrainingDataset:
    """Generate propensity-weighted ``(T=8, D=25)`` allowlisted sequences across all 10 patterns.

    Each physical trajectory receives a unique ``group_id`` shared across its primary row and
    any deterministically rotated sibling-class ``y=0`` negative rows so group-level
    train/calibration splits have zero sequence leakage while guaranteeing rich held-out
    negative calibration coverage (``n_cal >= 24`` per pattern at default settings).
    """
    rng = np.random.default_rng(seed)
    seqs: list[np.ndarray] = []
    p_idxs: list[int] = []
    labels: list[float] = []
    logits: list[float] = []
    ht_ws: list[float] = []
    gids: list[int] = []

    n_pats = len(ENET_PATTERNS)
    n_sib = max(0, min(int(sibling_negatives_per_sample), n_pats - 1))
    next_gid = 0

    for pat_idx, pat_name in enumerate(ENET_PATTERNS):
        spec = catalog.PATTERNS[pat_name]
        other_pats = [idx for idx in range(n_pats) if idx != pat_idx]
        for i in range(samples_per_pattern):
            gid = next_gid
            next_gid += 1
            is_pos = (i % 3) == 0
            frames: list[dict[str, float]] = []
            for t in range(ENET_WINDOW_T):
                # Ramp physical intensity across the 8 frames for positive events
                ramp = (t + 1) / float(ENET_WINDOW_T) if is_pos else 0.0
                fdict: dict[str, float] = {}
                for fname, prior in spec.priors.items():
                    sign = 1.0 if prior.weight >= 0.0 else -1.0
                    shift = sign * (1.85 * ramp) if is_pos else (-0.35 * sign)
                    noise = float(rng.normal(0.0, 0.45))
                    val = _clamp_synthetic_feature(fname, prior.mean + (shift + noise) * prior.std)
                    fdict[fname] = val
                frames.append(validate_allowlisted_features(fdict))
            seq_fp16 = standardize_allowlist_window(frames)
            base_l = cal.logit_prior(pat_name, frames[-1])
            # Simulate MNAR propensity: sampled negatives have pi in [0.05, 0.5], labeled alerts have pi = 1.0
            pi = 1.0 if is_pos else float(rng.choice([0.05, 0.10, 0.25, 1.0]))
            base_w = 1.0 / clamp_propensity(pi)

            seqs.append(seq_fp16)
            p_idxs.append(pat_idx)
            labels.append(1.0 if is_pos else 0.0)
            logits.append(float(base_l))
            ht_ws.append(base_w)
            gids.append(gid)

            if n_sib > 0 and other_pats:
                offset = (i * n_sib) % len(other_pats)
                for k in range(n_sib):
                    other_idx = other_pats[(offset + k) % len(other_pats)]
                    other_name = ENET_PATTERNS[other_idx]
                    seqs.append(seq_fp16)
                    p_idxs.append(other_idx)
                    labels.append(0.0)
                    logits.append(float(cal.logit_prior(other_name, frames[-1])))
                    ht_ws.append(0.25 * base_w)
                    gids.append(gid)

    ht_arr = np.asarray(ht_ws, dtype=np.float32)
    ht_arr = ht_arr / max(float(np.mean(ht_arr)), 1e-6)
    return TrainingDataset(
        sequences=np.stack(seqs, axis=0).astype(np.float16),
        pattern_idx=np.asarray(p_idxs, dtype=np.int64),
        labels=np.asarray(labels, dtype=np.float32),
        base_logits=np.asarray(logits, dtype=np.float32),
        ht_weights=ht_arr,
        group_id=np.asarray(gids, dtype=np.int64),
    )


def load_corpus_dataset(corpus_path: Path | str) -> TrainingDataset:
    """Load a clean-commercial behavioral corpus exported by ``scripts/datasets_patterns.py``.

    Fails closed if top-level or any per-window ``provenance`` is missing or not
    ``"clean_commercial"``. Expands benign foils and sibling classes as ``y=0``
    negatives across all 10 patterns so every pattern calibrates ``null_mgf_log_z``
    cleanly without falling back to ``delta_bound``.
    """
    path = Path(corpus_path)
    meta_path = path / "metadata.json" if path.is_dir() else path
    if not meta_path.is_file():
        raise FileNotFoundError(f"Corpus metadata file not found: {meta_path}")
    raw = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Corpus metadata must be a JSON object")
    top_prov = raw.get("provenance")
    if top_prov != PROVENANCE_CLEAN:
        raise ValueError(
            f"Corpus provenance must be {PROVENANCE_CLEAN!r}, got {top_prov!r} (refusing non-commercial data)"
        )

    npz_path = meta_path.with_name("corpus.npz")
    if npz_path.is_file():
        with np.load(npz_path, allow_pickle=False) as npz:
            if "enet_feature_names" in npz:
                names = [str(n) for n in npz["enet_feature_names"].tolist()]
                disallowed = [n for n in names if n not in catalog.FEATURE_ALLOWLIST]
                if disallowed:
                    raise ValueError(f"Corpus npz contains non-allowlisted features: {disallowed}")

    windows = raw.get("windows")
    if not isinstance(windows, list) or not windows:
        raise ValueError("Corpus metadata contains no windows")

    seqs: list[np.ndarray] = []
    p_idxs: list[int] = []
    labels: list[float] = []
    logits: list[float] = []
    ht_ws: list[float] = []
    gids: list[int] = []
    neg_expansion_scale = 0.25

    for idx, entry in enumerate(windows):
        if not isinstance(entry, dict):
            raise ValueError(f"Corpus window {idx} is not a JSON object")
        rec_prov = entry.get("provenance")
        if rec_prov != PROVENANCE_CLEAN:
            raise ValueError(
                f"Corpus window {idx} provenance must be {PROVENANCE_CLEAN!r}, got {rec_prov!r}"
            )
        raw_frames = entry.get("frames")
        if not isinstance(raw_frames, list) or not raw_frames:
            raise ValueError(f"Corpus window {idx} has no frames")
        frames = [validate_allowlisted_features(f) for f in raw_frames]
        seq_fp16 = standardize_allowlist_window(frames)
        pi = clamp_propensity(float(entry.get("sampling_propensity", 1.0)))
        role_w = max(1e-3, float(entry.get("role_weight", 1.0)))
        base_w = role_w / pi

        cls_name = str(entry.get("class_name", ""))
        mapped_pat = _CORPUS_CLASS_TO_PATTERN.get(cls_name, str(entry.get("pattern", "")))
        is_hn = bool(entry.get("is_hard_negative", False)) or int(entry.get("label", 0)) == 0

        if is_hn:
            # Benign hard-negative foils are valid H0 negatives for every pattern.
            for pat_idx, pat_name in enumerate(ENET_PATTERNS):
                seqs.append(seq_fp16)
                p_idxs.append(pat_idx)
                labels.append(0.0)
                logits.append(float(cal.logit_prior(pat_name, frames[-1])))
                ht_ws.append(base_w * neg_expansion_scale)
                gids.append(idx)
        else:
            if mapped_pat not in catalog.PATTERNS:
                raise ValueError(f"Unknown pattern {mapped_pat!r} in corpus window {idx}")
            target_idx = ENET_PATTERNS.index(mapped_pat)
            seqs.append(seq_fp16)
            p_idxs.append(target_idx)
            labels.append(1.0)
            logits.append(float(entry.get("base_logit", cal.logit_prior(mapped_pat, frames[-1]))))
            ht_ws.append(base_w)
            gids.append(idx)

            # Sibling-class negatives ensure every pattern has H0 coverage even without foils.
            for pat_idx, pat_name in enumerate(ENET_PATTERNS):
                if pat_idx == target_idx:
                    continue
                seqs.append(seq_fp16)
                p_idxs.append(pat_idx)
                labels.append(0.0)
                logits.append(float(cal.logit_prior(pat_name, frames[-1])))
                ht_ws.append(base_w * neg_expansion_scale)
                gids.append(idx)

    ht_arr = np.asarray(ht_ws, dtype=np.float32)
    ht_arr = ht_arr / max(float(np.mean(ht_arr)), 1e-6)
    return TrainingDataset(
        sequences=np.stack(seqs, axis=0).astype(np.float16),
        pattern_idx=np.asarray(p_idxs, dtype=np.int64),
        labels=np.asarray(labels, dtype=np.float32),
        base_logits=np.asarray(logits, dtype=np.float32),
        ht_weights=ht_arr,
        group_id=np.asarray(gids, dtype=np.int64),
    )


def load_exported_json_dataset(input_json: Path | str) -> TrainingDataset:
    raw = json.loads(Path(input_json).read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "provenance" in raw and raw.get("provenance") != PROVENANCE_CLEAN:
        raise ValueError(
            f"Refusing non-commercial provenance {raw.get('provenance')!r} in E-Net training JSON"
        )
    windows = raw.get("windows") if isinstance(raw, dict) else None
    if not isinstance(windows, list) or not windows:
        raise ValueError("Exported training JSON contains no windows")

    seqs: list[np.ndarray] = []
    p_idxs: list[int] = []
    labels: list[float] = []
    logits: list[float] = []
    ht_ws: list[float] = []
    gids: list[int] = []

    for idx, entry in enumerate(windows):
        if isinstance(entry, dict) and "provenance" in entry and entry.get("provenance") != PROVENANCE_CLEAN:
            raise ValueError(
                f"Refusing non-commercial window provenance {entry.get('provenance')!r} in E-Net training JSON"
            )
        pat_name = str(entry["pattern"])
        if pat_name not in catalog.PATTERNS:
            raise ValueError(f"Unknown pattern {pat_name!r} in training window")
        frames = [validate_allowlisted_features(f) for f in entry["frames"]]
        seq_fp16 = standardize_allowlist_window(frames)
        y = 1.0 if int(entry["label"]) == 1 else 0.0
        pi = clamp_propensity(float(entry.get("sampling_propensity", 1.0)))
        role_w = max(1e-3, float(entry.get("role_weight", 1.0)))
        base_l = float(entry.get("base_logit", cal.logit_prior(pat_name, frames[-1])))

        seqs.append(seq_fp16)
        p_idxs.append(ENET_PATTERNS.index(pat_name))
        labels.append(y)
        logits.append(base_l)
        ht_ws.append(role_w / pi)
        gids.append(idx)

    ht_arr = np.asarray(ht_ws, dtype=np.float32)
    ht_arr = ht_arr / max(float(np.mean(ht_arr)), 1e-6)
    return TrainingDataset(
        sequences=np.stack(seqs, axis=0).astype(np.float16),
        pattern_idx=np.asarray(p_idxs, dtype=np.int64),
        labels=np.asarray(labels, dtype=np.float32),
        base_logits=np.asarray(logits, dtype=np.float32),
        ht_weights=ht_arr,
        group_id=np.asarray(gids, dtype=np.int64),
    )


def merge_training_datasets(datasets: Sequence[TrainingDataset]) -> TrainingDataset:
    """Concatenate one or more :class:`TrainingDataset` sources with globally disjoint ``group_id``s."""
    if not datasets:
        raise ValueError("At least one TrainingDataset is required")
    if len(datasets) == 1:
        return datasets[0]
    seqs = np.concatenate([d.sequences for d in datasets], axis=0).astype(np.float16)
    p_idx = np.concatenate([d.pattern_idx for d in datasets], axis=0).astype(np.int64)
    lbls = np.concatenate([d.labels for d in datasets], axis=0).astype(np.float32)
    lgts = np.concatenate([d.base_logits for d in datasets], axis=0).astype(np.float32)
    ht_w = np.concatenate([d.ht_weights for d in datasets], axis=0).astype(np.float32)
    ht_w = ht_w / max(float(np.mean(ht_w)), 1e-6)

    offset = 0
    remapped_gids: list[np.ndarray] = []
    for d in datasets:
        g = d.resolved_group_ids()
        if g.size == 0:
            remapped_gids.append(np.empty(0, dtype=np.int64))
            continue
        _, inv = np.unique(g, return_inverse=True)
        remapped_gids.append(inv.astype(np.int64) + offset)
        offset += int(inv.max()) + 1
    merged_gids = np.concatenate(remapped_gids, axis=0).astype(np.int64)

    return TrainingDataset(
        sequences=seqs,
        pattern_idx=p_idx,
        labels=lbls,
        base_logits=lgts,
        ht_weights=ht_w,
        group_id=merged_gids,
    )


def ensure_multiclass_negative_coverage(
    dataset: TrainingDataset,
    *,
    min_negatives_per_pattern: int = 120,
    seed: int = 42,
) -> TrainingDataset:
    """Ensure every pattern has distinct ``y=0`` physical-window negatives from foils & sibling classes.

    Draws strictly without replacement across distinct physical ``group_id``s (first from
    benign/negative physical windows of other patterns, then from sibling-class windows),
    preserving each borrowed window's original ``group_id`` so train/calibration group
    splits remain 100% leak-free.
    """
    rng = np.random.default_rng(seed)
    src_gids = dataset.resolved_group_ids()

    extra_seqs: list[np.ndarray] = []
    extra_p: list[int] = []
    extra_y: list[float] = []
    extra_l: list[float] = []
    extra_w: list[float] = []
    extra_g: list[int] = []

    # Build one representative row index per unique physical group_id for Tier 1 (negatives) and Tier 2 (siblings).
    neg_gid_to_row: dict[int, int] = {}
    all_gid_to_row: dict[int, int] = {}
    for row_i in range(dataset.sequences.shape[0]):
        gid = int(src_gids[row_i])
        if gid not in all_gid_to_row:
            all_gid_to_row[gid] = row_i
        if dataset.labels[row_i] < 0.5 and gid not in neg_gid_to_row:
            neg_gid_to_row[gid] = row_i

    for pat_idx, pat_name in enumerate(ENET_PATTERNS):
        pat_mask = dataset.pattern_idx == pat_idx
        cur_neg_gids = set(src_gids[pat_mask & (dataset.labels < 0.5)].tolist())
        existing_pat_gids = set(src_gids[pat_mask].tolist())
        needed = max(0, int(min_negatives_per_pattern) - len(cur_neg_gids))
        if needed == 0:
            continue

        # Tier 1: distinct benign/negative physical windows not already associated with pat_idx.
        tier1_rows = [row_i for gid, row_i in neg_gid_to_row.items() if gid not in existing_pat_gids]
        # Tier 2: distinct sibling-class physical windows (from other patterns) not in existing_pat_gids or Tier 1.
        tier1_gids = {int(src_gids[r]) for r in tier1_rows}
        tier2_rows = [
            row_i
            for gid, row_i in all_gid_to_row.items()
            if gid not in existing_pat_gids and gid not in tier1_gids
        ]

        chosen_rows: list[int] = []
        if tier1_rows:
            perm1 = rng.permutation(len(tier1_rows))
            for idx_pos in perm1[:needed]:
                chosen_rows.append(tier1_rows[int(idx_pos)])
        remaining = needed - len(chosen_rows)
        if remaining > 0 and tier2_rows:
            perm2 = rng.permutation(len(tier2_rows))
            for idx_pos in perm2[:remaining]:
                chosen_rows.append(tier2_rows[int(idx_pos)])

        prior_bias = float(catalog.PATTERNS[pat_name].bias)
        for src_i in chosen_rows:
            extra_seqs.append(dataset.sequences[src_i])
            extra_p.append(pat_idx)
            extra_y.append(0.0)
            extra_l.append(prior_bias)
            extra_w.append(0.25)
            extra_g.append(int(src_gids[src_i]))

    if not extra_seqs:
        return dataset

    seqs = np.concatenate([dataset.sequences, np.stack(extra_seqs, axis=0).astype(np.float16)], axis=0)
    p_idx = np.concatenate([dataset.pattern_idx, np.asarray(extra_p, dtype=np.int64)], axis=0)
    lbls = np.concatenate([dataset.labels, np.asarray(extra_y, dtype=np.float32)], axis=0)
    lgts = np.concatenate([dataset.base_logits, np.asarray(extra_l, dtype=np.float32)], axis=0)
    ht_w = np.concatenate([dataset.ht_weights, np.asarray(extra_w, dtype=np.float32)], axis=0)
    ht_w = ht_w / max(float(np.mean(ht_w)), 1e-6)
    gids = np.concatenate([src_gids, np.asarray(extra_g, dtype=np.int64)], axis=0)
    return TrainingDataset(
        sequences=seqs,
        pattern_idx=p_idx,
        labels=lbls,
        base_logits=lgts,
        ht_weights=ht_w,
        group_id=gids,
    )


def load_training_dataset(
    *,
    synthetic_bootstrap: bool = False,
    corpus_path: Path | str | None = None,
    input_json: Path | str | None = None,
    samples_per_pattern: int = 80,
    seed: int = 42,
) -> TrainingDataset:
    """Load and compose training data from any combination of bootstrap, corpus, and input JSON."""
    parts: list[TrainingDataset] = []
    if synthetic_bootstrap:
        parts.append(build_synthetic_bootstrap_dataset(samples_per_pattern=samples_per_pattern, seed=seed))
    if corpus_path is not None:
        parts.append(load_corpus_dataset(corpus_path))
    if input_json is not None:
        parts.append(load_exported_json_dataset(input_json))
    if not parts:
        raise ValueError("At least one data source is required (--synthetic-bootstrap, --corpus, or --input-json)")
    merged = merge_training_datasets(parts)
    return ensure_multiclass_negative_coverage(merged, seed=seed)


def calibrate_null_mgf_log_z(
    cal_out: np.ndarray,
    p_cal: np.ndarray,
    y_cal: np.ndarray,
    *,
    delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
) -> dict[str, float]:
    """Compute Empirical-Bernstein 99% upper confidence bound on per-pattern null log-MGF."""
    cal_arr = np.asarray(cal_out, dtype=np.float64)
    p_arr = np.asarray(p_cal, dtype=np.int64)
    y_arr = np.asarray(y_cal, dtype=np.float64)
    bound = float(delta_bound)
    span = math.exp(bound) - math.exp(-bound)
    log_inv_d = math.log(100.0)
    null_mgf_log_z: dict[str, float] = {}

    for pat_idx, pat_name in enumerate(ENET_PATTERNS):
        mask = (y_arr < 0.5) & (p_arr == pat_idx)
        if not np.any(mask):
            mask = y_arr < 0.5
        if np.any(mask):
            r_vals = np.clip(cal_arr[mask, pat_idx], -bound, bound)
            exp_r = np.exp(r_vals)
            n_r = float(exp_r.size)
            mean_e = float(np.mean(exp_r))
            var_e = float(np.var(exp_r, ddof=1)) if exp_r.size > 1 else (math.exp(bound) ** 2)
            ucb_z = mean_e + math.sqrt(2.0 * var_e * log_inv_d / n_r) + (3.0 * span * log_inv_d) / n_r
            # Since exp(r) <= exp(bound) deterministically, log(E[exp(r)]) <= bound is an exact upper bound.
            null_mgf_log_z[pat_name] = round(min(bound, math.log(max(ucb_z, 1.0))), 6)
        else:
            null_mgf_log_z[pat_name] = round(bound, 6)
    return null_mgf_log_z


def _stratified_train_cal_split(
    pattern_idx: np.ndarray,
    labels: np.ndarray,
    *,
    group_id: np.ndarray | None = None,
    cal_fraction: float = 0.20,
    seed: int = 42,
) -> tuple[np.ndarray, np.ndarray]:
    """Deterministic group-level stratified train/calibration split with zero window leakage.

    All rows sharing a physical ``group_id`` are assigned atomically to either ``tr_idx``
    or ``cal_idx``, guaranteeing ``set(group_id[tr_idx]).isdisjoint(set(group_id[cal_idx]))``
    whenever at least two distinct physical windows exist.
    """
    rng = np.random.default_rng(seed)
    p_arr = np.asarray(pattern_idx, dtype=np.int64)
    y_bin = (np.asarray(labels, dtype=np.float32) >= 0.5).astype(np.int64)
    g_arr = (
        np.asarray(group_id, dtype=np.int64)
        if group_id is not None
        else np.arange(p_arr.size, dtype=np.int64)
    )

    gid_to_rows: dict[int, list[int]] = {}
    for row_i in range(p_arr.size):
        gid_to_rows.setdefault(int(g_arr[row_i]), []).append(row_i)

    strata: dict[tuple[int, int], list[int]] = {}
    for gid in sorted(gid_to_rows):
        rows = gid_to_rows[gid]
        pos_pats = [int(p_arr[r]) for r in rows if y_bin[r] == 1]
        if pos_pats:
            stratum = (min(pos_pats), 1)
        else:
            unique_pats = sorted({int(p_arr[r]) for r in rows})
            stratum = (unique_pats[0], 0) if len(unique_pats) == 1 else (-1, 0)
        strata.setdefault(stratum, []).append(gid)

    tr_gids: list[int] = []
    cal_gids: list[int] = []
    for stratum in sorted(strata):
        s_gids = np.asarray(strata[stratum], dtype=np.int64)
        shuffled = rng.permutation(s_gids)
        if shuffled.size == 1:
            tr_gids.append(int(shuffled[0]))
        else:
            n_cal = max(1, int(round(cal_fraction * shuffled.size)))
            n_cal = min(n_cal, shuffled.size - 1)
            cal_gids.extend(int(g) for g in shuffled[:n_cal])
            tr_gids.extend(int(g) for g in shuffled[n_cal:])

    if not cal_gids:
        if len(tr_gids) >= 2:
            cal_gids.append(tr_gids.pop())
        else:
            cal_gids = list(tr_gids)

    tr_parts = [r for gid in tr_gids for r in gid_to_rows[gid]]
    cal_parts = [r for gid in cal_gids for r in gid_to_rows[gid]]
    return np.asarray(tr_parts, dtype=np.int64), np.asarray(cal_parts, dtype=np.int64)


def train_and_export_enet(
    dataset: TrainingDataset,
    out_dir: Path | str,
    *,
    device_index: int = 0,
    epochs: int = 45,
    lr: float = 8e-3,
    tau_quantile: float = 0.95,
    delta_bound: float = ENET_DEFAULT_DELTA_BOUND,
    seed: int = 42,
) -> tuple[TemporalENetMLP, Path, ENetManifest]:
    """Train FP16 E-Net strictly on PyTorch CUDA and export ``enet_fp16.onnx`` + manifest."""
    gpu = require_gpu(device_index)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)
    device = torch.device(f"cuda:{gpu.device_index}")

    model = TemporalENetMLP(delta_bound=delta_bound).to(device=device, dtype=torch.float32)
    null_quantiles = nn.Parameter(torch.zeros(len(ENET_PATTERNS), device=device, dtype=torch.float32))
    optimizer = torch.optim.AdamW([*model.parameters(), null_quantiles], lr=lr, weight_decay=1e-3)

    x_all = torch.as_tensor(dataset.sequences, dtype=torch.float32, device=device)
    p_all = torch.as_tensor(dataset.pattern_idx, dtype=torch.long, device=device)
    y_all = torch.as_tensor(dataset.labels, dtype=torch.float32, device=device)
    l0_all = torch.as_tensor(dataset.base_logits, dtype=torch.float32, device=device)
    w_all = torch.as_tensor(dataset.ht_weights, dtype=torch.float32, device=device)

    tr_idx_np, cal_idx_np = _stratified_train_cal_split(
        dataset.pattern_idx,
        dataset.labels,
        group_id=dataset.resolved_group_ids(),
        seed=seed,
    )
    tr_idx = torch.as_tensor(tr_idx_np, dtype=torch.long, device=device)
    cal_idx = torch.as_tensor(cal_idx_np, dtype=torch.long, device=device)

    x_tr, p_tr, y_tr, l0_tr, w_tr = (
        x_all[tr_idx],
        p_all[tr_idx],
        y_all[tr_idx],
        l0_all[tr_idx],
        w_all[tr_idx],
    )

    model.train()
    for _epoch in range(max(1, int(epochs))):
        optimizer.zero_grad(set_to_none=True)
        deltas_full = model(x_tr)[:, 0, :]
        delta = deltas_full.gather(1, p_tr[:, None]).squeeze(1)

        # 1. Propensity-weighted Brier calibration loss
        probs = torch.sigmoid(l0_tr + delta)
        brier_loss = torch.mean(w_tr * ((probs - y_tr) ** 2))

        # 2. Pinball (conformal upper quantile tau = 0.95) loss on H0 negatives
        neg_mask = y_tr < 0.5
        if torch.any(neg_mask):
            u_neg = delta[neg_mask] - null_quantiles[p_tr[neg_mask]]
            pinball = torch.maximum(tau_quantile * u_neg, (tau_quantile - 1.0) * u_neg)
            pinball_loss = torch.mean(w_tr[neg_mask] * pinball)
            w_neg = w_tr[neg_mask]
            log_z_null = torch.log(
                torch.sum(w_neg * torch.exp(delta[neg_mask])) / torch.clamp(torch.sum(w_neg), min=1e-6)
            )
        else:
            pinball_loss = torch.tensor(0.0, device=device)
            log_z_null = torch.tensor(0.0, device=device)

        # 3. Kelly / GRO log-wealth regret loss under tilted null MGF
        pos_mask = y_tr >= 0.5
        if torch.any(pos_mask):
            tilted_pos = 0.4 + 0.6 * torch.exp(delta[pos_mask] - log_z_null)
            wealth_regret = -torch.mean(w_tr[pos_mask] * torch.log(torch.clamp(tilted_pos, min=1e-4)))
        else:
            wealth_regret = torch.tensor(0.0, device=device)

        loss = brier_loss + 0.45 * pinball_loss + 0.45 * wealth_regret + 0.15 * (log_z_null ** 2)
        loss.backward()
        optimizer.step()

    # Switch to exact FP16 inference weights on CUDA and calibrate held-out null log-MGF per pattern.
    model_fp16 = model.half().eval()
    with torch.no_grad():
        x_cal_fp16 = x_all[cal_idx].to(dtype=torch.float16)
        cal_out_np = model_fp16(x_cal_fp16)[:, 0, :].detach().to(device="cpu", dtype=torch.float64).numpy()
        p_cal_np = p_all[cal_idx].detach().cpu().numpy()
        y_cal_np = y_all[cal_idx].detach().cpu().numpy()
    null_mgf_log_z = calibrate_null_mgf_log_z(
        cal_out_np,
        p_cal_np,
        y_cal_np,
        delta_bound=delta_bound,
    )

    torch.cuda.synchronize(gpu.device_index)

    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    onnx_target = out_path / ENET_FILENAME
    onnx_bytes = serialize_enet_fp16_onnx(model_fp16)

    # Optional structural check if upstream `onnx` wheel happens to be installed
    try:
        import onnx as _onnx_pkg  # noqa: PLC0415

        _onnx_pkg.checker.check_model(onnx_bytes)
    except ImportError:
        pass

    staging = out_path / f".{ENET_FILENAME}.{os.getpid()}.part"
    staging.write_bytes(onnx_bytes)
    os.replace(staging, onnx_target)

    manifest = write_enet_manifest(
        onnx_target,
        null_mgf_log_z=null_mgf_log_z,
        delta_bound=delta_bound,
        scorer_version=catalog.SCORER_VERSION,
    )
    return model_fp16, onnx_target, manifest


async def trigger_conformal_warmup_invalidation(database_url: str) -> int:
    """Trigger ``invalidate_stale_calibrations`` against *database_url* after model update."""
    from sentinel.models.base import get_engine, get_session  # noqa: PLC0415

    engine = get_engine(database_url)
    try:
        count = 0
        async for session in get_session(engine):
            count = await cal.invalidate_stale_calibrations(session)
            await session.commit()
        return count
    finally:
        await engine.dispose()


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Train FP16 E-Net on CUDA and export opset-18 ONNX.")
    parser.add_argument(
        "--synthetic-bootstrap",
        action="store_true",
        help="Train on synthetic allowlisted trajectories (composable with --corpus and --input-json).",
    )
    parser.add_argument(
        "--corpus",
        type=Path,
        default=None,
        help="Path to clean-commercial behavioral corpus directory or metadata.json (composable with --input-json).",
    )
    parser.add_argument(
        "--input-json",
        type=Path,
        default=None,
        help="Path to JSON exported by /api/patterns/risk/export-training-windows or hard-negative windows JSON.",
    )
    parser.add_argument("--out", type=Path, required=True, help="Output directory for enet_fp16.onnx and manifest.")
    parser.add_argument("--epochs", type=int, default=45, help="CUDA training epochs (default: 45).")
    parser.add_argument("--samples-per-pattern", type=int, default=80, help="Bootstrap samples per pattern.")
    parser.add_argument("--device", type=int, default=0, help="CUDA device index (default: 0).")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed.")
    parser.add_argument("--invalidate-db", type=str, default=None, help="Optional SQLAlchemy DB URL to refresh stale calibrations.")
    args = parser.parse_args(argv)
    if not args.synthetic_bootstrap and args.corpus is None and args.input_json is None:
        parser.error("at least one data source is required: --synthetic-bootstrap, --corpus, or --input-json")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    dataset = load_training_dataset(
        synthetic_bootstrap=bool(args.synthetic_bootstrap),
        corpus_path=args.corpus,
        input_json=args.input_json,
        samples_per_pattern=args.samples_per_pattern,
        seed=args.seed,
    )

    _model, onnx_path, manifest = train_and_export_enet(
        dataset,
        args.out,
        device_index=args.device,
        epochs=args.epochs,
        seed=args.seed,
    )
    invalidated = 0
    if args.invalidate_db:
        invalidated = asyncio.run(trigger_conformal_warmup_invalidation(args.invalidate_db))

    summary: dict[str, Any] = {
        "onnx_path": str(onnx_path),
        "sha256": manifest.sha256,
        "size_bytes": manifest.size_bytes,
        "opset_version": manifest.opset_version,
        "invalidated_calibrations": invalidated,
    }
    print(json.dumps(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
