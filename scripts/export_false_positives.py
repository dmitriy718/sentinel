"""Export collected false positive data for YOLO retraining or E-Net feedback mining.

Usage:
    # Classic YOLO false-positive image export (default)
    python scripts/export_false_positives.py [--output /path/to/output]

    # E-Net hard-negative feedback mining JSON for scripts/train_enet_conformal.py --input-json
    python scripts/export_false_positives.py --format training-json \
        [--db-url sqlite+aiosqlite:///...] \
        [--output /path/to/enet_feedback_training.json]

Notes on ``--format training-json``:
- Exports human-reviewed ``PatternFeedback`` joined with stored ``PatternEvent``
  allowlisted scalar ``window_features`` (``(T<=8, D<=25)`` scalars only) and
  optional opt-in ``PatternFeatureSample`` rows.
- Strictly targets ``scripts/train_enet_conformal.py --input-json`` (DB feedback
  stores allowlisted scalars only — never raw skeletons for ST-GCN).
- Assigns ``role_weight=2.0`` (configurable via ``--hard-negative-weight``) on
  human-reviewed ``false_benign`` hard negatives and stamps clean-room
  ``"provenance": "clean_commercial"``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from sentinel.config import SentinelConfig  # noqa: E402
from sentinel.models.base import get_engine, get_session  # noqa: E402
from sentinel.models.camera import Camera  # noqa: E402
from sentinel.models.pattern import (  # noqa: E402
    PatternEvent,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.patterns import calibration as cal  # noqa: E402
from sentinel.patterns import catalog  # noqa: E402
from sentinel.risk.conformal import validate_allowlisted_features  # noqa: E402
from sentinel.risk.debiased_calibrator import clamp_propensity  # noqa: E402
from sentinel.risk.manifest import ENET_FEATURES, ENET_WINDOW_T  # noqa: E402
from sentinel.storage.false_positives import export_yolo_dataset  # noqa: E402

PROVENANCE_CLEAN = "clean_commercial"
HARD_NEGATIVE_ROLE_WEIGHT = 2.0


def _clean_allowlisted_mapping(raw: Any) -> dict[str, float]:
    """Extract only finite real scalar features belonging to ``FEATURE_ALLOWLIST``."""
    if not isinstance(raw, Mapping):
        return {}
    candidate: dict[str, float] = {}
    for key, val in raw.items():
        if key not in catalog.FEATURE_ALLOWLIST:
            continue
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            continue
        fval = float(val)
        if not math.isfinite(fval):
            continue
        candidate[str(key)] = fval
    if not candidate:
        return {}
    return validate_allowlisted_features(candidate)


def _extract_allowlisted_frames(features_raw: Any) -> list[dict[str, float]]:
    """Extract ``1..8`` allowlisted scalar frames from stored ``features_json``.

    Prefers stored ``window_features`` (``T<=8, D<=25`` allowlisted scalars) and
    falls back to single-frame allowlisted scalars when no window was persisted.
    Never emits non-allowlisted keys, bounding boxes, track IDs, or raw skeletons.
    """
    if not isinstance(features_raw, Mapping):
        return []
    frames: list[dict[str, float]] = []
    raw_window = features_raw.get("window_features")
    if isinstance(raw_window, list) and raw_window:
        for entry in raw_window[-ENET_WINDOW_T:]:
            cleaned = _clean_allowlisted_mapping(entry)
            if cleaned:
                frames.append(cleaned)
    if not frames:
        scalar_frame = _clean_allowlisted_mapping(features_raw)
        if scalar_frame:
            frames.append(scalar_frame)
    return frames


async def export_enet_training_json(
    session: AsyncSession,
    output_path: Path | str,
    *,
    tenant_id: int | None = None,
    site_id: int | None = None,
    pattern: str | None = None,
    limit: int = 10_000,
    hard_negative_weight: float = HARD_NEGATIVE_ROLE_WEIGHT,
    include_samples: bool = True,
) -> dict[str, Any]:
    """Export human-reviewed pattern feedback and opt-in samples as E-Net training JSON.

    Output is directly consumable by ``scripts/train_enet_conformal.py --input-json``
    and ``load_exported_json_dataset()``. Contains strictly allowlisted scalar
    windows (``T<=8, D<=25``) with zero PII, track IDs, camera IDs, or raw skeletons.
    """
    if pattern is not None and pattern not in catalog.PATTERNS:
        raise ValueError(f"Unknown pattern: {pattern!r}")
    if limit < 1:
        raise ValueError("limit must be >= 1")
    hn_weight = float(hard_negative_weight)
    if not math.isfinite(hn_weight) or hn_weight <= 0.0:
        raise ValueError("hard_negative_weight must be finite and positive")

    ev_query = (
        select(
            PatternEvent.id,
            PatternEvent.pattern,
            PatternEvent.features_json,
            PatternEvent.capture_ts,
            PatternFeedback.label,
            PatternFeedback.reviewer_role,
        )
        .join(
            PatternFeedback,
            (PatternFeedback.event_id == PatternEvent.id)
            & (PatternFeedback.tenant_id == PatternEvent.tenant_id),
        )
        .join(
            Camera,
            (Camera.id == PatternEvent.camera_id)
            & (Camera.tenant_id == PatternEvent.tenant_id),
        )
    )
    if tenant_id is not None:
        ev_query = ev_query.where(PatternEvent.tenant_id == int(tenant_id))
    if site_id is not None:
        ev_query = ev_query.where(Camera.site_id == int(site_id))
    if pattern is not None:
        ev_query = ev_query.where(PatternEvent.pattern == pattern)

    ev_rows = (
        await session.execute(
            ev_query.order_by(PatternEvent.capture_ts.asc(), PatternEvent.id.asc()).limit(
                max(limit * 4, limit + 100)
            )
        )
    ).all()

    grouped: dict[int, tuple[str, Any, float, list[tuple[str, str]]]] = {}
    for ev_id, pat_key, feat_json, cap_ts, lbl, role in ev_rows:
        grouped.setdefault(
            int(ev_id),
            (str(pat_key), feat_json, float(cap_ts), []),
        )[3].append((str(lbl), str(role)))

    windows: list[dict[str, Any]] = []
    positives = 0
    hard_negatives = 0
    sampled_negatives = 0

    for _ev_id, (pat_key, feat_raw, _cap_ts, reviews) in sorted(
        grouped.items(), key=lambda kv: (kv[1][2], kv[0])
    ):
        if len(windows) >= limit:
            break
        if pat_key not in catalog.PATTERNS:
            continue
        resolved = cal.resolve_label(reviews)
        if resolved is None:
            continue
        lbl, role = resolved
        if lbl in cal.POSITIVE_LABELS:
            y = 1
            role_w = float(cal.ROLE_WEIGHT.get(role, 1.0))
            source = "feedback_positive"
        elif lbl in cal.NEGATIVE_LABELS:
            y = 0
            role_w = hn_weight
            source = "feedback_false_benign"
        else:
            continue

        frames = _extract_allowlisted_frames(feat_raw)
        if not frames:
            continue

        windows.append(
            {
                "provenance": PROVENANCE_CLEAN,
                "pattern": pat_key,
                "label": y,
                "sampling_propensity": 1.0,
                "role_weight": round(role_w, 4),
                "base_logit": round(float(cal.logit_prior(pat_key, frames[-1])), 6),
                "source": source,
                "frames": frames,
            }
        )
        if y == 1:
            positives += 1
        else:
            hard_negatives += 1

    if include_samples and len(windows) < limit:
        remaining = limit - len(windows)
        samp_query = select(
            PatternFeatureSample.id,
            PatternFeatureSample.pattern,
            PatternFeatureSample.features_json,
            PatternFeatureSample.sampling_propensity,
            PatternFeatureSample.created_at,
        ).join(
            Camera,
            (Camera.id == PatternFeatureSample.camera_id)
            & (Camera.tenant_id == PatternFeatureSample.tenant_id),
        )
        if tenant_id is not None:
            samp_query = samp_query.where(PatternFeatureSample.tenant_id == int(tenant_id))
        if site_id is not None:
            samp_query = samp_query.where(Camera.site_id == int(site_id))
        if pattern is not None:
            samp_query = samp_query.where(PatternFeatureSample.pattern == pattern)

        samp_rows = (
            await session.execute(
                samp_query.order_by(
                    PatternFeatureSample.created_at.asc(),
                    PatternFeatureSample.id.asc(),
                ).limit(remaining)
            )
        ).all()
        for _sid, pat_key, feat_raw, pi_raw, _created_at in samp_rows:
            if len(windows) >= limit:
                break
            pat_str = str(pat_key)
            if pat_str not in catalog.PATTERNS:
                continue
            frames = _extract_allowlisted_frames(feat_raw)
            if not frames:
                continue
            pi_val = clamp_propensity(pi_raw if pi_raw is not None else 1.0)
            windows.append(
                {
                    "provenance": PROVENANCE_CLEAN,
                    "pattern": pat_str,
                    "label": 0,
                    "sampling_propensity": round(pi_val, 6),
                    "role_weight": 1.0,
                    "base_logit": round(float(cal.logit_prior(pat_str, frames[-1])), 6),
                    "source": "sampled_negative",
                    "frames": frames,
                }
            )
            sampled_negatives += 1

    out = Path(output_path)
    if (out.exists() and out.is_dir()) or out.suffix.lower() != ".json":
        out = out / "enet_feedback_training.json"
    out.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "schema_version": 1,
        "target": "enet_conformal",
        "provenance": PROVENANCE_CLEAN,
        "feature_allowlist_dim": len(ENET_FEATURES),
        "max_window_frames": ENET_WINDOW_T,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "total": len(windows),
            "positives": positives,
            "hard_negatives": hard_negatives,
            "sampled_negatives": sampled_negatives,
        },
        "windows": windows,
    }
    tmp_path = out.with_suffix(out.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, out)

    return {
        "exported": len(windows),
        "positives": positives,
        "hard_negatives": hard_negatives,
        "sampled_negatives": sampled_negatives,
        "output_path": str(out),
        "provenance": PROVENANCE_CLEAN,
    }


async def _run_training_json_export(args: argparse.Namespace) -> dict[str, Any]:
    cfg = SentinelConfig()
    db_url = args.db_url or cfg.database.url
    output_path = args.output or str(Path(args.data_dir) / "exports" / "enet_feedback_training.json")
    engine = get_engine(db_url)
    try:
        async for session in get_session(engine):
            return await export_enet_training_json(
                session,
                output_path,
                tenant_id=args.tenant_id,
                site_id=args.site_id,
                pattern=args.pattern,
                limit=args.limit,
                hard_negative_weight=args.hard_negative_weight,
                include_samples=not args.no_samples,
            )
        raise RuntimeError("Could not acquire database session")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export false positives for YOLO retraining or E-Net feedback hard-negative mining"
    )
    parser.add_argument(
        "--format",
        choices=("yolo", "training-json"),
        default="yolo",
        help="Export format: 'yolo' (image negatives) or 'training-json' (E-Net allowlisted windows)",
    )
    parser.add_argument(
        "--output",
        help="Output path (directory for yolo; JSON file or directory for training-json)",
    )
    parser.add_argument("--data-dir", default="/mnt/sentinel-data", help="Sentinel data directory")
    parser.add_argument("--db-url", default=None, help="Async SQLAlchemy database URL (training-json)")
    parser.add_argument("--tenant-id", type=int, default=None, help="Optional tenant filter (training-json)")
    parser.add_argument("--site-id", type=int, default=None, help="Optional site filter (training-json)")
    parser.add_argument("--pattern", default=None, help="Optional pattern key filter (training-json)")
    parser.add_argument("--limit", type=int, default=10_000, help="Maximum windows to export (training-json)")
    parser.add_argument(
        "--hard-negative-weight",
        type=float,
        default=HARD_NEGATIVE_ROLE_WEIGHT,
        help="role_weight assigned to human-reviewed false_benign negatives (default: 2.0)",
    )
    parser.add_argument(
        "--no-samples",
        action="store_true",
        help="Exclude opt-in PatternFeatureSample rows and export human PatternFeedback only",
    )
    args = parser.parse_args()

    if args.format == "training-json":
        print("Exporting human-reviewed pattern feedback as E-Net training JSON...")
        result = asyncio.run(_run_training_json_export(args))
        print(
            f"\nExported: {result['exported']} windows "
            f"(positives={result['positives']}, hard_negatives={result['hard_negatives']}, "
            f"sampled_negatives={result['sampled_negatives']})"
        )
        print(f"Training JSON saved to: {result['output_path']}")
        print("Use with: python scripts/train_enet_conformal.py --input-json <path>")
        return

    print("Exporting false positive data in YOLO format...")
    result = export_yolo_dataset(
        data_dir=args.data_dir,
        output_dir=args.output,
    )

    print(f"\nExported: {result.get('exported', 0)} samples")
    if result.get("class_distribution"):
        print("Class distribution of false positives:")
        for cls, count in result["class_distribution"].items():
            print(f"  {cls}: {count}")
    if result.get("output_dir"):
        print(f"\nDataset saved to: {result['output_dir']}")
        print("\nTo use in training, merge with your base COCO dataset:")
        print("  1. Copy images/ into your training images directory")
        print("  2. Copy labels/ into your training labels directory")
        print("  3. These negative samples teach YOLO to NOT detect in similar scenes")


if __name__ == "__main__":
    main()
