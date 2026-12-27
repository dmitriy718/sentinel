"""Recovery actions — disk cleanup, memory relief, thermal management."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json
import logging
import os
import shutil
import sqlite3
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("sentinel.watchdog.recovery")

_BACKUP_MANIFEST = "manifest.json"
_BACKUP_SCHEMA_VERSION = 1
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_BACKUP_FILES = 100
_MAX_SECRET_BYTES = 1024 * 1024


class BackupValidationError(RuntimeError):
    """Raised when a backup cannot be trusted for restoration."""


def _folder_date(file_path: Path, root: Path) -> datetime | None:
    """Return the innermost ``YYYY-MM-DD`` recording-date folder for a clip, if any."""
    for part in reversed(file_path.relative_to(root).parts[:-1]):
        try:
            return datetime.strptime(part, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _safe_unlink_within_root(file_path: Path, root: Path) -> bool:
    """Unlink ``file_path`` only if it is not a symlink and stays within ``root``."""
    if file_path.is_symlink():
        raise OSError(f"Refusing to unlink symlink: {file_path.name}")
    resolved_root = root.resolve()
    resolved_file = file_path.resolve()
    if resolved_file == resolved_root or not resolved_file.is_relative_to(resolved_root):
        raise OSError(f"Refusing to unlink path outside root: {file_path.name}")
    file_path.unlink()
    return True


def _prune_empty_dirs(clips_path: Path) -> None:
    for dir_path in sorted(clips_path.rglob("*"), reverse=True):
        if dir_path.is_dir():
            try:
                dir_path.rmdir()  # Only removes if empty
            except OSError:
                pass


def _infer_clip_tenant_and_root(
    file_path: Path,
    clips_path: Path,
    *,
    tenant_id: int | None,
    clips_root: str | None,
) -> tuple[int | None, str]:
    resolved_dir = clips_path.resolve()
    if tenant_id is not None:
        root = str(Path(clips_root).resolve()) if clips_root else str(resolved_dir.parent)
        return int(tenant_id), root
    if resolved_dir.name.isdigit():
        root = str(Path(clips_root).resolve()) if clips_root else str(resolved_dir.parent)
        return int(resolved_dir.name), root
    rel_parts = file_path.resolve().relative_to(resolved_dir).parts
    if rel_parts and rel_parts[0].isdigit():
        root = str(Path(clips_root).resolve()) if clips_root else str(resolved_dir)
        return int(rel_parts[0]), root
    return None, str(Path(clips_root).resolve()) if clips_root else str(resolved_dir)


def _find_expired_clips(
    clips_dir: str,
    retention_days: int = 30,
    preserve_escalated: bool = True,
    protected_paths: set[str] | None = None,
) -> tuple[list[Path], list[dict[str, Any]], int]:
    """Scan ``clips_dir`` and return ``(expired_files, failed_files, effective_days)``."""
    from sentinel.footage.policy import RETENTION_MIN_DAYS

    clips_path = Path(clips_dir)
    effective_days = max(int(retention_days), RETENTION_MIN_DAYS)
    if not clips_path.exists() or clips_path.is_symlink():
        return [], [], effective_days

    protected = {
        Path(value).resolve()
        for value in (protected_paths or set())
    }
    cutoff = datetime.now(timezone.utc) - timedelta(days=effective_days)
    cutoff_ts = cutoff.timestamp()
    # A recording-date folder covers a whole UTC day; only expire it once the
    # entire day is past the cutoff.
    cutoff_day = cutoff.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)

    expired: list[Path] = []
    failed_files: list[dict[str, Any]] = []

    for file_path in clips_path.rglob("*"):
        if file_path.is_symlink() or not file_path.is_file():
            continue
        relative_parts = file_path.relative_to(clips_path).parts
        if relative_parts and relative_parts[0] == "faces":
            continue
        if any(
            (clips_path.joinpath(*relative_parts[: i + 1])).is_symlink()
            for i in range(len(relative_parts) - 1)
        ):
            continue

        if preserve_escalated and "escalated" in file_path.parts:
            continue
        if file_path.resolve() in protected:
            continue

        try:
            if file_path.stat().st_mtime >= cutoff_ts:
                continue
            folder_day = _folder_date(file_path, clips_path)
            if folder_day is not None and folder_day > cutoff_day:
                continue
            expired.append(file_path)
        except OSError as e:
            logger.warning("Failed to inspect %s during retention scan: %s", file_path, e)
            failed_files.append({"path": str(file_path), "error": f"{type(e).__name__}: {e}"})

    return expired, failed_files, effective_days


def _find_emergency_candidates(
    clips_dir: str,
    protected_paths: set[str] | None = None,
) -> tuple[list[tuple[float, Path]], list[dict[str, Any]]]:
    clips_path = Path(clips_dir)
    if not clips_path.exists() or clips_path.is_symlink():
        return [], []

    protected = {
        Path(value).resolve()
        for value in (protected_paths or set())
    }
    files: list[tuple[float, Path]] = []
    failed_files: list[dict[str, Any]] = []
    for file_path in clips_path.rglob("*"):
        if file_path.is_symlink() or not file_path.is_file():
            continue
        relative_parts = file_path.relative_to(clips_path).parts
        if relative_parts and relative_parts[0] == "faces":
            continue
        if any(
            (clips_path.joinpath(*relative_parts[: i + 1])).is_symlink()
            for i in range(len(relative_parts) - 1)
        ):
            continue
        if (
            file_path.suffix in (".mp4", ".jpg")
            and "escalated" not in file_path.parts
            and file_path.resolve() not in protected
        ):
            try:
                files.append((file_path.stat().st_mtime, file_path))
            except OSError as e:
                logger.warning("Emergency cleanup: failed to stat %s: %s", file_path, e)
                failed_files.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )

    files.sort()  # oldest first
    return files, failed_files


@asynccontextmanager
async def _open_async_session(db_session: Any = None, session_factory: Any = None):
    if db_session is not None:
        yield db_session, False
        return
    if session_factory is None:
        yield None, False
        return
    resource = session_factory()
    if hasattr(resource, "__aenter__"):
        async with resource as sess:
            yield sess, True
        return
    if hasattr(resource, "__aiter__"):
        try:
            async for sess in resource:
                yield sess, True
                return
        finally:
            if hasattr(resource, "aclose"):
                await resource.aclose()
        return
    if inspect.isawaitable(resource):
        sess = await resource
        yield sess, True
        return
    yield resource, True


@contextmanager
def _open_sync_session(db_session: Any = None, session_factory: Any = None):
    if db_session is not None:
        yield db_session, False
        return
    if session_factory is None:
        yield None, False
        return
    resource = session_factory()
    if hasattr(resource, "__enter__"):
        with resource as sess:
            yield sess, True
        return
    yield resource, True


def _is_async_session_arg(db_session: Any, session_factory: Any) -> bool:
    from sqlalchemy.ext.asyncio import AsyncSession

    if isinstance(db_session, AsyncSession):
        return True
    return session_factory is not None and (
        inspect.iscoroutinefunction(session_factory)
        or inspect.isasyncgenfunction(session_factory)
    )


def _enqueue_and_process_clips_sync(
    session: Any,
    candidates: list[tuple[int, str, Path]],
    *,
    source: str,
    process_outbox: bool,
    owns_session: bool,
) -> tuple[int, int, list[dict[str, Any]], list[int]]:
    from sentinel.models.outbox import CleanupOutboxItem
    from sentinel.storage.cleanup_outbox import (
        DEFAULT_MAX_ATTEMPTS,
        STATUS_COMPLETED,
        STATUS_DEAD_LETTER,
        STATUS_FAILED,
        STATUS_PENDING,
        compute_next_attempt_at,
    )

    now = datetime.now(timezone.utc)
    rows: list[tuple[CleanupOutboxItem, Path]] = []
    for tid, root_dir, file_path in candidates:
        resolved = file_path.resolve()
        row = CleanupOutboxItem(
            tenant_id=int(tid),
            action_request_id=None,
            media_kind="clip",
            target_ref=str(resolved),
            payload_json=json.dumps(
                {"clips_dir": root_dir, "source": source},
                sort_keys=True,
                separators=(",", ":"),
            ),
            status=STATUS_PENDING,
            attempts=0,
            max_attempts=DEFAULT_MAX_ATTEMPTS,
            next_attempt_at=None,
            last_error=None,
            created_at=now,
            updated_at=now,
            completed_at=None,
        )
        session.add(row)
        rows.append((row, resolved))

    if rows:
        session.flush()

    deleted = 0
    failed_files: list[dict[str, Any]] = []
    if process_outbox:
        for row, resolved in rows:
            row.attempts = int(row.attempts or 0) + 1
            row.updated_at = now
            try:
                try:
                    resolved.unlink()
                except FileNotFoundError:
                    pass
            except OSError as exc:
                err_msg = f"{type(exc).__name__}: {exc}"[:1000]
                row.last_error = err_msg
                max_attempts = max(1, int(row.max_attempts or DEFAULT_MAX_ATTEMPTS))
                if row.attempts >= max_attempts:
                    row.status = STATUS_DEAD_LETTER
                    row.next_attempt_at = None
                else:
                    row.status = STATUS_FAILED
                    row.next_attempt_at = compute_next_attempt_at(row.attempts, now)
                logger.warning("Cleanup outbox item %s (%s) failed: %s", row.id, resolved, err_msg)
                failed_files.append(
                    {
                        "path": str(resolved),
                        "error": err_msg,
                        "outbox_item_id": row.id,
                        "status": row.status,
                    }
                )
            else:
                row.status = STATUS_COMPLETED
                row.completed_at = now
                row.next_attempt_at = None
                row.last_error = None
                deleted += 1
        if rows:
            session.flush()

    if owns_session and rows:
        session.commit()

    return deleted, len(rows), failed_files, [row.id for row, _ in rows]


async def cleanup_old_clips_async(
    clips_dir: str,
    retention_days: int = 30,
    preserve_escalated: bool = True,
    protected_paths: set[str] | None = None,
    *,
    db_session: Any = None,
    session_factory: Any = None,
    tenant_id: int | None = None,
    clips_root: str | None = None,
    config: Any = None,
    process_outbox: bool = True,
) -> dict[str, Any]:
    """Delete expired clips via ``cleanup_outbox`` when a DB session is provided.

    Falls back to direct ``unlink()`` ONLY when neither ``db_session`` nor
    ``session_factory`` is available. Always returns ``failed_files`` and
    ``failed_count`` so ``OSError`` failures are never silently dropped.
    """
    clips_path = Path(clips_dir)
    expired, failed_files, effective_days = await asyncio.to_thread(
        _find_expired_clips,
        clips_dir,
        retention_days,
        preserve_escalated,
        protected_paths,
    )

    if not expired:
        return {
            "deleted": 0,
            "enqueued": 0,
            "failed_count": len(failed_files),
            "failed_files": failed_files,
            "outbox_item_ids": [],
            "used_outbox": db_session is not None or session_factory is not None,
        }

    if db_session is not None or session_factory is not None:
        from sentinel.storage.cleanup_outbox import (
            STATUS_COMPLETED,
            enqueue_cleanup_items,
            process_cleanup_outbox,
        )

        grouped: dict[int, list[dict[str, Any]]] = {}
        fallback_direct: list[Path] = []
        for file_path in expired:
            resolved_tid, root_dir = _infer_clip_tenant_and_root(
                file_path,
                clips_path,
                tenant_id=tenant_id,
                clips_root=clips_root,
            )
            if resolved_tid is None:
                fallback_direct.append(file_path)
                continue
            grouped.setdefault(resolved_tid, []).append(
                {
                    "media_kind": "clip",
                    "target_ref": str(file_path.resolve()),
                    "payload_json": {
                        "clips_dir": root_dir,
                        "source": "retention",
                    },
                }
            )

        deleted = 0
        enqueued_rows: list[Any] = []
        async with _open_async_session(db_session, session_factory) as (session, owns_session):
            if session is not None and grouped:
                for tid, items in grouped.items():
                    rows = await enqueue_cleanup_items(
                        session,
                        tenant_id=tid,
                        items=items,
                    )
                    enqueued_rows.extend(rows)

                if process_outbox and enqueued_rows:
                    await process_cleanup_outbox(
                        session,
                        config=config,
                        item_ids=[row.id for row in enqueued_rows],
                        limit=max(100, len(enqueued_rows) + 10),
                    )
                    for row in enqueued_rows:
                        if row.status == STATUS_COMPLETED:
                            deleted += 1
                        else:
                            failed_files.append(
                                {
                                    "path": row.target_ref,
                                    "error": row.last_error or row.status,
                                    "outbox_item_id": row.id,
                                    "status": row.status,
                                }
                            )
                if owns_session:
                    await session.commit()
            else:
                fallback_direct.extend(expired)

        for file_path in fallback_direct:
            try:
                _safe_unlink_within_root(file_path, clips_path)
                deleted += 1
            except OSError as e:
                logger.warning("Failed to delete %s: %s", file_path, e)
                failed_files.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )

        if deleted > 0:
            logger.info(
                "Retention cleanup: deleted %s files older than %s days",
                deleted,
                effective_days,
            )
            await asyncio.to_thread(_prune_empty_dirs, clips_path)

        return {
            "deleted": deleted,
            "enqueued": len(enqueued_rows),
            "failed_count": len(failed_files),
            "failed_files": failed_files,
            "outbox_item_ids": [row.id for row in enqueued_rows],
            "used_outbox": bool(enqueued_rows),
        }

    # Direct unlink fallback when no DB session is available.
    deleted = 0

    def _unlink_direct() -> tuple[int, list[dict[str, Any]]]:
        local_deleted = 0
        local_failed: list[dict[str, Any]] = []
        for file_path in expired:
            try:
                _safe_unlink_within_root(file_path, clips_path)
                local_deleted += 1
            except OSError as e:
                logger.warning("Failed to delete %s: %s", file_path, e)
                local_failed.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )
        _prune_empty_dirs(clips_path)
        return local_deleted, local_failed

    deleted, direct_failed = await asyncio.to_thread(_unlink_direct)
    failed_files.extend(direct_failed)
    if deleted > 0:
        logger.info(
            "Retention cleanup: deleted %s files older than %s days",
            deleted,
            effective_days,
        )
    return {
        "deleted": deleted,
        "enqueued": 0,
        "failed_count": len(failed_files),
        "failed_files": failed_files,
        "outbox_item_ids": [],
        "used_outbox": False,
    }


def cleanup_old_clips(
    clips_dir: str,
    retention_days: int = 30,
    preserve_escalated: bool = True,
    protected_paths: set[str] | None = None,
    *,
    db_session: Any = None,
    session_factory: Any = None,
    tenant_id: int | None = None,
    clips_root: str | None = None,
    process_outbox: bool = True,
    return_details: bool = False,
) -> int | dict[str, Any]:
    """Delete clips older than retention period.

    Hardened against manipulation of the inputs it reads:
    - ``retention_days`` is clamped to the 7-day evidence floor.
    - Symlinks and non-regular files are never followed or deleted.
    - Face enrollment images (``faces/``) are not footage and are skipped.
    - A file is old only if both its mtime and its recording-date folder are
      older than the cutoff, so touching mtime alone cannot expire footage.

    When ``db_session`` or ``session_factory`` is provided, deletions are
    enqueued through ``cleanup_outbox`` (recording per-file errors and retries)
    and a result dict containing ``deleted``, ``enqueued``, ``failed_count``,
    and ``failed_files`` is returned. Direct ``unlink()`` is used as a fallback
    only when no DB session is available; pass ``return_details=True`` to
    receive the full result dictionary with ``failed_files`` / ``failed_count``.
    """
    if _is_async_session_arg(db_session, session_factory):
        return asyncio.run(
            cleanup_old_clips_async(
                clips_dir,
                retention_days,
                preserve_escalated,
                protected_paths,
                db_session=db_session,
                session_factory=session_factory,
                tenant_id=tenant_id,
                clips_root=clips_root,
                process_outbox=process_outbox,
            )
        )

    clips_path = Path(clips_dir)
    expired, failed_files, effective_days = _find_expired_clips(
        clips_dir,
        retention_days,
        preserve_escalated,
        protected_paths,
    )

    if db_session is not None or session_factory is not None:
        outbox_candidates: list[tuple[int, str, Path]] = []
        fallback_direct: list[Path] = []
        for file_path in expired:
            resolved_tid, root_dir = _infer_clip_tenant_and_root(
                file_path,
                clips_path,
                tenant_id=tenant_id,
                clips_root=clips_root,
            )
            if resolved_tid is None:
                fallback_direct.append(file_path)
            else:
                outbox_candidates.append((resolved_tid, root_dir, file_path))

        deleted = 0
        enqueued_count = 0
        outbox_ids: list[int] = []
        if outbox_candidates:
            with _open_sync_session(db_session, session_factory) as (session, owns_session):
                if session is not None:
                    (
                        outbox_deleted,
                        enqueued_count,
                        outbox_failed,
                        outbox_ids,
                    ) = _enqueue_and_process_clips_sync(
                        session,
                        outbox_candidates,
                        source="retention",
                        process_outbox=process_outbox,
                        owns_session=owns_session,
                    )
                    deleted += outbox_deleted
                    failed_files.extend(outbox_failed)
                else:
                    fallback_direct.extend(fp for _, _, fp in outbox_candidates)

        for file_path in fallback_direct:
            try:
                _safe_unlink_within_root(file_path, clips_path)
                deleted += 1
            except OSError as e:
                logger.warning("Failed to delete %s: %s", file_path, e)
                failed_files.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )

        if deleted > 0:
            logger.info(
                "Retention cleanup: deleted %s files older than %s days",
                deleted,
                effective_days,
            )
            _prune_empty_dirs(clips_path)

        return {
            "deleted": deleted,
            "enqueued": enqueued_count,
            "failed_count": len(failed_files),
            "failed_files": failed_files,
            "outbox_item_ids": outbox_ids,
            "used_outbox": enqueued_count > 0,
        }

    # Direct unlink fallback ONLY when no DB session is available.
    deleted = 0
    for file_path in expired:
        try:
            _safe_unlink_within_root(file_path, clips_path)
            deleted += 1
        except OSError as e:
            logger.warning("Failed to delete %s: %s", file_path, e)
            failed_files.append(
                {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
            )

    if deleted > 0:
        logger.info(
            "Retention cleanup: deleted %s files older than %s days",
            deleted,
            effective_days,
        )

    if clips_path.exists() and not clips_path.is_symlink():
        _prune_empty_dirs(clips_path)

    if return_details:
        return {
            "deleted": deleted,
            "enqueued": 0,
            "failed_count": len(failed_files),
            "failed_files": failed_files,
            "outbox_item_ids": [],
            "used_outbox": False,
        }
    return deleted


async def emergency_cleanup_async(
    clips_dir: str,
    target_free_percent: float = 20.0,
    protected_paths: set[str] | None = None,
    *,
    db_session: Any = None,
    session_factory: Any = None,
    tenant_id: int | None = None,
    clips_root: str | None = None,
    config: Any = None,
    process_outbox: bool = True,
) -> dict[str, Any]:
    """Async emergency disk cleanup routing through ``cleanup_outbox`` when DB is available."""
    import psutil

    clips_path = Path(clips_dir)
    if not clips_path.exists() or clips_path.is_symlink():
        return {
            "deleted": 0,
            "enqueued": 0,
            "failed_count": 0,
            "failed_files": [],
            "outbox_item_ids": [],
            "used_outbox": db_session is not None or session_factory is not None,
        }

    files, failed_files = await asyncio.to_thread(
        _find_emergency_candidates, clips_dir, protected_paths
    )
    deleted = 0
    enqueued_ids: list[int] = []
    used_outbox = False

    if db_session is not None or session_factory is not None:
        from sentinel.storage.cleanup_outbox import (
            STATUS_COMPLETED,
            enqueue_cleanup_items,
            process_cleanup_outbox,
        )

        async with _open_async_session(db_session, session_factory) as (session, owns_session):
            for _mtime, file_path in files:
                disk = psutil.disk_usage(clips_dir)
                free_percent = 100 - disk.percent
                if free_percent >= target_free_percent:
                    break
                resolved_tid, root_dir = _infer_clip_tenant_and_root(
                    file_path,
                    clips_path,
                    tenant_id=tenant_id,
                    clips_root=clips_root,
                )
                if session is not None and resolved_tid is not None:
                    used_outbox = True
                    rows = await enqueue_cleanup_items(
                        session,
                        tenant_id=resolved_tid,
                        items=[
                            {
                                "media_kind": "clip",
                                "target_ref": str(file_path.resolve()),
                                "payload_json": {
                                    "clips_dir": root_dir,
                                    "source": "emergency_cleanup",
                                },
                            }
                        ],
                    )
                    enqueued_ids.extend(row.id for row in rows)
                    if process_outbox:
                        await process_cleanup_outbox(
                            session,
                            config=config,
                            item_ids=[row.id for row in rows],
                            limit=10,
                        )
                        for row in rows:
                            if row.status == STATUS_COMPLETED:
                                deleted += 1
                            else:
                                failed_files.append(
                                    {
                                        "path": row.target_ref,
                                        "error": row.last_error or row.status,
                                        "outbox_item_id": row.id,
                                        "status": row.status,
                                    }
                                )
                else:
                    try:
                        _safe_unlink_within_root(file_path, clips_path)
                        deleted += 1
                    except OSError as e:
                        logger.warning(
                            "Emergency cleanup: failed to delete %s: %s", file_path, e
                        )
                        failed_files.append(
                            {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                        )
            if owns_session and session is not None and enqueued_ids:
                await session.commit()
    else:
        for _mtime, file_path in files:
            disk = psutil.disk_usage(clips_dir)
            free_percent = 100 - disk.percent
            if free_percent >= target_free_percent:
                break
            try:
                _safe_unlink_within_root(file_path, clips_path)
                deleted += 1
            except OSError as e:
                logger.warning("Emergency cleanup: failed to delete %s: %s", file_path, e)
                failed_files.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )

    if deleted > 0:
        logger.warning("Emergency cleanup: deleted %s files to free disk space", deleted)

    return {
        "deleted": deleted,
        "enqueued": len(enqueued_ids),
        "failed_count": len(failed_files),
        "failed_files": failed_files,
        "outbox_item_ids": enqueued_ids,
        "used_outbox": used_outbox,
    }


def emergency_cleanup(
    clips_dir: str,
    target_free_percent: float = 20.0,
    protected_paths: set[str] | None = None,
    *,
    db_session: Any = None,
    session_factory: Any = None,
    tenant_id: int | None = None,
    clips_root: str | None = None,
    process_outbox: bool = True,
) -> dict[str, Any]:
    """Emergency disk cleanup — delete oldest reviewed clips first.

    Uses ``cleanup_outbox`` when ``db_session`` or ``session_factory`` is
    provided, falling back to direct ``unlink()`` only when no DB session is
    available (e.g. emergency disk-full recovery without DB). Always returns
    a result dictionary with ``failed_files`` and ``failed_count``.
    """
    if _is_async_session_arg(db_session, session_factory):
        return asyncio.run(
            emergency_cleanup_async(
                clips_dir,
                target_free_percent,
                protected_paths,
                db_session=db_session,
                session_factory=session_factory,
                tenant_id=tenant_id,
                clips_root=clips_root,
                process_outbox=process_outbox,
            )
        )

    import psutil

    clips_path = Path(clips_dir)
    if not clips_path.exists() or clips_path.is_symlink():
        return {
            "deleted": 0,
            "enqueued": 0,
            "failed_count": 0,
            "failed_files": [],
            "outbox_item_ids": [],
            "used_outbox": False,
        }

    files, failed_files = _find_emergency_candidates(clips_dir, protected_paths)
    deleted = 0
    enqueued_count = 0
    outbox_ids: list[int] = []
    used_outbox = False

    if db_session is not None or session_factory is not None:
        with _open_sync_session(db_session, session_factory) as (session, owns_session):
            for _mtime, file_path in files:
                disk = psutil.disk_usage(clips_dir)
                free_percent = 100 - disk.percent
                if free_percent >= target_free_percent:
                    break
                resolved_tid, root_dir = _infer_clip_tenant_and_root(
                    file_path,
                    clips_path,
                    tenant_id=tenant_id,
                    clips_root=clips_root,
                )
                if session is not None and resolved_tid is not None:
                    used_outbox = True
                    (
                        item_deleted,
                        item_enqueued,
                        item_failed,
                        item_ids,
                    ) = _enqueue_and_process_clips_sync(
                        session,
                        [(resolved_tid, root_dir, file_path)],
                        source="emergency_cleanup",
                        process_outbox=process_outbox,
                        owns_session=False,
                    )
                    deleted += item_deleted
                    enqueued_count += item_enqueued
                    failed_files.extend(item_failed)
                    outbox_ids.extend(item_ids)
                else:
                    try:
                        _safe_unlink_within_root(file_path, clips_path)
                        deleted += 1
                    except OSError as e:
                        logger.warning(
                            "Emergency cleanup: failed to delete %s: %s", file_path, e
                        )
                        failed_files.append(
                            {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                        )
            if owns_session and session is not None and outbox_ids:
                session.commit()
    else:
        for _mtime, file_path in files:
            disk = psutil.disk_usage(clips_dir)
            free_percent = 100 - disk.percent
            if free_percent >= target_free_percent:
                break

            try:
                _safe_unlink_within_root(file_path, clips_path)
                deleted += 1
            except OSError as e:
                logger.warning("Emergency cleanup: failed to delete %s: %s", file_path, e)
                failed_files.append(
                    {"path": str(file_path), "error": f"{type(e).__name__}: {e}"}
                )

    if deleted > 0:
        logger.warning("Emergency cleanup: deleted %s files to free disk space", deleted)

    return {
        "deleted": deleted,
        "enqueued": enqueued_count,
        "failed_count": len(failed_files),
        "failed_files": failed_files,
        "outbox_item_ids": outbox_ids,
        "used_outbox": used_outbox,
    }


def create_backup(
    data_dir: str = "/mnt/sentinel-data",
    max_backups: int = 7,
) -> str | None:
    """Create a checksummed backup of the database, config, and local keys.

    Args:
        data_dir: Sentinel data directory.
        max_backups: Maximum number of backup sets to keep.

    Returns:
        Path to backup directory, or None if failed.
    """
    data_path = Path(data_dir)
    backup_dir = data_path / "backups"
    created_at = datetime.now(timezone.utc)
    backup_name = created_at.strftime("%Y-%m-%dT%H%M%SZ")
    backup_path = backup_dir / backup_name
    staging_path = backup_dir / f".{backup_name}.{os.getpid()}.tmp"

    try:
        backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        _set_private_mode(backup_dir, directory=True)
        if staging_path.exists():
            shutil.rmtree(staging_path)
        staging_path.mkdir(parents=True, exist_ok=False, mode=0o700)
        _set_private_mode(staging_path, directory=True)

        # Use SQLite's online backup API so WAL transactions are captured
        # consistently instead of copying a live database file.
        db_path = data_path / "analytics" / "sentinel.db"
        if db_path.exists():
            destination = staging_path / "sentinel.db"
            temporary = staging_path / "sentinel.db.tmp"
            temporary.unlink(missing_ok=True)
            source_db = None
            destination_db = None
            try:
                source_db = sqlite3.connect(db_path)
                destination_db = sqlite3.connect(temporary)
                source_db.backup(destination_db)
            except sqlite3.DatabaseError:
                # A corrupt or non-SQLite file is still valuable forensic
                # evidence. Copy it byte-for-byte after releasing handles.
                if destination_db is not None:
                    destination_db.close()
                    destination_db = None
                if source_db is not None:
                    source_db.close()
                    source_db = None
                temporary.unlink(missing_ok=True)
                shutil.copy2(db_path, temporary)
            finally:
                if destination_db is not None:
                    destination_db.close()
                if source_db is not None:
                    source_db.close()
            os.replace(temporary, destination)
            _set_private_mode(destination)

        # Backup config
        from sentinel.utils.config_file import get_config_path

        config_src = get_config_path()
        if config_src.exists():
            config_destination = staging_path / "sentinel.yaml"
            shutil.copy2(config_src, config_destination)
            _set_private_mode(config_destination)

        # The database can contain encrypted camera and notification values.
        # Restoring it without the matching local keys makes those records
        # unrecoverable, so include only bounded regular files from secrets/.
        secrets_src = data_path / "secrets"
        if secrets_src.is_dir():
            secrets_destination = staging_path / "secrets"
            secrets_destination.mkdir(mode=0o700)
            _set_private_mode(secrets_destination, directory=True)
            for source in sorted(secrets_src.iterdir()):
                if source.is_symlink():
                    continue
                if source.is_file():
                    if source.stat().st_size > _MAX_SECRET_BYTES:
                        raise ValueError(
                            f"Secret file exceeds {_MAX_SECRET_BYTES} bytes: {source.name}"
                        )
                    destination = secrets_destination / source.name
                    shutil.copy2(source, destination, follow_symlinks=False)
                    _set_private_mode(destination)
                elif source.is_dir() and source.name == "key_vault":
                    kv_dest = secrets_destination / "key_vault"
                    kv_dest.mkdir(mode=0o700)
                    _set_private_mode(kv_dest, directory=True)
                    for kv_file in sorted(source.iterdir()):
                        if kv_file.is_symlink() or not kv_file.is_file():
                            continue
                        if kv_file.stat().st_size > _MAX_SECRET_BYTES:
                            raise ValueError(
                                f"KeyVault file exceeds {_MAX_SECRET_BYTES} bytes: {kv_file.name}"
                            )
                        dest_file = kv_dest / kv_file.name
                        shutil.copy2(kv_file, dest_file, follow_symlinks=False)
                        _set_private_mode(dest_file)

        files = {
            path.relative_to(staging_path).as_posix(): _sha256_file(path)
            for path in sorted(staging_path.rglob("*"))
            if path.is_file() and path.name != _BACKUP_MANIFEST
        }
        manifest = {
            "schema_version": _BACKUP_SCHEMA_VERSION,
            "sentinel_version": _sentinel_version(),
            "created_at": created_at.isoformat(),
            "files": files,
        }
        manifest_path = staging_path / _BACKUP_MANIFEST
        manifest_temporary = staging_path / f"{_BACKUP_MANIFEST}.tmp"
        manifest_temporary.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(manifest_temporary, manifest_path)
        _set_private_mode(manifest_path)

        os.replace(staging_path, backup_path)
        logger.info("Backup created: %s", backup_path)

        # Prune old backups
        backups = sorted(
            [d for d in backup_dir.iterdir() if d.is_dir() and not d.name.startswith(".")],
            key=lambda d: d.name,
        )
        while len(backups) > max_backups:
            old = backups.pop(0)
            if old.resolve().is_relative_to(backup_dir.resolve()):
                shutil.rmtree(old)
            logger.info("Pruned old backup: %s", old)

        return str(backup_path)

    except Exception as e:
        shutil.rmtree(staging_path, ignore_errors=True)
        logger.error("Backup failed: %s", e)
        return None


def verify_backup(backup_path: str | Path) -> dict:
    """Verify backup paths, checksums, and SQLite integrity."""
    root = Path(backup_path).resolve()
    manifest_path = root / _BACKUP_MANIFEST
    if not root.is_dir() or not manifest_path.is_file():
        raise BackupValidationError("Backup manifest is missing")
    if manifest_path.stat().st_size > _MAX_MANIFEST_BYTES:
        raise BackupValidationError("Backup manifest is too large")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BackupValidationError("Backup manifest is invalid") from exc
    if manifest.get("schema_version") != _BACKUP_SCHEMA_VERSION:
        raise BackupValidationError("Backup schema version is unsupported")
    files = manifest.get("files")
    if not isinstance(files, dict) or not 1 <= len(files) <= _MAX_BACKUP_FILES:
        raise BackupValidationError("Backup file inventory is invalid")

    for relative_name, expected_digest in files.items():
        if not isinstance(relative_name, str) or not isinstance(expected_digest, str):
            raise BackupValidationError("Backup file entry is invalid")
        source = _safe_backup_member(root, relative_name)
        if not source.is_file() or source.is_symlink():
            raise BackupValidationError(f"Backup file is missing: {relative_name}")
        observed_digest = _sha256_file(source)
        if not hmac.compare_digest(observed_digest, expected_digest.lower()):
            raise BackupValidationError(
                f"Backup checksum mismatch: {relative_name}"
            )

    database = root / "sentinel.db"
    if "sentinel.db" not in files or not database.is_file():
        raise BackupValidationError("Backup database is missing")
    _verify_sqlite_database(database)
    return manifest


def restore_backup(
    backup_path: str | Path,
    data_dir: str | Path,
) -> dict[str, str | int]:
    """Restore a verified database and local keys while all services are stopped.

    This function intentionally does not restore ``sentinel.yaml`` because
    appliance configuration may be a read-only deployment mount. The verified
    copy remains in the backup set for an operator-controlled restore.
    """
    root = Path(backup_path).resolve()
    manifest = verify_backup(root)
    data_root = Path(data_dir).resolve()
    analytics_dir = data_root / "analytics"
    secrets_dir = data_root / "secrets"
    analytics_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    secrets_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    _set_private_mode(analytics_dir, directory=True)
    _set_private_mode(secrets_dir, directory=True)

    database_destination = analytics_dir / "sentinel.db"
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    recovery_copy = analytics_dir / f"sentinel.db.pre-restore-{timestamp}"
    if database_destination.is_file():
        _copy_sqlite_database(database_destination, recovery_copy)
        _set_private_mode(recovery_copy)

    # Back up existing secrets/ and key_vault/ alongside the pre-restore DB.
    secrets_backup_dir = data_root / f"secrets.pre-restore-{timestamp}"
    if secrets_dir.is_dir():
        if secrets_backup_dir.exists():
            shutil.rmtree(secrets_backup_dir)
        secrets_backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _set_private_mode(secrets_backup_dir, directory=True)
        for src in sorted(secrets_dir.iterdir()):
            if src.is_symlink():
                continue
            if src.is_file():
                dst = secrets_backup_dir / src.name
                shutil.copy2(src, dst, follow_symlinks=False)
                _set_private_mode(dst)
            elif src.is_dir() and src.name == "key_vault":
                kv_bkp = secrets_backup_dir / "key_vault"
                kv_bkp.mkdir(mode=0o700, exist_ok=True)
                _set_private_mode(kv_bkp, directory=True)
                for kv_file in sorted(src.iterdir()):
                    if kv_file.is_symlink() or not kv_file.is_file():
                        continue
                    dst = kv_bkp / kv_file.name
                    shutil.copy2(kv_file, dst, follow_symlinks=False)
                    _set_private_mode(dst)

    staged: list[tuple[Path, Path]] = []
    replaced: list[tuple[Path, Path | None]] = []
    quarantined_sidecars: list[tuple[Path, Path]] = []
    try:
        database_staging = analytics_dir / ".sentinel.db.restore.tmp"
        shutil.copy2(root / "sentinel.db", database_staging)
        _verify_sqlite_database(database_staging)
        _set_private_mode(database_staging)
        staged.append((database_staging, database_destination))

        for relative_name in sorted(manifest["files"]):
            if not relative_name.startswith("secrets/"):
                continue
            source = _safe_backup_member(root, relative_name)
            rel_sub = Path(relative_name).relative_to("secrets")
            if len(rel_sub.parts) == 1:
                dest_dir = secrets_dir
            elif len(rel_sub.parts) == 2 and rel_sub.parts[0] == "key_vault":
                dest_dir = secrets_dir / "key_vault"
                dest_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                _set_private_mode(dest_dir, directory=True)
            else:
                raise ValueError(f"Unsupported secrets member path: {relative_name}")
            destination = dest_dir / rel_sub.name
            temporary = dest_dir / f".{destination.name}.restore.tmp"
            shutil.copy2(source, temporary, follow_symlinks=False)
            _set_private_mode(temporary)
            staged.append((temporary, destination))

        # Quarantine stale WAL/SHM sidecars so SQLite never replays old WAL
        # frames against the restored database file.
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{database_destination}{suffix}")
            if sidecar.exists() or sidecar.is_symlink():
                quarantined = Path(f"{database_destination}{suffix}.pre-restore-{timestamp}")
                os.replace(sidecar, quarantined)
                quarantined_sidecars.append((quarantined, sidecar))

        # Replace keys and database; roll everything back together on failure.
        for temporary, destination in staged:
            rollback_source: Path | None = None
            if destination == database_destination and recovery_copy.is_file():
                rollback_source = recovery_copy
            elif destination.is_relative_to(secrets_dir) and secrets_backup_dir.is_dir():
                candidate = secrets_backup_dir / destination.relative_to(secrets_dir)
                if candidate.is_file():
                    rollback_source = candidate
            os.replace(temporary, destination)
            replaced.append((destination, rollback_source))
    except Exception:
        for destination, rollback_source in reversed(replaced):
            try:
                if rollback_source is not None and rollback_source.is_file():
                    tmp_rb = destination.with_name(f".{destination.name}.rollback.tmp")
                    shutil.copy2(rollback_source, tmp_rb, follow_symlinks=False)
                    _set_private_mode(tmp_rb)
                    os.replace(tmp_rb, destination)
                else:
                    destination.unlink(missing_ok=True)
            except OSError:
                logger.exception("Rollback failed for %s", destination)
        for quarantined, original in reversed(quarantined_sidecars):
            try:
                if os.path.lexists(quarantined) and not os.path.lexists(original):
                    os.replace(quarantined, original)
            except OSError:
                logger.exception("Rollback failed for SQLite sidecar %s", original)
        raise
    finally:
        for temporary, _destination in staged:
            temporary.unlink(missing_ok=True)

    return {
        "restored_files": len(staged),
        "sentinel_version": str(manifest.get("sentinel_version", "unknown")),
        "pre_restore_database": str(recovery_copy)
        if recovery_copy.is_file()
        else "",
        "pre_restore_secrets": str(secrets_backup_dir)
        if secrets_backup_dir.is_dir()
        else "",
    }


def _copy_sqlite_database(source: Path, destination: Path) -> None:
    source_db = sqlite3.connect(source)
    destination_db = sqlite3.connect(destination)
    try:
        source_db.backup(destination_db)
    finally:
        destination_db.close()
        source_db.close()


def _verify_sqlite_database(path: Path) -> None:
    try:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
            if result is None or result[0] != "ok":
                raise BackupValidationError("Backup database integrity check failed")
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not {"users", "schema_migrations"}.issubset(tables):
                raise BackupValidationError(
                    "Backup database is missing required Sentinel tables"
                )
        finally:
            connection.close()
    except sqlite3.DatabaseError as exc:
        raise BackupValidationError("Backup database is invalid") from exc


def _safe_backup_member(root: Path, relative_name: str) -> Path:
    relative = Path(relative_name)
    if relative.is_absolute() or ".." in relative.parts:
        raise BackupValidationError("Backup contains an unsafe path")
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise BackupValidationError("Backup contains an unsafe path") from exc
    return candidate


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _set_private_mode(path: Path, *, directory: bool = False) -> None:
    try:
        path.chmod(0o700 if directory else 0o600)
    except OSError:
        # Windows ACLs and some mounted filesystems do not implement POSIX mode
        # bits; deployment ACLs remain the controlling boundary there.
        pass


def _sentinel_version() -> str:
    from sentinel.version import __version__

    return __version__
