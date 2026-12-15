"""Purpose-bound keys, authenticated encryption, and message signing for biometric data.

Every purpose gets its own key derived with HKDF from the installation device key,
so a key used for one hop (for example, crop transport) cannot decrypt or sign
another (for example, stored embeddings). Ciphertexts carry a version and key id
so keys can be rotated: decryption also accepts the previous device key if one is
kept at ``<secret_dir>/encryption.key.previous``.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import lru_cache
import hashlib
import hmac
import json
import os
import struct
from typing import Any
import base64

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from sentinel.utils.envelope import PURPOSES, cached_device_keys, clear_device_key_cache

_VERSION_V1 = b"v1"
_VERSION_V2 = b"v2"
_VERSION = _VERSION_V2
_NONCE_BYTES = 12


class FaceCryptoError(Exception):
    """Raised when data cannot be authenticated or decrypted."""


def _device_keys() -> list[bytes]:
    return cached_device_keys()


@lru_cache(maxsize=64)
def _derive(device_key: bytes, purpose: str) -> bytes:
    if purpose not in PURPOSES:
        raise ValueError(f"Unknown key purpose: {purpose}")
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"sentinel-face-keys",
        info=purpose.encode("ascii"),
    ).derive(device_key)


def _key_id(key: bytes) -> bytes:
    return hashlib.sha256(key).hexdigest()[:8].encode("ascii")


def purpose_keys(purpose: str) -> list[tuple[bytes, bytes]]:
    """(key_id, key) pairs, current key first."""
    return [(_key_id(k), k) for k in (_derive(d, purpose) for d in _device_keys())]


def _aad_v1(parts: Iterable[Any]) -> bytes:
    return "|".join(str(p) for p in parts).encode("utf-8")


def _aad_v2(parts: Iterable[Any]) -> bytes:
    """Length-prefixed AAD framing preventing delimiter-injection collisions."""
    encoded = [str(p).encode("utf-8") for p in parts]
    chunks = [struct.pack(">I", len(encoded))]
    for item in encoded:
        chunks.append(struct.pack(">I", len(item)))
        chunks.append(item)
    return b"".join(chunks)


def _aad(parts: Iterable[Any]) -> bytes:
    return _aad_v2(parts)


def encrypt(purpose: str, plaintext: bytes, aad_parts: Iterable[Any]) -> bytes:
    """AES-256-GCM. Layout: b"v2:" + kid(8) + b":" + nonce(12) + ciphertext+tag."""
    kid, key = purpose_keys(purpose)[0]
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, plaintext, _aad_v2(aad_parts))
    return _VERSION_V2 + b":" + kid + b":" + nonce + sealed


def decrypt(purpose: str, blob: bytes, aad_parts: Iterable[Any]) -> bytes:
    """Authenticate and decrypt (v2 length-prefixed AAD with v1 legacy fallback)."""
    parts_list = list(aad_parts)
    try:
        version, kid, rest = blob.split(b":", 2)
    except ValueError as exc:
        raise FaceCryptoError("Malformed ciphertext") from exc
    if len(rest) <= _NONCE_BYTES:
        raise FaceCryptoError("Unsupported ciphertext version")
    if version == _VERSION_V2:
        aad = _aad_v2(parts_list)
    elif version == _VERSION_V1:
        aad = _aad_v1(parts_list)
    else:
        raise FaceCryptoError("Unsupported ciphertext version")
    for candidate_kid, key in purpose_keys(purpose):
        if candidate_kid != kid:
            continue
        try:
            return AESGCM(key).decrypt(rest[:_NONCE_BYTES], rest[_NONCE_BYTES:], aad)
        except Exception as exc:  # cryptography raises InvalidTag
            raise FaceCryptoError("Ciphertext failed authentication") from exc
    raise FaceCryptoError("No key available for this ciphertext")


def needs_rekey(blob: bytes, purpose: str) -> bool:
    current_kid = purpose_keys(purpose)[0][0]
    return not blob.startswith(_VERSION_V2 + b":" + current_kid + b":")


def canonical_json(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def sign(purpose: str, payload: dict[str, Any]) -> str:
    """HMAC-SHA256 over canonical JSON with the current purpose key."""
    _, key = purpose_keys(purpose)[0]
    return base64.urlsafe_b64encode(hmac.new(key, canonical_json(payload), hashlib.sha256).digest()).decode("ascii")


def verify(purpose: str, payload: dict[str, Any], signature: str) -> bool:
    try:
        provided = base64.urlsafe_b64decode(signature.encode("ascii"))
    except Exception:
        return False
    message = canonical_json(payload)
    return any(
        hmac.compare_digest(hmac.new(key, message, hashlib.sha256).digest(), provided)
        for _, key in purpose_keys(purpose)
    )


def subject_ref(tenant_id: int, face_id: int) -> str:
    """Pseudonymous, stable reference for audit records (never a name)."""
    _, key = purpose_keys("audit-subject-v1")[0]
    return hmac.new(key, f"{tenant_id}|{face_id}".encode(), hashlib.sha256).hexdigest()[:32]


__all__ = [
    "FaceCryptoError",
    "PURPOSES",
    "canonical_json",
    "clear_device_key_cache",
    "decrypt",
    "encrypt",
    "needs_rekey",
    "purpose_keys",
    "sign",
    "subject_ref",
    "verify",
]
