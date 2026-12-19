"""Explicit, reversible face gallery model migration state machine.

Lifecycle::

    idle -> shadow_enrolling -> ready_for_cutover -> cutover_complete | rolled_back

Safety invariants:
1. Both source and target models MUST be registered in
   :data:`sentinel.faces.model_manifest.EMBEDDING_MODELS`.
2. Cutover fails closed if any required active identity lacks a ready sample in
   ``target_model`` (default ``min_coverage=1.0``).
3. Cutover NEVER deletes ``source_model`` samples; they are retained intact so
   :meth:`GalleryModelMigration.rollback_migration` is 100% lossless.
4. Deleting ``source_model`` samples requires an explicit, separate
   :meth:`GalleryModelMigration.purge_source_samples` call with
   ``confirm_purge=True`` after cutover is complete.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import numpy as np
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.faces.gallery import (
    EMBEDDING_MODEL,
    active_identity_filter,
    bump_gallery_version,
    encrypt_embedding,
)
from sentinel.faces.model_manifest import (
    FaceModelError,
    get_embedding_model_spec,
)
from sentinel.models.face import (
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
)

MIGRATION_STATES = frozenset(
    {"idle", "shadow_enrolling", "ready_for_cutover", "cutover_complete", "rolled_back"}
)


class GalleryMigrationError(RuntimeError):
    """Raised when a gallery model migration step violates safety preconditions."""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _sample_model_filter(model_id: str):
    if model_id == EMBEDDING_MODEL:
        return or_(KnownFaceSample.embedding_model == model_id, KnownFaceSample.embedding_model.is_(None))
    return KnownFaceSample.embedding_model == model_id


def _suppression_model_filter(model_id: str):
    return FaceSuppressionTemplate.embedding_model == model_id


@dataclass(frozen=True)
class GalleryMigrationStatus:
    """Snapshot of a tenant's face embedding model & migration readiness state."""

    state: str  # idle | shadow_enrolling | ready_for_cutover | cutover_complete | rolled_back
    tenant_id: int
    active_model: str
    active_dim: int
    source_model: str | None = None
    target_model: str | None = None
    source_dim: int | None = None
    target_dim: int | None = None
    total_identities: int = 0
    covered_in_target: int = 0
    missing_identity_ids: list[int] = field(default_factory=list)
    coverage_ratio: float = 1.0
    min_coverage: float = 1.0
    can_cutover: bool = False
    source_samples_retained: bool = True
    samples_by_model: dict[str, int] = field(default_factory=dict)
    suppression_by_model: dict[str, int] = field(default_factory=dict)
    started_at: str | None = None
    cutover_at: str | None = None
    rolled_back_at: str | None = None
    purged_at: str | None = None
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "tenant_id": self.tenant_id,
            "active_model": self.active_model,
            "active_dim": self.active_dim,
            "source_model": self.source_model,
            "target_model": self.target_model,
            "source_dim": self.source_dim,
            "target_dim": self.target_dim,
            "total_identities": self.total_identities,
            "covered_in_target": self.covered_in_target,
            "missing_identity_ids": list(self.missing_identity_ids),
            "coverage_ratio": round(float(self.coverage_ratio), 6),
            "min_coverage": float(self.min_coverage),
            "can_cutover": bool(self.can_cutover),
            "source_samples_retained": bool(self.source_samples_retained),
            "samples_by_model": dict(self.samples_by_model),
            "suppression_by_model": dict(self.suppression_by_model),
            "started_at": self.started_at,
            "cutover_at": self.cutover_at,
            "rolled_back_at": self.rolled_back_at,
            "purged_at": self.purged_at,
            "reasons": list(self.reasons),
        }

    def to_public_summary(self) -> dict[str, Any]:
        """Privacy-safe summary without identity IDs (suitable for /api/faces/status)."""
        return {
            "state": self.state,
            "active_model": self.active_model,
            "active_dim": self.active_dim,
            "source_model": self.source_model,
            "target_model": self.target_model,
            "coverage_ratio": round(float(self.coverage_ratio), 6),
            "can_cutover": bool(self.can_cutover),
            "source_samples_retained": bool(self.source_samples_retained),
        }


async def _get_or_create_settings(session: AsyncSession, tenant_id: int) -> FaceSettings:
    settings = await session.get(FaceSettings, tenant_id)
    if settings is None:
        settings = FaceSettings(
            tenant_id=tenant_id,
            active_embedding_model=EMBEDDING_MODEL,
        )
        session.add(settings)
        await session.flush()
    return settings


async def _model_sample_counts(
    session: AsyncSession,
    tenant_id: int,
    *,
    now: datetime,
) -> tuple[dict[str, int], dict[str, int]]:
    sample_rows = (
        await session.execute(
            select(KnownFaceSample.embedding_model, func.count(KnownFaceSample.id))
            .join(KnownFace, KnownFace.id == KnownFaceSample.known_face_id)
            .where(
                KnownFace.tenant_id == tenant_id,
                KnownFaceSample.tenant_id == tenant_id,
                KnownFaceSample.status == "ready",
                KnownFaceSample.encrypted_embedding.is_not(None),
                *active_identity_filter(now),
            )
            .group_by(KnownFaceSample.embedding_model)
        )
    ).all()
    samples_by_model: dict[str, int] = {}
    for model_name, count in sample_rows:
        key = model_name or EMBEDDING_MODEL
        samples_by_model[key] = samples_by_model.get(key, 0) + int(count)

    supp_rows = (
        await session.execute(
            select(FaceSuppressionTemplate.embedding_model, func.count(FaceSuppressionTemplate.id))
            .where(
                FaceSuppressionTemplate.tenant_id == tenant_id,
                FaceSuppressionTemplate.retain_until > _naive_utc(now),
            )
            .group_by(FaceSuppressionTemplate.embedding_model)
        )
    ).all()
    suppression_by_model: dict[str, int] = {}
    for model_name, count in supp_rows:
        key = model_name or EMBEDDING_MODEL
        suppression_by_model[key] = suppression_by_model.get(key, 0) + int(count)
    return samples_by_model, suppression_by_model


async def _identity_ids_for_model(
    session: AsyncSession,
    tenant_id: int,
    model_id: str,
    *,
    now: datetime,
) -> set[int]:
    rows = (
        await session.execute(
            select(KnownFace.id)
            .distinct()
            .join(KnownFaceSample, KnownFaceSample.known_face_id == KnownFace.id)
            .where(
                KnownFace.tenant_id == tenant_id,
                KnownFaceSample.tenant_id == tenant_id,
                KnownFaceSample.status == "ready",
                KnownFaceSample.encrypted_embedding.is_not(None),
                _sample_model_filter(model_id),
                *active_identity_filter(now),
            )
        )
    ).scalars().all()
    return {int(fid) for fid in rows}


def _validate_min_coverage(min_coverage: float) -> float:
    if isinstance(min_coverage, bool):
        raise GalleryMigrationError("min_coverage must be a float in (0.0, 1.0]")
    val = float(min_coverage)
    if not (0.0 < val <= 1.0):
        raise GalleryMigrationError(f"min_coverage must be in (0.0, 1.0], got {min_coverage!r}")
    return val


class GalleryModelMigration:
    """Orchestrates safe, dual-partition, reversible gallery model migrations."""

    @staticmethod
    async def plan_migration(
        session: AsyncSession,
        tenant_id: int,
        source_model: str,
        target_model: str,
        *,
        min_coverage: float = 1.0,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Compute exact per-identity sample coverage from *source_model* to *target_model*."""
        eff_min_cov = _validate_min_coverage(min_coverage)
        try:
            src_spec = get_embedding_model_spec(source_model)
            dst_spec = get_embedding_model_spec(target_model)
        except (FaceModelError, ValueError) as exc:
            raise GalleryMigrationError(str(exc)) from exc
        if src_spec.model_id == dst_spec.model_id:
            raise GalleryMigrationError(
                f"source_model and target_model must differ (both are {src_spec.model_id!r})"
            )

        eff_now = now or _utcnow()
        settings = await session.get(FaceSettings, tenant_id)
        active_model = (
            settings.active_embedding_model
            if settings is not None and settings.active_embedding_model
            else EMBEDDING_MODEL
        )
        active_spec = get_embedding_model_spec(active_model)
        stored = dict(settings.migration_state or {}) if settings is not None else {}

        source_ids = await _identity_ids_for_model(session, tenant_id, src_spec.model_id, now=eff_now)
        target_ids = await _identity_ids_for_model(session, tenant_id, dst_spec.model_id, now=eff_now)
        covered_ids = source_ids & target_ids
        missing_ids = sorted(source_ids - target_ids)
        total = len(source_ids)
        covered = len(covered_ids)
        ratio = (covered / total) if total > 0 else 1.0

        reasons: list[str] = []
        can_cutover = ratio >= eff_min_cov and (len(missing_ids) == 0 if eff_min_cov >= 1.0 else True)
        if not can_cutover:
            reasons.append(
                f"target model {dst_spec.model_id!r} covers {covered}/{total} active identities "
                f"({ratio:.1%}, required {eff_min_cov:.1%}); missing identity_ids={missing_ids}"
            )

        samples_by_model, suppression_by_model = await _model_sample_counts(
            session, tenant_id, now=eff_now
        )
        source_retained = samples_by_model.get(src_spec.model_id, 0) > 0 or total == 0

        if (
            stored.get("state") == "cutover_complete"
            and stored.get("source_model") == src_spec.model_id
            and stored.get("target_model") == dst_spec.model_id
            and active_model == dst_spec.model_id
        ):
            state = "cutover_complete"
        elif (
            stored.get("state") == "rolled_back"
            and stored.get("source_model") == src_spec.model_id
            and stored.get("target_model") == dst_spec.model_id
            and active_model == src_spec.model_id
        ):
            state = "rolled_back"
        else:
            state = "ready_for_cutover" if can_cutover else "shadow_enrolling"

        return GalleryMigrationStatus(
            state=state,
            tenant_id=tenant_id,
            active_model=active_spec.model_id,
            active_dim=active_spec.dim,
            source_model=src_spec.model_id,
            target_model=dst_spec.model_id,
            source_dim=src_spec.dim,
            target_dim=dst_spec.dim,
            total_identities=total,
            covered_in_target=covered,
            missing_identity_ids=missing_ids,
            coverage_ratio=ratio,
            min_coverage=eff_min_cov,
            can_cutover=can_cutover,
            source_samples_retained=source_retained,
            samples_by_model=samples_by_model,
            suppression_by_model=suppression_by_model,
            started_at=stored.get("started_at"),
            cutover_at=stored.get("cutover_at"),
            rolled_back_at=stored.get("rolled_back_at"),
            purged_at=stored.get("purged_at"),
            reasons=reasons,
        )

    @classmethod
    async def start_shadow_enrollment(
        cls,
        session: AsyncSession,
        tenant_id: int,
        source_model: str,
        target_model: str,
        *,
        min_coverage: float = 1.0,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Record a migration in ``shadow_enrolling`` (or ``ready_for_cutover``) without changing active model."""
        eff_now = now or _utcnow()
        plan = await cls.plan_migration(
            session,
            tenant_id,
            source_model,
            target_model,
            min_coverage=min_coverage,
            now=eff_now,
        )
        settings = await _get_or_create_settings(session, tenant_id)
        settings.migration_state = {
            "state": "ready_for_cutover" if plan.can_cutover else "shadow_enrolling",
            "source_model": plan.source_model,
            "target_model": plan.target_model,
            "min_coverage": plan.min_coverage,
            "started_at": _iso_utc(eff_now),
            "cutover_at": None,
            "rolled_back_at": None,
            "purged_at": None,
            "source_samples_retained": True,
        }
        await session.flush()
        return await cls.plan_migration(
            session,
            tenant_id,
            source_model,
            target_model,
            min_coverage=min_coverage,
            now=eff_now,
        )

    @staticmethod
    async def shadow_enroll_sample(
        session: AsyncSession,
        tenant_id: int,
        face_id: int,
        vec: np.ndarray,
        *,
        target_model: str,
        quality: dict[str, Any] | None = None,
        encryption_version: str | None = None,
        bump_version: bool = False,
        redis_client=None,
    ) -> KnownFaceSample:
        """Persist a shadow-partition sample in *target_model* while leaving source samples untouched."""
        try:
            spec = get_embedding_model_spec(target_model)
        except (FaceModelError, ValueError) as exc:
            raise GalleryMigrationError(str(exc)) from exc
        face = (
            await session.execute(
                select(KnownFace).where(
                    KnownFace.id == face_id,
                    KnownFace.tenant_id == tenant_id,
                )
            )
        ).scalar_one_or_none()
        if face is None:
            raise GalleryMigrationError(f"Identity {face_id} not found for tenant {tenant_id}")
        eff_enc_ver = encryption_version or spec.encryption_version
        sample = KnownFaceSample(
            known_face_id=face.id,
            tenant_id=tenant_id,
            status="pending",
            embedding_model=spec.model_id,
            embedding_dim=spec.dim,
            encryption_version=eff_enc_ver,
            quality=quality or {},
        )
        session.add(sample)
        await session.flush()
        sample.encrypted_embedding = encrypt_embedding(
            tenant_id,
            face.id,
            sample.id,
            vec,
            model=spec.model_id,
            encryption_version=eff_enc_ver,
        )
        sample.status = "ready"
        sample.processed_at = _naive_utc(_utcnow())
        await session.flush()
        if bump_version:
            await bump_gallery_version(session, tenant_id, redis_client=redis_client)
        return sample

    @classmethod
    async def verify_cutover_ready(
        cls,
        session: AsyncSession,
        tenant_id: int,
        source_model: str,
        target_model: str,
        *,
        min_coverage: float = 1.0,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Fail closed unless *target_model* is registered and meets *min_coverage*."""
        plan = await cls.plan_migration(
            session,
            tenant_id,
            source_model,
            target_model,
            min_coverage=min_coverage,
            now=now,
        )
        if not plan.can_cutover:
            detail = "; ".join(plan.reasons) or "cutover preconditions not met"
            raise GalleryMigrationError(f"Cutover refused: {detail}")
        return plan

    @classmethod
    async def execute_cutover(
        cls,
        session: AsyncSession,
        tenant_id: int,
        source_model: str,
        target_model: str,
        *,
        min_coverage: float = 1.0,
        redis_client=None,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Atomically activate *target_model* after verifying coverage, retaining *source_model* samples."""
        eff_now = now or _utcnow()
        plan = await cls.verify_cutover_ready(
            session,
            tenant_id,
            source_model,
            target_model,
            min_coverage=min_coverage,
            now=eff_now,
        )
        settings = await _get_or_create_settings(session, tenant_id)
        prev = dict(settings.migration_state or {})
        settings.active_embedding_model = plan.target_model or target_model
        settings.migration_state = {
            "state": "cutover_complete",
            "source_model": plan.source_model,
            "target_model": plan.target_model,
            "min_coverage": plan.min_coverage,
            "started_at": prev.get("started_at") or _iso_utc(eff_now),
            "cutover_at": _iso_utc(eff_now),
            "rolled_back_at": None,
            "purged_at": None,
            "source_samples_retained": True,
            "coverage_at_cutover": plan.coverage_ratio,
            "total_identities_at_cutover": plan.total_identities,
        }
        await bump_gallery_version(session, tenant_id, redis_client=redis_client)
        await session.flush()
        return await cls.plan_migration(
            session,
            tenant_id,
            source_model,
            target_model,
            min_coverage=min_coverage,
            now=eff_now,
        )

    @classmethod
    async def rollback_migration(
        cls,
        session: AsyncSession,
        tenant_id: int,
        *,
        source_model: str | None = None,
        redis_client=None,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Atomically revert active model to *source_model* with zero data loss."""
        eff_now = now or _utcnow()
        settings = await _get_or_create_settings(session, tenant_id)
        prev = dict(settings.migration_state or {})
        rollback_source = source_model or prev.get("source_model")
        if not rollback_source:
            raise GalleryMigrationError("No source_model recorded for rollback")
        try:
            src_spec = get_embedding_model_spec(rollback_source)
        except (FaceModelError, ValueError) as exc:
            raise GalleryMigrationError(str(exc)) from exc

        target_model = prev.get("target_model")
        if target_model is None and settings.active_embedding_model != src_spec.model_id:
            target_model = settings.active_embedding_model

        if prev.get("source_samples_retained") is False:
            raise GalleryMigrationError(
                f"Cannot roll back to {src_spec.model_id!r}: source samples were already purged"
            )

        # Verify source samples are still present whenever target partition has active identities.
        source_ids = await _identity_ids_for_model(session, tenant_id, src_spec.model_id, now=eff_now)
        if target_model and target_model != src_spec.model_id:
            target_ids = await _identity_ids_for_model(session, tenant_id, target_model, now=eff_now)
            if target_ids and not source_ids:
                raise GalleryMigrationError(
                    f"Cannot roll back to {src_spec.model_id!r}: no ready source samples remain"
                )

        settings.active_embedding_model = src_spec.model_id
        settings.migration_state = {
            **prev,
            "state": "rolled_back",
            "source_model": src_spec.model_id,
            "target_model": target_model,
            "rolled_back_at": _iso_utc(eff_now),
            "source_samples_retained": True,
        }
        await bump_gallery_version(session, tenant_id, redis_client=redis_client)
        await session.flush()
        if target_model and target_model != src_spec.model_id:
            return await cls.plan_migration(
                session,
                tenant_id,
                src_spec.model_id,
                target_model,
                min_coverage=float(prev.get("min_coverage", 1.0)),
                now=eff_now,
            )
        return await cls.get_status(session, tenant_id, now=eff_now)

    @classmethod
    async def purge_source_samples(
        cls,
        session: AsyncSession,
        tenant_id: int,
        source_model: str,
        *,
        confirm_purge: bool = False,
        include_suppression: bool = False,
        redis_client=None,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Explicitly purge retained *source_model* samples after a completed cutover.

        Never called automatically during cutover. Requires ``confirm_purge=True``
        and refuses if *source_model* is still active or cutover is not complete.
        """
        if not confirm_purge:
            raise GalleryMigrationError(
                "Refusing to purge source samples without explicit confirm_purge=True"
            )
        try:
            src_spec = get_embedding_model_spec(source_model)
        except (FaceModelError, ValueError) as exc:
            raise GalleryMigrationError(str(exc)) from exc

        eff_now = now or _utcnow()
        settings = await session.get(FaceSettings, tenant_id)
        active_model = (
            settings.active_embedding_model
            if settings is not None and settings.active_embedding_model
            else EMBEDDING_MODEL
        )
        if active_model == src_spec.model_id:
            raise GalleryMigrationError(
                f"Cannot purge {src_spec.model_id!r}: it is currently the active embedding model"
            )
        prev = dict(settings.migration_state or {}) if settings is not None else {}
        if prev.get("state") != "cutover_complete" or prev.get("source_model") != src_spec.model_id:
            raise GalleryMigrationError(
                f"Cannot purge {src_spec.model_id!r}: migration is not in cutover_complete for this source model"
            )

        sample_res = await session.execute(
            delete(KnownFaceSample).where(
                KnownFaceSample.tenant_id == tenant_id,
                _sample_model_filter(src_spec.model_id),
            )
        )
        samples_deleted = int(sample_res.rowcount or 0)
        supp_deleted = 0
        if include_suppression:
            supp_res = await session.execute(
                delete(FaceSuppressionTemplate).where(
                    FaceSuppressionTemplate.tenant_id == tenant_id,
                    _suppression_model_filter(src_spec.model_id),
                )
            )
            supp_deleted = int(supp_res.rowcount or 0)

        assert settings is not None
        settings.migration_state = {
            **prev,
            "source_samples_retained": False,
            "purged_at": _iso_utc(eff_now),
        }
        await bump_gallery_version(session, tenant_id, redis_client=redis_client)
        await session.flush()
        return {
            "samples_deleted": samples_deleted,
            "suppression_templates_deleted": supp_deleted,
        }

    @classmethod
    async def get_status(
        cls,
        session: AsyncSession,
        tenant_id: int,
        *,
        target_model: str | None = None,
        min_coverage: float = 1.0,
        now: datetime | None = None,
    ) -> GalleryMigrationStatus:
        """Return current migration & active-model status for *tenant_id*."""
        eff_now = now or _utcnow()
        settings = await session.get(FaceSettings, tenant_id)
        active_model = (
            settings.active_embedding_model
            if settings is not None and settings.active_embedding_model
            else EMBEDDING_MODEL
        )
        active_spec = get_embedding_model_spec(active_model)
        stored = dict(settings.migration_state or {}) if settings is not None else {}

        eff_target = target_model or stored.get("target_model")
        eff_source = stored.get("source_model") or active_model
        if eff_target and eff_source and eff_target != eff_source:
            return await cls.plan_migration(
                session,
                tenant_id,
                eff_source,
                eff_target,
                min_coverage=float(stored.get("min_coverage", min_coverage)),
                now=eff_now,
            )

        samples_by_model, suppression_by_model = await _model_sample_counts(
            session, tenant_id, now=eff_now
        )
        active_ids = await _identity_ids_for_model(session, tenant_id, active_spec.model_id, now=eff_now)
        return GalleryMigrationStatus(
            state=stored.get("state", "idle") if stored.get("state") in MIGRATION_STATES else "idle",
            tenant_id=tenant_id,
            active_model=active_spec.model_id,
            active_dim=active_spec.dim,
            source_model=stored.get("source_model"),
            target_model=stored.get("target_model"),
            source_dim=(
                get_embedding_model_spec(stored["source_model"]).dim
                if stored.get("source_model")
                else None
            ),
            target_dim=(
                get_embedding_model_spec(stored["target_model"]).dim
                if stored.get("target_model")
                else None
            ),
            total_identities=len(active_ids),
            covered_in_target=len(active_ids),
            missing_identity_ids=[],
            coverage_ratio=1.0,
            min_coverage=float(min_coverage),
            can_cutover=False,
            source_samples_retained=bool(stored.get("source_samples_retained", True)),
            samples_by_model=samples_by_model,
            suppression_by_model=suppression_by_model,
            started_at=stored.get("started_at"),
            cutover_at=stored.get("cutover_at"),
            rolled_back_at=stored.get("rolled_back_at"),
            purged_at=stored.get("purged_at"),
            reasons=[],
        )


# Module-level functional helpers for direct imports
plan_migration = GalleryModelMigration.plan_migration
verify_cutover_ready = GalleryModelMigration.verify_cutover_ready
execute_cutover = GalleryModelMigration.execute_cutover
rollback_migration = GalleryModelMigration.rollback_migration
purge_source_samples = GalleryModelMigration.purge_source_samples
get_migration_status = GalleryModelMigration.get_status

__all__ = [
    "MIGRATION_STATES",
    "GalleryMigrationError",
    "GalleryMigrationStatus",
    "GalleryModelMigration",
    "execute_cutover",
    "get_migration_status",
    "plan_migration",
    "purge_source_samples",
    "rollback_migration",
    "verify_cutover_ready",
]
