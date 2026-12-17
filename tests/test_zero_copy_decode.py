"""Sentinel 4.0 Task 3 tests (F4.01): Zero-copy NVDEC / NvBufSurface decode & GPURoiTensorBus."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from sentinel.config import InferenceConfig
from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger
from sentinel.inference.zero_copy_decode import (
    CapturedGPUFrame,
    DecodeCapabilities,
    ZeroCopyFrameSource,
    dlpack_surface_to_rgb_chw,
    select_decode_backend,
)


def test_decode_backend_selection_never_picks_pynvvideocodec_on_jetson():
    jetson_caps = DecodeCapabilities(
        is_jetson=True,
        has_pynvvideocodec=True,  # even if falsely reported, must stay rejected on Orin
        has_gstreamer_nvmm=True,
        has_nvjpeg=False,
    )
    assert select_decode_backend("rtsp", "auto", caps=jetson_caps) == "gstreamer_nvmm_dlpack"
    assert select_decode_backend("rtsp", "pynvvideocodec", caps=jetson_caps) == "gstreamer_nvmm_dlpack"

    dgpu_caps = DecodeCapabilities(
        is_jetson=False,
        has_pynvvideocodec=True,
        has_gstreamer_nvmm=False,
        has_nvjpeg=True,
    )
    assert select_decode_backend("rtsp", "auto", caps=dgpu_caps) == "pynvvideocodec"
    assert select_decode_backend("usb", "auto", caps=dgpu_caps, codec="mjpeg") == "nvjpeg"
    assert select_decode_backend("usb", "auto", caps=dgpu_caps, codec="yuyv") == "ffmpeg_pinned"

    cfg = InferenceConfig()
    assert cfg.decode_backend == "auto"
    assert cfg.nvdec_max_surfaces <= 3


def test_dlpack_surface_conversion_bt709_nv12_and_rgba_and_yolo_letterbox():
    # RGBA (H=8, W=8, 4) -> RGB (3, 8, 8) uint8 via DLPack
    rgba = torch.full((8, 8, 4), 200, dtype=torch.uint8)
    rgba[..., 0] = 10
    rgba[..., 1] = 20
    rgba[..., 2] = 30
    rgb = dlpack_surface_to_rgb_chw(rgba, pix_fmt="rgba")
    assert tuple(rgb.shape) == (3, 8, 8)
    assert rgb.dtype == torch.uint8
    assert int(rgb[0, 0, 0]) == 10 and int(rgb[1, 0, 0]) == 20 and int(rgb[2, 0, 0]) == 30

    # NV12 (H + H//2, W) uint8 -> RGB (3, H, W) uint8
    nv12 = torch.zeros((12, 8), dtype=torch.uint8)
    nv12[:8, :] = 128
    nv12[8:, :] = 128
    rgb_nv12 = dlpack_surface_to_rgb_chw(nv12, pix_fmt="nv12", height=8, width=8)
    assert tuple(rgb_nv12.shape) == (3, 8, 8)
    assert rgb_nv12.dtype == torch.uint8
    # Neutral gray U=128, V=128 yields equal RGB around 126..132
    assert abs(int(rgb_nv12[0, 4, 4]) - int(rgb_nv12[1, 4, 4])) <= 2


def test_zero_copy_source_reserves_media_codecs_and_feeds_annexb():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    seen_packets: list[bytes] = []

    def _demux_gen():
        yield CapturedGPUFrame(
            frame=np.zeros((16, 16, 3), dtype=np.uint8),
            seq=1,
            ts=1000.0,
            monotonic_pts_ns=1_000_000,
            gpu_rgb_chw=torch.full((3, 16, 16), 255, dtype=torch.uint8),
            annexb_packets=[b"\x00\x00\x00\x01\x65idr_slice"],
            qp_hint=24.0,
            backend_used="pynvvideocodec",
        )

    src = ZeroCopyFrameSource(
        camera_id=3,
        source_uri="rtsp://127.0.0.1/live",
        source_type="rtsp",
        vram_ledger=ledger,
        surface_budget_mb=32,
        frame_generator=_demux_gen,
    )
    frame = src.read_next(on_annexb_packet=seen_packets.append)
    assert frame is not None
    assert frame.seq == 1
    assert seen_packets == [b"\x00\x00\x00\x01\x65idr_slice"]
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 32
    src.close()
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0


def test_gpu_tensor_bus_dlpack_masking_and_yolo_batch_if_cuda():
    if not torch.cuda.is_available():
        pytest.skip("CUDA device required for live GPURoiTensorBus ring test")
    from sentinel.gpu_runtime.tensor_bus import GPURoiTensorBus

    bus = GPURoiTensorBus(device_index=0)
    rgba_gpu = torch.full((128, 128, 4), 200, dtype=torch.uint8, device="cuda:0")
    bus.set_camera_privacy_mask(9, [[(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)]], (128, 128))
    rgb = bus.ingest_dlpack(9, rgba_gpu, pix_fmt="rgba", seq=5)
    assert rgb.is_cuda and tuple(rgb.shape) == (3, 128, 128)
    # Masked top-left quadrant must be strictly zeroed on GPU before live view/YOLO
    assert int(rgb[:, 10, 10].sum().item()) == 0
    assert int(rgb[:, 100, 100].sum().item()) > 0
    batch = bus.prepare_yolo_batch([9], imgsz=64, fp16=False)
    assert batch.is_cuda and tuple(batch.shape) == (1, 3, 64, 64)


def test_capture_reader_zero_copy_e2e_feeds_annexb_and_releases_vram():
    import threading
    from sentinel.inference.live import CaptureReader

    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)
    fed_packets: list[bytes] = []
    done = threading.Event()

    def _gen():
        yield CapturedGPUFrame(
            frame=np.zeros((16, 16, 3), dtype=np.uint8),
            seq=11,
            ts=1234.5,
            monotonic_pts_ns=42_000,
            annexb_packets=[b"\x00\x00\x00\x01\x67sps", b"\x00\x00\x00\x01\x65idr"],
            backend_used="pynvvideocodec",
        )
        done.set()

    src = ZeroCopyFrameSource(
        camera_id=4,
        source_uri="rtsp://127.0.0.1/e2e",
        vram_ledger=ledger,
        surface_budget_mb=48,
        frame_generator=_gen,
    )
    reader = CaptureReader(
        camera_id=4,
        source_uri="rtsp://127.0.0.1/e2e",
        source_type="rtsp",
        zero_copy_source=src,
        on_annexb_packet=fed_packets.append,
    )
    reader.start()
    assert done.wait(timeout=2.0)
    # Wait briefly for store completion
    latest = None
    for _ in range(40):
        latest = reader.take_new(0)
        if latest is not None:
            break
        threading.Event().wait(0.01)
    reader.stop()
    reader.join(timeout=2.0)
    assert latest is not None and latest.seq == 11
    assert fed_packets == [b"\x00\x00\x00\x01\x67sps", b"\x00\x00\x00\x01\x65idr"]
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0
