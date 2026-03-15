"""Recovery actions — disk cleanup, memory relief, thermal management."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

logger = logging.getLogger("sentinel.watchdog.recovery")


def cleanup_old_clips(
    clips_dir: str,
    retention_days: int = 30,
    preserve_escalated: bool = True,
) -> int:
    """Delete clips older than retention period.

    Args:
        clips_dir: Root clips directory.
        retention_days: Delete clips older than this many days.
        preserve_escalated: If True, skip files in directories named 'escalated'.

    Returns:
        Number of files deleted.
    """
    clips_path = Path(clips_dir)
    if not clips_path.exists():
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()
    deleted = 0

    for file_path in clips_path.rglob("*"):
        if not file_path.is_file():
            continue

        if preserve_escalated and "escalated" in str(file_path):
            continue

        try:
            if file_path.stat().st_mtime < cutoff_ts:
                file_path.unlink()
                deleted += 1
        except OSError as e:
            logger.warning(f"Failed to delete {file_path}: {e}")

    if deleted > 0:
        logger.info(f"Retention cleanup: deleted {deleted} files older than {retention_days} days")

    # Clean up empty directories
    for dir_path in sorted(clips_path.rglob("*"), reverse=True):
        if dir_path.is_dir():
            try:
                dir_path.rmdir()  # Only removes if empty
            except OSError:
                pass

    return deleted


def emergency_cleanup(
    clips_dir: str,
    target_free_percent: float = 20.0,
) -> int:
    """Emergency disk cleanup — delete oldest reviewed clips first.

    Called when disk usage exceeds safe threshold.

    Args:
        clips_dir: Root clips directory.
        target_free_percent: Keep deleting until this % is free.

    Returns:
        Number of files deleted.
    """
    import psutil

    clips_path = Path(clips_dir)
    if not clips_path.exists():
        return 0

    # Collect all clip files sorted by modification time (oldest first)
    files = []
    for file_path in clips_path.rglob("*"):
        if file_path.is_file() and file_path.suffix in (".mp4", ".jpg"):
            try:
                files.append((file_path.stat().st_mtime, file_path))
            except OSError:
                continue

    files.sort()  # oldest first
    deleted = 0

    for mtime, file_path in files:
        disk = psutil.disk_usage(clips_dir)
        free_percent = 100 - disk.percent
        if free_percent >= target_free_percent:
            break

        try:
            file_path.unlink()
            deleted += 1
        except OSError as e:
            logger.warning(f"Emergency cleanup: failed to delete {file_path}: {e}")

    if deleted > 0:
        logger.warning(f"Emergency cleanup: deleted {deleted} files to free disk space")

    return deleted


def create_backup(
    data_dir: str = "/mnt/sentinel-data",
    max_backups: int = 7,
) -> str | None:
    """Create a backup of database and config files.

    Args:
        data_dir: Sentinel data directory.
        max_backups: Maximum number of backup sets to keep.

    Returns:
        Path to backup directory, or None if failed.
    """
    import shutil

    data_path = Path(data_dir)
    backup_dir = data_path / "backups"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    backup_path = backup_dir / today

    try:
        backup_path.mkdir(parents=True, exist_ok=True)

        # Backup database
        db_path = data_path / "analytics" / "sentinel.db"
        if db_path.exists():
            shutil.copy2(db_path, backup_path / "sentinel.db")

        # Backup config
        config_src = Path("/opt/sentinel/config/sentinel.yaml")
        if config_src.exists():
            shutil.copy2(config_src, backup_path / "sentinel.yaml")

        logger.info(f"Backup created: {backup_path}")

        # Prune old backups
        backups = sorted(
            [d for d in backup_dir.iterdir() if d.is_dir()],
            key=lambda d: d.name,
        )
        while len(backups) > max_backups:
            old = backups.pop(0)
            shutil.rmtree(old)
            logger.info(f"Pruned old backup: {old}")

        return str(backup_path)

    except Exception as e:
        logger.error(f"Backup failed: {e}")
        return None
