"""Sequential Risk & Adaptive Conformal Uncertainty API (``/api/patterns/risk``).

Mounted under :mod:`sentinel.api.patterns` so ``sentinel/main.py`` is untouched.
All queries are strictly tenant-scoped:
- ``viewer+``: ``GET /api/patterns/risk/status`` (shadow cameras redacted for viewers)
- ``owner/admin``: ``GET /api/patterns/risk/fairness`` (Benjamini-Hochberg step-up FDR +
  Empirical-Bernstein precision intervals + James-Stein shrunk camera intercepts)
- ``owner`` (strict ``require_tenant_owner``): ``GET /api/patterns/risk/export-training-windows``
  (exports propensity-weighted ``(T=8, D=25)`` ``FEATURE_ALLOWLIST`` sequences for
  ``scripts/train_enet_conformal.py``; zero pixels, zero boxes, zero track IDs,
  zero biometric/face joins, audited in the Merkle chain).
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternEvent,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.models.user import User
from sentinel.patterns import calibration as cal
from sentinel.patterns import catalog
from sentinel.patterns.policy import calibration_is_current
from sentinel.patterns.stage import STATUS_KEY, redact, risk_camera_key
from sentinel.risk.conformal import SCENE_REGIMES, validate_allowlisted_features
from sentinel.risk.debiased_calibrator import clamp_propensity
from sentinel.risk.drift import DRIFT_CODE_TO_STATE, DRIFT_NOMINAL, DRIFT_RECALIBRATION_RECOMMENDED
from sentinel.risk.eprocess import EProcessConfig
from sentinel.risk.manifest import (
    ENET_FEATURES,
    ENET_FILENAME,
    ENET_MANIFEST_FILENAME,
    ENET_MODEL_NAME,
    ENET_PATTERNS,
    ENET_WINDOW_T,
    ENetManifestError,
    load_enet_manifest,
    risk_models_dir,
)
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/risk", tags=["early-warning-risk"])

MAX_GROUP_GAP_S = 2.0


def require_tenant_owner(user: User) -> User:
    """Strict tenant owner guard: admins, viewers, and inactive users are rejected."""
    if user.role != "owner" or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only tenant owners can export risk training windows",
        )
    return user


def require_owner_or_admin(user: User) -> User:
    if user.role not in {"owner", "admin"} or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner or admin access required",
        )
    return user


def _privileged(user: User) -> bool:
    return user.role in {"owner", "admin"}


async def read_transient_camera_risk(camera_ids: list[int]) -> dict[int, dict[str, float]]:
    """Best-effort fetch of ``sentinel:risk:camera:{id}`` from ``redis-transient``."""
    if not camera_ids:
        return {}
    try:
        from sentinel.utils.transient_redis import get_transient_redis_async  # noqa: PLC0415

        client = get_transient_redis_async(socket_timeout=0.25)
        try:
            keys = [risk_camera_key(cid) for cid in camera_ids]
            raw_values = await client.mget(keys)
        finally:
            await client.aclose()
    except Exception:
        return {}

    out: dict[int, dict[str, float]] = {}
    for cid, raw in zip(camera_ids, raw_values, strict=False):
        if not raw:
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                out[cid] = {
                    "epistemic_sd": round(float(parsed.get("epistemic_sd", 0.0)), 4),
                    "max_log_e": round(float(parsed.get("max_log_e", 0.0)), 4),
                }
        except (TypeError, ValueError):
            continue
    return out


async def read_risk_drift_summary() -> dict[str, Any] | None:
    """Best-effort fetch of ``drift_summary`` from main Redis ``sentinel:patterns:status``."""
    try:
        import redis.asyncio as redis_async  # noqa: PLC0415

        client = redis_async.Redis.from_url(
            load_config().redis.url,
            socket_timeout=0.25,
            socket_connect_timeout=0.25,
        )
        try:
            raw = await client.get(STATUS_KEY)
        finally:
            await client.aclose()
    except Exception:
        return None
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    drift = parsed.get("drift_summary")
    return drift if isinstance(drift, dict) else None


def _filter_drift_for_tenant(
    raw_drift: dict[str, Any] | None,
    *,
    allowed_camera_ids: set[int],
    shadow_camera_ids: set[int],
    privileged: bool,
) -> dict[str, Any]:
    """Filter streaming drift telemetry strictly to the requesting tenant's visible cameras."""
    cameras_out: dict[str, dict[str, Any]] = {}
    overall_code = DRIFT_NOMINAL
    raw_cams = raw_drift.get("cameras") if isinstance(raw_drift, dict) else None
    if isinstance(raw_cams, dict):
        for raw_cid, cam_entry in sorted(raw_cams.items()):
            try:
                cid = int(raw_cid)
            except (TypeError, ValueError):
                continue
            if cid not in allowed_camera_ids:
                continue
            if not privileged and cid in shadow_camera_ids:
                continue
            if not isinstance(cam_entry, dict):
                continue
            raw_code = cam_entry.get("state_code", DRIFT_NOMINAL)
            if isinstance(raw_code, bool) or not isinstance(raw_code, (int, float)):
                cam_code = DRIFT_NOMINAL
            else:
                cam_code = max(DRIFT_NOMINAL, min(DRIFT_RECALIBRATION_RECOMMENDED, int(raw_code)))
            overall_code = max(overall_code, cam_code)
            raw_patterns = cam_entry.get("patterns")
            patterns_clean = dict(raw_patterns) if isinstance(raw_patterns, dict) else {}
            cameras_out[str(cid)] = {
                "state": DRIFT_CODE_TO_STATE[cam_code],
                "state_code": cam_code,
                "patterns": patterns_clean,
            }
    return {
        "overall_state": DRIFT_CODE_TO_STATE[overall_code],
        "overall_state_code": overall_code,
        "cameras": cameras_out,
    }


def _classify_enet_manifest_error(message: str) -> str:
    lower = message.lower()
    if any(
        token in lower
        for token in ("schema mismatch", "does not match canonical", "expected opset", "expected window_t")
    ):
        return "schema_mismatch"
    return "invalid_manifest"


def _enet_status_block() -> dict[str, Any]:
    config = load_config()
    base = risk_models_dir(config)
    onnx_path = base / ENET_FILENAME
    manifest_path = base / ENET_MANIFEST_FILENAME
    if not (onnx_path.is_file() and manifest_path.is_file()):
        return {
            "provisioned": False,
            "expected_name": ENET_MODEL_NAME,
            "filename": ENET_FILENAME,
            "sha256": None,
            "opset_version": None,
            "window_t": ENET_WINDOW_T,
            "feature_dim": len(ENET_FEATURES),
            "pattern_dim": len(ENET_PATTERNS),
            "reason": "not_provisioned",
            "error": None,
        }
    try:
        manifest = load_enet_manifest(manifest_path)
        size_ok = onnx_path.stat().st_size == manifest.size_bytes
    except (ENetManifestError, OSError, ValueError) as exc:
        err_text = redact(str(exc)) or exc.__class__.__name__
        return {
            "provisioned": False,
            "expected_name": ENET_MODEL_NAME,
            "filename": ENET_FILENAME,
            "sha256": None,
            "opset_version": None,
            "window_t": ENET_WINDOW_T,
            "feature_dim": len(ENET_FEATURES),
            "pattern_dim": len(ENET_PATTERNS),
            "reason": _classify_enet_manifest_error(err_text),
            "error": err_text,
        }
    return {
        "provisioned": bool(size_ok),
        "name": manifest.name,
        "expected_name": ENET_MODEL_NAME,
        "filename": manifest.filename,
        "sha256": manifest.sha256 if size_ok else None,
        "size_bytes": manifest.size_bytes,
        "opset_version": manifest.opset_version,
        "dtype": manifest.dtype,
        "window_t": manifest.window_t,
        "feature_dim": len(manifest.features),
        "pattern_dim": len(manifest.patterns),
        "scorer_version": manifest.scorer_version,
        "calibration_dataset_sha256": manifest.calibration_dataset_sha256 or None,
        "calibration_summary": dict(manifest.calibration_summary),
        "signed": bool(manifest.signature_b64),
        "signer_fingerprint": manifest.signer_fingerprint,
        "reason": None if size_ok else "size_mismatch",
        "error": None if size_ok else "E-Net ONNX size mismatch against manifest",
    }


@router.get("/status")
async def risk_status(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    cameras = (
        await session.execute(
            select(Camera)
            .where(Camera.tenant_id == user.tenant_id, Camera.deleted_at.is_(None))
            .order_by(Camera.id)
        )
    ).scalars().all()
    cam_ids = [c.id for c in cameras]
    settings_map: dict[int, PatternCameraSettings] = {}
    if cam_ids:
        settings_map = {
            r.camera_id: r
            for r in (
                await session.execute(
                    select(PatternCameraSettings).where(
                        PatternCameraSettings.tenant_id == user.tenant_id,
                        PatternCameraSettings.camera_id.in_(cam_ids),
                    )
                )
            ).scalars()
        }

    transient_risk = await read_transient_camera_risk(cam_ids)
    raw_drift = await read_risk_drift_summary()
    priv = _privileged(user)
    camera_entries: list[dict[str, Any]] = []
    shadow_cam_ids: set[int] = set()
    for cam in cameras:
        row = settings_map.get(cam.id)
        is_shadow = bool(row.shadow) if row is not None else False
        if is_shadow:
            shadow_cam_ids.add(cam.id)
        telemetry = None if (is_shadow and not priv) else transient_risk.get(cam.id)
        entry: dict[str, Any] = {
            "camera_id": cam.id,
            "camera_name": cam.name,
            "site_id": cam.site_id,
            "telemetry": telemetry,
        }
        if priv:
            entry["shadow"] = is_shadow
        camera_entries.append(entry)

    drift_block = _filter_drift_for_tenant(
        raw_drift,
        allowed_camera_ids=set(cam_ids),
        shadow_camera_ids=shadow_cam_ids,
        privileged=priv,
    )

    active_cals = (
        await session.execute(
            select(PatternCalibration)
            .where(
                PatternCalibration.tenant_id == user.tenant_id,
                PatternCalibration.status == "active",
            )
            .order_by(PatternCalibration.id.desc())
        )
    ).scalars().all()

    default_cfg = EProcessConfig()
    return {
        "v": 1,
        "model_id": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION,
        "regimes": list(SCENE_REGIMES),
        "eprocess_defaults": {
            "alpha_target": default_cfg.alpha_target,
            "tau_0": default_cfg.tau_0,
            "lambda_max": default_cfg.lambda_max,
            "e_floor": default_cfg.e_floor,
        },
        "enet": _enet_status_block(),
        "drift": drift_block,
        "cameras": camera_entries,
        "calibrations": [
            {
                "id": c.id,
                "site_id": c.site_id,
                "pattern": c.pattern,
                "kind": c.kind,
                "current": calibration_is_current(c),
                "has_laplace_hessian": c.hessian_diag_json is not None,
                "conformal_q": c.conformal_q_json if priv else None,
                "eprocess_cfg": c.eprocess_cfg_json if priv else None,
            }
            for c in active_cals
        ],
    }


@router.get("/fairness")
async def risk_fairness(
    q_fdr: float = Query(0.05, ge=0.001, le=0.25),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner_or_admin(user)
    stats = await cal.camera_statistics(session, user.tenant_id)
    exposure: dict[int, tuple[int, float]] = {}
    for cid, entry in stats.items():
        f_block = entry.get("fairness") or {}
        exposure[cid] = (int(entry.get("alert_events_7d", 0)), float(f_block.get("exposure_hours", 0.0)))
    bh_flags = cal.fairness_flags(exposure, alpha=q_fdr)
    cameras_out = []
    flagged_ids: list[int] = []
    for cid in sorted(stats):
        item = dict(stats[cid])
        item["fairness"] = bh_flags.get(cid)
        if item["fairness"] and item["fairness"].get("flag"):
            flagged_ids.append(cid)
        cameras_out.append(item)

    active_cals = (
        await session.execute(
            select(PatternCalibration).where(
                PatternCalibration.tenant_id == user.tenant_id,
                PatternCalibration.status == "active",
            )
        )
    ).scalars().all()
    intercepts = [
        {
            "calibration_id": c.id,
            "site_id": c.site_id,
            "pattern": c.pattern,
            "camera_intercepts": (c.eprocess_cfg_json or {}).get("camera_intercepts", {}),
        }
        for c in active_cals
        if c.eprocess_cfg_json and (c.eprocess_cfg_json or {}).get("camera_intercepts")
    ]
    return {
        "q_fdr": q_fdr,
        "fdr_method": "benjamini_hochberg_step_up",
        "precision_bound_method": "empirical_bernstein_95",
        "flagged_camera_ids": flagged_ids,
        "cameras": cameras_out,
        "shrunk_intercepts": intercepts,
    }


@router.get("/export-training-windows")
async def export_training_windows(
    site_id: int | None = Query(None),
    pattern: str | None = Query(None),
    limit: int = Query(2000, ge=1, le=10000),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_tenant_owner(user)
    if site_id is not None:
        site = (
            await session.execute(
                select(Site).where(Site.id == site_id, Site.tenant_id == user.tenant_id)
            )
        ).scalar_one_or_none()
        if site is None:
            raise HTTPException(status_code=404, detail="Site not found")
    if pattern is not None and pattern not in catalog.PATTERNS:
        raise HTTPException(status_code=422, detail="Unknown pattern")

    # 1. Fetch labeled PatternEvents (propensity = 1.0, owner/admin resolved labels).
    ev_query = (
        select(
            PatternEvent.id,
            PatternEvent.camera_id,
            PatternEvent.pattern,
            PatternEvent.features_json,
            PatternEvent.capture_ts,
            PatternFeedback.label,
            PatternFeedback.reviewer_role,
        )
        .join(PatternFeedback, PatternFeedback.event_id == PatternEvent.id)
        .join(Camera, Camera.id == PatternEvent.camera_id)
        .where(
            PatternEvent.tenant_id == user.tenant_id,
            PatternFeedback.tenant_id == user.tenant_id,
            Camera.tenant_id == user.tenant_id,
        )
    )
    if site_id is not None:
        ev_query = ev_query.where(Camera.site_id == site_id)
    if pattern is not None:
        ev_query = ev_query.where(PatternEvent.pattern == pattern)

    ev_rows = (await session.execute(ev_query.order_by(PatternEvent.capture_ts.asc()).limit(limit * 3))).all()
    grouped_ev: dict[int, tuple[int, str, dict, float, list[tuple[str, str]]]] = {}
    for ev_id, cam_id, pat_key, feat_json, cap_ts, lbl, role in ev_rows:
        grouped_ev.setdefault(
            int(ev_id), (int(cam_id), str(pat_key), feat_json or {}, float(cap_ts), [])
        )[4].append((str(lbl), str(role)))

    # Stream records per (camera_id, pattern): (timestamp, clean_features, label, propensity, role_weight)
    streams: dict[tuple[int, str], list[tuple[float, dict[str, float], int, float, float]]] = defaultdict(list)
    for _ev_id, (cam_id, pat_key, feat_raw, cap_ts, reviews) in sorted(grouped_ev.items()):
        if pat_key not in catalog.PATTERNS:
            continue
        resolved = cal.resolve_label(reviews)
        if resolved is None:
            continue
        lbl, role = resolved
        if lbl in cal.POSITIVE_LABELS:
            y = 1
        elif lbl in cal.NEGATIVE_LABELS:
            y = 0
        else:
            continue
        clean = validate_allowlisted_features(
            {k: float(v) for k, v in feat_raw.items() if k in catalog.FEATURE_ALLOWLIST}
        )
        if not clean:
            continue
        streams[(cam_id, pat_key)].append(
            (cap_ts, clean, y, 1.0, float(cal.ROLE_WEIGHT.get(role, 1.0)))
        )

    # 2. Fetch opt-in PatternFeatureSamples (presumed negatives, label = 0, propensity in [0.01, 1.0]).
    samp_query = (
        select(
            PatternFeatureSample.camera_id,
            PatternFeatureSample.pattern,
            PatternFeatureSample.features_json,
            PatternFeatureSample.sampling_propensity,
            PatternFeatureSample.created_at,
        )
        .join(Camera, Camera.id == PatternFeatureSample.camera_id)
        .where(
            PatternFeatureSample.tenant_id == user.tenant_id,
            Camera.tenant_id == user.tenant_id,
        )
    )
    if site_id is not None:
        samp_query = samp_query.where(Camera.site_id == site_id)
    if pattern is not None:
        samp_query = samp_query.where(PatternFeatureSample.pattern == pattern)

    samp_rows = (
        await session.execute(samp_query.order_by(PatternFeatureSample.created_at.asc()).limit(limit))
    ).all()
    for cam_id, pat_key, feat_raw, pi_raw, created_at in samp_rows:
        if pat_key not in catalog.PATTERNS:
            continue
        clean = validate_allowlisted_features(
            {k: float(v) for k, v in (feat_raw or {}).items() if k in catalog.FEATURE_ALLOWLIST}
        )
        if not clean:
            continue
        ts_val = float(created_at.timestamp()) if created_at is not None else 0.0
        pi_val = clamp_propensity(pi_raw if pi_raw is not None else 1.0)
        streams[(int(cam_id), str(pat_key))].append((ts_val, clean, 0, pi_val, 1.0))

    # 3. Assemble causal T=8 allowlisted windows without emitting camera_id, track_id, pixels, or identities.
    windows: list[dict[str, Any]] = []
    for (_cam_id, pat_key), items in sorted(streams.items()):
        items.sort(key=lambda r: r[0])
        causal_buf: list[tuple[float, dict[str, float]]] = []
        for ts_val, clean_f, y_lbl, pi_val, r_weight in items:
            if causal_buf and (ts_val - causal_buf[-1][0] > MAX_GROUP_GAP_S):
                causal_buf.clear()
            causal_buf.append((ts_val, clean_f))
            if len(causal_buf) > ENET_WINDOW_T:
                causal_buf = causal_buf[-ENET_WINDOW_T:]
            frames = [f for _t, f in causal_buf]
            while len(frames) < ENET_WINDOW_T:
                frames.insert(0, frames[0])
            windows.append(
                {
                    "pattern": pat_key,
                    "label": y_lbl,
                    "sampling_propensity": round(pi_val, 6),
                    "role_weight": round(r_weight, 4),
                    "base_logit": round(cal.logit_prior(pat_key, clean_f), 6),
                    "frames": frames,
                }
            )
            if len(windows) >= limit:
                break
        if len(windows) >= limit:
            break

    audit_details = {
        "site_id": site_id,
        "pattern": pattern,
        "exported_windows": len(windows),
    }
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "patterns.risk_training_exported",
        "risk_training_windows",
        None if site_id is None else str(site_id),
        audit_details,
    )
    await global_merkle_engine.append_block(
        session,
        tenant_id=user.tenant_id,
        action="patterns.risk_training_exported",
        payload=audit_details,
        actor_id=user.id,
        commit=False,
    )
    await session.commit()

    return {
        "v": 1,
        "model_id": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION,
        "window_t": ENET_WINDOW_T,
        "feature_order": list(ENET_FEATURES),
        "pattern_order": list(ENET_PATTERNS),
        "count": len(windows),
        "windows": windows,
    }
