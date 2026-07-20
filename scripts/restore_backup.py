"""Verify or restore an offline Sentinel backup set.

All Sentinel services must be stopped before ``--restore`` is used.
Verification is read-only and is the default operation.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from sentinel.watchdog.recovery import (
    BackupValidationError,
    restore_backup,
    verify_backup,
)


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
        "--confirm-services-stopped",
        action="store_true",
        help="Required acknowledgement for a restore operation",
    )
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        manifest = verify_backup(args.backup_path)
        print(
            "Backup verified: "
            f"Sentinel {manifest.get('sentinel_version', 'unknown')}, "
            f"{len(manifest['files'])} files"
        )
        if not args.restore:
            return 0
        if not args.confirm_services_stopped:
            print(
                "ERROR: --confirm-services-stopped is required for restore",
                file=sys.stderr,
            )
            return 2
        result = restore_backup(args.backup_path, args.data_dir)
    except BackupValidationError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(
        f"Restore complete: {result['restored_files']} files; "
        f"pre-restore database: {result['pre_restore_database'] or 'none'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
