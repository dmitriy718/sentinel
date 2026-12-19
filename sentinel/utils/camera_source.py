"""Protection and stable matching for camera connection strings."""

from __future__ import annotations

import hashlib
import hmac

from sentinel.utils.security import (
    decrypt_with_device_keys,
    encrypt_value,
    get_device_key,
)

_PREFIX = "enc:v1:"


def protect_camera_uri(uri: str, source_type: str) -> str:
    """Encrypt network camera URIs; local device identifiers are not secrets."""
    if source_type != "rtsp" or uri.startswith(_PREFIX):
        return uri
    return _PREFIX + encrypt_value(uri, get_device_key())


def reveal_camera_uri(value: str) -> str:
    """Return a plaintext camera URI, supporting legacy unencrypted rows and key rotation."""
    if not value.startswith(_PREFIX):
        return value
    return decrypt_with_device_keys(value.removeprefix(_PREFIX))


def camera_source_fingerprint(uri: str, source_type: str) -> str:
    """Installation-local keyed fingerprint for duplicate detection."""
    canonical = f"{source_type}\0{uri}".encode("utf-8")
    return hmac.new(get_device_key(), canonical, hashlib.sha256).hexdigest()
