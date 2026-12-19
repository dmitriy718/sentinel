"""Encrypted embedding storage and tenant gallery loading (shared by faces service and worker).

Embeddings are AES-GCM under ``face-embedding-v1`` with AAD
``tenant|face|sample|model`` so a ciphertext cannot be moved between rows.
Suppression templates use AAD ``tenant|suppression|template|model``.
Galleries are only ever decrypted in memory.
"""

from __future__ import annotations

from datetime import datetime, timezone

import numpy as np
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.faces import crypto
from sentinel.faces.matching import Gallery, Identity, l2n
from sentinel.models.face import FaceSettings, FaceSuppressionTemplate, KnownFace, KnownFaceSample

EMBEDDING_MODEL = "sface-2021dec"
EMBEDDING_DIM = 128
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


def encrypt_embedding(tenant_id: int, face_id: int, sample_id: int, vec: np.ndarray) -> bytes:
    data = l2n(vec).astype("<f4").tobytes()
    return crypto.encrypt(EMBEDDING_PURPOSE, data, (tenant_id, face_id, sample_id, EMBEDDING_MODEL))


def decrypt_embedding(tenant_id: int, face_id: int, sample_id: int, blob: bytes, model: str) -> np.ndarray:
    data = crypto.decrypt(EMBEDDING_PURPOSE, blob, (tenant_id, face_id, sample_id, model))
    vec = np.frombuffer(data, dtype="<f4")
    if vec.shape != (EMBEDDING_DIM,):
        raise crypto.FaceCryptoError("unexpected embedding size")
    return vec


def encrypt_suppression(tenant_id: int, template_id: int, vec: np.ndarray) -> bytes:
    data = l2n(vec).astype("<f4").tobytes()
    return crypto.encrypt(EMBEDDING_PURPOSE, data, (tenant_id, "suppression", template_id, EMBEDDING_MODEL))


def decrypt_suppression(tenant_id: int, template_id: int, blob: bytes, model: str) -> np.ndarray:
    data = crypto.decrypt(EMBEDDING_PURPOSE, blob, (tenant_id, "suppression", template_id, model))
    return np.frombuffer(data, dtype="<f4")


def embedding_to_bytes(vec: np.ndarray) -> bytes:
    return l2n(vec).astype("<f4").tobytes()


def embedding_from_bytes(data: bytes) -> np.ndarray:
    vec = np.frombuffer(data, dtype="<f4")
    if vec.shape != (EMBEDDING_DIM,):
        raise ValueError("unexpected embedding size")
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


async def load_gallery(session: AsyncSession, tenant_id: int, *, now: datetime | None = None) -> Gallery:
    now = now or datetime.now(timezone.utc)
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
        try:
            vec = decrypt_embedding(tenant_id, face.id, sample.id, sample.encrypted_embedding, mname)
        except crypto.FaceCryptoError:
            continue  # a tampered or foreign blob never enters the gallery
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
        try:
            tmpl = decrypt_suppression(tenant_id, row.id, row.encrypted_embedding, row.embedding_model)
            templates.append(tmpl)
            templates_by_model.setdefault(row.embedding_model, []).append(tmpl)
        except crypto.FaceCryptoError:
            continue
    settings = await session.get(FaceSettings, tenant_id)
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
        model_name=EMBEDDING_MODEL,
        suppression_by_model=templates_by_model,
        recognized_threshold=rec_thresh,
    )


async def bump_gallery_version(session: AsyncSession, tenant_id: int, redis_client=None) -> int:
    """Increment the tenant gallery version (DB is the source of truth, Redis mirrors it)."""
    settings = await session.get(FaceSettings, tenant_id)
    if settings is None:
        settings = FaceSettings(tenant_id=tenant_id, gallery_version=1)
        session.add(settings)
    settings.gallery_version = int(settings.gallery_version or 0) + 1
    await session.flush()
    if redis_client is not None:
        try:
            await _maybe_await(redis_client.set(gallery_version_key(tenant_id), settings.gallery_version))
        except Exception:
            pass  # faces service also polls the DB-backed version on cold start
    return int(settings.gallery_version)


async def _maybe_await(value):
    if hasattr(value, "__await__"):
        return await value
    return value
