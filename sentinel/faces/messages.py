"""Signed, replay-protected messages and encrypted blobs between face components.

Hops (each with its own HKDF purpose key, see :mod:`sentinel.faces.crypto`):

* inference -> faces service: crops on ``redis-transient`` (``face-crop-v1``),
  AES-GCM with AAD ``camera|track|capture_ts|msg_id``.
* faces service -> worker: events on main Redis (``face-event-v1`` HMAC over
  ``type``, ``msg_id``, ``ts``, ``camera_id`` and the payload). Any biometric
  blob inside an event (embedding, thumbnail) is AES-GCM with ``face-job-v1``
  and AAD ``camera|msg_id|ts|type``. Names never travel over Redis.

Every receiver checks the signature, a freshness window, and a consumed-id
cache (``SET NX EX``) so a valid message cannot be replayed.
"""

from __future__ import annotations

import base64

from sentinel.faces import crypto
from sentinel.utils.envelope import (
    FRESHNESS_SECONDS,
    REPLAY_TTL_SECONDS,
    Envelope,
    MessageRejected,
    build_envelope,
    new_msg_id,
    open_envelope,
)

EVENT_PURPOSE = "face-event-v1"
JOB_PURPOSE = "face-job-v1"
CROP_PURPOSE = "face-crop-v1"
HEARTBEAT_PURPOSE = "face-heartbeat-v1"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


# ── crops (inference -> faces service) ───────────────────────────────────


def seal_crop(camera_id: int, track_id: int, capture_ts: float, msg_id: str, plaintext: bytes) -> bytes:
    return crypto.encrypt(CROP_PURPOSE, plaintext, (camera_id, track_id, f"{capture_ts:.6f}", msg_id))


def open_crop(camera_id: int, track_id: int, capture_ts: float, msg_id: str, blob: bytes) -> bytes:
    try:
        return crypto.decrypt(CROP_PURPOSE, blob, (camera_id, track_id, f"{capture_ts:.6f}", msg_id))
    except crypto.FaceCryptoError as exc:
        raise MessageRejected(f"crop failed authentication: {exc}") from exc


# ── event blobs (faces service -> worker) ────────────────────────────────


def seal_blob(camera_id: int, msg_id: str, ts: float, kind: str, plaintext: bytes) -> str:
    return _b64(crypto.encrypt(JOB_PURPOSE, plaintext, (camera_id, msg_id, f"{ts:.6f}", kind)))


def open_blob(camera_id: int, msg_id: str, ts: float, kind: str, sealed: str) -> bytes:
    try:
        return crypto.decrypt(JOB_PURPOSE, _unb64(sealed), (camera_id, msg_id, f"{ts:.6f}", kind))
    except (crypto.FaceCryptoError, ValueError) as exc:
        raise MessageRejected(f"event blob failed authentication: {exc}") from exc


__all__ = [
    "CROP_PURPOSE",
    "EVENT_PURPOSE",
    "Envelope",
    "FRESHNESS_SECONDS",
    "HEARTBEAT_PURPOSE",
    "JOB_PURPOSE",
    "MessageRejected",
    "REPLAY_TTL_SECONDS",
    "build_envelope",
    "new_msg_id",
    "open_blob",
    "open_crop",
    "open_envelope",
    "seal_blob",
    "seal_crop",
]
