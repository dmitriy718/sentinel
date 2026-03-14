"""Security utilities: password hashing, Fernet encryption, device key derivation."""

from __future__ import annotations

import base64
import hashlib
import platform
import uuid

from cryptography.fernet import Fernet
from passlib.context import CryptContext

_pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def hash_password(password: str) -> str:
    """Hash a password with bcrypt."""
    return _pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a password against its bcrypt hash."""
    return _pwd_context.verify(plain_password, hashed_password)


def get_device_key() -> bytes:
    """Derive a Fernet-compatible encryption key from device hardware identifiers.

    Uses a combination of machine-id and hostname as the seed, run through
    PBKDF2 to produce a 32-byte key suitable for Fernet.

    Returns:
        bytes: A URL-safe base64-encoded 32-byte key.
    """
    try:
        with open("/etc/machine-id") as f:
            machine_id = f.read().strip()
    except FileNotFoundError:
        machine_id = str(uuid.getnode())

    seed = f"{machine_id}:{platform.node()}".encode()

    derived = hashlib.pbkdf2_hmac(
        "sha256",
        seed,
        salt=b"sentinel-ai-device-key-v1",
        iterations=100_000,
    )

    return base64.urlsafe_b64encode(derived[:32])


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
