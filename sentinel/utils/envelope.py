"""Shared HKDF purpose-bound HMAC stream envelope primitives (biometric-free).

Provides signed, freshness-checked, replay-protected Redis stream envelopes for
both non-biometric pipelines (Early Warning pattern events) and face event
streams without importing ``sentinel.faces.*`` in non-biometric modules.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import hmac
import json
import math
import threading
import time
from typing import Any
import uuid

from cryptography.hazmat.primitives import hashes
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

FRESHNESS_SECONDS = 30.0
REPLAY_TTL_SECONDS = 120

_DEVICE_KEYS_LOCK = threading.Lock()
_DEVICE_KEYS_CACHE: tuple[
    tuple[str, tuple[int, int], tuple[int, int] | None],
    tuple[bytes, ...],
] | None = None


class MessageRejected(Exception):
    """A message failed authentication, freshness, or replay checks."""


def new_msg_id() -> str:
    return uuid.uuid4().hex


def clear_device_key_cache() -> None:
    """Clear in-process ``st_mtime_ns`` device key cache (for key rotation tests)."""
    global _DEVICE_KEYS_CACHE
    with _DEVICE_KEYS_LOCK:
        _DEVICE_KEYS_CACHE = None
    derive_purpose_key.cache_clear()


def cached_device_keys() -> list[bytes]:
    """Return ``[current_key, optional_previous_key]`` cached by file ``st_mtime_ns``."""
    global _DEVICE_KEYS_CACHE
    secret_dir = _default_secret_dir()
    main_path = secret_dir / "encryption.key"
    prev_path = secret_dir / "encryption.key.previous"

    if not main_path.exists():
        get_device_key()

    main_stat = main_path.stat()
    main_sig = (int(main_stat.st_mtime_ns), int(main_stat.st_size))
    prev_sig: tuple[int, int] | None = None
    if prev_path.exists():
        pstat = prev_path.stat()
        prev_sig = (int(pstat.st_mtime_ns), int(pstat.st_size))

    cache_sig = (str(secret_dir), main_sig, prev_sig)
    with _DEVICE_KEYS_LOCK:
        if _DEVICE_KEYS_CACHE is not None and _DEVICE_KEYS_CACHE[0] == cache_sig:
            return list(_DEVICE_KEYS_CACHE[1])

        keys = [get_device_key()]
        if prev_sig is not None and prev_path.exists():
            prev_bytes = prev_path.read_bytes().strip()
            if prev_bytes:
                keys.append(prev_bytes)
        _DEVICE_KEYS_CACHE = (cache_sig, tuple(keys))
        return list(keys)


@lru_cache(maxsize=64)
def derive_purpose_key(device_key: bytes, purpose: str) -> bytes:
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
    """Return ``(key_id, derived_key)`` pairs, current key first."""
    return [(_key_id(k), k) for k in (derive_purpose_key(d, purpose) for d in cached_device_keys())]


def canonical_json(data: dict[str, Any]) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def sign_purpose(purpose: str, payload: dict[str, Any]) -> str:
    """HMAC-SHA256 over canonical JSON with the current purpose key."""
    _, key = purpose_keys(purpose)[0]
    return base64.urlsafe_b64encode(
        hmac.new(key, canonical_json(payload), hashlib.sha256).digest()
    ).decode("ascii")


def verify_purpose(purpose: str, payload: dict[str, Any], signature: str) -> bool:
    try:
        provided = base64.b64decode(signature.encode("ascii"), altchars=b"-_", validate=True)
    except Exception:
        return False
    message = canonical_json(payload)
    return any(
        hmac.compare_digest(hmac.new(key, message, hashlib.sha256).digest(), provided)
        for _, key in purpose_keys(purpose)
    )


@dataclass(frozen=True)
class Envelope:
    type: str
    msg_id: str
    ts: float
    camera_id: int
    payload: dict[str, Any]


def _signed_view(kind: str, msg_id: str, ts: float, camera_id: int, payload_json: str) -> dict[str, Any]:
    return {
        "type": kind,
        "msg_id": msg_id,
        "ts": f"{ts:.6f}",
        "camera_id": int(camera_id),
        "payload": payload_json,
    }


def build_envelope(
    purpose: str,
    kind: str,
    camera_id: int,
    payload: dict[str, Any],
    *,
    msg_id: str | None = None,
    ts: float | None = None,
) -> dict[str, str]:
    """Build Redis stream fields for a signed message."""
    msg_id = msg_id or new_msg_id()
    ts = time.time() if ts is None else ts
    payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    view = _signed_view(kind, msg_id, ts, camera_id, payload_json)
    return {
        "type": kind,
        "msg_id": msg_id,
        "ts": f"{ts:.6f}",
        "camera_id": str(int(camera_id)),
        "payload": payload_json,
        "sig": sign_purpose(purpose, view),
    }


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def open_envelope(
    purpose: str,
    fields: dict[Any, Any],
    *,
    replay_store: Any = None,
    now: float | None = None,
    max_age: float = FRESHNESS_SECONDS,
    allowed_types: frozenset[str] | None = None,
    replay_key_prefix: str = "sentinel:faces:seen",
) -> Envelope:
    """Verify signature, freshness, and optional replay guard; return parsed envelope."""
    try:
        f = {_text(k): _text(v) for k, v in fields.items()}
        kind, msg_id, ts_text, camera_text = f["type"], f["msg_id"], f["ts"], f["camera_id"]
        payload_json, sig = f["payload"], f["sig"]
        ts, camera_id = float(ts_text), int(camera_text)
    except (KeyError, ValueError) as exc:
        raise MessageRejected("malformed message") from exc
    if allowed_types is not None and kind not in allowed_types:
        raise MessageRejected(f"unexpected message type {kind!r}")
    if len(msg_id) != 32 or not all(c in "0123456789abcdef" for c in msg_id):
        raise MessageRejected("malformed message id")
    if not verify_purpose(purpose, _signed_view(kind, msg_id, ts, camera_id, payload_json), sig):
        raise MessageRejected("bad signature")
    now = time.time() if now is None else now
    if not math.isfinite(ts) or not math.isfinite(now) or abs(now - ts) > max_age:
        raise MessageRejected("stale message")
    if replay_store is not None:
        key = f"{replay_key_prefix}:{purpose}:{msg_id}"
        if not replay_store.set(key, "1", nx=True, ex=REPLAY_TTL_SECONDS):
            raise MessageRejected("replayed message")
    try:
        payload = json.loads(payload_json)
    except ValueError as exc:
        raise MessageRejected("malformed payload") from exc
    if not isinstance(payload, dict):
        raise MessageRejected("malformed payload")
    return Envelope(kind, msg_id, ts, camera_id, payload)


__all__ = [
    "Envelope",
    "FRESHNESS_SECONDS",
    "MessageRejected",
    "PURPOSES",
    "REPLAY_TTL_SECONDS",
    "build_envelope",
    "cached_device_keys",
    "canonical_json",
    "clear_device_key_cache",
    "derive_purpose_key",
    "new_msg_id",
    "open_envelope",
    "purpose_keys",
    "sign_purpose",
    "verify_purpose",
]
