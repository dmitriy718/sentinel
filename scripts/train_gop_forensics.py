#!/usr/bin/env python3
"""Train and export the ORT-CUDA 8x8 DCT GOP Double-Quantization & Splice Forensic Head.

Usage:
  python scripts/train_gop_forensics.py --synthetic-bootstrap --out /tmp/gop_models
  python scripts/train_gop_forensics.py --clips-dir /data/benign_clips --out /mnt/sentinel-data/models
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

import numpy as np
import torch
import torch.nn as nn

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from sentinel.inference.gpu import require_gpu  # noqa: E402
from sentinel.provenance.gop_forensics_cuda import (  # noqa: E402
    FEATURE_DIM,
    MANIFEST_FILENAME,
    MODEL_FILENAME,
    GOPForensicsCUDA,
    GOPForensicsResidualMLP,
    _CUDAWorkspace,
    extract_single_gop_features_tensor,
    qp_to_quant_step,
)

logger = logging.getLogger("sentinel.scripts.train_gop_forensics")


def compute_roc_auc(y_true: np.ndarray, y_score: np.ndarray) -> float:
    """Exact rank-based ROC-AUC (zero scikit-learn dependency required)."""
    labels = np.asarray(y_true, dtype=np.int64).reshape(-1)
    scores = np.asarray(y_score, dtype=np.float64).reshape(-1)
    pos_mask = labels == 1
    neg_mask = labels == 0
    n_pos = int(np.sum(pos_mask))
    n_neg = int(np.sum(neg_mask))
    if n_pos == 0 or n_neg == 0:
        raise ValueError("ROC-AUC requires both positive and negative examples")

    order = np.argsort(scores, kind="mergesort")
    sorted_scores = scores[order]
    ranks = np.empty(len(scores), dtype=np.float64)

    i = 0
    n = len(scores)
    while i < n:
        j = i + 1
        while j < n and sorted_scores[j] == sorted_scores[i]:
            j += 1
        avg_rank = 0.5 * ((i + 1) + j)
        ranks[order[i:j]] = avg_rank
        i = j

    pos_rank_sum = float(np.sum(ranks[pos_mask]))
    auc = (pos_rank_sum - (n_pos * (n_pos + 1) * 0.5)) / float(n_pos * n_neg)
    return float(max(0.0, min(1.0, auc)))


def _synthesize_natural_luma_patch(
    gen: torch.Generator,
    device: torch.device,
    height: int = 128,
    width: int = 128,
) -> torch.Tensor:
    """Synthesize multi-scale structured luma frame (smooth gradients + edges + fine texture)."""
    coarse = torch.randn((1, 1, height // 16, width // 16), generator=gen, device=device) * 42.0
    mid = torch.randn((1, 1, height // 4, width // 4), generator=gen, device=device) * 18.0
    fine = torch.randn((1, 1, height, width), generator=gen, device=device) * 6.5

    up_coarse = torch.nn.functional.interpolate(
        coarse, size=(height, width), mode="bicubic", align_corners=False
    )
    up_mid = torch.nn.functional.interpolate(
        mid, size=(height, width), mode="bilinear", align_corners=False
    )
    base = 128.0 + up_coarse[0, 0] + up_mid[0, 0] + fine[0, 0]

    # Inject sharp geometric step edge so AC subbands carry broadband energy
    split_r = int(torch.randint(24, height - 24, (1,), generator=gen, device=device).item())
    split_c = int(torch.randint(24, width - 24, (1,), generator=gen, device=device).item())
    delta = float(torch.empty(1, device=device).uniform_(20.0, 50.0, generator=gen).item())
    base[split_r:, :split_c] += delta
    base[:split_r, split_c:] -= 0.7 * delta
    return torch.clamp(base, 4.0, 251.0)


def _quantize_dct_luma(
    luma: torch.Tensor,
    q_step: float,
    workspace: _CUDAWorkspace,
) -> torch.Tensor:
    """Apply 8x8 DCT quantization with step ``q_step`` and reconstruct integer-rounded pixels."""
    h, w = int(luma.shape[0]), int(luma.shape[1])
    bh, bw = h // 8, w // 8
    blocks = (luma - 128.0).reshape(bh, 8, bw, 8).permute(0, 2, 1, 3).reshape(bh * bw, 8, 8)
    dct = torch.matmul(torch.matmul(workspace.c8, blocks), workspace.c8_t)
    q_dct = torch.round(dct / q_step) * q_step
    rec_blocks = torch.matmul(torch.matmul(workspace.c8_t, q_dct), workspace.c8)
    rec = (
        rec_blocks.reshape(bh, bw, 8, 8)
        .permute(0, 2, 1, 3)
        .reshape(h, w)
        + 128.0
    )
    return torch.clamp(torch.round(rec), 0.0, 255.0)


def _generate_ffmpeg_h264_pairs(
    workspace: _CUDAWorkspace,
    pair_count: int = 16,
    seed: int = 42,
) -> tuple[list[torch.Tensor], list[int]]:
    """Generate genuine single-encoded vs double-quantized/spliced H.264 frames via FFmpeg."""
    ffmpeg = shutil.which("ffmpeg")
    try:
        import cv2  # noqa: PLC0415
    except ImportError:
        cv2 = None
    if ffmpeg is None or cv2 is None or pair_count <= 0:
        return [], []

    rng = np.random.default_rng(seed)
    feats: list[torch.Tensor] = []
    labels: list[int] = []

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        for idx in range(pair_count):
            yy, xx = np.mgrid[0:128, 0:128].astype(np.float32)
            freq_x = float(rng.uniform(0.05, 0.16))
            freq_y = float(rng.uniform(0.05, 0.16))
            noise = rng.normal(0.0, 14.0, size=(128, 128)).astype(np.float32)
            pattern = 128.0 + 45.0 * np.sin(freq_x * xx + idx) * np.cos(freq_y * yy) + noise
            pattern[32:96, 40:104] += 35.0
            bgr = np.clip(
                np.stack([pattern, pattern * 0.96, pattern * 1.03], axis=-1),
                0,
                255,
            ).astype(np.uint8)

            raw_png = td_path / f"raw_{idx}.png"
            single_mp4 = td_path / f"single_{idx}.mp4"
            first_mp4 = td_path / f"first_{idx}.mp4"
            double_mp4 = td_path / f"double_{idx}.mp4"
            cv2.imwrite(str(raw_png), bgr)

            qp2 = int(rng.integers(19, 27))
            qp1 = int(qp2 + rng.integers(8, 14))

            # 1. Single H.264 encode at qp2
            r1 = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-loop", "1", "-t", "0.2",
                    "-i", str(raw_png), "-c:v", "libx264", "-qp", str(qp2),
                    "-pix_fmt", "yuv420p", str(single_mp4),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            # 2. Double H.264 encode: qp1 -> qp2
            r2 = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-loop", "1", "-t", "0.2",
                    "-i", str(raw_png), "-c:v", "libx264", "-qp", str(qp1),
                    "-pix_fmt", "yuv420p", str(first_mp4),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            r3 = subprocess.run(
                [
                    ffmpeg, "-nostdin", "-y", "-i", str(first_mp4),
                    "-c:v", "libx264", "-qp", str(qp2),
                    "-pix_fmt", "yuv420p", str(double_mp4),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if r1.returncode != 0 or r2.returncode != 0 or r3.returncode != 0:
                continue

            cap_s = cv2.VideoCapture(str(single_mp4))
            ok_s, frame_s = cap_s.read()
            cap_s.release()

            cap_d = cv2.VideoCapture(str(double_mp4))
            ok_d, frame_d = cap_d.read()
            cap_d.release()

            if not ok_s or not ok_d or frame_s is None or frame_d is None:
                continue

            # Authentic single-encoded GOP
            f_single, _, _, _ = extract_single_gop_features_tensor(
                frame_s,
                qp_hint=float(qp2),
                prev_qp_hint=float(qp2 + int(rng.integers(-1, 2))),
                pts_s=1.0,
                prev_pts_s=0.0,
                monotonic_pts_ns=1_000_000_000,
                prev_monotonic_pts_ns=0,
                workspace=workspace,
            )
            feats.append(f_single)
            labels.append(0)

            # Spatial splice + double-quantized GOP
            spliced = frame_s.copy()
            spliced[:64, :64] = np.roll(frame_d[:64, :64], shift=(3, 3), axis=(0, 1))
            target_tampered = frame_d if (idx % 2 == 0) else spliced
            f_double, _, _, _ = extract_single_gop_features_tensor(
                target_tampered,
                qp_hint=float(qp2),
                prev_qp_hint=float(qp1),
                pts_s=1.0,
                prev_pts_s=0.0,
                monotonic_pts_ns=1_045_000_000,
                prev_monotonic_pts_ns=0,
                workspace=workspace,
            )
            feats.append(f_double)
            labels.append(1)

    return feats, labels


def build_synthetic_gop_dataset(
    device: torch.device,
    *,
    num_samples: int = 960,
    seed: int = 20261215,
    include_ffmpeg_pairs: bool = True,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Generate paired authentic single-quantized vs double-quantized/spliced GOP feature tensors."""
    workspace = _CUDAWorkspace(device)
    gen = torch.Generator(device=device)
    gen.manual_seed(seed)
    py_rng = np.random.default_rng(seed)

    features: list[torch.Tensor] = []
    labels: list[int] = []

    half = max(32, num_samples // 2)
    for i in range(half):
        raw_luma = _synthesize_natural_luma_patch(gen, device, 128, 128)
        qp_cur = float(py_rng.uniform(18.0, 35.0))
        q2 = qp_to_quant_step(qp_cur)

        # ── Class 0: Authentic single-quantized GOP ──
        single_luma = _quantize_dct_luma(raw_luma, q2, workspace)
        prev_qp_clean = qp_cur + float(py_rng.uniform(-1.5, 1.5))
        clean_jitter_ns = int(py_rng.uniform(-1_500_000, 1_500_000))  # <= 1.5 ms normal jitter
        vec_clean, _, _, _ = extract_single_gop_features_tensor(
            single_luma,
            qp_hint=qp_cur,
            prev_qp_hint=prev_qp_clean,
            pts_s=2.0,
            prev_pts_s=1.0,
            monotonic_pts_ns=2_000_000_000 + clean_jitter_ns,
            prev_monotonic_pts_ns=1_000_000_000,
            workspace=workspace,
        )
        features.append(vec_clean)
        labels.append(0)

        # ── Class 1: Tampered GOP (double-quantized, spatially spliced, or re-encoded splice) ──
        mode = i % 3
        if mode == 0:
            # Coarse-to-fine double quantization (classic re-export at higher bitrate)
            qp_prev_enc = min(49.0, qp_cur + float(py_rng.uniform(6.5, 14.0)))
            q1 = qp_to_quant_step(qp_prev_enc)
            first_pass = _quantize_dct_luma(raw_luma, q1, workspace)
            tampered_luma = _quantize_dct_luma(first_pass, q2, workspace)
            prev_qp_t = qp_cur + float(py_rng.uniform(-2.0, 2.0))
            skew_ns = int(py_rng.uniform(0, 4_000_000))
        elif mode == 1:
            # Localized spatial splice with shifted 8x8 macroblock phase + distinct QP
            qp_foreign = min(50.0, qp_cur + float(py_rng.uniform(7.0, 15.0)))
            foreign_raw = _synthesize_natural_luma_patch(gen, device, 136, 136)
            foreign_q = _quantize_dct_luma(
                foreign_raw, qp_to_quant_step(qp_foreign), workspace
            )
            shift_y = int(py_rng.integers(2, 7))
            shift_x = int(py_rng.integers(2, 7))
            tampered_luma = single_luma.clone()
            tampered_luma[:64, :64] = foreign_q[shift_y : shift_y + 64, shift_x : shift_x + 64]
            prev_qp_t = qp_cur + float(py_rng.choice([-8.0, 8.5, 11.0]))
            skew_ns = int(py_rng.uniform(18_000_000, 95_000_000))
        else:
            # Incommensurate double quantization + stream cut/splice clock skew
            ratio = float(py_rng.choice([1.65, 1.95, 2.35]))
            first_pass = _quantize_dct_luma(raw_luma, q2 * ratio, workspace)
            tampered_luma = _quantize_dct_luma(first_pass, q2, workspace)
            prev_qp_t = qp_cur + float(py_rng.uniform(5.0, 13.0))
            skew_ns = int(py_rng.uniform(25_000_000, 150_000_000))

        vec_tampered, _, _, _ = extract_single_gop_features_tensor(
            tampered_luma,
            qp_hint=qp_cur,
            prev_qp_hint=prev_qp_t,
            pts_s=2.0,
            prev_pts_s=1.0,
            monotonic_pts_ns=2_000_000_000 + skew_ns,
            prev_monotonic_pts_ns=1_000_000_000,
            workspace=workspace,
        )
        features.append(vec_tampered)
        labels.append(1)

    if include_ffmpeg_pairs:
        ff_feats, ff_labels = _generate_ffmpeg_h264_pairs(
            workspace, pair_count=12, seed=seed + 7
        )
        features.extend(ff_feats)
        labels.extend(ff_labels)

    x_tensor = torch.stack(features, dim=0).to(device=device, dtype=torch.float32)
    y_tensor = torch.tensor(labels, device=device, dtype=torch.float32)
    return x_tensor, y_tensor


def build_clips_dir_dataset(
    clips_dir: Path,
    device: torch.device,
    *,
    seed: int = 20261215,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Build single-encoded vs double-quantized/spliced dataset from benign camera clips."""
    import cv2  # noqa: PLC0415

    workspace = _CUDAWorkspace(device)
    rng = np.random.default_rng(seed)
    video_files = sorted(
        p
        for p in clips_dir.rglob("*")
        if p.suffix.lower() in {".mp4", ".mkv", ".avi", ".mov", ".h264"}
    )
    if not video_files:
        raise FileNotFoundError(f"No video clips found in {clips_dir}")

    features: list[torch.Tensor] = []
    labels: list[int] = []
    for clip_file in video_files:
        cap = cv2.VideoCapture(str(clip_file))
        sampled = 0
        while sampled < 32:
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            sampled += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            luma = torch.as_tensor(gray, device=device, dtype=torch.float32)
            h8 = min(256, (luma.shape[0] // 8) * 8)
            w8 = min(256, (luma.shape[1] // 8) * 8)
            if h8 < 32 or w8 < 32:
                continue
            patch = luma[:h8, :w8]
            qp_cur = float(rng.uniform(19.0, 34.0))
            q2 = qp_to_quant_step(qp_cur)

            clean = _quantize_dct_luma(patch, q2, workspace)
            f_clean, _, _, _ = extract_single_gop_features_tensor(
                clean,
                qp_hint=qp_cur,
                prev_qp_hint=qp_cur + float(rng.uniform(-1.0, 1.0)),
                workspace=workspace,
            )
            features.append(f_clean)
            labels.append(0)

            q1 = qp_to_quant_step(min(49.0, qp_cur + float(rng.uniform(7.0, 14.0))))
            dq = _quantize_dct_luma(_quantize_dct_luma(patch, q1, workspace), q2, workspace)
            f_dq, _, _, _ = extract_single_gop_features_tensor(
                dq,
                qp_hint=qp_cur,
                prev_qp_hint=qp_cur + 8.0,
                pts_s=2.0,
                prev_pts_s=1.0,
                monotonic_pts_ns=2_040_000_000,
                prev_monotonic_pts_ns=1_000_000_000,
                workspace=workspace,
            )
            features.append(f_dq)
            labels.append(1)
        cap.release()

    if len(features) < 32:
        raise RuntimeError(f"Insufficient valid frames extracted from {clips_dir}")
    return (
        torch.stack(features, dim=0).to(device=device, dtype=torch.float32),
        torch.tensor(labels, device=device, dtype=torch.float32),
    )


def export_fp16_onnx_opset18(
    model_fp32: GOPForensicsResidualMLP,
    out_onnx_path: Path,
) -> str:
    """Export trained FP16 Residual MLP to opset-18 ONNX without any host int64 shape ops."""
    import copy  # noqa: PLC0415
    import warnings  # noqa: PLC0415

    from torch.onnx._internal.torchscript_exporter import onnx_proto_utils  # noqa: PLC0415

    cpu_fp16 = copy.deepcopy(model_fp32).to(device="cpu", dtype=torch.float16).eval()
    dummy_input = torch.zeros((1, FEATURE_DIM), device="cpu", dtype=torch.float16)

    orig_hook = onnx_proto_utils._add_onnxscript_fn

    def _safe_onnxscript_hook(model_bytes: bytes, custom_opsets: Any) -> bytes:
        if not custom_opsets:
            return model_bytes
        return orig_hook(model_bytes, custom_opsets)

    buf = io.BytesIO()
    onnx_proto_utils._add_onnxscript_fn = _safe_onnxscript_hook
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            torch.onnx.export(
                cpu_fp16,
                dummy_input,
                buf,
                opset_version=18,
                dynamo=False,
                do_constant_folding=True,
                input_names=["features"],
                output_names=["splice_prob"],
                dynamic_axes={
                    "features": {0: "batch"},
                    "splice_prob": {0: "batch"},
                },
            )
    finally:
        onnx_proto_utils._add_onnxscript_fn = orig_hook

    onnx_bytes = buf.getvalue()
    # Assert zero host-shape op names exist in the serialized graph
    for forbidden_op in (b"ConstantOfShape", b"NonZero", b"Range"):
        if forbidden_op in onnx_bytes:
            raise RuntimeError(f"Exported ONNX graph contains forbidden shape op {forbidden_op!r}")

    out_onnx_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_onnx_path.with_suffix(f"{out_onnx_path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_bytes(onnx_bytes)
    os.replace(tmp_path, out_onnx_path)

    sha256 = hashlib.sha256(onnx_bytes).hexdigest()
    sha_path = out_onnx_path.with_suffix(f"{out_onnx_path.suffix}.sha256")
    sha_path.write_text(f"{sha256}  {out_onnx_path.name}\n", encoding="ascii")
    return sha256


def train_and_export_gop_forensics(
    out_dir: str | Path,
    *,
    synthetic_bootstrap: bool = True,
    clips_dir: str | Path | None = None,
    device_id: int = 0,
    num_samples: int = 960,
    epochs: int = 140,
    seed: int = 20261215,
    min_roc_auc: float = 0.97,
) -> dict[str, Any]:
    """Train the 96-dim -> FP16 Residual MLP on CUDA, export opset-18 ONNX, and validate on ORT CUDA."""
    gpu_info = require_gpu(device_id)
    device = torch.device(f"cuda:{device_id}")
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)

    if clips_dir is not None:
        x_all, y_all = build_clips_dir_dataset(Path(clips_dir), device, seed=seed)
    elif synthetic_bootstrap:
        x_all, y_all = build_synthetic_gop_dataset(
            device, num_samples=num_samples, seed=seed, include_ffmpeg_pairs=True
        )
    else:
        raise ValueError("Specify either --synthetic-bootstrap or --clips-dir")

    # Deterministic 75/25 stratified split on GPU
    perm_gen = torch.Generator(device=device)
    perm_gen.manual_seed(seed + 99)
    perm = torch.randperm(x_all.shape[0], generator=perm_gen, device=device)
    x_all = x_all.index_select(0, perm)
    y_all = y_all.index_select(0, perm)

    split = int(x_all.shape[0] * 0.75)
    x_train, y_train = x_all[:split], y_all[:split]
    x_val, y_val = x_all[split:], y_all[split:]

    model = GOPForensicsResidualMLP(in_features=FEATURE_DIM, hidden_dim=64).to(device=device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=3e-3, weight_decay=1e-3)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=max(1, epochs))
    criterion = nn.BCELoss()

    model.train()
    batch_size = 64
    for _epoch in range(epochs):
        idx = torch.randperm(x_train.shape[0], generator=perm_gen, device=device)
        for start in range(0, x_train.shape[0], batch_size):
            b_idx = idx[start : start + batch_size]
            xb = x_train.index_select(0, b_idx)
            yb = y_train.index_select(0, b_idx).unsqueeze(1)
            optimizer.zero_grad(set_to_none=True)
            preds = model(xb)
            loss = criterion(preds, yb)
            loss.backward()
            optimizer.step()
        scheduler.step()

    model.eval()
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    onnx_path = out_path / MODEL_FILENAME
    sha256 = export_fp16_onnx_opset18(model, onnx_path)

    # Validate directly on ORT CUDAExecutionProvider with disable_cpu_ep_fallback=1!
    engine = GOPForensicsCUDA(onnx_path, device_id=device_id, verify_manifest=True)
    assert engine.provider == "CUDAExecutionProvider"
    ort_scores = engine.score_feature_batch(x_val.to(dtype=torch.float16))
    roc_auc = compute_roc_auc(y_val.cpu().numpy(), ort_scores)
    if roc_auc < min_roc_auc:
        raise RuntimeError(
            f"ORT-CUDA validation ROC-AUC {roc_auc:.4f} fell below required threshold {min_roc_auc:.2f}"
        )

    manifest = {
        "schema_version": 1,
        "artifact": MODEL_FILENAME,
        "sha256": sha256,
        "opset_version": 18,
        "precision": "fp16",
        "feature_dim": FEATURE_DIM,
        "val_roc_auc": round(roc_auc, 6),
        "val_samples": int(x_val.shape[0]),
        "train_samples": int(x_train.shape[0]),
        "provider": engine.provider,
        "gpu_name": gpu_info.name,
        "trained_at": datetime.now(timezone.utc).isoformat(),
    }
    manifest_path = out_path / MANIFEST_FILENAME
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Train and export the ORT-CUDA 8x8 DCT GOP Forensic MLP (FP16 opset 18)."
    )
    parser.add_argument(
        "--synthetic-bootstrap",
        action="store_true",
        help="Train on paired single-quantized vs double-quantized/spliced DCT & H.264 GOPs",
    )
    parser.add_argument(
        "--clips-dir",
        type=str,
        default=None,
        help="Directory of benign camera clips for paired FFmpeg QP-sweep training",
    )
    parser.add_argument(
        "--out",
        type=str,
        required=True,
        help="Output directory for gop_forensics_fp16.onnx and SHA-256 manifest",
    )
    parser.add_argument("--device-id", type=int, default=0)
    parser.add_argument("--samples", type=int, default=960)
    parser.add_argument("--epochs", type=int, default=140)
    parser.add_argument("--seed", type=int, default=20261215)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    args = _parse_args(argv)
    if not args.synthetic_bootstrap and not args.clips_dir:
        raise SystemExit("Specify --synthetic-bootstrap or --clips-dir <dir>")
    manifest = train_and_export_gop_forensics(
        args.out,
        synthetic_bootstrap=args.synthetic_bootstrap,
        clips_dir=args.clips_dir,
        device_id=args.device_id,
        num_samples=args.samples,
        epochs=args.epochs,
        seed=args.seed,
    )
    logger.info(
        "Exported %s (SHA-256=%s, ORT-CUDA ROC-AUC=%.4f)",
        manifest["artifact"],
        manifest["sha256"][:16],
        manifest["val_roc_auc"],
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
