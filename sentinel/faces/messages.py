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
from sentinel.faces.model_manifest import (
    EMBEDDER_MODEL,
    SUPPORTED_ENCRYPTION_VERSIONS,
    FaceModelError,
    get_embedding_model_spec,
)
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


def extract_embedding_metadata(
    payload: dict,
    *,
    default_model: str = EMBEDDER_MODEL,
) -> tuple[str, int, str]:
    """Validate ``embedding_model``, ``embedding_dim``, and ``encryption_version`` in a signed payload.

    Returns ``(model_id, embedding_dim, encryption_version)`` or raises
    :class:`MessageRejected` if the model is unregistered, the dimension does
    not match the registered spec, or the encryption version is unsupported.
    """
    raw_model = payload.get("embedding_model")
    model_id = default_model if raw_model is None else str(raw_model)
    try:
        spec = get_embedding_model_spec(model_id)
    except (FaceModelError, ValueError) as exc:
        raise MessageRejected(f"unregistered embedding model: {exc}") from exc

    raw_dim = payload.get("embedding_dim")
    if raw_dim is not None:
        if isinstance(raw_dim, bool):
            raise MessageRejected("invalid embedding_dim: boolean not allowed")
        try:
            parsed_dim = int(raw_dim)
        except (TypeError, ValueError) as exc:
            raise MessageRejected(f"invalid embedding_dim: {raw_dim!r}") from exc
        if parsed_dim != spec.dim:
            raise MessageRejected(
                f"embedding_dim mismatch for model {spec.model_id!r}: "
                f"expected {spec.dim}, got {parsed_dim}"
            )

    raw_ver = payload.get("encryption_version")
    enc_ver = spec.encryption_version if raw_ver is None else str(raw_ver)
    if enc_ver not in SUPPORTED_ENCRYPTION_VERSIONS:
        raise MessageRejected(f"unsupported encryption_version: {enc_ver!r}")

    return spec.model_id, spec.dim, enc_ver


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
    "extract_embedding_metadata",
    "new_msg_id",
    "open_blob",
    "open_crop",
    "open_envelope",
    "seal_blob",
    "seal_crop",
]
