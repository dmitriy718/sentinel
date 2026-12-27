"""C2PA JUMBF container embedding & asynchronous RFC 3161 TSA anchoring (F4.13)."""

from __future__ import annotations

import base64
from collections.abc import Callable
from datetime import datetime, timezone
import hashlib
import json
import secrets
import struct
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot
from sentinel.version import __version__

# Official C2PA JUMBF UUID box type (16 bytes): d8fec3d6-1b0e-483c-9297-5828877ec481
C2PA_JUMBF_UUID = bytes.fromhex("d8fec3d61b0e483c92975828877ec481")
# SHA-256 AlgorithmIdentifier DER OID 2.16.840.1.101.3.4.2.1 with NULL parameter
_SHA256_ALG_ID_DER = bytes.fromhex("300d06096086480165030402010500")


def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, val: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(val)) + val


def _der_int(val: int) -> bytes:
    if val == 0:
        return _der_tlv(0x02, b"\x00")
    raw = val.to_bytes((val.bit_length() + 7) // 8, "big")
    if raw[0] & 0x80:
        raw = b"\x00" + raw
    return _der_tlv(0x02, raw)


def build_rfc3161_timestamp_req(digest_bytes: bytes, *, nonce: int | None = None) -> bytes:
    """Build valid ASN.1 DER RFC 3161 ``TimeStampReq`` bytes for a SHA-256 digest."""
    if len(digest_bytes) != 32:
        raise ValueError("RFC 3161 SHA-256 imprint must be 32 bytes")
    imprint = _der_tlv(0x30, _SHA256_ALG_ID_DER + _der_tlv(0x04, digest_bytes))
    parts = [_der_int(1), imprint]
    if nonce is not None:
        parts.append(_der_int(max(1, int(nonce))))
    parts.append(b"\x01\x01\xff")  # certReq = TRUE
    return _der_tlv(0x30, b"".join(parts))


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_c2pa_manifest(
    *,
    asset_sha256: str,
    camera_id: int,
    rot: HardwareRootOfTrust | None = None,
    sei_chain_head: str | None = None,
) -> dict[str, Any]:
    """Create a cryptographically signed C2PA 2.1 manifest bound to the clip SHA-256."""
    signer = rot or global_hardware_rot
    claim = {
        "c2pa_version": "2.1",
        "claim_generator": f"Sentinel/{__version__}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "camera_id": int(camera_id),
        "assertions": [
            {"label": "c2pa.hash.data", "data": {"alg": "sha256", "hash": asset_sha256}},
            {"label": "sentinel.sei_chain", "data": {"head": sei_chain_head or ""}},
        ],
        "epoch_id": signer.current_epoch_id,
        "public_key_fingerprint": signer.public_key_fingerprint,
    }
    claim_bytes = _canonical_json(claim)
    sig_bytes = signer.sign_bytes(claim_bytes)
    return {
        "claim": claim,
        "signature_b64": base64.b64encode(sig_bytes).decode("ascii"),
        "manifest_sha256": hashlib.sha256(claim_bytes).hexdigest(),
    }


def embed_c2pa_jumbf_uuid_box(mp4_bytes: bytes, manifest: dict[str, Any]) -> bytes:
    """Append an ISO BMFF ``uuid`` C2PA JUMBF superbox cleanly without touching ``mdat``."""
    payload = C2PA_JUMBF_UUID + _canonical_json(manifest)
    box_size = 8 + len(payload)
    uuid_box = struct.pack(">I4s", box_size, b"uuid") + payload
    return bytes(mp4_bytes) + uuid_box


def _strip_c2pa_boxes(mp4_bytes: bytes) -> tuple[bytes, dict[str, Any] | None, int]:
    """Walk top-level BMFF boxes cleanly, separating C2PA UUID box(es) from canonical bytes."""
    pos = 0
    total = len(mp4_bytes)
    base_chunks: list[bytes] = []
    found_manifest: dict[str, Any] | None = None
    c2pa_count = 0

    while pos + 8 <= total:
        size = struct.unpack(">I", mp4_bytes[pos : pos + 4])[0]
        box_type = mp4_bytes[pos + 4 : pos + 8]
        if size == 1 and pos + 16 <= total:
            size = struct.unpack(">Q", mp4_bytes[pos + 8 : pos + 16])[0]
        if size < 8 or pos + size > total:
            base_chunks.append(mp4_bytes[pos:])
            break
        box = mp4_bytes[pos : pos + size]
        if box_type == b"uuid" and len(box) >= 24 and box[8:24] == C2PA_JUMBF_UUID:
            c2pa_count += 1
            if c2pa_count == 1:
                try:
                    found_manifest = json.loads(box[24:].decode("utf-8"))
                except Exception:
                    found_manifest = None
        else:
            base_chunks.append(box)
        pos += size
    return b"".join(base_chunks), found_manifest, c2pa_count


def extract_c2pa_jumbf_from_mp4(mp4_bytes: bytes) -> dict[str, Any] | None:
    _base, manifest, count = _strip_c2pa_boxes(mp4_bytes)
    if count != 1:
        return None
    return manifest


def verify_c2pa_bundle(
    mp4_bytes: bytes,
    *,
    public_key_pem: str | None = None,
) -> dict[str, Any]:
    """Verify embedded C2PA JUMBF signature and clip SHA-256 integrity."""
    base_mp4, manifest, c2pa_count = _strip_c2pa_boxes(mp4_bytes)
    if c2pa_count == 0:
        return {"valid": False, "reason": "missing_c2pa_jumbf_box"}
    if c2pa_count > 1:
        return {"valid": False, "reason": "duplicate_c2pa_jumbf_box"}
    if manifest is None or not isinstance(manifest, dict):
        return {"valid": False, "reason": "missing_c2pa_jumbf_box"}

    claim = manifest.get("claim")
    sig_b64 = manifest.get("signature_b64")
    if not isinstance(claim, dict) or not isinstance(sig_b64, str):
        return {"valid": False, "reason": "malformed_c2pa_manifest"}

    assertions = claim.get("assertions") or []
    hash_entry = next((a for a in assertions if a.get("label") == "c2pa.hash.data"), None)
    expected_hash = (hash_entry or {}).get("data", {}).get("hash")
    actual_hash = hashlib.sha256(base_mp4).hexdigest()
    if not expected_hash or expected_hash != actual_hash:
        return {
            "valid": False,
            "reason": "asset_hash_mismatch",
            "expected_sha256": expected_hash,
            "actual_sha256": actual_hash,
        }

    claim_bytes = _canonical_json(claim)
    try:
        sig_bytes = base64.b64decode(sig_b64)
        pem = public_key_pem or global_hardware_rot.public_key_pem
        pub = load_pem_public_key(pem.encode("utf-8"))
        assert isinstance(pub, Ed25519PublicKey)
        pub.verify(sig_bytes, claim_bytes)
    except Exception:
        return {"valid": False, "reason": "invalid_c2pa_signature"}

    return {
        "valid": True,
        "c2pa_manifest_sha256": manifest.get("manifest_sha256") or hashlib.sha256(claim_bytes).hexdigest(),
        "asset_sha256": actual_hash,
        "camera_id": claim.get("camera_id"),
        "claim_generator": claim.get("claim_generator"),
    }


def _read_der_tlv(buf: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset + 2 > len(buf):
        raise ValueError("Truncated DER TLV")
    tag = buf[offset]
    first_len = buf[offset + 1]
    pos = offset + 2
    if first_len < 0x80:
        length = first_len
    else:
        num_bytes = first_len & 0x7F
        if num_bytes == 0 or num_bytes > 4 or pos + num_bytes > len(buf):
            raise ValueError("Invalid DER length encoding")
        length = int.from_bytes(buf[pos : pos + num_bytes], "big")
        pos += num_bytes
    end = pos + length
    if end > len(buf):
        raise ValueError("Truncated DER value")
    return tag, buf[pos:end], end


def _is_valid_rfc3161_timestamp_resp(resp: bytes) -> bool:
    """Minimally validate ASN.1 DER ``TimeStampResp`` structure and PKIStatus (0 or 1)."""
    try:
        tag, body, end = _read_der_tlv(resp, 0)
        if tag != 0x30 or end != len(resp):
            return False
        status_tag, status_body, _next = _read_der_tlv(body, 0)
        if status_tag != 0x30:
            return False
        code_tag, code_bytes, _ = _read_der_tlv(status_body, 0)
        if code_tag != 0x02 or not code_bytes:
            return False
        pki_status = int.from_bytes(code_bytes, "big", signed=True)
        return pki_status in (0, 1)
    except ValueError:
        return False


class TSABackgroundAnchor:
    """Non-blocking RFC 3161 TimeStampReq dispatcher (never stalls live video capture)."""

    def __init__(
        self,
        *,
        tsa_url: str | None = None,
        transport: Callable[[str, bytes], bytes] | None = None,
    ) -> None:
        self.tsa_url = tsa_url
        self._transport = transport

    def anchor_digest_sync(self, digest_bytes: bytes) -> dict[str, Any]:
        nonce = secrets.randbits(63) or 1
        req_der = build_rfc3161_timestamp_req(digest_bytes, nonce=nonce)
        if not self.tsa_url:
            return {"tsa_status": "pending_offline", "tsa_token_b64": None}
        from sentinel.utils.network import (
            PinnedPublicSyncTransport,
            UnsafeURL,
            resolve_and_validate_public_ips_sync,
        )

        try:
            if self._transport is not None:
                resp = self._transport(self.tsa_url, req_der)
            else:
                import httpx

                parsed, ips = resolve_and_validate_public_ips_sync(
                    self.tsa_url, allow_http=False
                )
                port = parsed.port or 443
                host = (parsed.hostname or "").strip().strip("[]").lower()
                transport = PinnedPublicSyncTransport(
                    allow_http=False,
                    reject_redirects=True,
                    pinned_ips={(host, int(port)): ips},
                )
                with httpx.Client(
                    transport=transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=2.5,
                ) as client:
                    r = client.post(
                        self.tsa_url,
                        content=req_der,
                        headers={"Content-Type": "application/timestamp-query"},
                    )
                    r.raise_for_status()
                    resp = r.content
            if not resp:
                return {"tsa_status": "degraded_empty_response", "tsa_token_b64": None}
            if not _is_valid_rfc3161_timestamp_resp(resp):
                return {"tsa_status": "degraded_invalid_response", "tsa_token_b64": None}
            return {
                "tsa_status": "anchored",
                "tsa_token_b64": base64.b64encode(resp).decode("ascii"),
            }
        except UnsafeURL:
            return {"tsa_status": "destination_rejected", "tsa_token_b64": None}
        except Exception:
            return {"tsa_status": "degraded_offline", "tsa_token_b64": None}
