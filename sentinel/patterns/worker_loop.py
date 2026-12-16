"""Worker task: consume signed Early Warning events from ``sentinel:patterns``.

* Consumer group ``pattern-persist``; reclaim (``XAUTOCLAIM``) after 60 s idle,
  so a worker killed before or after the insert loses nothing and stores
  nothing twice (``source_msg_id`` UNIQUE).
* Rejected messages (bad signature, stale > 15 min, malformed, wrong type,
  invalid payload) are XACKed, counted and logged — never left pending.
* Failures inside the transaction leave the message pending (retried).
* Metrics (stream length, pending count, outcome counters) are written to the
  ``sentinel:patterns:worker`` hash every loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import time

from sqlalchemy.ext.asyncio import async_sessionmaker

from sentinel.patterns import messages
from sentinel.patterns.persist import PatternEventPersister, PersistResult
from sentinel.utils.envelope import MessageRejected

logger = logging.getLogger("sentinel.patterns.worker")

GROUP = "pattern-persist"
RECLAIM_IDLE_MS = 60_000
RECLAIM_EVERY_S = 30.0
METRICS_KEY = "sentinel:patterns:worker"
MAINTENANCE_EVERY_S = 600.0


MAX_DELIVERY_ATTEMPTS = 5


async def handle_pattern_entry(
    persister: PatternEventPersister,
    engine,
    redis_client,
    entry_id,
    fields,
    *,
    delivery_attempts: dict[str, int] | None = None,
) -> str:
    """Process one stream entry; returns the outcome (``failed``/``retry`` stay pending)."""
    entry_key = entry_id.decode() if isinstance(entry_id, bytes) else str(entry_id)
    try:
        env = persister.open(fields)
    except MessageRejected as exc:
        persister.stats["rejected"] += 1
        logger.warning("Rejected pattern message %s: %s", entry_id, exc)
        await redis_client.xack(messages.STREAM, GROUP, entry_id)
        if delivery_attempts is not None:
            delivery_attempts.pop(entry_key, None)
        return "rejected"
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            result: PersistResult = await persister.handle(session, env)
    except Exception:
        persister.stats["failed"] += 1
        if delivery_attempts is not None:
            attempts = delivery_attempts.get(entry_key, 0) + 1
            delivery_attempts[entry_key] = attempts
            if len(delivery_attempts) > 1024:
                delivery_attempts.clear()
            if attempts >= MAX_DELIVERY_ATTEMPTS:
                logger.error(
                    "Dead-lettering poison pattern message %s after %d attempts",
                    entry_key,
                    attempts,
                )
                delivery_attempts.pop(entry_key, None)
                await redis_client.xack(messages.STREAM, GROUP, entry_id)
                return "dead_lettered"
        logger.exception("Pattern message %s could not be persisted; it will be retried", entry_id)
        return "failed"
    if result.status == "retry":
        return "retry"
    if result.status in {"rejected", "dropped"}:
        logger.info("Pattern message %s %s: %s", entry_id, result.status, result.detail)
    if delivery_attempts is not None:
        delivery_attempts.pop(entry_key, None)
    await redis_client.xack(messages.STREAM, GROUP, entry_id)
    return result.status


async def ensure_group(redis_client) -> None:
    try:
        await redis_client.xgroup_create(messages.STREAM, GROUP, id="0", mkstream=True)
    except Exception as exc:
        if "BUSYGROUP" not in str(exc):
            raise


async def write_metrics(redis_client, persister: PatternEventPersister) -> None:
    try:
        length = int(await redis_client.xlen(messages.STREAM))
        pending_info = await redis_client.xpending(messages.STREAM, GROUP)
        pending = int((pending_info or {}).get("pending", 0)) if isinstance(pending_info, dict) else 0
        await redis_client.hset(
            METRICS_KEY,
            mapping={
                "stream_length": length,
                "pending": pending,
                "counts": json.dumps(dict(persister.stats), sort_keys=True),
                "ts": f"{time.time():.3f}",
            },
        )
    except Exception:
        logger.debug("Could not write pattern worker metrics", exc_info=True)


async def run_pattern_maintenance(engine) -> None:
    """Mark calibrations stale when the model or scorer changed."""
    from sentinel.patterns.calibration import invalidate_stale_calibrations  # noqa: PLC0415

    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        changed = await invalidate_stale_calibrations(session)
        await session.commit()
        if changed:
            logger.info("Marked %s pattern calibrations stale (model or scorer changed)", changed)


async def run_pattern_event_loop(engine, redis_client, config, *, persister: PatternEventPersister | None = None,
                                 iterations: int | None = None) -> None:
    persister = persister or PatternEventPersister(config)
    consumer = f"{socket.gethostname()}-{os.getpid()}"
    loop = asyncio.get_running_loop()
    last_reclaim = 0.0
    last_maintenance = 0.0
    count = 0
    group_ready = False
    delivery_attempts: dict[str, int] = {}
    while iterations is None or count < iterations:
        count += 1
        try:
            if not group_ready:
                await ensure_group(redis_client)
                group_ready = True
            batch = await redis_client.xreadgroup(GROUP, consumer, {messages.STREAM: ">"}, count=16, block=1000)
            for _stream, entries in batch or []:
                for entry_id, fields in entries:
                    await handle_pattern_entry(
                        persister,
                        engine,
                        redis_client,
                        entry_id,
                        fields,
                        delivery_attempts=delivery_attempts,
                    )
            now = loop.time()
            if now - last_reclaim >= RECLAIM_EVERY_S:
                last_reclaim = now
                claimed = await redis_client.xautoclaim(
                    messages.STREAM, GROUP, consumer, min_idle_time=RECLAIM_IDLE_MS, start_id="0-0", count=16
                )
                for entry_id, fields in claimed[1]:
                    await handle_pattern_entry(
                        persister,
                        engine,
                        redis_client,
                        entry_id,
                        fields,
                        delivery_attempts=delivery_attempts,
                    )
            if now - last_maintenance >= MAINTENANCE_EVERY_S:
                last_maintenance = now
                await run_pattern_maintenance(engine)
            await write_metrics(redis_client, persister)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if "NOGROUP" in str(exc):
                group_ready = False
            logger.exception("Pattern event loop error; retrying in 2 s")
            await asyncio.sleep(2)
