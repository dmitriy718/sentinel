"""Verify or restore an offline Sentinel backup set.

All Sentinel services must be stopped before ``--restore`` is used.
Verification is read-only and is the default operation.
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any
from urllib.parse import quote
import uuid

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.watchdog.recovery import (
    BackupValidationError,
    restore_backup,
    verify_backup,
)


def _run_async(coro):
    """Run an async coroutine cleanly whether or not an event loop is already active."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _planned_restore_targets(manifest: dict[str, Any], data_dir: Path) -> list[dict[str, str]]:
    """Compute exact files that ``restore_backup`` would restore without mutating disk."""
    data_root = data_dir.resolve()
    planned: list[dict[str, str]] = []
    files = manifest.get("files", {})
    if "sentinel.db" in files:
        planned.append(
            {
                "source": "sentinel.db",
                "destination": str(data_root / "analytics" / "sentinel.db"),
            }
        )
    for relative_name in sorted(files):
        if not relative_name.startswith("secrets/"):
            continue
        rel_sub = Path(relative_name).relative_to("secrets")
        planned.append(
            {
                "source": relative_name,
                "destination": str(data_root / "secrets" / rel_sub),
            }
        )
    return planned


def _verify_restored_postconditions(restored_db: Path) -> dict[str, Any]:
    """Run SQLite PRAGMA integrity_check and Sentinel migration postconditions on restored DB."""
    sqlite_integrity_result = "missing"
    sqlite_integrity_ok = False
    sqlite_error: str | None = None

    if restored_db.is_file():
        try:
            encoded_db_path = quote(restored_db.resolve().as_posix(), safe="/")
            conn = sqlite3.connect(f"file:{encoded_db_path}?mode=ro", uri=True)
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
                sqlite_integrity_result = str(row[0]) if row else "empty"
                sqlite_integrity_ok = sqlite_integrity_result == "ok"
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            sqlite_integrity_result = "error"
            sqlite_error = str(exc)
    else:
        sqlite_error = f"Restored database file not found: {restored_db}"

    migration_ok = False
    migration_report: dict[str, Any] = {}
    migration_error: str | None = None

    if sqlite_integrity_ok:
        from sentinel.migrations.postconditions import (  # noqa: PLC0415
            verify_migration_postconditions,
        )
        from sentinel.models.base import get_engine  # noqa: PLC0415

        db_url = f"sqlite+aiosqlite:///{restored_db.resolve().as_posix()}"

        async def _run_postconditions():
            engine = get_engine(db_url)
            try:
                return await verify_migration_postconditions(engine)
            finally:
                await engine.dispose()

        try:
            report = _run_async(_run_postconditions())
            migration_report = report.to_dict()
            migration_ok = bool(report.ok)
        except Exception as exc:
            migration_error = str(exc)

    return {
        "ok": bool(sqlite_integrity_ok and migration_ok),
        "sqlite_integrity_ok": sqlite_integrity_ok,
        "sqlite_integrity_check": sqlite_integrity_result,
        "sqlite_error": sqlite_error,
        "migration_postconditions_ok": migration_ok,
        "migration_postconditions": migration_report,
        "migration_error": migration_error,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup_path", type=Path)
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("/mnt/sentinel-data"),
        help="Sentinel data root to restore into",
    )
    parser.add_argument(
        "--restore",
        action="store_true",
        help="Perform the restore after verification",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify backup and preview planned restore operations without touching --data-dir",
    )
    parser.add_argument(
        "--confirm-services-stopped",
        action="store_true",
        help="Required acknowledgement for a restore operation",
    )
    parser.add_argument(
        "--execution-id",
        type=str,
        default=None,
        help="Operator execution identifier recorded in the restore audit outcome",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON audit outcome summary",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    execution_id = (args.execution_id or "").strip() or f"restore_{uuid.uuid4().hex[:16]}"
    as_json = bool(args.json)

    try:
        manifest = verify_backup(args.backup_path)
    except BackupValidationError as exc:
        outcome = {
            "status": "failed",
            "execution_id": execution_id,
            "dry_run": bool(args.dry_run),
            "backup_path": str(args.backup_path),
            "data_dir": str(args.data_dir),
            "verified": False,
            "postcondition_ok": False,
            "error": str(exc),
            "timestamp": _utcnow_iso(),
        }
        if as_json:
            print(json.dumps(outcome, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        planned = _planned_restore_targets(manifest, args.data_dir)
        target_db = args.data_dir.resolve() / "analytics" / "sentinel.db"
        outcome = {
            "status": "dry_run",
            "execution_id": execution_id,
            "dry_run": True,
            "backup_path": str(args.backup_path),
            "data_dir": str(args.data_dir),
            "sentinel_version": str(manifest.get("sentinel_version", "unknown")),
            "verified": True,
            "backup_file_count": len(manifest["files"]),
            "planned_restores": planned,
            "existing_database_present": target_db.is_file(),
            "confirm_services_stopped": bool(args.confirm_services_stopped),
            "postcondition_ok": True,
            "timestamp": _utcnow_iso(),
        }
        if as_json:
            print(json.dumps(outcome, indent=2))
        else:
            print(
                f"Dry-run [{execution_id}]: backup verified "
                f"(Sentinel {outcome['sentinel_version']}, {outcome['backup_file_count']} files); "
                f"would restore {len(planned)} file(s) into {args.data_dir} "
                "(no files modified)."
            )
        return 0

    if not args.restore:
        outcome = {
            "status": "verified",
            "execution_id": execution_id,
            "dry_run": False,
            "backup_path": str(args.backup_path),
            "data_dir": str(args.data_dir),
            "sentinel_version": str(manifest.get("sentinel_version", "unknown")),
            "verified": True,
            "backup_file_count": len(manifest["files"]),
            "postcondition_ok": True,
            "timestamp": _utcnow_iso(),
        }
        if as_json:
            print(json.dumps(outcome, indent=2))
        else:
            print(
                "Backup verified: "
                f"Sentinel {manifest.get('sentinel_version', 'unknown')}, "
                f"{len(manifest['files'])} files"
            )
        return 0

    if not args.confirm_services_stopped:
        err = "--confirm-services-stopped is required for restore"
        if as_json:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "execution_id": execution_id,
                        "dry_run": False,
                        "backup_path": str(args.backup_path),
                        "data_dir": str(args.data_dir),
                        "verified": True,
                        "postcondition_ok": False,
                        "error": err,
                        "timestamp": _utcnow_iso(),
                    },
                    indent=2,
                )
            )
        else:
            print(f"ERROR: {err}", file=sys.stderr)
        return 2

    try:
        result = restore_backup(args.backup_path, args.data_dir)
    except BackupValidationError as exc:
        if as_json:
            print(
                json.dumps(
                    {
                        "status": "failed",
                        "execution_id": execution_id,
                        "dry_run": False,
                        "backup_path": str(args.backup_path),
                        "data_dir": str(args.data_dir),
                        "verified": False,
                        "postcondition_ok": False,
                        "error": str(exc),
                        "timestamp": _utcnow_iso(),
                    },
                    indent=2,
                )
            )
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    restored_db = args.data_dir.resolve() / "analytics" / "sentinel.db"
    postconditions = _verify_restored_postconditions(restored_db)
    postcondition_ok = bool(postconditions["ok"])

    outcome = {
        "status": "restored" if postcondition_ok else "restored_with_postcondition_failure",
        "execution_id": execution_id,
        "dry_run": False,
        "backup_path": str(args.backup_path),
        "data_dir": str(args.data_dir),
        "sentinel_version": str(result.get("sentinel_version", "unknown")),
        "verified": True,
        "restored_files": int(result["restored_files"]),
        "pre_restore_database": result["pre_restore_database"] or None,
        "restored_database": str(restored_db),
        "postcondition_ok": postcondition_ok,
        "postconditions": postconditions,
        "timestamp": _utcnow_iso(),
    }

    if as_json:
        print(json.dumps(outcome, indent=2))
    else:
        print(
            f"Restore complete [{execution_id}]: {result['restored_files']} files; "
            f"pre-restore database: {result['pre_restore_database'] or 'none'}; "
            f"postconditions: {'PASS' if postcondition_ok else 'FAIL'} "
            f"(sqlite_integrity={postconditions['sqlite_integrity_check']}, "
            f"migrations={'PASS' if postconditions['migration_postconditions_ok'] else 'FAIL'})"
        )
    return 0 if postcondition_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
