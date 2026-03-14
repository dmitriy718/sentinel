"""Tests for security utilities."""

import pytest

from sentinel.utils.security import (
    decrypt_value,
    encrypt_value,
    get_device_key,
    hash_password,
    verify_password,
)


def test_password_hash_and_verify():
    """Hashed password verifies correctly."""
    password = "test-password-123!"
    hashed = hash_password(password)
    assert hashed != password
    assert verify_password(password, hashed) is True


def test_password_verify_wrong_password():
    """Wrong password does not verify."""
    hashed = hash_password("correct-password")
    assert verify_password("wrong-password", hashed) is False


def test_encrypt_decrypt_roundtrip():
    """Encrypted value decrypts back to original."""
    key = get_device_key()
    original = "my-secret-api-key-12345"
    encrypted = encrypt_value(original, key)
    assert encrypted != original
    decrypted = decrypt_value(encrypted, key)
    assert decrypted == original


def test_encrypt_produces_different_ciphertext():
    """Same plaintext produces different ciphertext each time (Fernet uses random IV)."""
    key = get_device_key()
    plaintext = "test-secret"
    enc1 = encrypt_value(plaintext, key)
    enc2 = encrypt_value(plaintext, key)
    assert enc1 != enc2


def test_decrypt_wrong_key_fails():
    """Decryption with wrong key raises an error."""
    from cryptography.fernet import Fernet

    key1 = Fernet.generate_key()
    key2 = Fernet.generate_key()
    encrypted = encrypt_value("secret", key1)
    with pytest.raises(Exception):
        decrypt_value(encrypted, key2)


def test_device_key_is_stable():
    """Device key is deterministic (same on repeated calls)."""
    key1 = get_device_key()
    key2 = get_device_key()
    assert key1 == key2
