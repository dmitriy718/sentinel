"""Purpose-bound keys, authenticated encryption, and message signing for biometric data.

Every purpose gets its own key derived with HKDF from the installation device key,
so a key used for one hop (for example, crop transport) cannot decrypt or sign
another (for example, stored embeddings). Ciphertexts carry a version and key id
so keys can be rotated: decryption also accepts the previous device key if one is
kept at ``<secret_dir>/encryption.key.previous``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from collections.abc import Iterable
from functools import lru_cache
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from sentinel.utils.security import _default_secret_dir, get_device_key

PURPOSES = frozenset(
    {
        "face-embedding-v1",
        "face-media-v1",
        "face-crop-v1",
        "face-event-v1",
        "face-job-v1",
        "face-heartbeat-v1",
        "audit-subject-v1",
        "pattern-event-v1",
    }
)
_VERSION = b"v1"
_NONCE_BYTES = 12


class FaceCryptoError(Exception):
    """Raised when data cannot be authenticated or decrypted."""


def _device_keys() -> list[bytes]:
    keys = [get_device_key()]
    previous = _default_secret_dir() / "encryption.key.previous"
    if previous.exists():
        keys.append(previous.read_bytes().strip())
    return keys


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


def _aad(parts: Iterable[Any]) -> bytes:
    return "|".join(str(p) for p in parts).encode("utf-8")


def encrypt(purpose: str, plaintext: bytes, aad_parts: Iterable[Any]) -> bytes:
    """AES-256-GCM. Layout: b"v1:" + kid(8) + b":" + nonce(12) + ciphertext+tag."""
    kid, key = purpose_keys(purpose)[0]
    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(key).encrypt(nonce, plaintext, _aad(aad_parts))
    return _VERSION + b":" + kid + b":" + nonce + sealed


def decrypt(purpose: str, blob: bytes, aad_parts: Iterable[Any]) -> bytes:
    """Authenticate and decrypt. The AAD must match exactly what was bound."""
    try:
        version, kid, rest = blob.split(b":", 2)
    except ValueError as exc:
        raise FaceCryptoError("Malformed ciphertext") from exc
    if version != _VERSION or len(rest) <= _NONCE_BYTES:
        raise FaceCryptoError("Unsupported ciphertext version")
    aad = _aad(aad_parts)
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
    return not blob.startswith(_VERSION + b":" + current_kid + b":")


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
