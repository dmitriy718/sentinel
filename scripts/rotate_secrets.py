#!/usr/bin/env python3
"""Atomic, verifiable secret and evidence-volume rotation utilities for Sentinel.

Covers:
1. Redis main & transient password files (0440, atomic os.replace).
2. JWT signing secret ``jwt-signing.key`` (0600, atomic os.replace).
3. Device encryption key ``encryption.key`` -> ``encryption.key.previous`` (0600)
   with live decrypt-with-previous + re-encrypt-with-new across camera URIs,
   webhook secrets, S3 credentials, face embeddings, SSO/HA secrets, and user
   notification preferences, including post-commit verification and rollback
   safety on any error.
4. Staged media/evidence volume rotation & swap with SHA-256 manifest
   verification, ``.prev`` rollback staging, atomic swap, and post-swap
   integrity verification.
"""

from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
from typing import Any, Callable, Iterator, Mapping, Sequence

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sentinel.faces import crypto as face_crypto  # noqa: E402
from sentinel.notifications.preferences import SECRET_KEYS as NOTIF_SECRET_KEYS  # noqa: E402
from sentinel.utils.camera_source import (  # noqa: E402
    camera_source_fingerprint,
    protect_camera_uri,
    reveal_camera_uri,
)
from sentinel.utils.envelope import clear_device_key_cache  # noqa: E402
from sentinel.utils.security import (  # noqa: E402
    decrypt_value,
    decrypt_with_device_keys,
    encrypt_value,
)

EMBEDDING_PURPOSE = "face-embedding-v1"
DEFAULT_EMBEDDING_MODEL = "sface-2021dec"


class SecretRotationError(RuntimeError):
    """Raised when a secret or volume rotation step fails."""


class VolumeIntegrityError(SecretRotationError):
    """Raised when SHA-256 volume manifest verification detects tampering or drift."""


def _fingerprint(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _fsync_dir(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def _atomic_write_bytes(path: Path, data: bytes, mode: int) -> None:
    """Write ``data`` to a sibling temp file, fsync, chmod, and atomically ``os.replace``."""
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_path = parent / f".{path.name}.new.{os.getpid()}.{secrets.token_hex(6)}"
    fd: int | None = None
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(str(tmp_path), flags, mode)
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            if os.name != "nt":
                os.fchmod(handle.fileno(), mode)
        os.replace(tmp_path, path)
        _fsync_dir(parent)
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    written = path.read_bytes()
    if written != data:
        raise SecretRotationError(f"Post-write verification failed for {path}")
    if os.name != "nt":
        actual_mode = path.stat().st_mode & 0o777
        if actual_mode != mode:
            raise SecretRotationError(
                f"Expected permissions {oct(mode)} on {path}, got {oct(actual_mode)}"
            )


@contextmanager
def _scoped_secret_dir(secrets_dir: Path) -> Iterator[None]:
    """Point Sentinel's secret-dir resolution exclusively at ``secrets_dir``."""
    resolved = str(secrets_dir.resolve())
    prev_double = os.environ.get("SENTINEL_SECURITY__SECRET_DIR")
    prev_single = os.environ.get("SENTINEL_SECURITY_SECRET_DIR")
    os.environ["SENTINEL_SECURITY__SECRET_DIR"] = resolved
    os.environ["SENTINEL_SECURITY_SECRET_DIR"] = resolved
    clear_device_key_cache()
    try:
        yield
    finally:
        if prev_double is None:
            os.environ.pop("SENTINEL_SECURITY__SECRET_DIR", None)
        else:
            os.environ["SENTINEL_SECURITY__SECRET_DIR"] = prev_double
        if prev_single is None:
            os.environ.pop("SENTINEL_SECURITY_SECRET_DIR", None)
        else:
            os.environ["SENTINEL_SECURITY_SECRET_DIR"] = prev_single
        clear_device_key_cache()


def rotate_redis_passwords(
    secrets_dir: Path | str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Rotate main and transient Redis password files atomically with 0440 permissions."""
    target_dir = Path(secrets_dir)
    files = ("redis.password", "redis-transient.password")
    results: dict[str, Any] = {}

    if not dry_run:
        target_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(target_dir, 0o750)

    for filename in files:
        path = target_dir / filename
        prev_bytes = path.read_bytes().strip() if path.exists() else None
        prev_fp = _fingerprint(prev_bytes) if prev_bytes else None

        if dry_run:
            results[filename] = {
                "path": str(path),
                "rotated": False,
                "dry_run": True,
                "previous_fingerprint": prev_fp,
                "target_mode": "0o440",
            }
            continue

        new_secret = secrets.token_urlsafe(32).encode("ascii")
        while prev_bytes is not None and new_secret == prev_bytes:
            new_secret = secrets.token_urlsafe(32).encode("ascii")

        _atomic_write_bytes(path, new_secret, 0o440)
        verify_bytes = path.read_bytes().strip()
        if len(verify_bytes) < 32 or verify_bytes != new_secret:
            raise SecretRotationError(f"Redis password verification failed for {path}")
        if prev_bytes is not None and verify_bytes == prev_bytes:
            raise SecretRotationError(f"Redis password did not change for {path}")

        results[filename] = {
            "path": str(path),
            "rotated": True,
            "dry_run": False,
            "previous_fingerprint": prev_fp,
            "new_fingerprint": _fingerprint(verify_bytes),
            "mode": oct(path.stat().st_mode & 0o777) if os.name != "nt" else "0o440",
            "verified": True,
        }

    return {
        "operation": "rotate_redis_passwords",
        "ok": True,
        "dry_run": dry_run,
        "secrets_dir": str(target_dir),
        "files": results,
    }


def rotate_jwt_secret(
    secrets_dir: Path | str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Rotate ``jwt-signing.key`` atomically with 0600 permissions."""
    target_dir = Path(secrets_dir)
    path = target_dir / "jwt-signing.key"
    prev_bytes = path.read_bytes().strip() if path.exists() else None
    prev_fp = _fingerprint(prev_bytes) if prev_bytes else None

    if dry_run:
        return {
            "operation": "rotate_jwt_secret",
            "ok": True,
            "dry_run": True,
            "path": str(path),
            "rotated": False,
            "previous_fingerprint": prev_fp,
            "target_mode": "0o600",
        }

    target_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(target_dir, 0o700)

    new_secret = secrets.token_urlsafe(48).encode("ascii")
    while prev_bytes is not None and new_secret == prev_bytes:
        new_secret = secrets.token_urlsafe(48).encode("ascii")

    _atomic_write_bytes(path, new_secret, 0o600)

    try:
        from sentinel.api.deps import reset_jwt_cache

        reset_jwt_cache()
    except Exception:
        pass

    verify_bytes = path.read_bytes().strip()
    if len(verify_bytes) < 32 or verify_bytes != new_secret:
        raise SecretRotationError(f"JWT signing key verification failed for {path}")

    return {
        "operation": "rotate_jwt_secret",
        "ok": True,
        "dry_run": False,
        "path": str(path),
        "rotated": True,
        "previous_fingerprint": prev_fp,
        "new_fingerprint": _fingerprint(verify_bytes),
        "mode": oct(path.stat().st_mode & 0o777) if os.name != "nt" else "0o600",
        "verified": True,
    }


def _reencrypt_notification_prefs(
    raw_prefs: Any, new_key: bytes
) -> tuple[Any, bool, dict[tuple[str, str], str]]:
    """Decrypt Fernet tokens in user notification preferences and re-encrypt with ``new_key``."""
    if raw_prefs is None:
        return None, False, {}
    if isinstance(raw_prefs, str):
        try:
            prefs = json.loads(raw_prefs)
        except json.JSONDecodeError:
            return raw_prefs, False, {}
        was_str = True
    elif isinstance(raw_prefs, dict):
        prefs = raw_prefs
        was_str = False
    else:
        return raw_prefs, False, {}

    updated = {}
    changed = False
    expected: dict[tuple[str, str], str] = {}
    for channel, cfg in prefs.items():
        if not isinstance(cfg, dict):
            updated[channel] = cfg
            continue
        new_cfg = dict(cfg)
        for field, value in cfg.items():
            if (
                field in NOTIF_SECRET_KEYS
                and isinstance(value, str)
                and value.startswith("gAAAA")
            ):
                plain = decrypt_with_device_keys(value)
                new_cfg[field] = encrypt_value(plain, new_key)
                expected[(str(channel), str(field))] = plain
                changed = True
        updated[channel] = new_cfg

    if not changed:
        return raw_prefs, False, {}
    return (json.dumps(updated) if was_str else updated), True, expected


def _reencrypt_db_sync(
    conn: Any,
    old_key: bytes,
    new_key: bytes,
    *,
    dry_run: bool,
    inject_failure: bool = False,
) -> tuple[dict[str, int], dict[str, Any]]:
    """Re-encrypt all device-key-protected rows inside an open sync SQLAlchemy connection."""
    tables = set(inspect(conn).get_table_names())
    counts: dict[str, int] = {
        "cameras": 0,
        "webhooks": 0,
        "s3_archive_configs": 0,
        "known_face_samples": 0,
        "face_suppression_templates": 0,
        "sso_providers": 0,
        "ha_bridge_configs": 0,
        "user_notification_prefs": 0,
    }
    expectations: dict[str, Any] = {
        "cameras": {},
        "webhooks": {},
        "s3_archive_configs": {},
        "known_face_samples": {},
        "face_suppression_templates": {},
        "sso_providers": {},
        "ha_bridge_configs": {},
        "user_notification_prefs": {},
    }

    if inject_failure:
        raise RuntimeError("Injected post-key-swap failure to test rollback safety")

    if "cameras" in tables:
        rows = conn.execute(
            text("SELECT id, source_type, source_uri FROM cameras")
        ).mappings().all()
        for row in rows:
            uri = row["source_uri"] or ""
            if not uri.startswith("enc:v1:"):
                continue
            counts["cameras"] += 1
            if dry_run:
                continue
            plain = reveal_camera_uri(uri)
            new_uri = protect_camera_uri(plain, "rtsp")
            new_fp = camera_source_fingerprint(plain, row["source_type"])
            conn.execute(
                text(
                    "UPDATE cameras SET source_uri = :uri, source_fingerprint = :fp WHERE id = :id"
                ),
                {"uri": new_uri, "fp": new_fp, "id": row["id"]},
            )
            expectations["cameras"][int(row["id"])] = plain

    if "webhooks" in tables:
        rows = conn.execute(text("SELECT id, secret FROM webhooks")).mappings().all()
        for row in rows:
            secret = row["secret"] or ""
            if not secret.startswith("gAAAA"):
                continue
            counts["webhooks"] += 1
            if dry_run:
                continue
            plain = decrypt_with_device_keys(secret)
            new_secret = encrypt_value(plain, new_key)
            conn.execute(
                text("UPDATE webhooks SET secret = :secret WHERE id = :id"),
                {"secret": new_secret, "id": row["id"]},
            )
            expectations["webhooks"][int(row["id"])] = plain

    if "s3_archive_configs" in tables:
        rows = conn.execute(
            text("SELECT id, secret_access_key_enc FROM s3_archive_configs")
        ).mappings().all()
        for row in rows:
            secret = row["secret_access_key_enc"] or ""
            if not secret.startswith("gAAAA"):
                continue
            counts["s3_archive_configs"] += 1
            if dry_run:
                continue
            plain = decrypt_with_device_keys(secret)
            new_secret = encrypt_value(plain, new_key)
            conn.execute(
                text(
                    "UPDATE s3_archive_configs SET secret_access_key_enc = :secret WHERE id = :id"
                ),
                {"secret": new_secret, "id": row["id"]},
            )
            expectations["s3_archive_configs"][int(row["id"])] = plain

    if "known_face_samples" in tables:
        rows = conn.execute(
            text(
                "SELECT id, tenant_id, known_face_id, encrypted_embedding, embedding_model "
                "FROM known_face_samples WHERE encrypted_embedding IS NOT NULL"
            )
        ).mappings().all()
        for row in rows:
            blob = bytes(row["encrypted_embedding"])
            if not blob:
                continue
            counts["known_face_samples"] += 1
            if dry_run:
                continue
            model = row["embedding_model"] or DEFAULT_EMBEDDING_MODEL
            aad = (int(row["tenant_id"]), int(row["known_face_id"]), int(row["id"]), model)
            raw_vec = face_crypto.decrypt(EMBEDDING_PURPOSE, blob, aad)
            new_blob = face_crypto.encrypt(EMBEDDING_PURPOSE, raw_vec, aad)
            conn.execute(
                text(
                    "UPDATE known_face_samples SET encrypted_embedding = :blob WHERE id = :id"
                ),
                {"blob": new_blob, "id": row["id"]},
            )
            expectations["known_face_samples"][int(row["id"])] = (aad, raw_vec)

    if "face_suppression_templates" in tables:
        rows = conn.execute(
            text(
                "SELECT id, tenant_id, encrypted_embedding, embedding_model "
                "FROM face_suppression_templates WHERE encrypted_embedding IS NOT NULL"
            )
        ).mappings().all()
        for row in rows:
            blob = bytes(row["encrypted_embedding"])
            if not blob:
                continue
            counts["face_suppression_templates"] += 1
            if dry_run:
                continue
            model = row["embedding_model"] or DEFAULT_EMBEDDING_MODEL
            aad = (int(row["tenant_id"]), "suppression", int(row["id"]), model)
            raw_vec = face_crypto.decrypt(EMBEDDING_PURPOSE, blob, aad)
            new_blob = face_crypto.encrypt(EMBEDDING_PURPOSE, raw_vec, aad)
            conn.execute(
                text(
                    "UPDATE face_suppression_templates SET encrypted_embedding = :blob WHERE id = :id"
                ),
                {"blob": new_blob, "id": row["id"]},
            )
            expectations["face_suppression_templates"][int(row["id"])] = (aad, raw_vec)

    if "sso_providers" in tables:
        rows = conn.execute(
            text("SELECT id, client_secret FROM sso_providers WHERE client_secret IS NOT NULL")
        ).mappings().all()
        for row in rows:
            secret = row["client_secret"] or ""
            if not secret.startswith("gAAAA"):
                continue
            counts["sso_providers"] += 1
            if dry_run:
                continue
            plain = decrypt_with_device_keys(secret)
            new_secret = encrypt_value(plain, new_key)
            conn.execute(
                text("UPDATE sso_providers SET client_secret = :secret WHERE id = :id"),
                {"secret": new_secret, "id": row["id"]},
            )
            expectations["sso_providers"][int(row["id"])] = plain

    if "ha_bridge_configs" in tables:
        rows = conn.execute(
            text(
                "SELECT id, mqtt_password_enc FROM ha_bridge_configs "
                "WHERE mqtt_password_enc IS NOT NULL"
            )
        ).mappings().all()
        for row in rows:
            secret = row["mqtt_password_enc"] or ""
            if not secret.startswith("gAAAA"):
                continue
            counts["ha_bridge_configs"] += 1
            if dry_run:
                continue
            plain = decrypt_with_device_keys(secret)
            new_secret = encrypt_value(plain, new_key)
            conn.execute(
                text(
                    "UPDATE ha_bridge_configs SET mqtt_password_enc = :secret WHERE id = :id"
                ),
                {"secret": new_secret, "id": row["id"]},
            )
            expectations["ha_bridge_configs"][int(row["id"])] = plain

    if "users" in tables:
        rows = conn.execute(
            text("SELECT id, notification_prefs FROM users WHERE notification_prefs IS NOT NULL")
        ).mappings().all()
        for row in rows:
            raw_prefs = row["notification_prefs"]
            if dry_run:
                if isinstance(raw_prefs, str) and "gAAAA" in raw_prefs:
                    counts["user_notification_prefs"] += 1
                elif isinstance(raw_prefs, dict) and "gAAAA" in json.dumps(raw_prefs):
                    counts["user_notification_prefs"] += 1
                continue
            reencrypted, changed, expected_map = _reencrypt_notification_prefs(raw_prefs, new_key)
            if changed:
                counts["user_notification_prefs"] += 1
                conn.execute(
                    text("UPDATE users SET notification_prefs = :prefs WHERE id = :id"),
                    {"prefs": reencrypted, "id": row["id"]},
                )
                expectations["user_notification_prefs"][int(row["id"])] = expected_map

    return counts, expectations


def _verify_reencrypted_db_sync(
    conn: Any,
    old_key: bytes,
    new_key: bytes,
    expectations: Mapping[str, Any],
) -> None:
    """Verify every re-encrypted row decrypts strictly under ``new_key`` with zero data loss."""
    for cam_id, expected_plain in expectations["cameras"].items():
        uri = conn.execute(
            text("SELECT source_uri FROM cameras WHERE id = :id"), {"id": cam_id}
        ).scalar_one()
        if not uri.startswith("enc:v1:"):
            raise SecretRotationError(f"Camera {cam_id} URI lost enc:v1: prefix")
        token = uri.removeprefix("enc:v1:")
        if decrypt_value(token, new_key) != expected_plain:
            raise SecretRotationError(f"Camera {cam_id} URI plaintext mismatch after rotation")
        if reveal_camera_uri(uri) != expected_plain:
            raise SecretRotationError(f"Camera {cam_id} reveal_camera_uri mismatch after rotation")
        try:
            decrypt_value(token, old_key)
        except InvalidToken:
            pass
        else:
            raise SecretRotationError(f"Camera {cam_id} URI still decryptable with old key")

    for wh_id, expected_plain in expectations["webhooks"].items():
        token = conn.execute(
            text("SELECT secret FROM webhooks WHERE id = :id"), {"id": wh_id}
        ).scalar_one()
        if decrypt_value(token, new_key) != expected_plain:
            raise SecretRotationError(f"Webhook {wh_id} secret mismatch after rotation")
        try:
            decrypt_value(token, old_key)
        except InvalidToken:
            pass
        else:
            raise SecretRotationError(f"Webhook {wh_id} secret still decryptable with old key")

    for s3_id, expected_plain in expectations["s3_archive_configs"].items():
        token = conn.execute(
            text("SELECT secret_access_key_enc FROM s3_archive_configs WHERE id = :id"),
            {"id": s3_id},
        ).scalar_one()
        if decrypt_value(token, new_key) != expected_plain:
            raise SecretRotationError(f"S3 config {s3_id} secret mismatch after rotation")
        try:
            decrypt_value(token, old_key)
        except InvalidToken:
            pass
        else:
            raise SecretRotationError(f"S3 config {s3_id} secret still decryptable with old key")

    for sample_id, (aad, expected_vec) in expectations["known_face_samples"].items():
        blob = bytes(
            conn.execute(
                text("SELECT encrypted_embedding FROM known_face_samples WHERE id = :id"),
                {"id": sample_id},
            ).scalar_one()
        )
        if face_crypto.needs_rekey(blob, EMBEDDING_PURPOSE):
            raise SecretRotationError(f"Face sample {sample_id} still uses previous key id")
        if face_crypto.decrypt(EMBEDDING_PURPOSE, blob, aad) != expected_vec:
            raise SecretRotationError(f"Face sample {sample_id} embedding mismatch after rotation")

    for tmpl_id, (aad, expected_vec) in expectations["face_suppression_templates"].items():
        blob = bytes(
            conn.execute(
                text("SELECT encrypted_embedding FROM face_suppression_templates WHERE id = :id"),
                {"id": tmpl_id},
            ).scalar_one()
        )
        if face_crypto.needs_rekey(blob, EMBEDDING_PURPOSE):
            raise SecretRotationError(f"Suppression template {tmpl_id} still uses previous key id")
        if face_crypto.decrypt(EMBEDDING_PURPOSE, blob, aad) != expected_vec:
            raise SecretRotationError(
                f"Suppression template {tmpl_id} embedding mismatch after rotation"
            )

    for sso_id, expected_plain in expectations["sso_providers"].items():
        token = conn.execute(
            text("SELECT client_secret FROM sso_providers WHERE id = :id"), {"id": sso_id}
        ).scalar_one()
        if decrypt_value(token, new_key) != expected_plain:
            raise SecretRotationError(f"SSO provider {sso_id} secret mismatch after rotation")

    for ha_id, expected_plain in expectations["ha_bridge_configs"].items():
        token = conn.execute(
            text("SELECT mqtt_password_enc FROM ha_bridge_configs WHERE id = :id"),
            {"id": ha_id},
        ).scalar_one()
        if decrypt_value(token, new_key) != expected_plain:
            raise SecretRotationError(f"HA bridge {ha_id} secret mismatch after rotation")

    for user_id, expected_map in expectations["user_notification_prefs"].items():
        raw_prefs = conn.execute(
            text("SELECT notification_prefs FROM users WHERE id = :id"), {"id": user_id}
        ).scalar_one()
        prefs = json.loads(raw_prefs) if isinstance(raw_prefs, str) else raw_prefs
        for (channel, field), expected_plain in expected_map.items():
            token = prefs[channel][field]
            if decrypt_value(token, new_key) != expected_plain:
                raise SecretRotationError(
                    f"User {user_id} notification secret {channel}.{field} mismatch"
                )


def _restore_keys_on_rollback(
    main_path: Path,
    prev_path: Path,
    old_key: bytes,
    prior_prev_bytes: bytes | None,
) -> None:
    _atomic_write_bytes(main_path, old_key, 0o600)
    if prior_prev_bytes is not None:
        _atomic_write_bytes(prev_path, prior_prev_bytes, 0o600)
    elif prev_path.exists():
        prev_path.unlink()
    clear_device_key_cache()


async def rotate_device_encryption_key_async(
    secrets_dir: Path | str,
    db_url_or_engine: str | Engine | AsyncEngine | None = None,
    *,
    dry_run: bool = False,
    _inject_failure_after_key_swap: bool = False,
) -> dict[str, Any]:
    """Async entrypoint for rotating ``encryption.key`` and re-encrypting DB secrets."""
    target_dir = Path(secrets_dir)
    main_path = target_dir / "encryption.key"
    prev_path = target_dir / "encryption.key.previous"

    if not main_path.exists():
        raise FileNotFoundError(f"Device encryption key does not exist: {main_path}")

    old_key = main_path.read_bytes().strip()
    Fernet(old_key)
    prior_prev_bytes = prev_path.read_bytes().strip() if prev_path.exists() else None
    new_key = Fernet.generate_key()

    if dry_run:
        counts: dict[str, int] = {}
        if db_url_or_engine is not None:
            with _scoped_secret_dir(target_dir):
                counts, _ = await _run_db_step_async(
                    db_url_or_engine,
                    lambda conn: _reencrypt_db_sync(conn, old_key, new_key, dry_run=True),
                    commit=False,
                )
        return {
            "operation": "rotate_device_encryption_key",
            "ok": True,
            "dry_run": True,
            "rotated": False,
            "secrets_dir": str(target_dir),
            "previous_fingerprint": _fingerprint(old_key),
            "reencrypted_counts": counts,
        }

    with _scoped_secret_dir(target_dir):
        _atomic_write_bytes(prev_path, old_key, 0o600)
        _atomic_write_bytes(main_path, new_key, 0o600)
        clear_device_key_cache()

        counts = {}
        try:
            if db_url_or_engine is not None:
                counts, expectations = await _run_db_step_async(
                    db_url_or_engine,
                    lambda conn: _reencrypt_db_sync(
                        conn,
                        old_key,
                        new_key,
                        dry_run=False,
                        inject_failure=_inject_failure_after_key_swap,
                    ),
                    commit=True,
                )
                await _run_db_step_async(
                    db_url_or_engine,
                    lambda conn: _verify_reencrypted_db_sync(
                        conn, old_key, new_key, expectations
                    ),
                    commit=False,
                )
            elif _inject_failure_after_key_swap:
                raise RuntimeError("Injected post-key-swap failure to test rollback safety")
        except Exception as exc:
            _restore_keys_on_rollback(main_path, prev_path, old_key, prior_prev_bytes)
            raise SecretRotationError(
                f"Device encryption key rotation failed and rolled back cleanly: {exc}"
            ) from exc

    return {
        "operation": "rotate_device_encryption_key",
        "ok": True,
        "dry_run": False,
        "rotated": True,
        "verified": True,
        "secrets_dir": str(target_dir),
        "key_path": str(main_path),
        "previous_key_path": str(prev_path),
        "previous_fingerprint": _fingerprint(old_key),
        "new_fingerprint": _fingerprint(new_key),
        "mode": oct(main_path.stat().st_mode & 0o777) if os.name != "nt" else "0o600",
        "previous_mode": oct(prev_path.stat().st_mode & 0o777) if os.name != "nt" else "0o600",
        "reencrypted_counts": counts,
    }


async def _run_db_step_async(
    db_url_or_engine: str | Engine | AsyncEngine,
    fn: Callable[[Any], Any],
    *,
    commit: bool,
) -> Any:
    if isinstance(db_url_or_engine, AsyncEngine):
        async with db_url_or_engine.begin() if commit else db_url_or_engine.connect() as conn:
            return await conn.run_sync(fn)

    if isinstance(db_url_or_engine, Engine):
        with db_url_or_engine.begin() if commit else db_url_or_engine.connect() as conn:
            return fn(conn)

    url = str(db_url_or_engine)
    if "+aiosqlite" in url or "+asyncpg" in url:
        engine = create_async_engine(url)
        try:
            async with engine.begin() if commit else engine.connect() as conn:
                return await conn.run_sync(fn)
        finally:
            await engine.dispose()

    sync_engine = create_engine(url)
    try:
        with sync_engine.begin() if commit else sync_engine.connect() as conn:
            return fn(conn)
    finally:
        sync_engine.dispose()


def rotate_device_encryption_key(
    secrets_dir: Path | str,
    db_url_or_engine: str | Engine | AsyncEngine | None = None,
    *,
    dry_run: bool = False,
    _inject_failure_after_key_swap: bool = False,
) -> dict[str, Any]:
    """Rotate ``encryption.key`` -> ``encryption.key.previous`` and re-encrypt DB rows.

    Accepts a sync or async SQLAlchemy engine/URL (or ``None`` for key-only rotation).
    When called from inside an already-running event loop with an ``AsyncEngine``,
    use ``await rotate_device_encryption_key_async(...)``.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            rotate_device_encryption_key_async(
                secrets_dir,
                db_url_or_engine,
                dry_run=dry_run,
                _inject_failure_after_key_swap=_inject_failure_after_key_swap,
            )
        )

    # Already inside an event loop: allow sync Engine or SQLite URL transparently.
    if isinstance(db_url_or_engine, AsyncEngine):
        raise RuntimeError(
            "Use `await rotate_device_encryption_key_async(...)` when passing an AsyncEngine inside an active event loop"
        )
    if isinstance(db_url_or_engine, str) and "+aiosqlite" in db_url_or_engine:
        db_url_or_engine = db_url_or_engine.replace("sqlite+aiosqlite://", "sqlite://", 1)

    target_dir = Path(secrets_dir)
    main_path = target_dir / "encryption.key"
    prev_path = target_dir / "encryption.key.previous"
    if not main_path.exists():
        raise FileNotFoundError(f"Device encryption key does not exist: {main_path}")
    old_key = main_path.read_bytes().strip()
    Fernet(old_key)
    prior_prev_bytes = prev_path.read_bytes().strip() if prev_path.exists() else None
    new_key = Fernet.generate_key()

    sync_engine: Engine | None = None
    owns_engine = False
    if isinstance(db_url_or_engine, Engine):
        sync_engine = db_url_or_engine
    elif isinstance(db_url_or_engine, str):
        sync_engine = create_engine(db_url_or_engine)
        owns_engine = True

    try:
        if dry_run:
            counts: dict[str, int] = {}
            if sync_engine is not None:
                with _scoped_secret_dir(target_dir), sync_engine.connect() as conn:
                    counts, _ = _reencrypt_db_sync(conn, old_key, new_key, dry_run=True)
            return {
                "operation": "rotate_device_encryption_key",
                "ok": True,
                "dry_run": True,
                "rotated": False,
                "secrets_dir": str(target_dir),
                "previous_fingerprint": _fingerprint(old_key),
                "reencrypted_counts": counts,
            }

        with _scoped_secret_dir(target_dir):
            _atomic_write_bytes(prev_path, old_key, 0o600)
            _atomic_write_bytes(main_path, new_key, 0o600)
            clear_device_key_cache()
            counts = {}
            try:
                if sync_engine is not None:
                    with sync_engine.begin() as conn:
                        counts, expectations = _reencrypt_db_sync(
                            conn,
                            old_key,
                            new_key,
                            dry_run=False,
                            inject_failure=_inject_failure_after_key_swap,
                        )
                    with sync_engine.connect() as conn:
                        _verify_reencrypted_db_sync(conn, old_key, new_key, expectations)
                elif _inject_failure_after_key_swap:
                    raise RuntimeError("Injected post-key-swap failure to test rollback safety")
            except Exception as exc:
                _restore_keys_on_rollback(main_path, prev_path, old_key, prior_prev_bytes)
                raise SecretRotationError(
                    f"Device encryption key rotation failed and rolled back cleanly: {exc}"
                ) from exc

        return {
            "operation": "rotate_device_encryption_key",
            "ok": True,
            "dry_run": False,
            "rotated": True,
            "verified": True,
            "secrets_dir": str(target_dir),
            "key_path": str(main_path),
            "previous_key_path": str(prev_path),
            "previous_fingerprint": _fingerprint(old_key),
            "new_fingerprint": _fingerprint(new_key),
            "mode": oct(main_path.stat().st_mode & 0o777) if os.name != "nt" else "0o600",
            "previous_mode": oct(prev_path.stat().st_mode & 0o777) if os.name != "nt" else "0o600",
            "reencrypted_counts": counts,
        }
    finally:
        if owns_engine and sync_engine is not None:
            sync_engine.dispose()


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def compute_volume_manifest(directory: Path | str) -> dict[str, dict[str, Any]]:
    """Return deterministic ``{rel_posix_path: {sha256, size}}`` for a volume directory."""
    root = Path(directory).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Volume directory does not exist: {root}")
    manifest: dict[str, dict[str, Any]] = {}
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        cur_path = Path(current)
        for dname in dirnames:
            dpath = cur_path / dname
            if dpath.is_symlink():
                raise VolumeIntegrityError(f"Symlink rejected in evidence volume: {dpath}")
        for fname in filenames:
            fpath = cur_path / fname
            if fpath.is_symlink():
                raise VolumeIntegrityError(f"Symlink rejected in evidence volume: {fpath}")
            rel = fpath.relative_to(root).as_posix()
            sha256_hex, size = _sha256_file(fpath)
            manifest[rel] = {"sha256": sha256_hex, "size": size}
    return manifest


def _manifest_digest(manifest: Mapping[str, Mapping[str, Any]]) -> str:
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _compare_manifests(
    expected: Mapping[str, Any],
    actual: Mapping[str, Mapping[str, Any]],
    *,
    stage: str,
) -> None:
    expected_hashes: dict[str, str] = {}
    for rel, val in expected.items():
        if isinstance(val, Mapping):
            expected_hashes[str(rel)] = str(val["sha256"])
        else:
            expected_hashes[str(rel)] = str(val)
    actual_hashes = {rel: meta["sha256"] for rel, meta in actual.items()}

    missing = sorted(set(expected_hashes) - set(actual_hashes))
    extra = sorted(set(actual_hashes) - set(expected_hashes))
    mismatched = sorted(
        rel
        for rel in set(expected_hashes) & set(actual_hashes)
        if expected_hashes[rel] != actual_hashes[rel]
    )
    if missing or extra or mismatched:
        raise VolumeIntegrityError(
            f"Volume integrity mismatch during {stage}: "
            f"missing={missing}, extra={extra}, mismatched={mismatched}"
        )


def _copy_volume_tree(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    for current, dirnames, filenames in os.walk(source, followlinks=False):
        dirnames.sort()
        filenames.sort()
        rel_dir = Path(current).relative_to(source)
        dest_dir = destination / rel_dir
        dest_dir.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            src_file = Path(current) / fname
            dst_file = dest_dir / fname
            shutil.copy2(src_file, dst_file)
            with dst_file.open("rb") as handle:
                os.fsync(handle.fileno())
        _fsync_dir(dest_dir)


def rotate_volume(
    source_dir: Path | str,
    target_dir: Path | str,
    *,
    verify_checksums: bool = True,
    dry_run: bool = False,
    expected_manifest: Mapping[str, Any] | None = None,
    _post_copy_hook: Callable[[Path], None] | None = None,
    _post_swap_hook: Callable[[Path], None] | None = None,
) -> dict[str, Any]:
    """Stage, SHA-256-verify, and atomically swap a media/evidence volume with ``.prev`` rollback."""
    src = Path(source_dir).resolve()
    dst = Path(target_dir).resolve()
    if not src.is_dir():
        raise FileNotFoundError(f"Source volume directory does not exist: {src}")
    if src == dst or src in dst.parents or dst in src.parents:
        raise ValueError(f"source_dir ({src}) and target_dir ({dst}) must not overlap")

    source_manifest = compute_volume_manifest(src)
    if verify_checksums and expected_manifest is not None:
        _compare_manifests(expected_manifest, source_manifest, stage="pre-copy source verification")

    total_bytes = sum(meta["size"] for meta in source_manifest.values())
    manifest_sha256 = _manifest_digest(source_manifest)
    prev_dir = dst.parent / f"{dst.name}.prev"

    if dry_run:
        return {
            "operation": "rotate_volume",
            "ok": True,
            "dry_run": True,
            "source_dir": str(src),
            "target_dir": str(dst),
            "prev_dir": str(prev_dir),
            "file_count": len(source_manifest),
            "total_bytes": total_bytes,
            "manifest_sha256": manifest_sha256,
            "verified": bool(verify_checksums),
            "rolled_back": False,
        }

    dst.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = dst.parent / f".{dst.name}.staging.{os.getpid()}.{secrets.token_hex(6)}"
    old_prev_backup: Path | None = None
    had_target = False

    try:
        _copy_volume_tree(src, staging_dir)
        if _post_copy_hook is not None:
            _post_copy_hook(staging_dir)

        if verify_checksums:
            staged_manifest = compute_volume_manifest(staging_dir)
            _compare_manifests(source_manifest, staged_manifest, stage="staging verification")

        if dst.exists():
            had_target = True
            if prev_dir.exists():
                old_prev_backup = (
                    dst.parent / f".{dst.name}.prev.old.{os.getpid()}.{secrets.token_hex(6)}"
                )
                os.rename(prev_dir, old_prev_backup)
            os.rename(dst, prev_dir)

        try:
            os.rename(staging_dir, dst)
            _fsync_dir(dst.parent)
        except Exception:
            if had_target and prev_dir.exists() and not dst.exists():
                os.rename(prev_dir, dst)
            if old_prev_backup is not None and old_prev_backup.exists() and not prev_dir.exists():
                os.rename(old_prev_backup, prev_dir)
            raise

        if _post_swap_hook is not None:
            _post_swap_hook(dst)

        if verify_checksums:
            try:
                post_manifest = compute_volume_manifest(dst)
                _compare_manifests(source_manifest, post_manifest, stage="post-swap verification")
            except Exception as exc:
                failed_dir = dst.parent / f".{dst.name}.failed.{os.getpid()}.{secrets.token_hex(6)}"
                os.rename(dst, failed_dir)
                if had_target and prev_dir.exists():
                    os.rename(prev_dir, dst)
                if old_prev_backup is not None and old_prev_backup.exists():
                    os.rename(old_prev_backup, prev_dir)
                _fsync_dir(dst.parent)
                shutil.rmtree(failed_dir, ignore_errors=True)
                raise VolumeIntegrityError(
                    f"Post-swap checksum verification failed; rolled back to previous volume: {exc}"
                ) from exc

        if old_prev_backup is not None and old_prev_backup.exists():
            shutil.rmtree(old_prev_backup, ignore_errors=True)

        return {
            "operation": "rotate_volume",
            "ok": True,
            "dry_run": False,
            "source_dir": str(src),
            "target_dir": str(dst),
            "prev_dir": str(prev_dir) if had_target else None,
            "file_count": len(source_manifest),
            "total_bytes": total_bytes,
            "manifest_sha256": manifest_sha256,
            "verified": bool(verify_checksums),
            "rolled_back": False,
        }
    except Exception:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        raise


def rollback_volume(target_dir: Path | str) -> dict[str, Any]:
    """Restore ``<target_dir>.prev`` back into ``<target_dir>`` atomically."""
    dst = Path(target_dir).resolve()
    prev_dir = dst.parent / f"{dst.name}.prev"
    if not prev_dir.is_dir():
        raise FileNotFoundError(f"Previous rollback volume does not exist: {prev_dir}")

    discard = dst.parent / f".{dst.name}.rolledback.{os.getpid()}.{secrets.token_hex(6)}"
    had_dst = dst.exists()
    if had_dst:
        os.rename(dst, discard)
    try:
        os.rename(prev_dir, dst)
        _fsync_dir(dst.parent)
    except Exception:
        if had_dst and discard.exists() and not dst.exists():
            os.rename(discard, dst)
        raise
    if discard.exists():
        shutil.rmtree(discard, ignore_errors=True)
    manifest = compute_volume_manifest(dst)
    return {
        "operation": "rollback_volume",
        "ok": True,
        "target_dir": str(dst),
        "file_count": len(manifest),
        "manifest_sha256": _manifest_digest(manifest),
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Atomic secret and evidence-volume rotation tool for Sentinel."
    )
    parser.add_argument(
        "--secrets-dir",
        type=Path,
        default=None,
        help="Directory holding encryption.key and jwt-signing.key.",
    )
    parser.add_argument(
        "--redis-secrets-dir",
        type=Path,
        default=None,
        help="Directory holding redis.password and redis-transient.password (defaults to --secrets-dir).",
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="Optional SQLAlchemy database URL for live re-encryption during device key rotation.",
    )
    parser.add_argument("--redis", action="store_true", help="Rotate Redis password files.")
    parser.add_argument("--jwt", action="store_true", help="Rotate JWT signing secret.")
    parser.add_argument("--device-key", action="store_true", help="Rotate device encryption key.")
    parser.add_argument("--volume", action="store_true", help="Rotate and verify an evidence volume.")
    parser.add_argument("--source-dir", type=Path, default=None, help="Source volume directory.")
    parser.add_argument("--target-dir", type=Path, default=None, help="Target volume directory.")
    parser.add_argument(
        "--no-verify-checksums",
        action="store_true",
        help="Skip SHA-256 verification during volume rotation (not recommended).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report planned operations without mutating disk or DB.")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if not any((args.redis, args.jwt, args.device_key, args.volume)):
        print("Specify at least one operation: --redis, --jwt, --device-key, or --volume", file=sys.stderr)
        return 2

    operations: list[dict[str, Any]] = []
    if args.redis:
        redis_dir = args.redis_secrets_dir or args.secrets_dir
        if redis_dir is None:
            print("--redis requires --redis-secrets-dir or --secrets-dir", file=sys.stderr)
            return 2
        operations.append(rotate_redis_passwords(redis_dir, dry_run=args.dry_run))

    if args.jwt:
        if args.secrets_dir is None:
            print("--jwt requires --secrets-dir", file=sys.stderr)
            return 2
        operations.append(rotate_jwt_secret(args.secrets_dir, dry_run=args.dry_run))

    if args.device_key:
        if args.secrets_dir is None:
            print("--device-key requires --secrets-dir", file=sys.stderr)
            return 2
        operations.append(
            rotate_device_encryption_key(
                args.secrets_dir,
                args.db_url,
                dry_run=args.dry_run,
            )
        )

    if args.volume:
        if args.source_dir is None or args.target_dir is None:
            print("--volume requires --source-dir and --target-dir", file=sys.stderr)
            return 2
        operations.append(
            rotate_volume(
                args.source_dir,
                args.target_dir,
                verify_checksums=not args.no_verify_checksums,
                dry_run=args.dry_run,
            )
        )

    report = {
        "ok": all(op.get("ok") for op in operations),
        "dry_run": args.dry_run,
        "operations": operations,
    }
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for op in operations:
            mode_label = "DRY-RUN" if op.get("dry_run") else "OK"
            print(f"[{mode_label}] {op['operation']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
