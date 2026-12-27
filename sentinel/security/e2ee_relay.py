"""Zero-knowledge E2EE media relay AEAD and GF(256) Shamir secret sharing (F4.16)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import os
import secrets
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_FORBIDDEN_CUSTODY_KEYS = frozenset(
    {"private_key", "raw_dek", "plaintext", "secret", "passphrase", "frame_bgr", "master_key"}
)

# Precompute GF(2^8) log / exp tables with AES polynomial x^8 + x^4 + x^3 + x + 1 (0x11b)
# using primitive generator 0x03 (x + 1) which has full multiplicative order 255.
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_EXP[_i + 255] = _x
    _GF_LOG[_x] = _i
    _x = (_x << 1) ^ _x
    if _x & 0x100:
        _x ^= 0x11B
del _x, _i


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[(_GF_LOG[a] + _GF_LOG[b]) % 255]


def _gf_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("GF(256) division by zero")
    if a == 0:
        return 0
    return _GF_EXP[(_GF_LOG[a] - _GF_LOG[b] + 255) % 255]


@dataclass(frozen=True)
class ShamirShare:
    x: int
    threshold: int
    y: bytes


def shamir_split(secret_bytes: bytes, *, threshold: int = 2, num_shares: int = 3) -> list[ShamirShare]:
    """Split ``secret_bytes`` into ``(threshold, num_shares)`` over GF(256)."""
    if not secret_bytes:
        raise ValueError("Secret must be non-empty")
    if threshold < 2 or threshold > num_shares or num_shares > 254:
        raise ValueError("Shamir requires 2 <= threshold <= num_shares <= 254")

    shares_y = [bytearray(len(secret_bytes)) for _ in range(num_shares)]
    for idx, secret_byte in enumerate(secret_bytes):
        coeffs = [secret_byte] + [secrets.randbelow(256) for _ in range(threshold - 1)]
        for s_idx in range(num_shares):
            x_val = s_idx + 1
            y_val = 0
            # Horner's method over GF(256)
            for coeff in reversed(coeffs):
                y_val = _gf_mul(y_val, x_val) ^ coeff
            shares_y[s_idx][idx] = y_val

    return [ShamirShare(x=i + 1, threshold=threshold, y=bytes(shares_y[i])) for i in range(num_shares)]


def shamir_recover(shares: Sequence[ShamirShare]) -> bytes:
    """Recover original secret from ``>= threshold`` shares via Lagrange interpolation at x=0."""
    if not shares:
        raise ValueError("No Shamir shares provided")
    threshold = int(shares[0].threshold)
    if threshold < 2 or threshold > 254:
        raise ValueError("Shamir threshold must be in [2, 254]")
    if len(shares) < threshold:
        raise ValueError(f"Insufficient shares: threshold={threshold}, got {len(shares)}")
    used = shares[:threshold]
    n_bytes = len(used[0].y)
    if n_bytes <= 0:
        raise ValueError("Shamir share payload must be non-empty")
    xs: list[int] = []
    for s in used:
        if isinstance(s.x, bool) or not isinstance(s.x, int) or not (1 <= s.x <= 255):
            raise ValueError(f"Shamir share x index must be an integer in [1, 255], got {s.x!r}")
        if int(s.threshold) != threshold:
            raise ValueError("All Shamir shares must share the same threshold")
        if len(s.y) != n_bytes:
            raise ValueError("Shamir share lengths must be uniform")
        xs.append(s.x)
    if len(set(xs)) != len(xs):
        raise ValueError("Duplicate Shamir share indices")

    out = bytearray(n_bytes)
    for b_idx in range(n_bytes):
        acc = 0
        for i in range(threshold):
            xi = xs[i]
            yi = used[i].y[b_idx]
            num = 1
            den = 1
            for j in range(threshold):
                if i == j:
                    continue
                xj = xs[j]
                num = _gf_mul(num, xj)
                den = _gf_mul(den, xi ^ xj)
            acc ^= _gf_mul(yi, _gf_div(num, den))
        out[b_idx] = acc
    return bytes(out)


def validate_zero_custody_envelope(envelope: Mapping[str, Any]) -> None:
    """Reject any key-custody upload containing plaintext cryptographic secrets."""
    for key in envelope:
        if str(key).lower() in _FORBIDDEN_CUSTODY_KEYS:
            raise ValueError(f"Server zero-custody violation: plaintext field {key!r} is forbidden")
    if "ciphertext_b64" not in envelope and "wrapped_dek_b64" not in envelope:
        raise ValueError("Zero-custody envelope must contain ciphertext_b64 or wrapped_dek_b64")


def _aad_for(camera_id: int, seq: int) -> bytes:
    return f"sentinel-e2ee:v4|{int(camera_id)}|{int(seq)}".encode("utf-8")


def encrypt_e2ee_payload(
    plaintext: bytes,
    dek_bytes: bytes,
    *,
    camera_id: int,
    seq: int,
) -> dict[str, Any]:
    nonce = os.urandom(12)
    ct = AESGCM(dek_bytes).encrypt(nonce, plaintext, _aad_for(camera_id, seq))
    return {"nonce": nonce, "ciphertext": ct, "camera_id": int(camera_id), "seq": int(seq)}


def decrypt_e2ee_payload(
    envelope: Mapping[str, Any],
    dek_bytes: bytes,
    *,
    camera_id: int,
    seq: int,
) -> bytes:
    return AESGCM(dek_bytes).decrypt(
        bytes(envelope["nonce"]),
        bytes(envelope["ciphertext"]),
        _aad_for(camera_id, seq),
    )
