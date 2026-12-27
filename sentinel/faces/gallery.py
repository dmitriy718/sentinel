"""Encrypted embedding storage and tenant gallery loading (shared by faces service and worker).

Embeddings are AES-GCM under ``face-embedding-v1``.
- ``encryption_version="v1"`` (backward-compatible legacy AAD):
  - Sample AAD: ``(tenant_id, face_id, sample_id, model)``
  - Suppression AAD: ``(tenant_id, "suppression", template_id, model)``
- ``encryption_version="v2"`` (dimension- & version-bound AAD):
  - Sample AAD: ``(tenant_id, face_id, sample_id, model, dim, "v2")``
  - Suppression AAD: ``(tenant_id, "suppression", template_id, model, dim, "v2")``

All operations validate ``model`` against :data:`sentinel.faces.model_manifest.EMBEDDING_MODELS`
and reject unregistered models, unsupported encryption versions, and dimension mismatches.
Galleries are only ever decrypted in memory and strictly partitioned by ``embedding_model``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.faces import crypto
from sentinel.faces.matching import Gallery, Identity, l2n
from sentinel.faces.model_manifest import (
    DEFAULT_ENCRYPTION_VERSION,
    EMBEDDER_MODEL,
    SUPPORTED_ENCRYPTION_VERSIONS,
    FaceModelError,
    get_embedding_model_spec,
)
from sentinel.models.face import FaceSettings, FaceSuppressionTemplate, KnownFace, KnownFaceSample

logger = logging.getLogger("sentinel.faces.gallery")

EMBEDDING_MODEL = EMBEDDER_MODEL
EMBEDDING_DIM = get_embedding_model_spec(EMBEDDER_MODEL).dim
EMBEDDING_PURPOSE = "face-embedding-v1"


def gallery_version_key(tenant_id: int) -> str:
    return f"sentinel:faces:gallery_version:{int(tenant_id)}"


def _naive_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _utc_timestamp(value: datetime | None) -> float | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc).timestamp()
    return value.astimezone(timezone.utc).timestamp()


def _embedding_aad(
    tenant_id: int,
    face_id: int,
    sample_id: int,
    model: str,
    dim: int,
    encryption_version: str,
) -> tuple[object, ...]:
    if encryption_version == "v1":
        return (tenant_id, face_id, sample_id, model)
    if encryption_version == "v2":
        return (tenant_id, face_id, sample_id, model, dim, "v2")
    raise crypto.FaceCryptoError(f"unsupported encryption version: {encryption_version!r}")


def _suppression_aad(
    tenant_id: int,
    template_id: int,
    model: str,
    dim: int,
    encryption_version: str,
) -> tuple[object, ...]:
    if encryption_version == "v1":
        return (tenant_id, "suppression", template_id, model)
    if encryption_version == "v2":
        return (tenant_id, "suppression", template_id, model, dim, "v2")
    raise crypto.FaceCryptoError(f"unsupported encryption version: {encryption_version!r}")


def embedding_to_bytes(
    vec: np.ndarray,
    *,
    model: str = EMBEDDING_MODEL,
    expected_dim: int | None = None,
) -> bytes:
    spec = get_embedding_model_spec(model)
    dim = spec.dim if expected_dim is None else int(expected_dim)
    if dim != spec.dim:
        raise ValueError(
            f"embedding dimension mismatch for model {model!r}: expected {spec.dim}, got {dim}"
        )
    arr = l2n(vec).astype("<f4")
    if arr.shape != (dim,):
        raise ValueError(
            f"unexpected embedding shape for model {model!r}: expected ({dim},), got {arr.shape}"
        )
    return arr.tobytes()


def embedding_from_bytes(
    data: bytes,
    *,
    model: str = EMBEDDING_MODEL,
    expected_dim: int | None = None,
) -> np.ndarray:
    spec = get_embedding_model_spec(model)
    dim = spec.dim if expected_dim is None else int(expected_dim)
    if dim != spec.dim:
        raise ValueError(
            f"embedding dimension mismatch for model {model!r}: expected {spec.dim}, got {dim}"
        )
    expected_bytes = dim * 4
    if len(data) != expected_bytes:
        raise ValueError(
            f"unexpected embedding size for model {model!r}: "
            f"expected {expected_bytes} bytes ({dim}-d), got {len(data)}"
        )
    vec = np.frombuffer(data, dtype="<f4")
    if vec.shape != (dim,) or not np.all(np.isfinite(vec)):
        raise ValueError(f"unexpected embedding size or non-finite values for model {model!r}")
    return vec


def encrypt_embedding(
    tenant_id: int,
    face_id: int,
    sample_id: int,
    vec: np.ndarray,
    *,
    model: str = EMBEDDING_MODEL,
    encryption_version: str = DEFAULT_ENCRYPTION_VERSION,
) -> bytes:
    spec = get_embedding_model_spec(model)
    if encryption_version not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise ValueError(f"unsupported encryption version: {encryption_version!r}")
    data = embedding_to_bytes(vec, model=model, expected_dim=spec.dim)
    aad = _embedding_aad(tenant_id, face_id, sample_id, model, spec.dim, encryption_version)
    return crypto.encrypt(EMBEDDING_PURPOSE, data, aad)


def decrypt_embedding(
    tenant_id: int,
    face_id: int,
    sample_id: int,
    blob: bytes,
    model: str = EMBEDDING_MODEL,
    *,
    expected_dim: int | None = None,
    encryption_version: str = DEFAULT_ENCRYPTION_VERSION,
) -> np.ndarray:
    spec = get_embedding_model_spec(model)
    if encryption_version not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise crypto.FaceCryptoError(f"unsupported encryption version: {encryption_version!r}")
    dim = spec.dim if expected_dim is None else int(expected_dim)
    if dim != spec.dim:
        raise crypto.FaceCryptoError(
            f"embedding dimension mismatch for model {model!r}: expected {spec.dim}, got {dim}"
        )
    aad = _embedding_aad(tenant_id, face_id, sample_id, model, dim, encryption_version)
    data = crypto.decrypt(EMBEDDING_PURPOSE, blob, aad)
    if len(data) != dim * 4:
        raise crypto.FaceCryptoError("unexpected embedding size")
    vec = np.frombuffer(data, dtype="<f4")
    if vec.shape != (dim,) or not np.all(np.isfinite(vec)):
        raise crypto.FaceCryptoError("unexpected embedding size")
    return vec


def encrypt_suppression(
    tenant_id: int,
    template_id: int,
    vec: np.ndarray,
    *,
    model: str = EMBEDDING_MODEL,
    encryption_version: str = DEFAULT_ENCRYPTION_VERSION,
) -> bytes:
    spec = get_embedding_model_spec(model)
    if encryption_version not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise ValueError(f"unsupported encryption version: {encryption_version!r}")
    data = embedding_to_bytes(vec, model=model, expected_dim=spec.dim)
    aad = _suppression_aad(tenant_id, template_id, model, spec.dim, encryption_version)
    return crypto.encrypt(EMBEDDING_PURPOSE, data, aad)


def decrypt_suppression(
    tenant_id: int,
    template_id: int,
    blob: bytes,
    model: str = EMBEDDING_MODEL,
    *,
    expected_dim: int | None = None,
    encryption_version: str = DEFAULT_ENCRYPTION_VERSION,
) -> np.ndarray:
    spec = get_embedding_model_spec(model)
    if encryption_version not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise crypto.FaceCryptoError(f"unsupported encryption version: {encryption_version!r}")
    dim = spec.dim if expected_dim is None else int(expected_dim)
    if dim != spec.dim:
        raise crypto.FaceCryptoError(
            f"suppression embedding dimension mismatch for model {model!r}: "
            f"expected {spec.dim}, got {dim}"
        )
    aad = _suppression_aad(tenant_id, template_id, model, dim, encryption_version)
    data = crypto.decrypt(EMBEDDING_PURPOSE, blob, aad)
    if len(data) != dim * 4:
        raise crypto.FaceCryptoError("unexpected embedding size")
    vec = np.frombuffer(data, dtype="<f4")
    if vec.shape != (dim,) or not np.all(np.isfinite(vec)):
        raise crypto.FaceCryptoError("unexpected embedding size")
    return vec


def active_identity_filter(now: datetime):
    now = _naive_utc(now)
    return (
        KnownFace.is_active.is_(True),
        KnownFace.enrollment_status == "ready",
        KnownFace.legacy_unverified.is_(False),
        KnownFace.suspended_at.is_(None),
        KnownFace.withdrawn_at.is_(None),
        or_(KnownFace.expires_at.is_(None), KnownFace.expires_at > now),
    )


async def gallery_version(session: AsyncSession, tenant_id: int) -> int:
    settings = await session.get(FaceSettings, tenant_id)
    return int(settings.gallery_version) if settings else 0


async def load_gallery(
    session: AsyncSession,
    tenant_id: int,
    *,
    now: datetime | None = None,
    model: str | None = None,
) -> Gallery:
    now = now or datetime.now(timezone.utc)
    settings = await session.get(FaceSettings, tenant_id)
    configured_model = (
        settings.active_embedding_model
        if settings is not None and getattr(settings, "active_embedding_model", None)
        else EMBEDDING_MODEL
    )
    active_model = model or configured_model
    rows = (
        await session.execute(
            select(KnownFace, KnownFaceSample)
            .join(KnownFaceSample, KnownFaceSample.known_face_id == KnownFace.id)
            .where(
                KnownFace.tenant_id == tenant_id,
                KnownFaceSample.tenant_id == tenant_id,
                KnownFaceSample.status == "ready",
                KnownFaceSample.encrypted_embedding.is_not(None),
                *active_identity_filter(now),
            )
        )
    ).all()
    identities: dict[tuple[int, str], Identity] = {}
    for face, sample in rows:
        mname = sample.embedding_model or EMBEDDING_MODEL
        edim = getattr(sample, "embedding_dim", None)
        ever = getattr(sample, "encryption_version", None) or DEFAULT_ENCRYPTION_VERSION
        try:
            vec = decrypt_embedding(
                tenant_id,
                face.id,
                sample.id,
                sample.encrypted_embedding,
                mname,
                expected_dim=edim,
                encryption_version=ever,
            )
        except (crypto.FaceCryptoError, FaceModelError, ValueError) as exc:
            logger.debug(
                "Skipping face sample %s for tenant %s (model=%s dim=%s ver=%s): %s",
                sample.id,
                tenant_id,
                mname,
                edim,
                ever,
                exc,
            )
            continue  # a tampered, unregistered, or dim-mismatched blob never enters the gallery
        ident = identities.setdefault(
            (face.id, mname),
            Identity(
                face.id,
                [],
                [],
                bool(face.provisional),
                model_name=mname,
                expires_at=_utc_timestamp(face.expires_at),
            ),
        )
        ident.samples.append(l2n(vec))
        yaw = (sample.quality or {}).get("yaw")
        if yaw is not None:
            ident.sample_yaws.append(float(yaw))
    templates: list[np.ndarray] = []
    templates_by_model: dict[str, list[np.ndarray]] = {}
    for row in (
        await session.execute(
            select(FaceSuppressionTemplate).where(
                FaceSuppressionTemplate.tenant_id == tenant_id,
                FaceSuppressionTemplate.retain_until > _naive_utc(now),
            )
        )
    ).scalars():
        mname = row.embedding_model or EMBEDDING_MODEL
        edim = getattr(row, "embedding_dim", None)
        ever = getattr(row, "encryption_version", None) or DEFAULT_ENCRYPTION_VERSION
        try:
            tmpl = decrypt_suppression(
                tenant_id,
                row.id,
                row.encrypted_embedding,
                mname,
                expected_dim=edim,
                encryption_version=ever,
            )
            templates.append(tmpl)
            templates_by_model.setdefault(mname, []).append(tmpl)
        except (crypto.FaceCryptoError, FaceModelError, ValueError) as exc:
            logger.debug(
                "Skipping suppression template %s for tenant %s (model=%s dim=%s ver=%s): %s",
                row.id,
                tenant_id,
                mname,
                edim,
                ever,
                exc,
            )
            continue
    version = int(settings.gallery_version) if settings else 0
    rec_thresh = (
        float(settings.recognized_threshold)
        if settings is not None and settings.recognized_threshold is not None
        else None
    )
    return Gallery(
        list(identities.values()),
        templates,
        version,
        model_name=active_model,
        suppression_by_model=templates_by_model,
        recognized_threshold=rec_thresh,
    )


async def bump_gallery_version(session: AsyncSession, tenant_id: int, redis_client=None) -> int:
    """Atomically increment the tenant gallery version in SQL (Redis mirrors it)."""
    result = await session.execute(
        update(FaceSettings)
        .where(FaceSettings.tenant_id == tenant_id)
        .values(gallery_version=func.coalesce(FaceSettings.gallery_version, 0) + 1)
        .execution_options(synchronize_session=False)
    )
    if (result.rowcount or 0) == 0:
        try:
            async with session.begin_nested():
                session.add(FaceSettings(tenant_id=tenant_id, gallery_version=2))
                await session.flush()
        except IntegrityError:
            await session.execute(
                update(FaceSettings)
                .where(FaceSettings.tenant_id == tenant_id)
                .values(gallery_version=func.coalesce(FaceSettings.gallery_version, 0) + 1)
                .execution_options(synchronize_session=False)
            )
    version = int(
        (
            await session.execute(
                select(FaceSettings.gallery_version).where(FaceSettings.tenant_id == tenant_id)
            )
        ).scalar_one()
    )
    if redis_client is not None:
        try:
            await _maybe_await(redis_client.set(gallery_version_key(tenant_id), version))
        except Exception:
            pass  # faces service also polls the DB-backed version on cold start
    return version


async def _maybe_await(value):
    if hasattr(value, "__await__"):
        return await value
    return value
