"""Durable per-object cleanup outbox with bounded backoff and reconciliation.

All destructive media deletions and external side effects enqueue rows into
``cleanup_outbox_items`` inside the same database transaction as the metadata
removal. Execution happens via :func:`process_cleanup_outbox` immediately
after commit (and periodically via :mod:`sentinel.maintenance`) so transient
filesystem or Redis errors are tracked per object and retried until confirmed
deleted or escalated to ``dead_letter``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import shutil
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sentinel.config import SentinelConfig, load_config
from sentinel.faces import media as _face_media
from sentinel.faces.media import delete_media
from sentinel.models.base import get_session
from sentinel.models.outbox import CleanupOutboxItem

_URL_CREDS_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/@]+@")
_REDIS_URL_RE = re.compile(r"rediss?://\S+", re.IGNORECASE)


def _redact_error_message(message: str) -> str:
    redacted = _URL_CREDS_RE.sub(r"\1<redacted>@", message)
    return _REDIS_URL_RE.sub("redis://<redacted>", redacted)

_ORIG_DELETE_MEDIA = delete_media

logger = logging.getLogger("sentinel.storage.cleanup_outbox")

VALID_MEDIA_KINDS = frozenset(
    {
        "face_log",
        "face_enroll",
        "staged_dir",
        "clip",
        "redis_tenant",
        "merkle_append",
    }
)

STATUS_PENDING = "pending"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_DEAD_LETTER = "dead_letter"
ACTIVE_RETRY_STATUSES = (STATUS_PENDING, STATUS_FAILED)

DEFAULT_MAX_ATTEMPTS = 10
BASE_BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 3600


class CleanupOutboxError(Exception):
    """Base error for cleanup outbox validation and execution."""


class CleanupPathError(CleanupOutboxError):
    """Raised when a cleanup target path violates tenant or storage scoping."""


CleanupHandler = Callable[
    [AsyncSession, CleanupOutboxItem, dict[str, Any], SentinelConfig, Any],
    Awaitable[None],
]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    dt = _as_utc(value)
    return dt.isoformat() if dt is not None else None


def compute_next_attempt_at(attempts: int, now: datetime) -> datetime:
    """Return bounded exponential backoff timestamp (30s, 60s, ..., 3600s max)."""
    exponent = max(0, int(attempts) - 1)
    delay_s = min(BASE_BACKOFF_SECONDS * (2**exponent), MAX_BACKOFF_SECONDS)
    return now + timedelta(seconds=delay_s)


def _parse_payload(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise CleanupOutboxError(f"Malformed cleanup payload_json: {exc}") from exc
    if not isinstance(parsed, dict):
        raise CleanupOutboxError("cleanup payload_json must decode to a JSON object")
    return parsed


def _serialize_payload(item: dict[str, Any]) -> str | None:
    raw = item.get("payload_json")
    if raw is None and "payload" in item:
        raw = item.get("payload")
    if raw is None:
        return None
    if isinstance(raw, str):
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("payload_json string must decode to a JSON object")
        return raw
    if isinstance(raw, dict):
        return json.dumps(raw, sort_keys=True, separators=(",", ":"))
    raise ValueError("payload_json must be a dict, JSON string, or None")


def _allowed_staged_roots(config: SentinelConfig) -> list[Path]:
    from sentinel.patterns.storage import dpia_root  # noqa: PLC0415

    candidates: list[Path] = []
    data_dir = getattr(config.storage, "data_dir", None)
    if data_dir:
        candidates.append(Path(str(data_dir)).resolve())

    clips_root = Path(config.storage.clips_dir).resolve()
    faces_root = Path(config.storage.faces_dir).resolve()
    exports_root = Path(
        getattr(config.storage, "exports_dir", None)
        or clips_root.parent / "exports"
    ).resolve()
    dpia_path = dpia_root().resolve()

    for base in (clips_root, faces_root, exports_root, dpia_path):
        candidates.append(base)
        parent = base.parent
        if parent != base and parent != Path(parent.anchor):
            candidates.append(parent)

    roots: list[Path] = []
    seen: set[Path] = set()
    for root in candidates:
        if root not in seen:
            seen.add(root)
            roots.append(root)
    return roots


def _validate_staged_dir_target(
    target_ref: str,
    tenant_id: int,
    config: SentinelConfig,
    payload: dict[str, Any],
) -> Path:
    if not target_ref or not target_ref.strip():
        raise CleanupPathError("staged_dir target_ref is empty")
    raw = Path(target_ref)
    if ".." in raw.parts:
        raise CleanupPathError("staged_dir target_ref contains path traversal")
    if raw.is_symlink():
        raise CleanupPathError("staged_dir target_ref must not be a symlink")

    resolved = raw.resolve()
    allowed_roots = _allowed_staged_roots(config)
    if not any(
        resolved != root and resolved.is_relative_to(root) for root in allowed_roots
    ):
        raise CleanupPathError("staged_dir target_ref escapes configured storage roots")

    tid = int(tenant_id)
    staged_prefix = f".sentinel-deleting-{tid}-"
    if resolved.name.startswith(staged_prefix):
        return resolved

    if payload.get("mode") == "live_tenant_dir":
        from sentinel.footage.wipe import _tenant_media_paths  # noqa: PLC0415

        allowed_live = {p.resolve() for p in _tenant_media_paths(config, tid)}
        if resolved.name == str(tid) and resolved in allowed_live:
            return resolved

    raise CleanupPathError(
        f"staged_dir target_ref {resolved.name!r} does not match tenant {tid} staging scope"
    )


def _validate_clip_target(
    target_ref: str,
    tenant_id: int,
    config: SentinelConfig,
    payload: dict[str, Any],
) -> Path:
    if not target_ref or not target_ref.strip():
        raise CleanupPathError("clip target_ref is empty")
    raw = Path(target_ref)
    if ".." in raw.parts:
        raise CleanupPathError("clip target_ref contains path traversal")

    clips_dir = str(payload.get("clips_dir") or config.storage.clips_dir)
    tenant_root = (Path(clips_dir).resolve() / str(int(tenant_id))).resolve()
    candidate = raw if raw.is_absolute() else (tenant_root / raw)
    if candidate.is_symlink():
        raise CleanupPathError("clip target_ref must not be a symlink")

    resolved = candidate.resolve()
    if resolved == tenant_root or not resolved.is_relative_to(tenant_root):
        raise CleanupPathError("clip target_ref escapes tenant clip directory")
    return resolved


async def _handle_face_media(
    _session: AsyncSession,
    item: CleanupOutboxItem,
    payload: dict[str, Any],
    config: SentinelConfig,
    _redis_client: Any,
) -> None:
    kind = "log" if item.media_kind == "face_log" else "enroll"
    faces_dir = str(payload.get("faces_dir") or config.storage.faces_dir)
    fn = delete_media if delete_media is not _ORIG_DELETE_MEDIA else _face_media.delete_media
    fn(faces_dir, int(item.tenant_id), kind, item.target_ref)


async def _handle_staged_dir(
    _session: AsyncSession,
    item: CleanupOutboxItem,
    payload: dict[str, Any],
    config: SentinelConfig,
    _redis_client: Any,
) -> None:
    target = _validate_staged_dir_target(
        item.target_ref, int(item.tenant_id), config, payload
    )
    if not os.path.lexists(target):
        return
    if target.is_symlink() or target.is_file():
        target.unlink()
        return
    await asyncio.to_thread(shutil.rmtree, target)


async def _handle_clip(
    session: AsyncSession,
    item: CleanupOutboxItem,
    payload: dict[str, Any],
    config: SentinelConfig,
    _redis_client: Any,
) -> None:
    target = _validate_clip_target(
        item.target_ref, int(item.tenant_id), config, payload
    )
    if target.is_dir():
        raise CleanupPathError("clip target_ref points to a directory")
    try:
        target.unlink()
    except FileNotFoundError:
        pass
    metadata_id = payload.get("metadata_id")
    if metadata_id is not None:
        from sentinel.models.s3_archive import ArchivedClipMetadata  # noqa: PLC0415

        meta = await session.get(ArchivedClipMetadata, int(metadata_id))
        if meta is not None and int(meta.tenant_id) == int(item.tenant_id):
            meta.is_local_available = False
            meta.local_path = None


async def _handle_redis_tenant(
    _session: AsyncSession,
    item: CleanupOutboxItem,
    payload: dict[str, Any],
    config: SentinelConfig,
    redis_client: Any,
) -> None:
    from sentinel.footage.wipe import purge_tenant_redis  # noqa: PLC0415

    raw_cam_ids = payload.get("camera_ids") or []
    cam_ids = [int(cid) for cid in raw_cam_ids]
    await purge_tenant_redis(
        config.redis.url,
        int(item.tenant_id),
        cam_ids,
        redis_client=redis_client,
    )


async def _find_existing_merkle_block(
    session: AsyncSession,
    *,
    tenant_id: int,
    action: str,
    change_request_id: int | None,
    expected_seq: int | None = None,
) -> Any | None:
    from sentinel.models.audit_chain import MerkleAuditBlock  # noqa: PLC0415

    if expected_seq is not None:
        by_seq = await session.scalar(
            select(MerkleAuditBlock).where(
                MerkleAuditBlock.tenant_id == int(tenant_id),
                MerkleAuditBlock.sequence_number == int(expected_seq),
                MerkleAuditBlock.action == action,
            )
        )
        if by_seq is not None:
            return by_seq

    if change_request_id is None:
        return None

    rows = (
        await session.execute(
            select(MerkleAuditBlock)
            .where(
                MerkleAuditBlock.tenant_id == int(tenant_id),
                MerkleAuditBlock.action == action,
            )
            .order_by(MerkleAuditBlock.sequence_number.desc())
            .limit(500)
        )
    ).scalars().all()
    target_id = int(change_request_id)
    for row in rows:
        data = row.payload_json if isinstance(row.payload_json, dict) else {}
        raw_req_id = data.get("change_request_id")
        if raw_req_id is not None and int(raw_req_id) == target_id:
            return row
    return None


async def _handle_merkle_append(
    session: AsyncSession,
    item: CleanupOutboxItem,
    payload: dict[str, Any],
    _config: SentinelConfig,
    _redis_client: Any,
) -> None:
    from sentinel.security import merkle_audit as _merkle_audit  # noqa: PLC0415

    action = str(payload.get("action") or "").strip()
    if not action:
        raise CleanupOutboxError("merkle_append payload requires a non-empty 'action'")
    block_payload = payload.get("payload")
    if block_payload is None:
        block_payload = {}
    if not isinstance(block_payload, dict):
        raise CleanupOutboxError("merkle_append 'payload' must be a JSON object")

    change_request_id = item.action_request_id
    if change_request_id is None and block_payload.get("change_request_id") is not None:
        change_request_id = int(block_payload["change_request_id"])
    raw_seq = payload.get("merkle_block_seq")
    expected_seq = int(raw_seq) if raw_seq is not None else None

    existing = await _find_existing_merkle_block(
        session,
        tenant_id=int(item.tenant_id),
        action=action,
        change_request_id=change_request_id,
        expected_seq=expected_seq,
    )
    if existing is not None:
        updated_payload = dict(payload)
        updated_payload["merkle_block_seq"] = int(existing.sequence_number)
        updated_payload["merkle_block_hash"] = str(existing.block_hash)
        item.payload_json = json.dumps(
            updated_payload, sort_keys=True, separators=(",", ":")
        )
        return

    actor_id = payload.get("actor_id")
    async with session.begin_nested():
        block = await _merkle_audit.global_merkle_engine.append_block(
            session,
            tenant_id=int(item.tenant_id),
            action=action,
            payload=block_payload,
            actor_id=int(actor_id) if actor_id is not None else None,
            commit=False,
        )
    if block is None or block.sequence_number is None or not block.block_hash:
        raise CleanupOutboxError(
            "merkle_append did not produce a persisted MerkleAuditBlock"
        )
    updated_payload = dict(payload)
    updated_payload["merkle_block_seq"] = int(block.sequence_number)
    updated_payload["merkle_block_hash"] = str(block.block_hash)
    item.payload_json = json.dumps(
        updated_payload, sort_keys=True, separators=(",", ":")
    )


_HANDLERS: dict[str, CleanupHandler] = {
    "face_log": _handle_face_media,
    "face_enroll": _handle_face_media,
    "staged_dir": _handle_staged_dir,
    "clip": _handle_clip,
    "redis_tenant": _handle_redis_tenant,
    "merkle_append": _handle_merkle_append,
}


def register_cleanup_handler(media_kind: str, handler: CleanupHandler) -> None:
    """Register or override a cleanup handler for a known media_kind."""
    if media_kind not in VALID_MEDIA_KINDS:
        raise ValueError(f"Unsupported cleanup media_kind: {media_kind!r}")
    _HANDLERS[media_kind] = handler


async def enqueue_cleanup_items(
    session: AsyncSession,
    *,
    tenant_id: int,
    items: Sequence[dict[str, Any]],
    action_request_id: int | None = None,
) -> list[CleanupOutboxItem]:
    """Persist per-object cleanup intents inside the caller's DB transaction.

    Does not commit so database row removals and cleanup intents commit
    atomically.
    """
    rows: list[CleanupOutboxItem] = []
    tid = int(tenant_id)
    now = _utcnow()
    for entry in items:
        media_kind = str(entry.get("media_kind") or "").strip()
        if media_kind not in VALID_MEDIA_KINDS:
            raise ValueError(f"Unsupported cleanup media_kind: {media_kind!r}")
        target_ref = str(entry.get("target_ref") or "").strip()
        if not target_ref:
            raise ValueError("cleanup item requires a non-empty target_ref")
        max_attempts = max(1, int(entry.get("max_attempts", DEFAULT_MAX_ATTEMPTS)))
        payload_json = _serialize_payload(entry)
        row = CleanupOutboxItem(
            tenant_id=tid,
            action_request_id=action_request_id,
            media_kind=media_kind,
            target_ref=target_ref,
            payload_json=payload_json,
            status=STATUS_PENDING,
            attempts=0,
            max_attempts=max_attempts,
            next_attempt_at=None,
            last_error=None,
            created_at=now,
            updated_at=now,
            completed_at=None,
        )
        session.add(row)
        rows.append(row)
    if rows:
        await session.flush()
    return rows


async def process_cleanup_outbox(
    session: AsyncSession,
    *,
    config: SentinelConfig | None = None,
    redis_client: Any = None,
    action_request_id: int | None = None,
    item_ids: Sequence[int] | None = None,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, int]:
    """Process due ``pending`` and ``failed`` cleanup outbox items.

    Updates per-object ``status``, ``attempts``, ``next_attempt_at``,
    ``last_error``, and ``completed_at`` in ``session`` (flushing without
    committing so callers retain transaction control).
    """
    cfg = config or load_config()
    current_time = _as_utc(now) or _utcnow()

    stmt = select(CleanupOutboxItem).where(
        CleanupOutboxItem.status.in_(ACTIVE_RETRY_STATUSES),
        or_(
            CleanupOutboxItem.next_attempt_at.is_(None),
            CleanupOutboxItem.next_attempt_at <= current_time,
        ),
    )
    if action_request_id is not None:
        stmt = stmt.where(CleanupOutboxItem.action_request_id == action_request_id)
    if item_ids is not None:
        ids = [int(i) for i in item_ids]
        if not ids:
            return {"processed": 0, "completed": 0, "failed": 0, "dead_letter": 0}
        stmt = stmt.where(CleanupOutboxItem.id.in_(ids))
    stmt = stmt.order_by(CleanupOutboxItem.id.asc()).limit(max(1, int(limit)))
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update(skip_locked=True)

    rows = list((await session.execute(stmt)).scalars().all())
    processed = 0
    completed = 0
    failed = 0
    dead_letter = 0

    for item in rows:
        due_at = _as_utc(item.next_attempt_at)
        if due_at is not None and due_at > current_time:
            continue
        claim = await session.execute(
            update(CleanupOutboxItem)
            .where(
                CleanupOutboxItem.id == item.id,
                CleanupOutboxItem.status.in_(ACTIVE_RETRY_STATUSES),
                CleanupOutboxItem.attempts == int(item.attempts or 0),
            )
            .values(attempts=int(item.attempts or 0) + 1, updated_at=current_time)
        )
        if claim.rowcount != 1:
            continue
        await session.refresh(item)

        processed += 1

        try:
            handler = _HANDLERS.get(item.media_kind)
            if handler is None:
                raise CleanupOutboxError(
                    f"No cleanup handler registered for media_kind={item.media_kind!r}"
                )
            payload = _parse_payload(item.payload_json)
            await handler(session, item, payload, cfg, redis_client)
        except Exception as exc:
            err_msg = _redact_error_message(f"{type(exc).__name__}: {exc}")[:1000]
            item.last_error = err_msg
            max_attempts = max(1, int(item.max_attempts or DEFAULT_MAX_ATTEMPTS))
            if item.attempts >= max_attempts:
                item.status = STATUS_DEAD_LETTER
                item.next_attempt_at = None
                dead_letter += 1
                logger.error(
                    "Cleanup outbox item %s (%s for tenant %s) dead-lettered after %s attempts: %s",
                    item.id,
                    item.media_kind,
                    item.tenant_id,
                    item.attempts,
                    err_msg,
                )
            else:
                item.status = STATUS_FAILED
                item.next_attempt_at = compute_next_attempt_at(
                    item.attempts, current_time
                )
                failed += 1
                logger.warning(
                    "Cleanup outbox item %s (%s for tenant %s) attempt %s/%s failed: %s",
                    item.id,
                    item.media_kind,
                    item.tenant_id,
                    item.attempts,
                    max_attempts,
                    err_msg,
                )
        else:
            item.status = STATUS_COMPLETED
            item.completed_at = current_time
            item.next_attempt_at = None
            item.last_error = None
            completed += 1

    if rows:
        await session.flush()

    return {
        "processed": processed,
        "completed": completed,
        "failed": failed,
        "dead_letter": dead_letter,
    }


def summarize_cleanup_items(rows: Sequence[CleanupOutboxItem]) -> dict[str, Any]:
    """Build exact per-object completion summary from CleanupOutboxItem rows."""
    completed = 0
    pending = 0
    failed = 0
    dead_letter = 0
    serialized: list[dict[str, Any]] = []

    merkle_block_seq: int | None = None
    merkle_block_hash: str | None = None
    for row in rows:
        if row.status == STATUS_COMPLETED:
            completed += 1
        elif row.status == STATUS_PENDING:
            pending += 1
        elif row.status == STATUS_FAILED:
            failed += 1
        elif row.status == STATUS_DEAD_LETTER:
            dead_letter += 1
        entry: dict[str, Any] = {
            "id": row.id,
            "media_kind": row.media_kind,
            "target_ref": row.target_ref,
            "status": row.status,
            "attempts": int(row.attempts or 0),
            "max_attempts": int(row.max_attempts or DEFAULT_MAX_ATTEMPTS),
            "last_error": row.last_error,
            "next_attempt_at": _iso(row.next_attempt_at),
            "completed_at": _iso(row.completed_at),
        }
        if row.media_kind == "merkle_append" and row.payload_json:
            try:
                parsed = _parse_payload(row.payload_json)
            except CleanupOutboxError:
                parsed = {}
            seq = parsed.get("merkle_block_seq")
            bhash = parsed.get("merkle_block_hash")
            if seq is not None:
                entry["merkle_block_seq"] = int(seq)
                if row.status == STATUS_COMPLETED:
                    merkle_block_seq = int(seq)
            if bhash is not None:
                entry["merkle_block_hash"] = str(bhash)
                if row.status == STATUS_COMPLETED:
                    merkle_block_hash = str(bhash)
        serialized.append(entry)

    total = len(rows)
    return {
        "total": total,
        "completed": completed,
        "pending": pending,
        "failed": failed,
        "dead_letter": dead_letter,
        "all_completed": (pending == 0 and failed == 0 and dead_letter == 0 and completed == total),
        "merkle_block_seq": merkle_block_seq,
        "merkle_block_hash": merkle_block_hash,
        "items": serialized,
    }


async def cleanup_summary_for_action(
    session: AsyncSession,
    action_request_id: int,
) -> dict[str, Any]:
    """Return exact per-object cleanup completion state for a FootageChangeRequest."""
    rows = list(
        (
            await session.execute(
                select(CleanupOutboxItem)
                .where(CleanupOutboxItem.action_request_id == int(action_request_id))
                .order_by(CleanupOutboxItem.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return summarize_cleanup_items(rows)


async def cleanup_summary_for_items(
    session: AsyncSession,
    item_ids: Sequence[int],
) -> dict[str, Any]:
    """Return exact per-object cleanup completion state for a specific set of item IDs."""
    ids = [int(i) for i in item_ids]
    if not ids:
        return summarize_cleanup_items([])
    rows = list(
        (
            await session.execute(
                select(CleanupOutboxItem)
                .where(CleanupOutboxItem.id.in_(ids))
                .order_by(CleanupOutboxItem.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return summarize_cleanup_items(rows)


async def outbox_health_counts(session: AsyncSession) -> dict[str, int]:
    """Return pending/failed/dead_letter counts for health and metrics telemetry."""
    counts = {
        STATUS_PENDING: 0,
        STATUS_FAILED: 0,
        STATUS_DEAD_LETTER: 0,
    }
    rows = (
        await session.execute(
            select(CleanupOutboxItem.status, func.count(CleanupOutboxItem.id))
            .where(CleanupOutboxItem.status.in_(tuple(counts.keys())))
            .group_by(CleanupOutboxItem.status)
        )
    ).all()
    for status_name, count in rows:
        if status_name in counts:
            counts[status_name] = int(count or 0)
    return counts


async def reconcile_cleanup_outbox(
    engine: AsyncEngine,
    config: SentinelConfig,
    *,
    limit: int = 100,
    now: datetime | None = None,
) -> dict[str, int]:
    """Periodic maintenance reconciliation pass over due cleanup outbox items."""
    async for session in get_session(engine):
        summary = await process_cleanup_outbox(
            session,
            config=config,
            limit=limit,
            now=now,
        )
        await session.commit()
        if summary["processed"]:
            logger.info("Cleanup outbox reconciliation pass: %s", summary)
        return summary
    return {"processed": 0, "completed": 0, "failed": 0, "dead_letter": 0}
