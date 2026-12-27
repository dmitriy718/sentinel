#!/usr/bin/env python3
"""Safely update PUBLIC_SITE_URL and NEXT_PUBLIC_API_BASE in a dotenv file."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    p = Path(sys.argv[1] if len(sys.argv) > 1 else "/root/horizon/.env")
    raw_mode = stat.S_IMODE(p.stat().st_mode) & 0o600
    target_mode = raw_mode if raw_mode else 0o600
    original_text = p.read_text(encoding="utf-8")
    lines = original_text.splitlines()
    out: list[str] = []
    seen_pub = seen_api = False
    for line in lines:
        if line.startswith("PUBLIC_SITE_URL="):
            out.append("PUBLIC_SITE_URL=https://novabyhorizon.com")
            seen_pub = True
        elif line.startswith("NEXT_PUBLIC_API_BASE="):
            out.append("NEXT_PUBLIC_API_BASE=https://novabyhorizon.com")
            seen_api = True
        else:
            out.append(line)
    if not seen_pub:
        out.append("PUBLIC_SITE_URL=https://novabyhorizon.com")
    if not seen_api:
        out.append("NEXT_PUBLIC_API_BASE=https://novabyhorizon.com")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    bak_path = p.parent / f"{p.name}.bak.{stamp}"
    bak_fd = os.open(bak_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(bak_fd, "w", encoding="utf-8") as bak_f:
            bak_f.write(original_text)
            bak_f.flush()
            os.fsync(bak_f.fileno())
    except BaseException:
        bak_path.unlink(missing_ok=True)
        raise

    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", dir=p.parent)
    tmp_path = Path(tmp_name)
    try:
        os.fchmod(fd, target_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_f:
            tmp_f.write("\n".join(out) + "\n")
            tmp_f.flush()
            os.fsync(tmp_f.fileno())
        os.replace(tmp_path, p)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    print(f"ok (backup: {bak_path.name})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
