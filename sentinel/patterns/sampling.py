"""Opt-in feature sampling for calibration (plan §2.4, R3, R6).

Samples are derived scalars only (allowlisted features, no ids, no boxes),
stored only when the camera's site has opted in (EU/EEA/UK additionally needs
an uploaded DPIA — enforced by the API when sampling is turned on), kept at
most 30 days, and purged when a refit is activated for that site + pattern.
Sampled windows are presumed negatives and never count toward the minimum N.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.camera import Camera
from sentinel.models.pattern import PatternFeatureSample, PatternSiteSettings
from sentinel.patterns import catalog
from sentinel.risk.debiased_calibrator import clamp_propensity

SAMPLE_MAX_AGE = timedelta(days=30)


def clean_features(features: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in (features or {}).items():
        if key not in catalog.FEATURE_ALLOWLIST:
            raise ValueError(f"feature {key!r} is not allowlisted")
        number = float(value)
        if not math.isfinite(number):
            raise ValueError(f"feature {key!r} is not finite")
        out[key] = number
    return out


async def sampling_enabled(session: AsyncSession, camera: Camera) -> bool:
    if camera.site_id is None:
        return False
    settings = await session.get(PatternSiteSettings, camera.site_id)
    return bool(settings and settings.tenant_id == camera.tenant_id and settings.sampling_opt_in)


async def record_sample(
    session: AsyncSession,
    camera: Camera,
    pattern: str,
    features: dict,
    *,
    sampling_propensity: float = 1.0,
) -> bool:
    """Store one propensity-tagged sample if the site opted in; returns whether it was stored."""
    if pattern not in catalog.PATTERNS or camera.deleted_at is not None:
        return False
    propensity = clamp_propensity(sampling_propensity)
    if not await sampling_enabled(session, camera):
        return False
    session.add(
        PatternFeatureSample(
            tenant_id=camera.tenant_id,
            camera_id=camera.id,
            pattern=pattern,
            features_json=clean_features(features),
            sampling_propensity=propensity,
        )
    )
    await session.flush()
    return True


async def purge_samples_for_refit(session: AsyncSession, *, tenant_id: int, site_id: int, pattern: str) -> int:
    camera_ids = select(Camera.id).where(Camera.tenant_id == tenant_id, Camera.site_id == site_id)
    result = await session.execute(
        delete(PatternFeatureSample).where(
            PatternFeatureSample.tenant_id == tenant_id,
            PatternFeatureSample.pattern == pattern,
            PatternFeatureSample.camera_id.in_(camera_ids),
        )
    )
    return int(result.rowcount or 0)


async def purge_site_samples(session: AsyncSession, *, tenant_id: int, site_id: int) -> int:
    """All samples of a site (sampling turned off)."""
    camera_ids = select(Camera.id).where(Camera.tenant_id == tenant_id, Camera.site_id == site_id)
    result = await session.execute(
        delete(PatternFeatureSample).where(
            PatternFeatureSample.tenant_id == tenant_id, PatternFeatureSample.camera_id.in_(camera_ids)
        )
    )
    return int(result.rowcount or 0)


async def purge_expired_samples(session: AsyncSession, tenant_id: int, *, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    cutoff = (now - SAMPLE_MAX_AGE).replace(tzinfo=None)
    result = await session.execute(
        delete(PatternFeatureSample).where(
            PatternFeatureSample.tenant_id == tenant_id, PatternFeatureSample.created_at < cutoff
        )
    )
    return int(result.rowcount or 0)
