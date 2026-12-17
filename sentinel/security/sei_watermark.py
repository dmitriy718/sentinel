"""H.264 / H.265 Supplemental Enhancement Information (SEI) Video Watermarking & GOP Chaining."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
from typing import Any, Literal

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

logger = logging.getLogger("sentinel.security.sei")

# 16-byte UUID for Sentinel SEI user data unregistered payload
SENTINEL_SEI_UUID = b"CERTSENTINEL_SEI"  # 16 ASCII bytes: 0x43, 0x45, ...
NAL_START_CODE_4 = b"\x00\x00\x00\x01"
NAL_START_CODE_3 = b"\x00\x00\x01"
GENESIS_GOP_HASH = "0" * 64


def compute_gop_chain_digest(
    prev_gop_hash: str,
    camera_id: int,
    monotonic_pts_ns: int,
    dhash64: int,
    nals_sha256: str,
) -> str:
    """Compute chained GOP digest:
    ``SHA256(h_GOP_{m-1} || camera_id || monotonic_pts_ns || dHash64 || SHA256(NALs_m))``.
    """
    dhash_hex = f"{int(dhash64) & ((1 << 64) - 1):016x}"
    preimage = (
        f"{prev_gop_hash.lower()}|{int(camera_id)}|{int(monotonic_pts_ns)}|"
        f"{dhash_hex}|{nals_sha256.lower()}"
    ).encode("ascii")
    return hashlib.sha256(preimage).hexdigest()


def _rbsp_to_ebsp(rbsp: bytes) -> bytes:
    """Apply H.264/HEVC Annex-B emulation-prevention escaping (insert ``0x03``)."""
    out = bytearray()
    zeros = 0
    for byte in rbsp:
        if zeros >= 2 and byte <= 0x03:
            out.append(0x03)
            zeros = 0
        out.append(byte)
        if byte == 0x00:
            zeros += 1
        else:
            zeros = 0
    return bytes(out)


def _ebsp_to_rbsp(ebsp: bytes) -> bytes:
    """Strip Annex-B emulation-prevention ``0x03`` bytes back to raw RBSP."""
    out = bytearray()
    zeros = 0
    i = 0
    n = len(ebsp)
    while i < n:
        byte = ebsp[i]
        if zeros >= 2 and byte == 0x03 and i + 1 < n and ebsp[i + 1] <= 0x03:
            i += 1
            zeros = 0
            continue
        out.append(byte)
        if byte == 0x00:
            zeros += 1
        else:
            zeros = 0
        i += 1
    return bytes(out)


def _wrap_sei_user_data_nal(
    payload_bytes: bytes,
    *,
    codec: Literal["h264", "hevc"] = "h264",
) -> bytes:
    """Wrap UTF-8 JSON bytes into an Annex-B SEI ``user_data_unregistered`` (type 5) NAL unit."""
    total_size = len(SENTINEL_SEI_UUID) + len(payload_bytes)
    sei_payload = bytearray([0x05])  # payloadType = 5 (user_data_unregistered)

    size_rem = total_size
    while size_rem >= 255:
        sei_payload.append(0xFF)
        size_rem -= 255
    sei_payload.append(size_rem)

    sei_payload.extend(SENTINEL_SEI_UUID)
    sei_payload.extend(payload_bytes)
    sei_payload.append(0x80)  # rbsp_trailing_bits

    if codec == "hevc":
        # HEVC 2-byte NAL header: forbidden_zero_bit=0, nal_unit_type=39 (PREFIX_SEI_NUT),
        # nuh_layer_id=0, nuh_temporal_id_plus1=1 -> (39 << 1) = 0x4E, 0x01
        nal_header = b"\x4e\x01"
    else:
        # H.264 1-byte NAL header: forbidden_zero_bit=0, nal_ref_idc=0, nal_unit_type=6 -> 0x06
        nal_header = b"\x06"
    return NAL_START_CODE_4 + nal_header + _rbsp_to_ebsp(bytes(sei_payload))


class SEIWatermarker:
    """
    Injects and extracts cryptographically signed SEI (User Data Unregistered) NAL units
    into H.264 / H.265 video streams and GOP-aligned clips to guarantee tamper-evident authenticity.
    """

    def __init__(self, rot: HardwareRootOfTrust | None = None) -> None:
        self.rot = rot or global_hardware_rot

    def create_sei_nal(
        self,
        camera_id: int,
        frame_hash: str,
        timestamp_iso: str | None = None,
    ) -> bytes:
        """Construct a complete SEI NAL unit (NAL type 6) containing signed manifest."""
        ts = timestamp_iso or datetime.now(timezone.utc).isoformat()

        with self.rot.vault._lock:
            epoch_id = self.rot.current_epoch_id
            fingerprint = self.rot.public_key_fingerprint
            manifest_data = {
                "camera_id": camera_id,
                "timestamp": ts,
                "frame_hash": frame_hash,
                "epoch_id": epoch_id,
                "fingerprint": fingerprint,
            }
            manifest_bytes = json.dumps(manifest_data, sort_keys=True).encode("utf-8")
            sig_raw = self.rot.sign_bytes(manifest_bytes)

        sig_b64 = base64.b64encode(sig_raw).decode("ascii")
        payload_obj = {
            "manifest": manifest_data,
            "signature_base64": sig_b64,
        }
        payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
        return _wrap_sei_user_data_nal(payload_bytes, codec="h264")

    def create_gop_sei_nal(
        self,
        *,
        camera_id: int,
        gop_seq: int,
        prev_gop_hash: str,
        monotonic_pts_ns: int,
        dhash64: int,
        nals_sha256: str,
        pts_s: float = 0.0,
        codec: Literal["h264", "hevc"] = "h264",
        timestamp_iso: str | None = None,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """Create a GOP-chained SEI NAL unit and return ``(sei_nal, gop_hash, payload_obj)``."""
        ts = timestamp_iso or datetime.now(timezone.utc).isoformat()
        gop_hash = compute_gop_chain_digest(
            prev_gop_hash=prev_gop_hash,
            camera_id=camera_id,
            monotonic_pts_ns=monotonic_pts_ns,
            dhash64=dhash64,
            nals_sha256=nals_sha256,
        )
        dhash_hex = f"{int(dhash64) & ((1 << 64) - 1):016x}"

        with self.rot.vault._lock:
            epoch_id = self.rot.current_epoch_id
            fingerprint = self.rot.public_key_fingerprint
            manifest_data: dict[str, Any] = {
                "kind": "gop_sei_v1",
                "camera_id": int(camera_id),
                "gop_seq": int(gop_seq),
                "prev_gop_hash": prev_gop_hash.lower(),
                "gop_hash": gop_hash,
                "monotonic_pts_ns": int(monotonic_pts_ns),
                "pts_s": round(float(pts_s), 6),
                "dhash64": dhash_hex,
                "nals_sha256": nals_sha256.lower(),
                "timestamp": ts,
                "epoch_id": epoch_id,
                "fingerprint": fingerprint,
            }
            manifest_bytes = json.dumps(manifest_data, sort_keys=True).encode("utf-8")
            sig_raw = self.rot.sign_bytes(manifest_bytes)

        sig_b64 = base64.b64encode(sig_raw).decode("ascii")
        payload_obj = {
            "manifest": manifest_data,
            "signature_base64": sig_b64,
        }
        payload_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
        sei_nal = _wrap_sei_user_data_nal(payload_bytes, codec=codec)
        return sei_nal, gop_hash, payload_obj

    def watermark_frame(self, frame_bytes: bytes, camera_id: int) -> bytes:
        """Inject SEI watermark NAL unit before the frame payload."""
        f_hash = hashlib.sha256(frame_bytes).hexdigest()
        sei_nal = self.create_sei_nal(camera_id, f_hash)
        return sei_nal + frame_bytes

    def extract_watermarks(self, bitstream: bytes) -> list[dict[str, Any]]:
        """Extract all Sentinel SEI watermark payloads from an Annex-B or MP4 video bitstream."""
        watermarks: list[dict[str, Any]] = []
        offset = 0
        decoder = json.JSONDecoder()

        while True:
            pos = bitstream.find(SENTINEL_SEI_UUID, offset)
            if pos == -1:
                break

            data_start = pos + len(SENTINEL_SEI_UUID)
            try:
                raw_slice = bitstream[data_start : data_start + 65536]
                chunk = _ebsp_to_rbsp(raw_slice)
                closing_brace = chunk.find(b"}\x80")
                if closing_brace != -1:
                    decoded = json.loads(chunk[: closing_brace + 1].decode("utf-8"))
                else:
                    text_prefix = chunk.decode("utf-8", errors="ignore").lstrip()
                    decoded, _ = decoder.raw_decode(text_prefix)
                if isinstance(decoded, dict):
                    watermarks.append(decoded)
            except Exception as e:
                logger.debug("Failed to parse SEI JSON chunk: %s", e)

            offset = data_start + 1

        return watermarks

    def verify_watermark(self, watermark_dict: dict[str, Any]) -> tuple[bool, str]:
        """Verify cryptographic digital signature of an extracted SEI watermark across RoT epochs."""
        try:
            manifest = watermark_dict.get("manifest")
            sig_b64 = watermark_dict.get("signature_base64")
            if not isinstance(manifest, dict) or not sig_b64:
                return False, "Missing manifest or signature in watermark"

            manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
            sig_raw = base64.b64decode(sig_b64)
            epoch_id = manifest.get("epoch_id")
            fingerprint = manifest.get("fingerprint")

            valid = self.rot.verify_bytes(
                manifest_bytes,
                sig_raw,
                epoch_id=int(epoch_id) if isinstance(epoch_id, int) else None,
                fingerprint=str(fingerprint) if isinstance(fingerprint, str) else None,
            )
            if not valid:
                return False, "Digital signature verification failed"

            return (
                True,
                f"SEI Watermark verified for camera {manifest.get('camera_id')} at {manifest.get('timestamp')}",
            )
        except Exception as e:
            return False, f"Watermark verification error: {str(e)}"


# Global SEI Watermarker Singleton
global_sei_watermarker = SEIWatermarker()
