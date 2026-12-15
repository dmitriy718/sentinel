"""Train and export the ``< 1 MB`` FP16 contextual-bandit VoI router to ONNX.

Trains a 2-layer ``(4 -> 32 -> 3)`` contextual-bandit action-value head strictly
on CUDA (:func:`sentinel.inference.gpu.require_gpu` enforced — never CPU) from
either ``--synthetic-bootstrap`` or ``--input-json`` exported by
``GET /api/system/gpu/export-voi-trajectories``.

Exports a static-shape ``(16, 4) -> (16, 3)`` opset-18 ``FLOAT16`` ONNX model
(``voi_router_fp16.onnx``) with zero host ``int64`` shape operators so ONNX
Runtime loads and runs 100% of nodes on ``CUDAExecutionProvider`` under
``session.disable_cpu_ep_fallback = "1"``, alongside a SHA-256 manifest.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Sequence

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sentinel.gpu_runtime.voi_scheduler import (
    BANDIT_BUCKET_SIZE,
    MAX_BANDIT_MODEL_BYTES,
    TRAJECTORY_FIELDS,
)
from sentinel.inference.gpu import require_gpu

FEATURE_NAMES: tuple[str, ...] = (
    "kinematic_entropy",
    "epistemic_sd",
    "zone_risk",
    "nvml_headroom",
)
ALLOWED_JSON_KEYS = frozenset(TRAJECTORY_FIELDS)
ONNX_FLOAT16_ELEM_TYPE = 10
ONNX_OPSET_VERSION = 18
ONNX_IR_VERSION = 8  # Standard IR version paired with ONNX opset 18


# ── Minimal spec-compliant ONNX ModelProto serializer (zero Shape/Cast bloat) ──


def _encode_varint(value: int) -> bytes:
    v = int(value)
    if v < 0:
        v &= (1 << 64) - 1
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def _pb_tag(field_num: int, wire_type: int) -> bytes:
    return _encode_varint((field_num << 3) | wire_type)


def _pb_int(field_num: int, value: int) -> bytes:
    return _pb_tag(field_num, 0) + _encode_varint(value)


def _pb_bytes(field_num: int, payload: bytes) -> bytes:
    return _pb_tag(field_num, 2) + _encode_varint(len(payload)) + payload


def _pb_str(field_num: int, text: str) -> bytes:
    return _pb_bytes(field_num, text.encode("utf-8"))


def _onnx_tensor_proto_fp16(name: str, array_fp16: np.ndarray) -> bytes:
    arr = np.ascontiguousarray(array_fp16, dtype=np.float16)
    buf = bytearray()
    for dim in arr.shape:
        buf += _pb_int(1, int(dim))
    buf += _pb_int(2, ONNX_FLOAT16_ELEM_TYPE)
    buf += _pb_str(8, name)
    buf += _pb_bytes(9, arr.tobytes())
    return bytes(buf)


def _onnx_value_info_fp16(name: str, shape: Sequence[int]) -> bytes:
    dims = b"".join(_pb_bytes(1, _pb_int(1, int(d))) for d in shape)
    tensor_type = _pb_int(1, ONNX_FLOAT16_ELEM_TYPE) + _pb_bytes(2, dims)
    type_proto = _pb_bytes(1, tensor_type)
    return _pb_str(1, name) + _pb_bytes(2, type_proto)


def _onnx_node_proto(
    op_type: str,
    inputs: Sequence[str],
    outputs: Sequence[str],
    name: str,
) -> bytes:
    buf = bytearray()
    for inp in inputs:
        buf += _pb_str(1, inp)
    for out in outputs:
        buf += _pb_str(2, out)
    buf += _pb_str(3, name)
    buf += _pb_str(4, op_type)
    return bytes(buf)


def serialize_static_fp16_mlp_onnx(
    w1_in_hidden: np.ndarray,
    b1_hidden: np.ndarray,
    w2_hidden_out: np.ndarray,
    b2_out: np.ndarray,
    *,
    bucket_size: int = BANDIT_BUCKET_SIZE,
) -> bytes:
    """Serialize a static ``(B, 4) -> (B, H) -> (B, 3)`` FP16 MLP to opset-18 ONNX.

    Uses only pure GPU tensor ops (``MatMul``, ``Add``, ``Relu``) with static 2D
    shapes and zero host ``int64`` shape/indexing ops, guaranteeing compatibility
    with ``session.disable_cpu_ep_fallback = "1"`` on ``CUDAExecutionProvider``.
    """
    w1 = np.ascontiguousarray(w1_in_hidden, dtype=np.float16)
    h_dim = int(w1.shape[1])
    b1 = np.ascontiguousarray(b1_hidden, dtype=np.float16).reshape(1, h_dim)
    w2 = np.ascontiguousarray(w2_hidden_out, dtype=np.float16)
    out_dim = int(w2.shape[1])
    b2 = np.ascontiguousarray(b2_out, dtype=np.float16).reshape(1, out_dim)
    b_sz = int(bucket_size)

    nodes = [
        _onnx_node_proto("MatMul", ("features", "w1"), ("h1_mm",), "matmul_layer1"),
        _onnx_node_proto("Add", ("h1_mm", "b1"), ("h1_lin",), "add_layer1"),
        _onnx_node_proto("Relu", ("h1_lin",), ("h1_act",), "relu_layer1"),
        _onnx_node_proto("MatMul", ("h1_act", "w2"), ("out_mm",), "matmul_layer2"),
        _onnx_node_proto("Add", ("out_mm", "b2"), ("action_values",), "add_layer2"),
    ]
    initializers = [
        _onnx_tensor_proto_fp16("w1", w1),
        _onnx_tensor_proto_fp16("b1", b1),
        _onnx_tensor_proto_fp16("w2", w2),
        _onnx_tensor_proto_fp16("b2", b2),
    ]
    inter_infos = [
        _onnx_value_info_fp16("h1_mm", (b_sz, h_dim)),
        _onnx_value_info_fp16("h1_lin", (b_sz, h_dim)),
        _onnx_value_info_fp16("h1_act", (b_sz, h_dim)),
        _onnx_value_info_fp16("out_mm", (b_sz, out_dim)),
    ]

    graph = bytearray()
    for n_bytes in nodes:
        graph += _pb_bytes(1, n_bytes)
    graph += _pb_str(2, "voi_router_fp16")
    for init_bytes in initializers:
        graph += _pb_bytes(5, init_bytes)
    graph += _pb_bytes(11, _onnx_value_info_fp16("features", (b_sz, int(w1.shape[0]))))
    graph += _pb_bytes(12, _onnx_value_info_fp16("action_values", (b_sz, out_dim)))
    for vi_bytes in inter_infos:
        graph += _pb_bytes(13, vi_bytes)

    opset_import = _pb_str(1, "") + _pb_int(2, ONNX_OPSET_VERSION)
    model = (
        _pb_int(1, ONNX_IR_VERSION)
        + _pb_str(2, "sentinel.gpu_runtime.voi_bandit")
        + _pb_str(3, "1.0.0")
        + _pb_bytes(7, bytes(graph))
        + _pb_bytes(8, opset_import)
    )
    return bytes(model)


# ── Trajectory validation & synthetic bootstrap ───────────────────────────


def validate_and_parse_trajectories(rows: Sequence[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Validate strictly non-biometric trajectory tuples and return ``(X, actions, rewards)``."""
    if not rows:
        raise ValueError("Trajectory dataset cannot be empty")
    xs: list[list[float]] = []
    acts: list[int] = []
    rewards: list[float] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"Row {idx} is not an object")
        unknown = set(row.keys()) - ALLOWED_JSON_KEYS
        if unknown:
            raise ValueError(
                f"Row {idx} contains disallowed/biometric keys {sorted(unknown)}; "
                f"only {sorted(ALLOWED_JSON_KEYS)} are permitted"
            )
        missing = ALLOWED_JSON_KEYS - set(row.keys())
        if missing:
            raise ValueError(f"Row {idx} missing required keys {sorted(missing)}")

        kin = float(row["kinematic_entropy"])
        epi = float(row["epistemic_sd"])
        zone = float(row["zone_risk"])
        headroom = float(row["nvml_headroom"])
        action_a = int(row["action_a"])
        gpu_ms = float(row["gpu_ms"])
        info_gain = float(row["alert_info_gain"])
        if action_a not in (0, 1, 2):
            raise ValueError(f"Row {idx} has invalid action_a={action_a}")

        # Contextual bandit net utility target: reward information gain while
        # penalizing GPU ms sharply when NVML thermal headroom is tight.
        cost_weight = 0.08 / max(0.15, headroom)
        net_reward = info_gain - cost_weight * gpu_ms
        xs.append([kin, epi, zone, headroom])
        acts.append(action_a)
        rewards.append(net_reward)

    return (
        np.asarray(xs, dtype=np.float32),
        np.asarray(acts, dtype=np.int64),
        np.asarray(rewards, dtype=np.float32),
    )


def generate_synthetic_trajectories(
    count: int = 2048,
    *,
    seed: int = 42,
) -> list[dict[str, float | int]]:
    """Generate realistic non-biometric VoI scheduling trajectories for bootstrap."""
    rng = np.random.default_rng(seed)
    rows: list[dict[str, float | int]] = []
    action_costs = (0.0, 2.2, 4.0)
    action_mult = (0.0, 1.0, 1.65)
    for _ in range(int(count)):
        kin = float(rng.beta(1.5, 3.0))
        epi = float(rng.beta(1.2, 4.0))
        zone = float(rng.uniform(0.0, 1.0))
        headroom = float(rng.uniform(0.15, 1.0))
        action_a = int(rng.integers(0, 3))
        gpu_ms = float(action_costs[action_a] * rng.uniform(0.9, 1.15))
        signal = 0.55 * kin + 0.45 * epi + 0.25 * zone
        info_gain = float(signal * action_mult[action_a] + rng.normal(0.0, 0.03))
        rows.append(
            {
                "kinematic_entropy": round(kin, 6),
                "epistemic_sd": round(epi, 6),
                "zone_risk": round(zone, 6),
                "nvml_headroom": round(headroom, 6),
                "action_a": action_a,
                "gpu_ms": round(gpu_ms, 4),
                "alert_info_gain": round(max(0.0, info_gain), 6),
            }
        )
    return rows


# ── GPU-only PyTorch training & static opset-18 FP16 ONNX export ──────────


def train_and_export_voi_bandit(
    trajectories: Sequence[dict[str, Any]],
    out_dir: Path | str,
    *,
    device_index: int = 0,
    hidden_dim: int = 32,
    epochs: int = 60,
    lr: float = 1e-2,
    bucket_size: int = BANDIT_BUCKET_SIZE,
    seed: int = 17,
) -> dict[str, Any]:
    """Train the 2-layer contextual bandit on CUDA and export ``voi_router_fp16.onnx``."""
    gpu_info = require_gpu(int(device_index))

    import torch  # noqa: PLC0415
    import torch.nn as nn  # noqa: PLC0415

    x_np, a_np, r_np = validate_and_parse_trajectories(trajectories)

    torch.manual_seed(int(seed))
    torch.cuda.manual_seed_all(int(seed))
    dev = torch.device(f"cuda:{int(device_index)}")

    x_gpu = torch.as_tensor(x_np, dtype=torch.float32, device=dev)
    a_gpu = torch.as_tensor(a_np, dtype=torch.int64, device=dev)
    r_gpu = torch.as_tensor(r_np, dtype=torch.float32, device=dev)

    model = nn.Sequential(
        nn.Linear(4, int(hidden_dim)),
        nn.ReLU(),
        nn.Linear(int(hidden_dim), 3),
    ).to(device=dev, dtype=torch.float32)

    optimizer = torch.optim.AdamW(model.parameters(), lr=float(lr), weight_decay=1e-4)
    final_loss = 0.0
    model.train()
    for _ in range(max(1, int(epochs))):
        optimizer.zero_grad(set_to_none=True)
        # Mixed-precision FP16 forward check on CUDA tensor cores
        with torch.amp.autocast("cuda", dtype=torch.float16):
            q_pred = model(x_gpu)
            chosen_q = q_pred.gather(1, a_gpu.unsqueeze(1)).squeeze(1)
            loss = nn.functional.smooth_l1_loss(chosen_q, r_gpu)
        loss.backward()
        optimizer.step()
        final_loss = float(loss.detach().item())

    model.eval()
    model_fp16 = model.half()
    with torch.no_grad():
        fc1: nn.Linear = model_fp16[0]  # type: ignore[assignment]
        fc2: nn.Linear = model_fp16[2]  # type: ignore[assignment]
        # PyTorch Linear stores weight as (out_features, in_features); transpose for MatMul(X, W)
        w1_np = fc1.weight.detach().t().contiguous().cpu().numpy().astype(np.float16)
        b1_np = fc1.bias.detach().contiguous().cpu().numpy().astype(np.float16)
        w2_np = fc2.weight.detach().t().contiguous().cpu().numpy().astype(np.float16)
        b2_np = fc2.bias.detach().contiguous().cpu().numpy().astype(np.float16)

    onnx_bytes = serialize_static_fp16_mlp_onnx(
        w1_np,
        b1_np,
        w2_np,
        b2_np,
        bucket_size=bucket_size,
    )
    if len(onnx_bytes) >= MAX_BANDIT_MODEL_BYTES:
        raise RuntimeError(
            f"Exported VoI bandit ONNX size {len(onnx_bytes)} exceeds 1 MB budget"
        )

    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    onnx_path = target_dir / "voi_router_fp16.onnx"
    onnx_path.write_bytes(onnx_bytes)

    sha256_hex = hashlib.sha256(onnx_bytes).hexdigest()
    sha_path = target_dir / "voi_router_fp16.onnx.sha256"
    sha_path.write_text(f"{sha256_hex}  voi_router_fp16.onnx\n", encoding="utf-8")

    manifest = {
        "artifact": "voi_router_fp16.onnx",
        "sha256": sha256_hex,
        "size_bytes": len(onnx_bytes),
        "opset_version": ONNX_OPSET_VERSION,
        "ir_version": ONNX_IR_VERSION,
        "precision": "fp16",
        "disable_cpu_ep_fallback_compatible": True,
        "bucket_size": int(bucket_size),
        "input_name": "features",
        "input_shape": [int(bucket_size), 4],
        "output_name": "action_values",
        "output_shape": [int(bucket_size), 3],
        "features": list(FEATURE_NAMES),
        "samples_trained": int(x_np.shape[0]),
        "epochs": int(epochs),
        "final_loss": round(final_loss, 6),
        "gpu_name": gpu_info.name,
        "compute_capability": gpu_info.compute_capability,
    }
    manifest_path = target_dir / "voi_router_fp16.manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {
        "onnx_path": str(onnx_path),
        "manifest_path": str(manifest_path),
        "sha256_path": str(sha_path),
        **manifest,
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train and export the CUDA FP16 contextual-bandit VoI router."
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument(
        "--synthetic-bootstrap",
        action="store_true",
        help="Train on synthetic non-biometric VoI scheduling trajectories on CUDA.",
    )
    src.add_argument(
        "--input-json",
        type=Path,
        help="Path to JSON exported from GET /api/system/gpu/export-voi-trajectories.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory for voi_router_fp16.onnx and its SHA-256 manifest.",
    )
    parser.add_argument("--device", type=int, default=0, help="CUDA device index (default: 0).")
    parser.add_argument("--epochs", type=int, default=60, help="Training epochs on CUDA.")
    parser.add_argument("--samples", type=int, default=2048, help="Synthetic sample count.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.synthetic_bootstrap:
        rows = generate_synthetic_trajectories(count=args.samples)
    else:
        payload = json.loads(args.input_json.read_text(encoding="utf-8"))
        rows = payload["trajectories"] if isinstance(payload, dict) and "trajectories" in payload else payload
    summary = train_and_export_voi_bandit(
        rows,
        args.out,
        device_index=args.device,
        epochs=args.epochs,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
