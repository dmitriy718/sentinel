"""Recovery actions — disk cleanup, memory relief, thermal management."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import shutil
import sqlite3
from datetime import datetime, timezone, timedelta
from pathlib import Path

logger = logging.getLogger("sentinel.watchdog.recovery")

_BACKUP_MANIFEST = "manifest.json"
_BACKUP_SCHEMA_VERSION = 1
_MAX_MANIFEST_BYTES = 1024 * 1024
_MAX_BACKUP_FILES = 100
_MAX_SECRET_BYTES = 1024 * 1024


class BackupValidationError(RuntimeError):
    """Raised when a backup cannot be trusted for restoration."""


def _folder_date(file_path: Path, root: Path) -> datetime | None:
    """Return the ``YYYY-MM-DD`` recording-date folder for a clip, if any."""
    for part in file_path.relative_to(root).parts[:-1]:
        try:
            return datetime.strptime(part, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def cleanup_old_clips(
    clips_dir: str,
    retention_days: int = 30,
    preserve_escalated: bool = True,
    protected_paths: set[str] | None = None,
) -> int:
    """Delete clips older than retention period.

    Hardened against manipulation of the inputs it reads:
    - ``retention_days`` is clamped to the 7-day evidence floor.
    - Symlinks and non-regular files are never followed or deleted.
    - Face enrollment images (``faces/``) are not footage and are skipped.
    - A file is old only if both its mtime and its recording-date folder are
      older than the cutoff, so touching mtime alone cannot expire footage.

    Args:
        clips_dir: Tenant clips directory.
        retention_days: Delete clips older than this many days.
        preserve_escalated: If True, skip files in directories named 'escalated'.
        protected_paths: Evidence paths that must never be deleted.

    Returns:
        Number of files deleted.
    """
    from sentinel.footage.policy import RETENTION_MIN_DAYS

    clips_path = Path(clips_dir)
    if not clips_path.exists() or clips_path.is_symlink():
        return 0

    retention_days = max(int(retention_days), RETENTION_MIN_DAYS)
    protected = {
        Path(value).resolve()
        for value in (protected_paths or set())
    }
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    cutoff_ts = cutoff.timestamp()
    # A recording-date folder covers a whole UTC day; only expire it once the
    # entire day is past the cutoff.
    cutoff_day = cutoff.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    deleted = 0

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
    protected_paths: set[str] | None = None,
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

    protected = {
        Path(value).resolve()
        for value in (protected_paths or set())
    }
    # Collect all unprotected clip files sorted by modification time.
    files = []
    for file_path in clips_path.rglob("*"):
        if (
            file_path.is_file()
            and file_path.suffix in (".mp4", ".jpg")
            and "escalated" not in file_path.parts
            and file_path.resolve() not in protected
        ):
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

    try:
        backup_path.mkdir(parents=True, exist_ok=False, mode=0o700)
        _set_private_mode(backup_dir, directory=True)
        _set_private_mode(backup_path, directory=True)

        # Use SQLite's online backup API so WAL transactions are captured
        # consistently instead of copying a live database file.
        db_path = data_path / "analytics" / "sentinel.db"
        if db_path.exists():
            destination = backup_path / "sentinel.db"
            temporary = backup_path / "sentinel.db.tmp"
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
            config_destination = backup_path / "sentinel.yaml"
            shutil.copy2(config_src, config_destination)
            _set_private_mode(config_destination)

        # The database can contain encrypted camera and notification values.
        # Restoring it without the matching local keys makes those records
        # unrecoverable, so include only bounded regular files from secrets/.
        secrets_src = data_path / "secrets"
        if secrets_src.is_dir():
            secrets_destination = backup_path / "secrets"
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
            path.relative_to(backup_path).as_posix(): _sha256_file(path)
            for path in sorted(backup_path.rglob("*"))
            if path.is_file() and path.name != _BACKUP_MANIFEST
        }
        manifest = {
            "schema_version": _BACKUP_SCHEMA_VERSION,
            "sentinel_version": _sentinel_version(),
            "created_at": created_at.isoformat(),
            "files": files,
        }
        manifest_path = backup_path / _BACKUP_MANIFEST
        manifest_temporary = backup_path / f"{_BACKUP_MANIFEST}.tmp"
        manifest_temporary.write_text(
            json.dumps(manifest, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(manifest_temporary, manifest_path)
        _set_private_mode(manifest_path)

        logger.info(f"Backup created: {backup_path}")

        # Prune old backups
        backups = sorted(
            [d for d in backup_dir.iterdir() if d.is_dir()],
            key=lambda d: d.name,
        )
        while len(backups) > max_backups:
            old = backups.pop(0)
            if old.resolve().is_relative_to(backup_dir.resolve()):
                shutil.rmtree(old)
            logger.info(f"Pruned old backup: {old}")

        return str(backup_path)

    except Exception as e:
        logger.error(f"Backup failed: {e}")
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

    staged: list[tuple[Path, Path]] = []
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

        # Replace keys first and the database last. Services must remain
        # stopped for the whole operation.
        for temporary, destination in staged:
            os.replace(temporary, destination)
    finally:
        for temporary, _destination in staged:
            temporary.unlink(missing_ok=True)

    return {
        "restored_files": len(staged),
        "sentinel_version": str(manifest.get("sentinel_version", "unknown")),
        "pre_restore_database": str(recovery_copy)
        if recovery_copy.is_file()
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
