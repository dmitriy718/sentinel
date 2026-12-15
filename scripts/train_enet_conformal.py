#!/usr/bin/env python3
"""Train custom FP16 Temporal-MLP E-Net on PyTorch CUDA and export opset-18 FP16 ONNX.

GPU-only invariant:
- Calls :func:`sentinel.inference.gpu.require_gpu` before allocating any model or
  dataset tensors. Never trains or exports on CPU.
- Trains a 3-layer Temporal-MLP over propensity-weighted ``(B, T=8, D=18)``
  ``FEATURE_ALLOWLIST`` sequences minimizing composite Pinball + Brier + log-wealth
  regret (Kelly/GRO) loss.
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
    """3-layer spatio-temporal MLP over ``(B, T=8, D=18)`` with zero shape/index ops."""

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
    sequences: np.ndarray  # (N, 8, 18) float16
    pattern_idx: np.ndarray  # (N,) int64
    labels: np.ndarray  # (N,) float32
    base_logits: np.ndarray  # (N,) float32
    ht_weights: np.ndarray  # (N,) float32


def build_synthetic_bootstrap_dataset(*, samples_per_pattern: int = 80, seed: int = 42) -> TrainingDataset:
    """Generate propensity-weighted ``(T=8, D=18)`` allowlisted sequences across all 7 patterns."""
    rng = np.random.default_rng(seed)
    seqs: list[np.ndarray] = []
    p_idxs: list[int] = []
    labels: list[float] = []
    logits: list[float] = []
    ht_ws: list[float] = []

    for pat_idx, pat_name in enumerate(ENET_PATTERNS):
        spec = catalog.PATTERNS[pat_name]
        for i in range(samples_per_pattern):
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
                    val = prior.mean + (shift + noise) * prior.std
                    if fname in {"min_distance", "object_wrist_distance", "dwell_s", "overlap_low_velocity_s", "post_fall_stillness_s"}:
                        val = max(0.0, val)
                    if fname == "group_size":
                        val = max(1.0, val)
                    fdict[fname] = float(val)
                frames.append(validate_allowlisted_features(fdict))
            seq_fp16 = standardize_allowlist_window(frames)
            base_l = cal.logit_prior(pat_name, frames[-1])
            # Simulate MNAR propensity: sampled negatives have pi in [0.05, 0.5], labeled alerts have pi = 1.0
            pi = 1.0 if is_pos else float(rng.choice([0.05, 0.10, 0.25, 1.0]))
            seqs.append(seq_fp16)
            p_idxs.append(pat_idx)
            labels.append(1.0 if is_pos else 0.0)
            logits.append(float(base_l))
            ht_ws.append(1.0 / clamp_propensity(pi))

    ht_arr = np.asarray(ht_ws, dtype=np.float32)
    ht_arr = ht_arr / max(float(np.mean(ht_arr)), 1e-6)
    return TrainingDataset(
        sequences=np.stack(seqs, axis=0).astype(np.float16),
        pattern_idx=np.asarray(p_idxs, dtype=np.int64),
        labels=np.asarray(labels, dtype=np.float32),
        base_logits=np.asarray(logits, dtype=np.float32),
        ht_weights=ht_arr,
    )


def load_exported_json_dataset(input_json: Path | str) -> TrainingDataset:
    raw = json.loads(Path(input_json).read_text(encoding="utf-8"))
    windows = raw.get("windows") if isinstance(raw, dict) else None
    if not isinstance(windows, list) or not windows:
        raise ValueError("Exported training JSON contains no windows")

    seqs: list[np.ndarray] = []
    p_idxs: list[int] = []
    labels: list[float] = []
    logits: list[float] = []
    ht_ws: list[float] = []

    for entry in windows:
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

    ht_arr = np.asarray(ht_ws, dtype=np.float32)
    ht_arr = ht_arr / max(float(np.mean(ht_arr)), 1e-6)
    return TrainingDataset(
        sequences=np.stack(seqs, axis=0).astype(np.float16),
        pattern_idx=np.asarray(p_idxs, dtype=np.int64),
        labels=np.asarray(labels, dtype=np.float32),
        base_logits=np.asarray(logits, dtype=np.float32),
        ht_weights=ht_arr,
    )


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

    n_total = x_all.shape[0]
    perm_gen = torch.Generator(device="cpu")
    perm_gen.manual_seed(seed)
    perm = torch.randperm(n_total, generator=perm_gen).to(device)
    split = max(1, int(0.8 * n_total))
    tr_idx = perm[:split]
    cal_idx = perm[split:] if split < n_total else perm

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
    null_mgf_log_z: dict[str, float] = {}
    with torch.no_grad():
        x_cal_fp16 = x_all[cal_idx].to(dtype=torch.float16)
        cal_out = model_fp16(x_cal_fp16)[:, 0, :].to(dtype=torch.float64)
        y_cal = y_all[cal_idx]
        p_cal = p_all[cal_idx]
        for pat_idx, pat_name in enumerate(ENET_PATTERNS):
            mask = (y_cal < 0.5) & (p_cal == pat_idx)
            if not torch.any(mask):
                mask = y_cal < 0.5
            if torch.any(mask):
                r_vals = torch.clamp(cal_out[mask, pat_idx], -delta_bound, delta_bound)
                exp_r = torch.exp(r_vals)
                n_r = float(exp_r.numel())
                mean_e = float(torch.mean(exp_r).item())
                var_e = float(torch.var(exp_r, unbiased=True).item()) if exp_r.numel() > 1 else (math.exp(delta_bound) ** 2)
                span = math.exp(delta_bound) - math.exp(-delta_bound)
                log_inv_d = math.log(100.0)
                ucb_z = mean_e + math.sqrt(2.0 * var_e * log_inv_d / n_r) + (3.0 * span * log_inv_d) / n_r
                null_mgf_log_z[pat_name] = round(math.log(max(ucb_z, 1.0)), 6)
            else:
                null_mgf_log_z[pat_name] = round(float(delta_bound), 6)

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
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--synthetic-bootstrap", action="store_true", help="Train on synthetic allowlisted trajectories.")
    src.add_argument("--input-json", type=Path, help="Path to JSON exported by /api/patterns/risk/export-training-windows.")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for enet_fp16.onnx and manifest.")
    parser.add_argument("--epochs", type=int, default=45, help="CUDA training epochs (default: 45).")
    parser.add_argument("--samples-per-pattern", type=int, default=80, help="Bootstrap samples per pattern.")
    parser.add_argument("--device", type=int, default=0, help="CUDA device index (default: 0).")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed.")
    parser.add_argument("--invalidate-db", type=str, default=None, help="Optional SQLAlchemy DB URL to refresh stale calibrations.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.synthetic_bootstrap:
        dataset = build_synthetic_bootstrap_dataset(
            samples_per_pattern=args.samples_per_pattern,
            seed=args.seed,
        )
    else:
        dataset = load_exported_json_dataset(args.input_json)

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
