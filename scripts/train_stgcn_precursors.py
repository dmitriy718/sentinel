#!/usr/bin/env python3
"""Train multi-head Causal ST-GCN precursor forecaster strictly on CUDA GPU.

Trains both the single-person skeleton head (5 classes over causally normalized
``(N, 24, 17, 3)`` COCO-17 sequences) and the pairwise/scene relational head
(3 classes over causal ``(P, 24, 8)`` inter-actor tensors) with Focal Loss,
hard-negative foil weighting, and validation temperature scaling.

Exports:
- Pure-Tensor ``state_dict`` checkpoint ``stgcn_precursor.pt`` (``<= 16 MB``,
  compatible with ``torch.load(..., weights_only=True)``) + SHA-256 manifest.
- Optional opset-17/18 ONNX graph ``stgcn_precursor.onnx`` + SHA-256 manifest.

Constraints:
- :func:`train_stgcn_gpu` enforces :func:`sentinel.inference.gpu.require_gpu`
  before allocating model or dataset tensors (never falls back to CPU).
- Refuses non-``clean_commercial`` corpora so academic BYOD datasets cannot be
  stamped into commercial production manifests.
- Never imports ``sentinel.faces.*`` or touches biometric/track identifiers.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.datasets_patterns import (  # noqa: E402
    PROVENANCE_CLEAN,
    BehavioralCorpusConfig,
    generate_clean_behavioral_corpus,
)
from sentinel.inference.gpu import require_gpu  # noqa: E402
from sentinel.patterns.manifest import (  # noqa: E402
    PAIR_FEATURE_DIM,
    PAIR_SCENE_PRECURSOR_CLASSES,
    SINGLE_PERSON_STGCN_CLASSES,
    STGCN_ALLOWED_OPSETS,
    STGCN_MAX_CHECKPOINT_BYTES,
    STGCN_ONNX_FILENAME,
    STGCN_PT_FILENAME,
    STGCN_REQUIRED_PROVENANCE,
    STGCN_TEMPORAL_WINDOW,
    STGCNManifestError,
    write_stgcn_manifest,
)
from sentinel.patterns.stgcn import CausalSTGCNNet, _STGCNOnnxWrapper  # noqa: E402


def focal_bce_with_logits(
    logits: torch.Tensor,
    targets: torch.Tensor,
    *,
    gamma: float = 2.0,
    sample_weights: torch.Tensor | None = None,
    pos_weight: torch.Tensor | None = None,
) -> torch.Tensor:
    """Multi-label binary Focal Loss with optional class pos_weight and hard-negative weighting."""
    bce = F.binary_cross_entropy_with_logits(logits, targets, reduction="none")
    probs = torch.sigmoid(logits)
    p_t = probs * targets + (1.0 - probs) * (1.0 - targets)
    modulating = (1.0 - p_t).clamp(min=1e-6).pow(float(gamma))
    loss = modulating * bce
    if pos_weight is not None:
        w = torch.where(targets > 0.5, pos_weight, torch.ones_like(targets))
        loss = loss * w
    if sample_weights is not None:
        loss = loss * sample_weights[:, None]
    return loss.mean()


def _fit_temperature(
    logits: torch.Tensor,
    targets: torch.Tensor,
    *,
    sample_weights: torch.Tensor | None = None,
    steps: int = 50,
    lr: float = 0.05,
) -> float:
    """Fit scalar temperature ``T in [0.25, 5.0]`` minimizing held-out BCE loss."""
    if logits.numel() == 0:
        return 1.0
    detached_logits = logits.detach().float()
    detached_targets = targets.detach().float()
    detached_weights = sample_weights.detach().float() if sample_weights is not None else None
    log_temp = torch.zeros(1, device=detached_logits.device, dtype=torch.float32, requires_grad=True)
    opt = torch.optim.Adam([log_temp], lr=lr)
    for _ in range(max(1, int(steps))):
        opt.zero_grad(set_to_none=True)
        temp = torch.exp(log_temp).clamp(0.25, 5.0)
        bce = F.binary_cross_entropy_with_logits(detached_logits / temp, detached_targets, reduction="none")
        if detached_weights is not None:
            bce = bce * detached_weights[:, None]
        loss = bce.mean()
        loss.backward()
        opt.step()
    final_t = float(torch.exp(log_temp).clamp(0.25, 5.0).item())
    return round(final_t if math.isfinite(final_t) else 1.0, 4)


def _load_corpus(
    corpus_path_or_cfg: Path | str | BehavioralCorpusConfig | Mapping[str, np.ndarray],
) -> tuple[dict[str, np.ndarray], str]:
    if isinstance(corpus_path_or_cfg, BehavioralCorpusConfig):
        if corpus_path_or_cfg.provenance != STGCN_REQUIRED_PROVENANCE:
            raise STGCNManifestError(
                f"Refusing non-commercial corpus provenance {corpus_path_or_cfg.provenance!r}; "
                f"expected {STGCN_REQUIRED_PROVENANCE!r}"
            )
        arrays, _records = generate_clean_behavioral_corpus(corpus_path_or_cfg)
        return arrays, PROVENANCE_CLEAN

    if isinstance(corpus_path_or_cfg, Mapping):
        raw_prov = corpus_path_or_cfg.get("provenance")
        if isinstance(raw_prov, np.ndarray) and raw_prov.ndim == 0:
            prov = str(raw_prov.item()).strip()
        else:
            prov = str(raw_prov or "").strip()
        if prov != STGCN_REQUIRED_PROVENANCE:
            raise STGCNManifestError(
                f"Refusing non-commercial or unverified corpus provenance {prov!r}; "
                f"expected {STGCN_REQUIRED_PROVENANCE!r}"
            )
        arrays = {k: np.asarray(v) for k, v in corpus_path_or_cfg.items() if k != "provenance"}
        return arrays, prov

    p = Path(corpus_path_or_cfg)
    if p.is_dir():
        npz_path = p / "corpus.npz"
        meta_path = p / "metadata.json"
    else:
        npz_path = p
        meta_path = p.with_name("metadata.json")
    if not npz_path.is_file():
        raise FileNotFoundError(f"Behavioral corpus NPZ not found: {npz_path}")
    provenance = PROVENANCE_CLEAN
    if meta_path.is_file():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        provenance = str(meta.get("provenance", ""))
    else:
        raise STGCNManifestError(f"Corpus metadata.json missing next to {npz_path.name}; provenance unverified")
    if provenance != STGCN_REQUIRED_PROVENANCE:
        raise STGCNManifestError(
            f"Refusing corpus {npz_path.name} with provenance={provenance!r}; "
            f"production ST-GCN requires {STGCN_REQUIRED_PROVENANCE!r}"
        )
    with np.load(npz_path, allow_pickle=False) as loaded:
        arrays = {k: np.asarray(loaded[k]) for k in loaded.files}
    return arrays, provenance


def _export_stgcn_onnx(
    model_cpu: CausalSTGCNNet,
    out_path: Path,
    *,
    opset_version: int = 18,
) -> Path:
    if int(opset_version) not in STGCN_ALLOWED_OPSETS:
        raise ValueError(f"opset_version must be in {STGCN_ALLOWED_OPSETS}, got {opset_version}")
    wrapper = _STGCNOnnxWrapper(model_cpu).eval()
    dummy_skel = torch.zeros((2, STGCN_TEMPORAL_WINDOW, 17, 3), dtype=torch.float32)
    dummy_pair = torch.zeros((2, STGCN_TEMPORAL_WINDOW, PAIR_FEATURE_DIM), dtype=torch.float32)
    staging = out_path.with_name(f".{out_path.name}.{os.getpid()}.part")
    try:
        with torch.no_grad():
            torch.onnx.export(
                wrapper,
                (dummy_skel, dummy_pair),
                str(staging),
                opset_version=int(opset_version),
                do_constant_folding=True,
                dynamo=False,
                input_names=["skeletons", "pair_features"],
                output_names=["solo_logits", "pair_logits"],
                dynamic_axes={
                    "skeletons": {0: "num_actors"},
                    "pair_features": {0: "num_pairs"},
                    "solo_logits": {0: "num_actors"},
                    "pair_logits": {0: "num_pairs"},
                },
            )
        size = staging.stat().st_size
        if size <= 0 or size > STGCN_MAX_CHECKPOINT_BYTES:
            raise STGCNManifestError(
                f"Exported ONNX {out_path.name} size {size} exceeds max {STGCN_MAX_CHECKPOINT_BYTES} bytes"
            )
        try:
            import onnx as _onnx_pkg  # noqa: PLC0415

            _onnx_pkg.checker.check_model(str(staging))
        except ImportError:
            pass
        os.replace(staging, out_path)
    finally:
        if staging.exists():
            staging.unlink(missing_ok=True)
    return out_path


def _train_stgcn_on_device(
    corpus_path_or_cfg: Path | str | BehavioralCorpusConfig | Mapping[str, np.ndarray],
    out_dir: Path | str,
    *,
    epochs: int = 40,
    device: torch.device,
    batch_size: int = 64,
    lr: float = 2e-3,
    hard_negative_weight: float = 2.0,
    focal_gamma: float = 2.0,
    export_onnx: bool = True,
    opset_version: int = 18,
    seed: int = 42,
    hidden_channels: int = 24,
    pair_hidden_channels: int = 24,
) -> dict[str, Any]:
    """Internal training & export routine parameterized by validated ``device``."""
    arrays, provenance = _load_corpus(corpus_path_or_cfg)
    required_keys = ("primary_skeletons", "pair_features", "solo_labels", "pair_labels", "is_hard_negative")
    missing = [k for k in required_keys if k not in arrays]
    if missing:
        raise ValueError(f"Behavioral corpus missing required arrays: {missing}")

    skel_np = np.asarray(arrays["primary_skeletons"], dtype=np.float32)
    pair_np = np.asarray(arrays["pair_features"], dtype=np.float32)
    solo_y_np = np.asarray(arrays["solo_labels"], dtype=np.float32)
    pair_y_np = np.asarray(arrays["pair_labels"], dtype=np.float32)
    hn_np = np.asarray(arrays["is_hard_negative"], dtype=bool)

    n_samples = skel_np.shape[0]
    if n_samples < 2:
        raise ValueError("Need at least 2 samples to train ST-GCN")
    if skel_np.shape[1:] != (STGCN_TEMPORAL_WINDOW, 17, 3):
        raise ValueError(f"Expected primary_skeletons shape (N, {STGCN_TEMPORAL_WINDOW}, 17, 3), got {skel_np.shape}")
    if pair_np.shape != (n_samples, STGCN_TEMPORAL_WINDOW, PAIR_FEATURE_DIM):
        raise ValueError(f"Expected pair_features shape (N, {STGCN_TEMPORAL_WINDOW}, {PAIR_FEATURE_DIM}), got {pair_np.shape}")
    if solo_y_np.shape != (n_samples, len(SINGLE_PERSON_STGCN_CLASSES)):
        raise ValueError(f"Unexpected solo_labels shape {solo_y_np.shape}")
    if pair_y_np.shape != (n_samples, len(PAIR_SCENE_PRECURSOR_CLASSES)):
        raise ValueError(f"Unexpected pair_labels shape {pair_y_np.shape}")

    torch.manual_seed(int(seed))
    if device.type == "cuda":
        torch.cuda.manual_seed_all(int(seed))

    rng = np.random.default_rng(int(seed))
    perm = rng.permutation(n_samples)
    val_n = max(1, int(round(0.2 * n_samples)))
    if val_n >= n_samples:
        val_n = 1
    tr_idx = perm[:-val_n]
    val_idx = perm[-val_n:]

    x_skel = torch.from_numpy(skel_np).to(device)
    x_pair = torch.from_numpy(pair_np).to(device)
    y_solo = torch.from_numpy(solo_y_np).to(device)
    y_pair = torch.from_numpy(pair_y_np).to(device)
    hn_mask = torch.from_numpy(hn_np).to(device)
    sample_w = torch.where(
        hn_mask,
        torch.full((n_samples,), float(hard_negative_weight), device=device, dtype=torch.float32),
        torch.ones((n_samples,), device=device, dtype=torch.float32),
    )

    tr_t = torch.from_numpy(tr_idx).to(device=device, dtype=torch.long)
    val_t = torch.from_numpy(val_idx).to(device=device, dtype=torch.long)

    # Bounded per-class pos_weight to prevent collapse on sparse precursor classes.
    solo_pos = y_solo[tr_t].sum(dim=0).clamp(min=1.0)
    solo_neg = (float(len(tr_idx)) - solo_pos).clamp(min=1.0)
    solo_pos_w = (solo_neg / solo_pos).clamp(1.0, 6.0)

    pair_pos = y_pair[tr_t].sum(dim=0).clamp(min=1.0)
    pair_neg = (float(len(tr_idx)) - pair_pos).clamp(min=1.0)
    pair_pos_w = (pair_neg / pair_pos).clamp(1.0, 6.0)

    model = CausalSTGCNNet(
        hidden_channels=int(hidden_channels),
        pair_hidden_channels=int(pair_hidden_channels),
    ).to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=float(lr), weight_decay=1e-3)

    eff_bs = max(1, min(int(batch_size), len(tr_idx)))
    final_loss = 0.0
    model.train()
    for _epoch in range(max(1, int(epochs))):
        order = tr_t[torch.randperm(len(tr_t), device=device)]
        epoch_loss = 0.0
        n_batches = 0
        for start in range(0, len(order), eff_bs):
            idx = order[start : start + eff_bs]
            optimizer.zero_grad(set_to_none=True)
            solo_logits, pair_logits = model(x_skel[idx], x_pair[idx])
            loss_solo = focal_bce_with_logits(
                solo_logits,
                y_solo[idx],
                gamma=focal_gamma,
                sample_weights=sample_w[idx],
                pos_weight=solo_pos_w,
            )
            loss_pair = focal_bce_with_logits(
                pair_logits,
                y_pair[idx],
                gamma=focal_gamma,
                sample_weights=sample_w[idx],
                pos_weight=pair_pos_w,
            )
            loss = loss_solo + loss_pair
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), max_norm=5.0)
            optimizer.step()
            epoch_loss += float(loss.item())
            n_batches += 1
        final_loss = epoch_loss / max(1, n_batches)

    # Calibrate temperature scaling on held-out validation split.
    model.eval()
    with torch.no_grad():
        model.solo_temperature.fill_(1.0)
        model.pair_temperature.fill_(1.0)
        val_solo_logits, val_pair_logits = model(x_skel[val_t], x_pair[val_t])
    solo_temp = _fit_temperature(val_solo_logits, y_solo[val_t], sample_weights=sample_w[val_t])
    pair_temp = _fit_temperature(val_pair_logits, y_pair[val_t], sample_weights=sample_w[val_t])
    with torch.no_grad():
        model.solo_temperature.fill_(solo_temp)
        model.pair_temperature.fill_(pair_temp)

    if device.type == "cuda":
        torch.cuda.synchronize(device)

    model_cpu = model.to("cpu").eval()
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)

    # Atomic pure-Tensor state_dict export (weights_only=True safe).
    clean_state = {k: v.detach().cpu().contiguous() for k, v in model_cpu.state_dict().items()}
    pt_path = out_root / STGCN_PT_FILENAME
    pt_staging = out_root / f".{STGCN_PT_FILENAME}.{os.getpid()}.part"
    try:
        torch.save(clean_state, pt_staging)
        if pt_staging.stat().st_size > STGCN_MAX_CHECKPOINT_BYTES:
            raise STGCNManifestError(
                f"ST-GCN checkpoint exceeds max {STGCN_MAX_CHECKPOINT_BYTES} bytes"
            )
        os.replace(pt_staging, pt_path)
    finally:
        if pt_staging.exists():
            pt_staging.unlink(missing_ok=True)

    pt_manifest = write_stgcn_manifest(
        pt_path,
        format="pt",
        provenance=provenance,
        hidden_channels=int(hidden_channels),
        pair_hidden_channels=int(pair_hidden_channels),
        solo_temperature=solo_temp,
        pair_temperature=pair_temp,
    )

    onnx_manifest_dict: dict[str, Any] | None = None
    onnx_path_str: str | None = None
    if export_onnx:
        onnx_path = _export_stgcn_onnx(
            model_cpu,
            out_root / STGCN_ONNX_FILENAME,
            opset_version=int(opset_version),
        )
        onnx_manifest = write_stgcn_manifest(
            onnx_path,
            format="onnx",
            provenance=provenance,
            hidden_channels=int(hidden_channels),
            pair_hidden_channels=int(pair_hidden_channels),
            solo_temperature=solo_temp,
            pair_temperature=pair_temp,
            opset_version=int(opset_version),
        )
        onnx_manifest_dict = onnx_manifest.to_dict()
        onnx_path_str = str(onnx_path)

    return {
        "device": str(device),
        "provenance": provenance,
        "epochs": int(epochs),
        "num_samples": int(n_samples),
        "final_loss": round(float(final_loss), 6),
        "solo_temperature": solo_temp,
        "pair_temperature": pair_temp,
        "pt_path": str(pt_path),
        "pt_manifest": pt_manifest.to_dict(),
        "onnx_path": onnx_path_str,
        "onnx_manifest": onnx_manifest_dict,
    }


def train_stgcn_gpu(
    corpus_path_or_cfg: Path | str | BehavioralCorpusConfig | Mapping[str, np.ndarray],
    out_dir: Path | str,
    *,
    epochs: int = 40,
    device_index: int = 0,
    batch_size: int = 64,
    lr: float = 2e-3,
    hard_negative_weight: float = 2.0,
    focal_gamma: float = 2.0,
    export_onnx: bool = True,
    opset_version: int = 18,
    seed: int = 42,
    hidden_channels: int = 24,
    pair_hidden_channels: int = 24,
) -> dict[str, Any]:
    """Train multi-head Causal ST-GCN strictly on CUDA GPU and export verified artifacts."""
    gpu = require_gpu(int(device_index))
    device = torch.device(f"cuda:{gpu.device_index}")
    return _train_stgcn_on_device(
        corpus_path_or_cfg,
        out_dir,
        epochs=epochs,
        device=device,
        batch_size=batch_size,
        lr=lr,
        hard_negative_weight=hard_negative_weight,
        focal_gamma=focal_gamma,
        export_onnx=export_onnx,
        opset_version=opset_version,
        seed=seed,
        hidden_channels=hidden_channels,
        pair_hidden_channels=pair_hidden_channels,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train multi-head Causal ST-GCN on CUDA GPU.")
    parser.add_argument("--corpus", type=Path, default=None, help="Directory or corpus.npz from datasets_patterns.py")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--lr", type=float, default=2e-3)
    parser.add_argument("--samples-per-class", type=int, default=64)
    parser.add_argument("--opset", type=int, default=18, choices=list(STGCN_ALLOWED_OPSETS))
    parser.add_argument("--no-onnx", action="store_true")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)

    source: Path | BehavioralCorpusConfig = (
        args.corpus
        if args.corpus is not None
        else BehavioralCorpusConfig(samples_per_class=args.samples_per_class, seed=args.seed)
    )
    summary = train_stgcn_gpu(
        source,
        args.out_dir,
        epochs=args.epochs,
        device_index=args.device,
        batch_size=args.batch_size,
        lr=args.lr,
        export_onnx=not args.no_onnx,
        opset_version=args.opset,
        seed=args.seed,
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
