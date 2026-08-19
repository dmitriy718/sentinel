"""Unit tests for H.264/H.265 SEI Video Watermarking."""

import hashlib
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.security.sei_watermark import (
    NAL_START_CODE_4,
    SENTINEL_SEI_UUID,
    SEIWatermarker,
)


def test_sei_nal_creation_and_extraction(tmp_path):
    rot = HardwareRootOfTrust(key_dir=tmp_path)
    watermarker = SEIWatermarker(rot=rot)

    dummy_frame = b"\x65\x88\x84\x00\x10\xFF\xAA\xBB\xCC\xDD" * 100
    f_hash = hashlib.sha256(dummy_frame).hexdigest()

    # 1. Create SEI NAL unit
    sei_nal = watermarker.create_sei_nal(
        camera_id=7,
        frame_hash=f_hash,
        timestamp_iso="2026-08-18T00:00:00.000000+00:00",
    )
    assert sei_nal.startswith(NAL_START_CODE_4)
    assert SENTINEL_SEI_UUID in sei_nal

    # 2. Emulate video bitstream with watermarked frame
    bitstream = sei_nal + NAL_START_CODE_4 + dummy_frame

    # 3. Extract watermarks
    extracted = watermarker.extract_watermarks(bitstream)
    assert len(extracted) == 1
    wm = extracted[0]
    assert wm["manifest"]["camera_id"] == 7
    assert wm["manifest"]["frame_hash"] == f_hash

    # 4. Verify cryptographic signature
    valid, msg = watermarker.verify_watermark(wm)
    assert valid is True
    assert "SEI Watermark verified" in msg

    # 5. Tampered frame hash in watermark fails verification
    wm_tampered = dict(wm)
    wm_tampered["manifest"] = dict(wm["manifest"])
    wm_tampered["manifest"]["frame_hash"] = "0" * 64
    invalid, err_msg = watermarker.verify_watermark(wm_tampered)
    assert invalid is False
