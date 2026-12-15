"""Site calibration of Early Warning scores (plan §5 R4–R6, §6 F8).

* **Labels.** Positive = ``true_escalated`` / ``true_resolved``; negative =
  ``false_benign``; ``unsure`` is excluded. Several reviews of one event are
  resolved by role: the owner beats an admin; a tie between reviewers of the
  same rank that disagree becomes ``unsure`` (excluded). Feedback weights:
  owner 1.0, admin 1.0.
* **Minimum data** counts **distinct events**: N >= 30 labeled events with
  >= 10 positives -> Platt (bias + global scale on the prior logit). With >=
  100 positives and >= 300 negatives -> full refit: numpy IRLS logistic
  regression on the standardized features with an L2 pull toward the prior
  weights, ``lambda * ||w - w0||^2``. Sampled windows (opt-in) count as
  presumed negatives for fitting, never toward N.
* Alert-only feedback calibrates precision, not recall (documented).
* **Approval.** Owner only; proposer != approver unless the tenant has exactly
  one owner (then ``self_approved=true``, audited). Activation retires the
  previous active calibration for the site + pattern and purges that
  pattern's samples at the site.
* **Invalidation.** A calibration is only "current" when its model and scorer
  version match the running ones; otherwise it is marked ``stale``.
* **Fairness.** Per-camera Poisson rate test against the site rate, minimum
  24 camera-hours exposure, welfare excluded; "noisy camera" suggestion when
  precision < 30 % over 7 days with N >= 10.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import numpy as np
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.camera import Camera
from sentinel.models.pattern import (
    PatternCalibration,
    PatternEvent,
    PatternFeatureSample,
    PatternFeedback,
)
from sentinel.models.user import User
from sentinel.patterns import catalog
from sentinel.risk.debiased_calibrator import (
    PropensityObservation,
    benjamini_hochberg_fdr,
    clamp_propensity,
    empirical_bernstein_precision_bounds,
    fit_debiased_irls,
)

POSITIVE_LABELS = frozenset({"true_escalated", "true_resolved"})
NEGATIVE_LABELS = frozenset({"false_benign"})
ROLE_RANK = {"owner": 2, "admin": 1}
ROLE_WEIGHT = {"owner": 1.0, "admin": 1.0}

MIN_EVENTS = 30
MIN_POSITIVES = 10
FULL_MIN_POSITIVES = 100
FULL_MIN_NEGATIVES = 300
RIDGE_LAMBDA = 1.0

FAIRNESS_MIN_HOURS = 24.0
FAIRNESS_WINDOW = timedelta(days=7)
NOISY_PRECISION = 0.30
NOISY_MIN_N = 10


class CalibrationError(ValueError):
    """Not enough data, or an invalid calibration transition."""


@dataclass(frozen=True)
class LabeledEvent:
    event_id: int
    features: dict[str, float]
    label: int  # 1 positive, 0 negative
    weight: float
    propensity: float = 1.0
    camera_id: int | None = None


def resolve_label(reviews: list[tuple[str, str]]) -> tuple[str, str] | None:
    """(label, role) for one event from (label, reviewer_role) pairs; owner beats admin."""
    ranked = [(ROLE_RANK.get(role, 0), label, role) for label, role in reviews if role in ROLE_RANK]
    if not ranked:
        return None
    top = max(r for r, _, _ in ranked)
    labels = {label for r, label, _ in ranked if r == top}
    role = next(role for r, _, role in ranked if r == top)
    if len(labels) != 1:
        # Disagreement among equal-rank reviewers: positive vs negative -> unsure;
        # two positive flavours still agree on the class.
        if labels <= POSITIVE_LABELS:
            return "true_escalated", role
        return "unsure", role
    return labels.pop(), role


def logit_prior(pattern: str, features: dict[str, float], weights: dict[str, float] | None = None,
                bias: float | None = None) -> float:
    spec = catalog.PATTERNS[pattern]
    z = spec.bias if bias is None else bias
    for name, prior in spec.priors.items():
        w = prior.weight if weights is None else float(weights.get(name, prior.weight))
        x = float(features.get(name, prior.mean))
        z += w * (x - prior.mean) / (prior.std or 1.0)
    return z


def _standardized(pattern: str, features: dict[str, float]) -> np.ndarray:
    spec = catalog.PATTERNS[pattern]
    return np.array(
        [(float(features.get(n, p.mean)) - p.mean) / (p.std or 1.0) for n, p in spec.priors.items()],
        dtype=np.float64,
    )


def _irls(x: np.ndarray, y: np.ndarray, sw: np.ndarray, w0: np.ndarray, lam: np.ndarray,
          iterations: int = 50) -> np.ndarray:
    """Weighted logistic regression, penalty sum(lam * (w - w0)^2), Newton/IRLS."""
    w = w0.astype(np.float64).copy()
    for _ in range(iterations):
        eta = np.clip(x @ w, -30, 30)
        p = 1.0 / (1.0 + np.exp(-eta))
        grad = x.T @ (sw * (p - y)) + 2.0 * lam * (w - w0)
        hess = (x * (sw * p * (1 - p))[:, None]).T @ x + np.diag(2.0 * lam + 1e-9)
        step = np.linalg.solve(hess, grad)
        w -= step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return w


def fit_platt(pattern: str, data: list[LabeledEvent], negatives: list[dict[str, float]] = ()) -> tuple[float, float]:
    """(bias, scale) so that p = sigmoid(scale * z_prior + bias)."""
    z = [logit_prior(pattern, e.features) for e in data] + [logit_prior(pattern, f) for f in negatives]
    y = [e.label for e in data] + [0] * len(negatives)
    sw = [e.weight for e in data] + [1.0] * len(negatives)
    x = np.column_stack([np.asarray(z, dtype=np.float64), np.ones(len(z))])
    # Mild pull toward the identity mapping (scale 1, bias 0) keeps small sites stable.
    w = _irls(x, np.asarray(y, float), np.asarray(sw, float), np.array([1.0, 0.0]), np.array([0.01, 0.01]))
    return float(w[1]), float(w[0])


def fit_full(pattern: str, data: list[LabeledEvent], negatives: list[dict[str, float]] = (),
             lam: float = RIDGE_LAMBDA) -> tuple[dict[str, float], float]:
    """(weights on standardized features, bias) with lambda * ||w - w0||^2."""
    spec = catalog.PATTERNS[pattern]
    names = list(spec.priors)
    rows = [_standardized(pattern, e.features) for e in data] + [_standardized(pattern, f) for f in negatives]
    x = np.column_stack([np.vstack(rows), np.ones(len(rows))])
    y = np.asarray([e.label for e in data] + [0] * len(negatives), dtype=np.float64)
    sw = np.asarray([e.weight for e in data] + [1.0] * len(negatives), dtype=np.float64)
    w0 = np.array([spec.priors[n].weight for n in names] + [spec.bias], dtype=np.float64)
    penalty = np.array([lam] * len(names) + [1e-6])
    w = _irls(x, y, sw, w0, penalty)
    return {n: float(v) for n, v in zip(names, w[:-1], strict=True)}, float(w[-1])


async def labeled_events(session: AsyncSession, tenant_id: int, site_id: int, pattern: str) -> list[LabeledEvent]:
    """Distinct labeled events for a site + pattern (unsure excluded)."""
    rows = (
        await session.execute(
            select(
                PatternEvent.id,
                PatternEvent.camera_id,
                PatternEvent.features_json,
                PatternFeedback.label,
                PatternFeedback.reviewer_role,
            )
            .join(PatternFeedback, PatternFeedback.event_id == PatternEvent.id)
            .join(Camera, Camera.id == PatternEvent.camera_id)
            .where(
                PatternEvent.tenant_id == tenant_id,
                PatternFeedback.tenant_id == tenant_id,
                Camera.site_id == site_id,
                Camera.tenant_id == tenant_id,
                PatternEvent.pattern == pattern,
            )
        )
    ).all()
    grouped: dict[int, tuple[int, dict, list[tuple[str, str]]]] = {}
    for event_id, camera_id, features, label, role in rows:
        grouped.setdefault(event_id, (int(camera_id), features or {}, []))[2].append((label, role))
    out = []
    for event_id, (camera_id, features, reviews) in sorted(grouped.items()):
        resolved = resolve_label(reviews)
        if resolved is None:
            continue
        label, role = resolved
        if label in POSITIVE_LABELS:
            y = 1
        elif label in NEGATIVE_LABELS:
            y = 0
        else:
            continue
        clean = {k: float(v) for k, v in features.items() if k in catalog.FEATURE_ALLOWLIST}
        out.append(
            LabeledEvent(
                event_id,
                clean,
                y,
                ROLE_WEIGHT.get(role, 1.0),
                propensity=1.0,
                camera_id=camera_id,
            )
        )
    return out


async def sampled_negatives_with_propensity(
    session: AsyncSession, tenant_id: int, site_id: int, pattern: str
) -> list[tuple[dict[str, float], float, int]]:
    rows = (
        await session.execute(
            select(
                PatternFeatureSample.features_json,
                PatternFeatureSample.sampling_propensity,
                PatternFeatureSample.camera_id,
            )
            .join(Camera, Camera.id == PatternFeatureSample.camera_id)
            .where(
                PatternFeatureSample.tenant_id == tenant_id,
                PatternFeatureSample.pattern == pattern,
                Camera.site_id == site_id,
                Camera.tenant_id == tenant_id,
            )
        )
    ).all()
    return [
        (
            {k: float(v) for k, v in (feat_raw or {}).items() if k in catalog.FEATURE_ALLOWLIST},
            clamp_propensity(pi_raw if pi_raw is not None else 1.0),
            int(cam_id),
        )
        for feat_raw, pi_raw, cam_id in rows
    ]


async def sampled_negatives(session: AsyncSession, tenant_id: int, site_id: int, pattern: str) -> list[dict]:
    items = await sampled_negatives_with_propensity(session, tenant_id, site_id, pattern)
    return [feat_dict for feat_dict, _pi, _cid in items]


async def propose_calibration(
    session: AsyncSession, *, tenant_id: int, site_id: int, pattern: str, user: User, use_samples: bool = False
) -> PatternCalibration:
    if pattern not in catalog.PATTERNS:
        raise CalibrationError("unknown pattern")
    data = await labeled_events(session, tenant_id, site_id, pattern)
    n_pos = sum(e.label for e in data)
    n_neg = len(data) - n_pos
    if len(data) < MIN_EVENTS or n_pos < MIN_POSITIVES:
        raise CalibrationError(
            f"needs at least {MIN_EVENTS} labeled events with {MIN_POSITIVES} confirmed "
            f"(have {len(data)} events, {n_pos} confirmed)"
        )
    neg_samples = (
        await sampled_negatives_with_propensity(session, tenant_id, site_id, pattern)
        if use_samples
        else []
    )
    total_neg = n_neg + len(neg_samples)
    kind = "full" if (n_pos >= FULL_MIN_POSITIVES and total_neg >= FULL_MIN_NEGATIVES) else "platt"
    observations = [
        PropensityObservation(
            features=e.features,
            label=e.label,
            role_weight=e.weight,
            propensity=e.propensity,
            camera_id=e.camera_id,
        )
        for e in data
    ] + [
        PropensityObservation(
            features=feat_dict,
            label=0,
            role_weight=1.0,
            propensity=pi_val,
            camera_id=cam_id,
        )
        for feat_dict, pi_val, cam_id in neg_samples
    ]
    debiased = fit_debiased_irls(pattern, observations, kind=kind, ridge_lambda=RIDGE_LAMBDA)
    row = PatternCalibration(
        tenant_id=tenant_id,
        site_id=site_id,
        pattern=pattern,
        kind=debiased.kind,
        weights_json=debiased.weights,
        hessian_diag_json=debiased.hessian_diag_json,
        conformal_q_json=debiased.conformal_q_json,
        eprocess_cfg_json=debiased.eprocess_cfg_json,
        bias=debiased.bias,
        scale=debiased.scale,
        n_events=len(data),
        n_pos=n_pos,
        n_neg=total_neg,
        model=catalog.MODEL_ID,
        scorer_version=catalog.SCORER_VERSION,
        status="proposed",
        proposed_by=user.id,
    )
    session.add(row)
    await session.flush()
    return row


async def owner_count(session: AsyncSession, tenant_id: int) -> int:
    return len(
        (
            await session.execute(
                select(User.id).where(User.tenant_id == tenant_id, User.role == "owner", User.is_active.is_(True))
            )
        ).all()
    )


async def approve_calibration(session: AsyncSession, row: PatternCalibration, user: User) -> int:
    """Activate; returns the number of purged samples."""
    if row.status != "proposed":
        raise CalibrationError("only a proposed calibration can be approved")
    if row.model != catalog.MODEL_ID or row.scorer_version != catalog.SCORER_VERSION:
        row.status = "stale"
        raise CalibrationError("the model or scorer changed since this was proposed; propose again")
    self_approved = False
    if row.proposed_by == user.id:
        if await owner_count(session, row.tenant_id) != 1:
            raise CalibrationError("a different owner must approve this calibration")
        self_approved = True
    await session.execute(
        update(PatternCalibration)
        .where(
            PatternCalibration.tenant_id == row.tenant_id,
            PatternCalibration.site_id == row.site_id,
            PatternCalibration.pattern == row.pattern,
            PatternCalibration.status == "active",
        )
        .values(status="rolled_back")
    )
    row.status = "active"
    row.approved_by = user.id
    row.self_approved = self_approved
    row.activated_at = datetime.now(timezone.utc)
    from sentinel.patterns.sampling import purge_samples_for_refit  # noqa: PLC0415

    return await purge_samples_for_refit(session, tenant_id=row.tenant_id, site_id=row.site_id, pattern=row.pattern)


def reject_calibration(row: PatternCalibration, user: User) -> None:
    if row.status != "proposed":
        raise CalibrationError("only a proposed calibration can be rejected")
    row.status = "rejected"
    row.approved_by = user.id


def rollback_calibration(row: PatternCalibration, user: User) -> None:
    """Return the pattern to the documented priors (uncalibrated)."""
    if row.status != "active":
        raise CalibrationError("only the active calibration can be rolled back")
    row.status = "rolled_back"


async def invalidate_stale_calibrations(
    session: AsyncSession,
    tenant_id: int | None = None,
) -> int:
    stmt = update(PatternCalibration).where(
        PatternCalibration.status.in_(("active", "proposed")),
        (PatternCalibration.model != catalog.MODEL_ID)
        | (PatternCalibration.scorer_version != catalog.SCORER_VERSION),
    )
    if tenant_id is not None:
        stmt = stmt.where(PatternCalibration.tenant_id == int(tenant_id))
    result = await session.execute(stmt.values(status="stale"))
    return int(result.rowcount or 0)


# ── fairness and noisy-camera statistics ─────────────────────────────────


def poisson_upper_tail(k: int, mu: float) -> float:
    """P(X >= k) for X ~ Poisson(mu)."""
    if k <= 0:
        return 1.0
    if mu <= 0:
        return 0.0
    term = math.exp(-mu)
    cdf = term
    for i in range(1, k):
        term *= mu / i
        cdf += term
    return max(0.0, 1.0 - cdf)


def poisson_lower_tail(k: int, mu: float) -> float:
    """P(X <= k)."""
    if mu <= 0:
        return 1.0
    term = math.exp(-mu)
    cdf = term
    for i in range(1, k + 1):
        term *= mu / i
        cdf += term
    return min(1.0, cdf)


def fairness_flags(cameras: dict[int, tuple[int, float]], alpha: float = 0.05) -> dict[int, dict]:
    """cameras: id -> (alert events, exposure hours). Two-sided Poisson test + BH step-up FDR."""
    eligible = {c: v for c, v in cameras.items() if v[1] >= FAIRNESS_MIN_HOURS}
    total_events = sum(v[0] for v in eligible.values())
    total_hours = sum(v[1] for v in eligible.values())
    out: dict[int, dict] = {}
    raw_p: dict[int, float] = {}
    stats_cache: dict[int, tuple[float, float | None]] = {}
    for camera_id, (events, hours) in cameras.items():
        if camera_id not in eligible or total_hours <= 0 or len(eligible) < 2:
            out[camera_id] = {
                "eligible": False,
                "flag": False,
                "z": None,
                "p": None,
                "q_value": None,
                "bh_threshold": None,
                "events": events,
                "exposure_hours": round(hours, 1),
            }
            continue
        mu = total_events / total_hours * hours
        if events >= mu:
            p = min(1.0, 2 * poisson_upper_tail(events, mu))
        else:
            p = min(1.0, 2 * poisson_lower_tail(events, mu))
        z = (events - mu) / math.sqrt(mu) if mu > 0 else None
        raw_p[camera_id] = p
        stats_cache[camera_id] = (mu, z)

    bh = benjamini_hochberg_fdr(raw_p, q_fdr=alpha) if raw_p else {}
    for camera_id, p in raw_p.items():
        events, hours = cameras[camera_id]
        mu, z = stats_cache[camera_id]
        bh_entry = bh[camera_id]
        out[camera_id] = {
            "eligible": True,
            "flag": bool(bh_entry["flag"]),
            "z": round(z, 2) if z is not None else None,
            "p": round(p, 4),
            "q_value": round(float(bh_entry["q_value"]), 4),
            "bh_threshold": round(float(bh_entry["bh_threshold"]), 4),
            "events": events,
            "exposure_hours": round(hours, 1),
            "expected": round(mu, 2),
        }
    return out


async def camera_statistics(session: AsyncSession, tenant_id: int, *, now: datetime | None = None) -> dict[int, dict]:
    """Per-camera precision, false alerts per camera-day, N, fairness and noisy flags (7 days)."""
    now = now or datetime.now(timezone.utc)
    since = (now - FAIRNESS_WINDOW).replace(tzinfo=None)
    cameras = (
        await session.execute(select(Camera).where(Camera.tenant_id == tenant_id, Camera.deleted_at.is_(None)))
    ).scalars().all()
    events = (
        await session.execute(
            select(
                PatternEvent.id,
                PatternEvent.camera_id,
                PatternEvent.stage,
                PatternEvent.alert_id,
                PatternEvent.created_at,
            ).where(
                PatternEvent.tenant_id == tenant_id,
                PatternEvent.created_at >= since,
                PatternEvent.shadow.is_(False),
            )
        )
    ).all()
    reviews: dict[int, list[tuple[str, str]]] = {}
    if events:
        for event_id, label, role in (
            await session.execute(
                select(
                    PatternFeedback.event_id,
                    PatternFeedback.label,
                    PatternFeedback.reviewer_role,
                )
                .join(PatternEvent, PatternEvent.id == PatternFeedback.event_id)
                .where(
                    PatternFeedback.tenant_id == tenant_id,
                    PatternEvent.tenant_id == tenant_id,
                    PatternEvent.created_at >= since,
                    PatternEvent.shadow.is_(False),
                )
            )
        ).all():
            reviews.setdefault(event_id, []).append((label, role))
    window_hours = FAIRNESS_WINDOW.total_seconds() / 3600
    cam_ids = [c.id for c in cameras]
    earliest_by_cam: dict[int, list[datetime]] = {}
    if cam_ids:
        from sentinel.models.camera_profile import CameraProfile  # noqa: PLC0415

        for cid_row, min_ts in (
            await session.execute(
                select(CameraProfile.camera_id, func.min(CameraProfile.created_at))
                .where(CameraProfile.camera_id.in_(cam_ids))
                .group_by(CameraProfile.camera_id)
            )
        ).all():
            if min_ts is not None:
                earliest_by_cam.setdefault(int(cid_row), []).append(min_ts)
        for cid_row, min_ts in (
            await session.execute(
                select(PatternEvent.camera_id, func.min(PatternEvent.created_at))
                .where(
                    PatternEvent.tenant_id == tenant_id,
                    PatternEvent.camera_id.in_(cam_ids),
                    PatternEvent.shadow.is_(False),
                )
                .group_by(PatternEvent.camera_id)
            )
        ).all():
            if min_ts is not None:
                earliest_by_cam.setdefault(int(cid_row), []).append(min_ts)
        for cid_row, min_ts in (
            await session.execute(
                select(
                    PatternFeatureSample.camera_id,
                    func.min(PatternFeatureSample.created_at),
                )
                .where(
                    PatternFeatureSample.tenant_id == tenant_id,
                    PatternFeatureSample.camera_id.in_(cam_ids),
                )
                .group_by(PatternFeatureSample.camera_id)
            )
        ).all():
            if min_ts is not None:
                earliest_by_cam.setdefault(int(cid_row), []).append(min_ts)

    per_camera: dict[int, dict] = {}
    exposure: dict[int, tuple[int, float]] = {}
    for camera in cameras:
        cam_events = [e for e in events if e[1] == camera.id]
        alerts = [e for e in cam_events if e[3] is not None and e[2] != catalog.STAGE_WELFARE]
        tp = fp = 0
        for e in cam_events:
            if e[2] == catalog.STAGE_WELFARE:
                continue
            resolved = resolve_label(reviews.get(e[0], []))
            if resolved is None:
                continue
            if resolved[0] in POSITIVE_LABELS:
                tp += 1
            elif resolved[0] in NEGATIVE_LABELS:
                fp += 1
        labeled = tp + fp
        precision = tp / labeled if labeled else None
        eb_low, eb_high = empirical_bernstein_precision_bounds(tp, fp) if labeled else (None, None)
        # Exposure: 7-day window clipped to Camera.created_at / CameraProfile.created_at / earliest event.
        start = since
        first_seen = min((e[4] for e in cam_events), default=None)
        cam_created = getattr(camera, "created_at", None)
        anchors = [
            a
            for a in (cam_created, first_seen, *earliest_by_cam.get(camera.id, ()))
            if a is not None
        ]
        if anchors:
            anchor = min(
                a.astimezone(timezone.utc).replace(tzinfo=None) if a.tzinfo else a
                for a in anchors
            )
            start = max(start, anchor)
        hours = max(0.0, min(window_hours, ((now.replace(tzinfo=None) - start).total_seconds()) / 3600))
        exposure[camera.id] = (len(alerts), hours)
        days = max(hours / 24.0, 1e-9)
        per_camera[camera.id] = {
            "camera_id": camera.id,
            "camera_name": camera.name,
            "n_labeled": labeled,
            "precision": round(precision, 3) if precision is not None else None,
            "precision_ci_low": round(eb_low, 3) if eb_low is not None else None,
            "precision_ci_high": round(eb_high, 3) if eb_high is not None else None,
            "false_alerts_per_camera_day": round(fp / days, 3) if hours >= 24 else None,
            "alert_events_7d": len(alerts),
            "noisy_camera_suggestion": bool(precision is not None and labeled >= NOISY_MIN_N
                                            and precision < NOISY_PRECISION),
        }
    flags = fairness_flags(exposure)
    for camera_id, data in per_camera.items():
        data["fairness"] = flags.get(camera_id)
    return per_camera
