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
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sentinel.faces import crypto

EVENT_PURPOSE = "face-event-v1"
JOB_PURPOSE = "face-job-v1"
CROP_PURPOSE = "face-crop-v1"
HEARTBEAT_PURPOSE = "face-heartbeat-v1"

FRESHNESS_SECONDS = 30.0
REPLAY_TTL_SECONDS = 120


class MessageRejected(Exception):
    """A message failed authentication, freshness, or replay checks."""


def new_msg_id() -> str:
    return uuid.uuid4().hex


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


# ── signed envelopes ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Envelope:
    type: str
    msg_id: str
    ts: float
    camera_id: int
    payload: dict[str, Any]


def _signed_view(kind: str, msg_id: str, ts: float, camera_id: int, payload_json: str) -> dict[str, Any]:
    return {"type": kind, "msg_id": msg_id, "ts": f"{ts:.6f}", "camera_id": int(camera_id), "payload": payload_json}


def build_envelope(
    purpose: str,
    kind: str,
    camera_id: int,
    payload: dict[str, Any],
    *,
    msg_id: str | None = None,
    ts: float | None = None,
) -> dict[str, str]:
    """Redis stream fields for a signed message."""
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
        "sig": crypto.sign(purpose, view),
    }


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def open_envelope(
    purpose: str,
    fields: dict,
    *,
    replay_store=None,
    now: float | None = None,
    max_age: float = FRESHNESS_SECONDS,
    allowed_types: frozenset[str] | None = None,
) -> Envelope:
    """Verify signature, freshness and replay; return the parsed envelope."""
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
    if not crypto.verify(purpose, _signed_view(kind, msg_id, ts, camera_id, payload_json), sig):
        raise MessageRejected("bad signature")
    now = time.time() if now is None else now
    if abs(now - ts) > max_age:
        raise MessageRejected("stale message")
    if replay_store is not None:
        key = f"sentinel:faces:seen:{purpose}:{msg_id}"
        if not replay_store.set(key, "1", nx=True, ex=REPLAY_TTL_SECONDS):
            raise MessageRejected("replayed message")
    try:
        payload = json.loads(payload_json)
    except ValueError as exc:
        raise MessageRejected("malformed payload") from exc
    if not isinstance(payload, dict):
        raise MessageRejected("malformed payload")
    return Envelope(kind, msg_id, ts, camera_id, payload)
