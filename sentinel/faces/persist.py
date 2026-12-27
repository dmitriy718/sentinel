"""Worker-side persistence of face events (the only writer of face data).

Every event from the faces service is verified (HMAC, freshness, replay) and
re-validated against the database at persist time: the camera still belongs to
the tenant, its compliance gate is still open, automatic enrollment is still
allowed, the identity is still active. Names are created and kept only here.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.faces import crypto, messages
from sentinel.faces.gallery import (
    EMBEDDING_MODEL,
    active_identity_filter,
    bump_gallery_version,
    embedding_from_bytes,
    encrypt_embedding,
    load_gallery,
)
from sentinel.faces.model_manifest import get_embedding_model_spec
from sentinel.faces.gates import load_camera_context
from sentinel.faces.matching import (
    ENROLL_SAMPLES,
    ENROLL_SAMPLES_FAST,
    MAX_SAMPLES_PER_IDENTITY,
    PROVISIONAL_TTL_S,
    auto_enroll_tier,
    enroll_rejected_key,
    worker_enroll_decision,
)
from sentinel.faces.media import write_media
from sentinel.models.face import FaceRecognitionLog, FaceRelease, FaceSettings, KnownFace, KnownFaceSample
from sentinel.utils.tenant_scope import (
    assert_tenant_match,
    get_tenant_entity,
    tenant_select,
)

logger = logging.getLogger("sentinel.faces.persist")

EVENT_TYPES = frozenset({"recognized", "grow_sample", "enroll_new"})
SIGHTING_DEDUP = timedelta(minutes=10)
PROVISIONAL_TTL = timedelta(days=7)
LINKED_UNSEEN_TTL = timedelta(days=90)
LINKED_HARD_MAX = timedelta(days=3 * 365)
SIGHTINGS_TTL = timedelta(days=30)
_VISITOR = re.compile(r"^Visitor (\d+)$")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def linked_expiry(face: KnownFace, release: FaceRelease | None, now: datetime) -> datetime:
    """Earliest of: release end, 90 days unseen, 3 years after linking."""
    candidates = [(_naive(face.last_seen_at) or now) + LINKED_UNSEEN_TTL]
    if face.linked_at is not None:
        candidates.append(_naive(face.linked_at) + LINKED_HARD_MAX)
    if release is not None:
        candidates.append(_naive(release.term_end))
    return min(candidates)


@dataclass
class PersistOutcome:
    status: str  # persisted | skipped | rejected
    detail: str = ""
    gallery_changed: bool = False
    enrolled_identity_id: int | None = None
    track_id: int | None = None


class FaceEventPersister:
    def __init__(self, *, faces_dir: str, faces_enabled: bool, redis_client=None, trace_factory=None) -> None:
        self.faces_dir = faces_dir
        self.faces_enabled = faces_enabled
        self.redis = redis_client
        self.trace_factory = trace_factory

    def _trace(self, camera_id: int, text: str, **data) -> None:
        if self.trace_factory is None:
            return
        try:
            self.trace_factory(camera_id).emit("face", text, **data)
        except Exception:
            pass

    @staticmethod
    def seen_key(msg_id: str) -> str:
        return f"sentinel:faces:seen:{messages.EVENT_PURPOSE}:{msg_id}"

    @staticmethod
    def lock_key(msg_id: str) -> str:
        return f"sentinel:faces:lock:{messages.EVENT_PURPOSE}:{msg_id}"

    async def open(self, fields: dict) -> messages.Envelope:
        env = messages.open_envelope(messages.EVENT_PURPOSE, fields, allowed_types=EVENT_TYPES)
        if self.redis is not None:
            if await self.redis.exists(self.seen_key(env.msg_id)):
                raise messages.MessageRejected("replayed message")
            acquired = await self.redis.set(self.lock_key(env.msg_id), "1", nx=True, ex=60)
            if not acquired:
                raise messages.MessageRejected("message currently being processed")
        return env

    async def release_lock(self, msg_id: str) -> None:
        if self.redis is not None:
            try:
                await self.redis.delete(self.lock_key(msg_id))
            except Exception:
                logger.debug("Could not release face event processing lock", exc_info=True)

    async def mark_committed(self, msg_id: str) -> None:
        if self.redis is not None:
            await self.redis.set(
                self.seen_key(msg_id),
                "1",
                ex=messages.REPLAY_TTL_SECONDS,
            )
            await self.release_lock(msg_id)

    async def _notify_enroll_discarded(self, enroll_key: str, reason: str) -> None:
        if not enroll_key or self.redis is None:
            return
        try:
            await self.redis.set(
                enroll_rejected_key(enroll_key),
                reason,
                ex=int(PROVISIONAL_TTL_S),
            )
        except Exception:
            logger.debug("Could not publish enroll discard feedback", exc_info=True)

    async def persist(self, session: AsyncSession, env: messages.Envelope) -> PersistOutcome:
        ctx = await load_camera_context(session, env.camera_id, faces_enabled=self.faces_enabled)
        if ctx is None:
            return PersistOutcome("rejected", "unknown camera")
        if not ctx.gate.open:
            return PersistOutcome("rejected", "face recognition is off for this camera")
        if env.type == "recognized":
            return await self._recognized(session, env, ctx.tenant_id)
        if env.type == "grow_sample":
            return await self._grow(session, env, ctx.tenant_id)
        if not ctx.auto_enroll:
            enroll_key = str(env.payload.get("enroll_key", ""))[:96]
            await self._notify_enroll_discarded(enroll_key, "auto_enroll_disabled")
            return PersistOutcome("rejected", f"auto-enrollment not allowed: {ctx.auto_enroll_reason}")
        return await self._enroll(session, env, ctx.tenant_id)

    async def _active_face(self, session, tenant_id: int, face_id) -> KnownFace | None:
        try:
            face_id = int(face_id)
        except (TypeError, ValueError):
            return None
        now = utcnow()
        face = (
            await session.execute(
                tenant_select(
                    KnownFace,
                    tenant_id,
                    KnownFace.id == face_id,
                    *active_identity_filter(now),
                )
            )
        ).scalar_one_or_none()
        if face is None:
            return None
        if face.release_id is not None:
            release = await get_tenant_entity(session, FaceRelease, face.release_id, tenant_id)
            if release is None or release.revoked_at is not None or _naive(release.term_end) <= now:
                return None
        return face

    async def _log_sighting(self, session, env, tenant_id: int, face: KnownFace, similarity: float, band: str | None,
                            thumb_sealed: str | None, blob_kind: str) -> bool:
        assert_tenant_match(face, tenant_id, resource="known_face")
        now = utcnow()
        face.last_seen_at = now
        if not face.provisional and face.release_id:
            release = await get_tenant_entity(session, FaceRelease, face.release_id, tenant_id)
            face.expires_at = linked_expiry(face, release, now)
        recent = (
            await session.execute(
                tenant_select(
                    FaceRecognitionLog,
                    tenant_id,
                    FaceRecognitionLog.known_face_id == face.id,
                    FaceRecognitionLog.camera_id == env.camera_id,
                    FaceRecognitionLog.created_at >= now - SIGHTING_DEDUP,
                ).limit(1)
            )
        ).scalar_one_or_none()
        if recent is not None:
            return False
        ref, digest = None, None
        if thumb_sealed:
            jpeg = messages.open_blob(env.camera_id, env.msg_id, env.ts, blob_kind, thumb_sealed)
            ref = f"log:{env.camera_id}:{env.msg_id}"
            write_media(self.faces_dir, tenant_id, "log", ref, jpeg)
            digest = hashlib.sha256(jpeg).hexdigest()
        session.add(FaceRecognitionLog(
            tenant_id=tenant_id, camera_id=env.camera_id, known_face_id=face.id,
            confidence=float(similarity), similarity_band=band, is_recognized=True,
            source_event_id=env.msg_id, thumbnail_path=ref, crop_sha256=digest, created_at=now,
        ))
        # A sighting is a logged visit (at most one per camera per 10 minutes),
        # not every recognition frame.
        face.sighting_count = int(face.sighting_count or 0) + 1
        return True

    async def _recognized(self, session, env, tenant_id: int) -> PersistOutcome:
        face = await self._active_face(session, tenant_id, env.payload.get("identity_id"))
        if face is None:
            return PersistOutcome("rejected", "identity is not active")
        logged = await self._log_sighting(
            session, env, tenant_id, face, float(env.payload.get("similarity", 0)),
            env.payload.get("band"), env.payload.get("thumb"), "recognized",
        )
        return PersistOutcome("persisted", "sighting logged" if logged else "sighting deduplicated")

    async def _add_samples(
        self,
        session,
        tenant_id: int,
        face: KnownFace,
        items,
        *,
        model: str = EMBEDDING_MODEL,
        encryption_version: str | None = None,
    ) -> int:
        assert_tenant_match(face, tenant_id, resource="known_face")
        spec = get_embedding_model_spec(model)
        eff_enc_ver = encryption_version or spec.encryption_version
        model_filter = (
            or_(KnownFaceSample.embedding_model == spec.model_id, KnownFaceSample.embedding_model.is_(None))
            if spec.model_id == EMBEDDING_MODEL
            else (KnownFaceSample.embedding_model == spec.model_id)
        )
        existing = (
            await session.execute(
                select(func.count(KnownFaceSample.id)).where(
                    KnownFaceSample.tenant_id == tenant_id,
                    KnownFaceSample.known_face_id == face.id,
                    KnownFaceSample.status == "ready",
                    model_filter,
                )
            )
        ).scalar_one()
        added = 0
        for vec, quality in items:
            if existing + added >= MAX_SAMPLES_PER_IDENTITY:
                break
            sample = KnownFaceSample(
                known_face_id=face.id,
                tenant_id=tenant_id,
                status="pending",
                embedding_model=spec.model_id,
                embedding_dim=spec.dim,
                encryption_version=eff_enc_ver,
                quality=quality,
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
            sample.processed_at = utcnow()
            added += 1
        return added

    async def _grow(self, session, env, tenant_id: int) -> PersistOutcome:
        face = await self._active_face(session, tenant_id, env.payload.get("identity_id"))
        if face is None:
            return PersistOutcome("rejected", "identity is not active")
        try:
            model_id, dim, enc_ver = messages.extract_embedding_metadata(env.payload)
            raw = messages.open_blob(env.camera_id, env.msg_id, env.ts, "grow_sample", env.payload["embedding"])
            vec = embedding_from_bytes(raw, model=model_id, expected_dim=dim)
        except (messages.MessageRejected, KeyError, ValueError) as exc:
            return PersistOutcome("rejected", str(exc))
        added = await self._add_samples(
            session,
            tenant_id,
            face,
            [(vec, env.payload.get("quality") or {})],
            model=model_id,
            encryption_version=enc_ver,
        )
        return PersistOutcome("persisted" if added else "skipped", "sample added" if added else "sample cap reached",
                              gallery_changed=bool(added))

    async def _next_visitor_number(self, session, tenant_id: int) -> int:
        recent_names = (
            await session.execute(
                select(KnownFace.name)
                .where(
                    KnownFace.tenant_id == tenant_id,
                    KnownFace.name.like("Visitor %"),
                )
                .order_by(KnownFace.id.desc())
                .limit(1024)
            )
        ).scalars()
        numbers = [int(m.group(1)) for n in recent_names if (m := _VISITOR.match(n or ""))]
        total_visitors = int(
            (
                await session.execute(
                    select(func.count(KnownFace.id)).where(
                        KnownFace.tenant_id == tenant_id,
                        KnownFace.name.like("Visitor %"),
                    )
                )
            ).scalar_one()
            or 0
        )
        return max(max(numbers, default=0), total_visitors) + 1

    async def _enroll(self, session, env, tenant_id: int) -> PersistOutcome:
        payload = env.payload
        enroll_key = str(payload.get("enroll_key", ""))[:96]
        if not enroll_key:
            return PersistOutcome("rejected", "missing enrollment key")
        duplicate = (
            await session.execute(
                tenant_select(KnownFace, tenant_id, KnownFace.enroll_key == enroll_key)
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            return PersistOutcome("skipped", "already enrolled (idempotent)")
        settings = await get_tenant_entity(session, FaceSettings, tenant_id, tenant_id)
        now = utcnow()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        today = (
            await session.execute(
                select(func.count(KnownFace.id)).where(
                    KnownFace.tenant_id == tenant_id,
                    KnownFace.source == "auto_consented",
                    KnownFace.created_at >= day_start,
                )
            )
        ).scalar_one()
        cap = int(settings.auto_enroll_daily_cap or 50) if settings else 50
        if today >= cap:
            if settings is not None:
                settings.auto_enroll_paused_until = day_start + timedelta(days=1)
            await self._notify_enroll_discarded(enroll_key, "daily_cap")
            self._trace(env.camera_id, "identity: automatic enrollment paused for today (daily cap reached); "
                        "the owner has been notified")
            return PersistOutcome("rejected", "daily auto-enroll cap reached; paused")
        samples = payload.get("samples") or []
        if len(samples) < ENROLL_SAMPLES_FAST:
            await self._notify_enroll_discarded(enroll_key, "not_enough_samples")
            return PersistOutcome("rejected", "not enough samples")
        try:
            model_id, dim, enc_ver = messages.extract_embedding_metadata(payload)
        except messages.MessageRejected as exc:
            await self._notify_enroll_discarded(enroll_key, "invalid_model_metadata")
            return PersistOutcome("rejected", str(exc))
        vectors = []
        for i, item in enumerate(samples[:MAX_SAMPLES_PER_IDENTITY]):
            try:
                if "embedding_model" in item or "embedding_dim" in item or "encryption_version" in item:
                    item_model, item_dim, item_ver = messages.extract_embedding_metadata(
                        item, default_model=model_id
                    )
                    if (item_model, item_dim, item_ver) != (model_id, dim, enc_ver):
                        raise ValueError("mixed embedding model metadata within enrollment bundle")
                raw = messages.open_blob(env.camera_id, env.msg_id, env.ts, f"enroll_new:{i}", item["embedding"])
                vec = embedding_from_bytes(raw, model=model_id, expected_dim=dim)
            except (messages.MessageRejected, KeyError, ValueError) as exc:
                await self._notify_enroll_discarded(enroll_key, "invalid_sample")
                return PersistOutcome("rejected", str(exc))
            vectors.append((vec, item.get("quality") or {}))
        min_iod = settings.auto_enroll_min_iod if settings is not None else None
        max_yaw = settings.auto_enroll_max_yaw if settings is not None else None
        min_score = settings.auto_enroll_min_score if settings is not None else None
        if len(vectors) < ENROLL_SAMPLES and not all(
            auto_enroll_tier(q, min_iod=min_iod, max_yaw=max_yaw, min_score=min_score) == "tier_a"
            for _, q in vectors
        ):
            await self._notify_enroll_discarded(enroll_key, "tier_a_required")
            return PersistOutcome("rejected", "two-sample enrollment requires all samples to pass tier_a")
        gallery = await load_gallery(session, tenant_id, model=model_id)
        decision, identity_id, top1 = worker_enroll_decision(
            gallery,
            [v for v, _ in vectors],
            qualities=[q for _, q in vectors],
            model_name=model_id,
        )
        track = payload.get("track")
        if decision == "suppressed":
            return PersistOutcome("skipped", "matches a do-not-re-enroll template")
        if decision == "discard":
            await self._notify_enroll_discarded(enroll_key, "discard")
            self._trace(env.camera_id, f"identity: enrollment for track #{track} discarded (similar to an existing "
                        f"identity, similarity {top1:.2f}, but not enough to attach)", track=track)
            return PersistOutcome("skipped", "ambiguous; discarded")
        if decision == "attach":
            face = await self._active_face(session, tenant_id, identity_id)
            if face is None:
                await self._notify_enroll_discarded(enroll_key, "attach_inactive")
                return PersistOutcome("skipped", "attach target inactive")
            added = await self._add_samples(
                session,
                tenant_id,
                face,
                vectors,
                model=model_id,
                encryption_version=enc_ver,
            )
            return PersistOutcome("persisted", f"attached {added} sample(s) to identity {face.id}",
                                  gallery_changed=bool(added))
        number = await self._next_visitor_number(session, tenant_id)
        face = KnownFace(
            tenant_id=tenant_id, name=f"Visitor {number}", label="visitor", provisional=True,
            source="auto_consented", consent_basis="consent", consent_method="site_release",
            consent_recorded_at=now, enrollment_status="ready", is_active=True,
            first_enrolled_at=now, last_seen_at=now, sighting_count=0, expires_at=now + PROVISIONAL_TTL,
            review_due_at=now + PROVISIONAL_TTL, enroll_key=enroll_key, source_camera_id=env.camera_id,
            embedding_model=model_id,
            created_at=now,
        )
        session.add(face)
        await session.flush()
        await self._add_samples(
            session,
            tenant_id,
            face,
            vectors[:MAX_SAMPLES_PER_IDENTITY],
            model=model_id,
            encryption_version=enc_ver,
        )
        if payload.get("thumb"):
            jpeg = messages.open_blob(env.camera_id, env.msg_id, env.ts, "enroll_new:thumb", payload["thumb"])
            ref = f"enroll:{face.id}:thumb"
            write_media(self.faces_dir, tenant_id, "enroll", ref, jpeg)
            face.thumbnail_path = ref
        face.sighting_count = 1
        session.add(FaceRecognitionLog(
            tenant_id=tenant_id, camera_id=env.camera_id, known_face_id=face.id, confidence=1.0,
            similarity_band=None, is_recognized=True, source_event_id=env.msg_id,
            thumbnail_path=face.thumbnail_path, created_at=now,
        ))
        from sentinel.security.merkle_audit import global_merkle_engine  # noqa: PLC0415

        await global_merkle_engine.append_block(
            session, tenant_id=tenant_id, action="face.auto_enrolled",
            payload={"subject_ref": crypto.subject_ref(tenant_id, face.id), "camera_id": env.camera_id,
                     "provisional": True},
            actor_id=None, commit=False,
        )
        self._trace(env.camera_id, f"identity: track #{track} stored as provisional {{identity}} "
                    "(auto-enrolled, unverified; expires in 7 days unless linked to a signed release)",
                    track=track, identity_id=face.id, st="enrolled")
        return PersistOutcome("persisted", f"provisional identity {face.id} created", gallery_changed=True,
                              enrolled_identity_id=face.id, track_id=track if isinstance(track, int) else None)


async def apply_face_retention(session: AsyncSession, faces_dir: str, *, now: datetime | None = None) -> dict:
    """Expire identities and sightings per the reconciled retention rules; purge their images via outbox."""
    from sentinel.models.face import FaceSuppressionTemplate  # noqa: PLC0415
    from sentinel.storage.cleanup_outbox import (  # noqa: PLC0415
        enqueue_cleanup_items,
        process_cleanup_outbox,
    )

    now = _naive(now) or utcnow()
    expired = (
        await session.execute(
            select(KnownFace).where(KnownFace.expires_at.is_not(None), KnownFace.expires_at <= now)
        )
    ).scalars().all()
    removed_faces = 0
    enqueued_ids: list[int] = []
    for face in expired:
        enqueued_ids.extend(
            await erase_identity(
                session,
                faces_dir,
                face,
                reason="expired",
                process_immediately=False,
            )
        )
        removed_faces += 1
    old_logs = (
        await session.execute(
            select(FaceRecognitionLog).where(
                FaceRecognitionLog.created_at < now - SIGHTINGS_TTL, FaceRecognitionLog.legal_hold.is_(False)
            )
        )
    ).scalars().all()
    for log in old_logs:
        if log.thumbnail_path and log.thumbnail_path.startswith("log:"):
            enqueued = await enqueue_cleanup_items(
                session,
                tenant_id=log.tenant_id,
                items=[
                    {
                        "media_kind": "face_log",
                        "target_ref": log.thumbnail_path,
                        "payload_json": {"faces_dir": faces_dir},
                    }
                ],
            )
            enqueued_ids.extend(row.id for row in enqueued)
        await session.delete(log)
    old_templates = (
        await session.execute(select(FaceSuppressionTemplate).where(FaceSuppressionTemplate.retain_until <= now))
    ).scalars().all()
    for template in old_templates:
        await session.delete(template)

    cleanup_counts = {"processed": 0, "completed": 0, "failed": 0, "dead_letter": 0}
    if enqueued_ids:
        cleanup_counts = await process_cleanup_outbox(
            session,
            item_ids=enqueued_ids,
            limit=max(100, len(enqueued_ids) + 10),
        )
    return {
        "identities": removed_faces,
        "sightings": len(old_logs),
        "suppression_templates": len(old_templates),
        "media_cleanup_completed": cleanup_counts["completed"],
        "media_cleanup_failed": cleanup_counts["failed"] + cleanup_counts["dead_letter"],
    }


async def erase_identity(
    session: AsyncSession,
    faces_dir: str,
    face: KnownFace,
    *,
    reason: str,
    tenant_id: int | None = None,
    process_immediately: bool = True,
) -> list[int]:
    """Delete an identity, its samples, sightings and images (not legal-hold evidence) via cleanup outbox."""
    from sentinel.security.merkle_audit import global_merkle_engine  # noqa: PLC0415
    from sentinel.storage.cleanup_outbox import (  # noqa: PLC0415
        enqueue_cleanup_items,
        process_cleanup_outbox,
    )

    if tenant_id is not None:
        assert_tenant_match(face, tenant_id, resource="known_face")
    resolved_tenant_id = face.tenant_id
    cleanup_items: list[dict[str, object]] = []
    logs = (
        await session.execute(
            tenant_select(
                FaceRecognitionLog,
                resolved_tenant_id,
                FaceRecognitionLog.known_face_id == face.id,
            )
        )
    ).scalars().all()
    for log in logs:
        if log.legal_hold:
            log.known_face_id = None  # evidence keeps its crop; the identity link goes
            continue
        if log.thumbnail_path and log.thumbnail_path.startswith("log:"):
            cleanup_items.append(
                {
                    "media_kind": "face_log",
                    "target_ref": log.thumbnail_path,
                    "payload_json": {"faces_dir": faces_dir},
                }
            )
        await session.delete(log)
    samples = (
        await session.execute(
            tenant_select(
                KnownFaceSample,
                resolved_tenant_id,
                KnownFaceSample.known_face_id == face.id,
            )
        )
    ).scalars().all()
    for sample in samples:
        await session.delete(sample)
    if face.thumbnail_path and face.thumbnail_path.startswith("enroll:"):
        cleanup_items.append(
            {
                "media_kind": "face_enroll",
                "target_ref": face.thumbnail_path,
                "payload_json": {"faces_dir": faces_dir},
            }
        )
    enqueued = (
        await enqueue_cleanup_items(
            session,
            tenant_id=resolved_tenant_id,
            items=cleanup_items,
        )
        if cleanup_items
        else []
    )
    enqueued_ids = [row.id for row in enqueued]
    await global_merkle_engine.append_block(
        session, tenant_id=resolved_tenant_id, action="face.erased",
        payload={"subject_ref": crypto.subject_ref(resolved_tenant_id, face.id), "reason": reason},
        actor_id=None, commit=False,
    )
    await session.delete(face)
    await bump_gallery_version(session, resolved_tenant_id)
    if process_immediately and enqueued_ids:
        await process_cleanup_outbox(
            session,
            item_ids=enqueued_ids,
            limit=max(100, len(enqueued_ids) + 10),
        )
    return enqueued_ids
