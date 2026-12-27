"""Worker task: consume signed face events and apply face retention."""

from __future__ import annotations

import asyncio
import logging
import os
import socket

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.faces import messages
from sentinel.faces.gallery import gallery_version_key
from sentinel.faces.persist import FaceEventPersister, apply_face_retention
from sentinel.faces.service import EVENTS_STREAM

logger = logging.getLogger("sentinel.faces.worker")

GROUP = "face-persist"
RETENTION_EVERY_S = 600.0
RECLAIM_IDLE_MS = 60_000
MAX_DELIVERY_ATTEMPTS = 5


def _announce_enrollment(camera_id: int, result) -> None:
    """Neutral live-view chip for a new provisional identity (no name over Redis)."""
    import json  # noqa: PLC0415
    import time  # noqa: PLC0415

    from sentinel.utils.transient_redis import get_transient_redis, live_meta_channel  # noqa: PLC0415

    try:
        client = get_transient_redis(socket_timeout=1)
        try:
            client.publish(live_meta_channel(camera_id), json.dumps({
                "t": "e", "kind": "enroll", "seq": None, "ts": time.time(),
                "id": result.track_id, "identity_id": result.enrolled_identity_id,
            }))
        finally:
            client.close()
    except Exception:
        pass  # the live view is best effort


async def _ensure_face_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(EVENTS_STREAM, GROUP, id="0", mkstream=True)
    except Exception as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def handle_face_event(
    persister: FaceEventPersister,
    engine,
    redis_client,
    entry_id,
    fields,
    *,
    delivery_attempts: dict[str, int] | None = None,
) -> str:
    entry_key = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
    try:
        env = await persister.open(fields)
    except messages.MessageRejected as exc:
        logger.warning("Rejected face event %s: %s", entry_id, exc)
        outcome = "rejected"
    else:
        outcome = "failed"
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                try:
                    result = await persister.persist(session, env)
                except IntegrityError:
                    await session.rollback()
                    await persister.mark_committed(env.msg_id)
                    outcome = "duplicate"
                else:
                    version = None
                    if result.gallery_changed:
                        from sentinel.faces.gallery import bump_gallery_version  # noqa: PLC0415
                        from sentinel.faces.gates import load_camera_context  # noqa: PLC0415

                        ctx = await load_camera_context(
                            session, env.camera_id, faces_enabled=persister.faces_enabled
                        )
                        if ctx is not None:
                            version = (
                                ctx.tenant_id,
                                await bump_gallery_version(session, ctx.tenant_id),
                            )
                    try:
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()
                        await persister.mark_committed(env.msg_id)
                        outcome = "duplicate"
                    else:
                        await persister.mark_committed(env.msg_id)
                        if version is not None:
                            await redis_client.set(gallery_version_key(version[0]), version[1])
                        outcome = result.status
                        if result.enrolled_identity_id is not None:
                            await asyncio.to_thread(_announce_enrollment, env.camera_id, result)
                        if result.status != "persisted":
                            logger.info(
                                "Face event %s %s: %s", env.type, result.status, result.detail
                            )
        except Exception:
            await persister.release_lock(env.msg_id)
            if delivery_attempts is not None:
                attempts = delivery_attempts.get(entry_key, 0) + 1
                delivery_attempts[entry_key] = attempts
                if len(delivery_attempts) > 1024:
                    delivery_attempts.clear()
                if attempts >= MAX_DELIVERY_ATTEMPTS:
                    logger.error(
                        "Dead-lettering poison face event %s after %d attempts",
                        entry_key,
                        attempts,
                    )
                    delivery_attempts.pop(entry_key, None)
                    await redis_client.xack(EVENTS_STREAM, GROUP, entry_id)
                    await redis_client.xdel(EVENTS_STREAM, entry_id)
                    return "dead_lettered"
            logger.exception("Face event %s could not be persisted; it will be retried", entry_id)
            return "failed"  # not acknowledged: reclaimed and retried
    if delivery_attempts is not None:
        delivery_attempts.pop(entry_key, None)
    await redis_client.xack(EVENTS_STREAM, GROUP, entry_id)
    await redis_client.xdel(EVENTS_STREAM, entry_id)  # biometric payloads never linger after ack
    return outcome


async def run_face_event_loop(engine, redis_client, config) -> None:
    from sentinel.inference.trace import InferenceTrace  # noqa: PLC0415

    import redis as sync_redis  # noqa: PLC0415

    trace_redis = sync_redis.Redis.from_url(config.redis.url, socket_timeout=2)
    persister = FaceEventPersister(
        faces_dir=config.storage.faces_dir,
        faces_enabled=config.faces.enabled,
        redis_client=redis_client,
        trace_factory=lambda cam: InferenceTrace(trace_redis, cam),
    )
    consumer = f"{socket.gethostname()}-{os.getpid()}"
    loop = asyncio.get_running_loop()
    last_retention = 0.0
    last_reclaim = 0.0
    group_ready = False
    delivery_attempts: dict[str, int] = {}
    try:
        while True:
            try:
                if not group_ready:
                    await _ensure_face_group(redis_client)
                    group_ready = True
                batch = await redis_client.xreadgroup(
                    GROUP, consumer, {EVENTS_STREAM: ">"}, count=16, block=1000
                )
                for _stream, entries in batch or []:
                    for entry_id, fields in entries:
                        await handle_face_event(
                            persister,
                            engine,
                            redis_client,
                            entry_id,
                            fields,
                            delivery_attempts=delivery_attempts,
                        )
                now = loop.time()
                if now - last_reclaim >= 30:
                    last_reclaim = now
                    claimed = await redis_client.xautoclaim(
                        EVENTS_STREAM,
                        GROUP,
                        consumer,
                        min_idle_time=RECLAIM_IDLE_MS,
                        start_id="0-0",
                        count=16,
                    )
                    for entry_id, fields in claimed[1]:
                        await handle_face_event(
                            persister,
                            engine,
                            redis_client,
                            entry_id,
                            fields,
                            delivery_attempts=delivery_attempts,
                        )
                if now - last_retention >= RETENTION_EVERY_S:
                    last_retention = now
                    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                        removed = await apply_face_retention(session, config.storage.faces_dir)
                        await session.commit()
                        if any(removed.values()):
                            logger.info("Face retention applied: %s", removed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if "NOGROUP" in str(exc):
                    group_ready = False
                logger.exception("Face event loop error; retrying in 2 s")
                await asyncio.sleep(2)
    finally:
        try:
            trace_redis.close()
        except Exception:
            pass
