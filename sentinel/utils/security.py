"""Security utilities: password hashing, Fernet encryption, device key derivation."""

from __future__ import annotations

import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from passlib.context import CryptContext

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
_DUMMY_PASSWORD_HASH = _pwd_context.hash("sentinel-dummy-password-never-valid")


def hash_password(password: str) -> str:
    """Hash a password with bcrypt."""
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password must not exceed 72 UTF-8 bytes")
    return _pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its bcrypt hash."""
    if len(plain_password.encode("utf-8")) > 72:
        return False
    return _pwd_context.verify(plain_password, hashed_password)


def verify_password_or_dummy(plain_password: str, hashed_password: str | None) -> bool:
    """Perform a bcrypt check even when an account does not exist."""
    return verify_password(plain_password, hashed_password or _DUMMY_PASSWORD_HASH)


def _default_secret_dir() -> Path:
    configured = os.getenv("SENTINEL_SECURITY_SECRET_DIR") or os.getenv(
        "SENTINEL_SECURITY__SECRET_DIR"
    )
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        base = Path(os.getenv("PROGRAMDATA", Path.home()))
        return base / "Sentinel" / "secrets"
    appliance_data = Path("/mnt/sentinel-data")
    if appliance_data.is_dir() and os.access(appliance_data, os.W_OK):
        return appliance_data / "secrets"
    system_dir = Path("/var/lib/sentinel/secrets")
    if system_dir.parent.exists() and os.access(system_dir.parent, os.W_OK):
        return system_dir
    return Path.home() / ".sentinel" / "secrets"


def get_or_create_secret(name: str, length: int = 48) -> bytes:
    """Load a persistent local secret or create it with owner-only access."""
    if not name or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_." for char in name):
        raise ValueError("Invalid secret name")
    directory = _default_secret_dir()
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name != "nt":
        directory.chmod(0o700)
    path = directory / name
    try:
        value = path.read_bytes().strip()
    except FileNotFoundError:
        value = secrets.token_urlsafe(length).encode("ascii")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as secret_file:
                secret_file.write(value)
                secret_file.flush()
                os.fsync(secret_file.fileno())
            if os.name != "nt":
                path.chmod(0o600)
        except FileExistsError:
            value = path.read_bytes().strip()
    if len(value) < 32:
        raise RuntimeError(f"Secret file is too short: {path}")
    return value


def get_device_key() -> bytes:
    """Return a persistent Fernet key independent of replaceable hardware."""
    key_path = _default_secret_dir() / "encryption.key"
    if key_path.exists():
        key = key_path.read_bytes().strip()
        Fernet(key)  # validate before returning
        return key
    directory = key_path.parent
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    if os.name != "nt":
        directory.chmod(0o700)
    key = Fernet.generate_key()
    try:
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as key_file:
            key_file.write(key)
            key_file.flush()
            os.fsync(key_file.fileno())
        if os.name != "nt":
            key_path.chmod(0o600)
    except FileExistsError:
        key = key_path.read_bytes().strip()
    Fernet(key)
    return key


def encrypt_value(plaintext: str, key: bytes) -> str:
    """Encrypt a string value using Fernet symmetric encryption.

    Args:
        plaintext: The value to encrypt.
        key: Fernet-compatible key (from get_device_key).

    Returns:
        Base64-encoded encrypted string.
    """
    f = Fernet(key)
    return f.encrypt(plaintext.encode()).decode()


def decrypt_value(encrypted: str, key: bytes) -> str:
    """Decrypt a Fernet-encrypted value.

    Args:
        encrypted: Base64-encoded encrypted string.
        key: Fernet-compatible key (from get_device_key).

    Returns:
        Decrypted plaintext string.
    """
    f = Fernet(key)
    return f.decrypt(encrypted.encode()).decode()


def get_device_keys() -> list[bytes]:
    """Return ``[current_key]`` plus ``previous_key`` when ``encryption.key.previous`` exists."""
    keys = [get_device_key()]
    prev_path = _default_secret_dir() / "encryption.key.previous"
    if prev_path.exists():
        prev_key = prev_path.read_bytes().strip()
        if prev_key and prev_key != keys[0]:
            Fernet(prev_key)
            keys.append(prev_key)
    return keys


def decrypt_with_device_keys(encrypted: str) -> str:
    """Decrypt a Fernet value trying the current key then ``encryption.key.previous``."""
    last_exc: Exception | None = None
    for key in get_device_keys():
        try:
            return decrypt_value(encrypted, key)
        except Exception as exc:
            last_exc = exc
    assert last_exc is not None
    raise last_exc
