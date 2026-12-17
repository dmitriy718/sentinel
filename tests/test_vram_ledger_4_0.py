"""Sentinel 4.0 Task 1 tests: cross-process VRAMLedger, Jetson caps, VLM exclusivity & RBSP SEI."""

from __future__ import annotations

import json
import fakeredis
import pytest

from sentinel.config import PatternsConfig
from sentinel.gpu_runtime import (
    SLOT_FACE_ORT_P2,
    SLOT_MEDIA_CODECS,
    SLOT_PLUGIN_SANDBOX,
    SLOT_RISK_FORENSIC_ORT,
    SLOT_RTMPOSE_ORT,
    SLOT_YOLO_PYTORCH,
    VRAMAllocationError,
    VRAMLedger,
)
from sentinel.gpu_runtime.vram_ledger import (
    JETSON_8GB_SLOT_CAPS_MB,
    SENTINEL_GPU_RESERVATION_KEY,
)
from sentinel.inference.gpu import GPUInfo, configure_gpu_vram_ledger
from sentinel.patterns.pose import PoseEngine
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.security.sei_watermark import (
    NAL_START_CODE_4,
    SENTINEL_SEI_UUID,
    SEIWatermarker,
    _wrap_sei_user_data_nal,
)


def test_4_0_slot_caps_and_jetson_profile_and_pose_limit_default():
    dgpu = VRAMLedger(total_memory_mb=7707, device_index=0)
    assert dgpu.slot_cap_mb(SLOT_YOLO_PYTORCH) == 2048
    assert dgpu.slot_cap_mb(SLOT_RTMPOSE_ORT) == 448
    assert dgpu.slot_cap_mb(SLOT_FACE_ORT_P2) == 384
    assert dgpu.slot_cap_mb(SLOT_RISK_FORENSIC_ORT) == 768
    assert dgpu.slot_cap_mb(SLOT_MEDIA_CODECS) == 384
    assert dgpu.slot_cap_mb(SLOT_PLUGIN_SANDBOX) == 384
    assert dgpu.allocated_mb == 0
    assert dgpu.guard_headroom_mb == 7707 - 4416

    jetson = VRAMLedger(total_memory_mb=7620, device_index=0, is_jetson=True)
    for slot_name, cap in JETSON_8GB_SLOT_CAPS_MB.items():
        assert jetson.slot_cap_mb(slot_name) == cap
    assert sum(JETSON_8GB_SLOT_CAPS_MB.values()) == 2784
    assert PatternsConfig().pose_gpu_mem_limit_mb == 448
    assert PoseEngine.__init__.__kwdefaults__["gpu_mem_limit_mb"] == 448


def test_cross_process_redis_coordination_and_faces_role():
    r = fakeredis.FakeRedis()
    gpu = GPUInfo(
        device_index=0,
        name="NVIDIA GeForce RTX 5060",
        compute_capability="12.0",
        total_memory_mb=8192,
        torch_version="2.14.1+cu130",
        cuda_version="13.0",
    )
    inf_ledger = configure_gpu_vram_ledger(
        gpu, role="inference", apply_hardware_caps=False, redis_client=r
    )
    faces_ledger = configure_gpu_vram_ledger(
        gpu, role="faces", apply_hardware_caps=False, redis_client=r
    )
    assert inf_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 2048
    # faces role does not overwrite or reserve YOLO slot
    assert faces_ledger.slot(SLOT_YOLO_PYTORCH).allocated_mb == 0

    inf_ledger.coordinate_redis_slot(r, SLOT_FACE_ORT_P2, "inf:yunet_ring", 192)
    faces_ledger.coordinate_redis_slot(r, SLOT_FACE_ORT_P2, "faces:sface_embed", 192)
    with pytest.raises(VRAMAllocationError, match="exhausted"):
        faces_ledger.coordinate_redis_slot(r, SLOT_FACE_ORT_P2, "faces:extra", 32)
    key = SENTINEL_GPU_RESERVATION_KEY.format(gpu_uuid="gpu-0")
    assert int(r.hget(key, f"{SLOT_FACE_ORT_P2}|faces:sface_embed")) == 192


def test_vlm_exclusivity_gate_on_8gb_vs_16gb_and_suspend_mode():
    ledger_8gb = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger_8gb.reserve(SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)

    with pytest.raises(VRAMAllocationError, match="(?i)co-residency|suspend"):
        ledger_8gb.allocate_vlm("qwen2_vl_2b_w4a16", 3200)

    # Suspending YOLO + Pose frees 8 GB card for Incident Triage Suspend Mode
    ledger_8gb.release(SLOT_YOLO_PYTORCH, "ultralytics_yolo")
    reserved = ledger_8gb.allocate_vlm("qwen2_vl_2b_w4a16", 3200, suspend_mode=True)
    assert reserved == 3200

    # Dedicated >=14 GB workstation/enterprise SKU allows co-resident VLM
    ledger_16gb = VRAMLedger(total_memory_mb=16384, device_index=0)
    ledger_16gb.reserve(SLOT_YOLO_PYTORCH, "ultralytics_yolo", 2048)
    assert ledger_16gb.allocate_vlm("qwen2_vl_2b_w4a16", 3200) == 3200


def test_sei_rbsp_emulation_prevention_and_large_pq_payload(tmp_path):
    # Payload >10 KB containing raw Annex-B start-code sequences
    large_payload = {
        "manifest": {
            "camera_id": 1,
            "raw_marker": "A" * 10240,
            "pq_signature_b64": "B" * 4500,
        },
        "signature_base64": "C" * 4500,
    }
    raw_bytes = json.dumps(large_payload).encode("utf-8") + b"\x00\x00\x01\x00\x00\x00\x00\x00\x03"
    # Verify wrapper escapes start codes in EBSP body after 4-byte Annex-B prefix + 1-byte header
    nal = _wrap_sei_user_data_nal(raw_bytes, codec="h264")
    assert nal.startswith(NAL_START_CODE_4 + b"\x06")
    ebsp_body = nal[5:]
    assert b"\x00\x00\x01" not in ebsp_body
    assert b"\x00\x00\x00" not in ebsp_body
    assert SENTINEL_SEI_UUID in ebsp_body

    # Full encode -> extract -> verify round-trip for a >10 KB payload
    rot = HardwareRootOfTrust(key_dir=tmp_path)
    wm = SEIWatermarker(rot=rot)
    json_bytes = json.dumps(large_payload, separators=(",", ":")).encode("utf-8")
    wrapped = _wrap_sei_user_data_nal(json_bytes, codec="h264")
    extracted = wm.extract_watermarks(wrapped + NAL_START_CODE_4 + b"\x65\x88\x00\x00\x01\xff")
    assert len(extracted) == 1
    assert extracted[0]["signature_base64"] == "C" * 4500
    assert len(extracted[0]["manifest"]["raw_marker"]) == 10240
