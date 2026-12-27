"""Encrypted face images on disk (thumbnails, enrollment samples, match crops).

Files are AES-GCM under ``face-media-v1`` with AAD ``tenant|kind|ref``; the
path is derived from the same values, so a file cannot be swapped for another
tenant's or another record's. Paths are always resolved under the configured
faces directory.
"""

from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from sentinel.faces import crypto

MEDIA_PURPOSE = "face-media-v1"
KINDS = frozenset({"enroll", "log"})
_REF = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")


class FaceMediaError(Exception):
    pass


def _check(kind: str, ref: str) -> None:
    if kind not in KINDS or not _REF.match(ref) or ".." in ref:
        raise FaceMediaError("invalid media reference")


def media_path(faces_dir: str, tenant_id: int, kind: str, ref: str) -> Path:
    _check(kind, ref)
    root = Path(faces_dir).resolve()
    tenant_root = root / str(int(tenant_id))
    raw = tenant_root / kind / f"{ref.replace(':', '_')}.jpg.enc"
    if raw.is_symlink():
        raise FaceMediaError("symlink media paths are not permitted")
    path = raw.resolve()
    if not path.is_relative_to(tenant_root):
        raise FaceMediaError("media path escapes the tenant directory")
    return path


def write_media(faces_dir: str, tenant_id: int, kind: str, ref: str, data: bytes) -> str:
    path = media_path(faces_dir, tenant_id, kind, ref)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
    sealed = crypto.encrypt(MEDIA_PURPOSE, data, (tenant_id, kind, ref))
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(sealed)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return str(path)


def read_media(faces_dir: str, tenant_id: int, kind: str, ref: str) -> bytes:
    path = media_path(faces_dir, tenant_id, kind, ref)
    try:
        return crypto.decrypt(MEDIA_PURPOSE, path.read_bytes(), (tenant_id, kind, ref))
    except (OSError, crypto.FaceCryptoError) as exc:
        raise FaceMediaError("face image unavailable") from exc


def delete_media(faces_dir: str, tenant_id: int, kind: str, ref: str) -> bool:
    """Delete an encrypted face media object under the tenant's directory.

    Returns ``True`` when the file existed and was unlinked, or ``False`` when
    the file was already absent (idempotent delete). Raises
    :class:`FaceMediaError` for invalid or out-of-scope references, and lets
    filesystem :class:`OSError` (including :class:`PermissionError`) propagate
    so callers and the cleanup outbox track failed deletions instead of
    silently dropping them.
    """
    path = media_path(faces_dir, tenant_id, kind, ref)
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
