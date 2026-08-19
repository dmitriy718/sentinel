"""H.264 / H.265 Supplemental Enhancement Information (SEI) Video Watermarking."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

logger = logging.getLogger("sentinel.security.sei")

# 16-byte UUID for Sentinel SEI user data unregistered payload
SENTINEL_SEI_UUID = b"CERTSENTINEL_SEI"  # 16 ASCII bytes: 0x43, 0x45, ...
NAL_START_CODE_4 = b"\x00\x00\x00\x01"
NAL_START_CODE_3 = b"\x00\x00\x01"


class SEIWatermarker:
    """
    Injects and extracts cryptographically signed SEI (User Data Unregistered) NAL units
    into H.264 / H.265 video streams and clips to guarantee tamper-evident authenticity.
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

        manifest_data = {
            "camera_id": camera_id,
            "timestamp": ts,
            "frame_hash": frame_hash,
            "fingerprint": self.rot.public_key_fingerprint,
        }
        manifest_bytes = json.dumps(manifest_data, sort_keys=True).encode("utf-8")
        sig_raw = self.rot.sign_bytes(manifest_bytes)
        sig_b64 = base64.b64encode(sig_raw).decode("ascii")

        payload_obj = {
            "manifest": manifest_data,
            "signature_base64": sig_b64,
        }
        payload_bytes = json.dumps(payload_obj).encode("utf-8")

        # SEI payload format:
        # payloadType = 5 (User data unregistered)
        # payloadSize = 16 (UUID) + len(payload_bytes)
        # 16 bytes UUID
        # user data bytes + trailing rbsp_trailing_bits (0x80)
        total_size = 16 + len(payload_bytes)
        sei_payload = bytearray([0x05])  # payloadType = 5 (User data unregistered)

        # payloadSize encoded in FF chunks if size >= 255
        size_rem = total_size
        while size_rem >= 255:
            sei_payload.append(0xFF)
            size_rem -= 255
        sei_payload.append(size_rem)

        sei_payload.extend(SENTINEL_SEI_UUID)
        sei_payload.extend(payload_bytes)
        sei_payload.append(0x80)  # rbsp_trailing_bits

        # H.264 NAL header for SEI: forbidden_zero_bit (0), nal_ref_idc (00), nal_unit_type (6) -> 0x06
        nal_header = b"\x06"
        return NAL_START_CODE_4 + nal_header + bytes(sei_payload)

    def watermark_frame(self, frame_bytes: bytes, camera_id: int) -> bytes:
        """Inject SEI watermark NAL unit before the frame payload."""
        f_hash = hashlib.sha256(frame_bytes).hexdigest()
        sei_nal = self.create_sei_nal(camera_id, f_hash)
        return sei_nal + frame_bytes

    def extract_watermarks(self, bitstream: bytes) -> list[dict[str, Any]]:
        """Extract all Sentinel SEI watermark payloads from a video bitstream."""
        watermarks = []
        offset = 0

        while True:
            # Find UUID marker
            pos = bitstream.find(SENTINEL_SEI_UUID, offset)
            if pos == -1:
                break

            data_start = pos + len(SENTINEL_SEI_UUID)
            # Find closing bracket of JSON
            try:
                chunk = bitstream[data_start : data_start + 4096]
                closing_brace = chunk.find(b"}\x80")
                if closing_brace != -1:
                    json_bytes = chunk[: closing_brace + 1]
                else:
                    # Fallback to last bracket
                    closing_bracket = chunk.rfind(b"}")
                    json_bytes = chunk[: closing_bracket + 1]

                decoded = json.loads(json_bytes.decode("utf-8"))
                watermarks.append(decoded)
            except Exception as e:
                logger.debug("Failed to parse SEI JSON chunk: %s", e)

            offset = data_start + 1

        return watermarks

    def verify_watermark(self, watermark_dict: dict[str, Any]) -> tuple[bool, str]:
        """Verify cryptographic digital signature of an extracted SEI watermark."""
        try:
            manifest = watermark_dict.get("manifest")
            sig_b64 = watermark_dict.get("signature_base64")
            if not manifest or not sig_b64:
                return False, "Missing manifest or signature in watermark"

            manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
            sig_raw = base64.b64decode(sig_b64)

            valid = self.rot.verify_bytes(manifest_bytes, sig_raw)
            if not valid:
                return False, "Digital signature verification failed"

            return True, f"SEI Watermark verified for camera {manifest.get('camera_id')} at {manifest.get('timestamp')}"
        except Exception as e:
            return False, f"Watermark verification error: {str(e)}"


# Global SEI Watermarker Singleton
global_sei_watermarker = SEIWatermarker()
