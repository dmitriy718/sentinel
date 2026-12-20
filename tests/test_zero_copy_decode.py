"""Rank 25 / Sentinel 4.0 Task 3 tests (F-17 / F4.01): Zero-copy decode, lazy D2H instrumentation & wiring."""

from __future__ import annotations

from types import SimpleNamespace
import threading

import cv2
import numpy as np
import pytest
import torch

from sentinel.capabilities import capability_manifest
from sentinel.config import InferenceConfig, SentinelConfig
from sentinel.gpu_runtime.vram_ledger import SLOT_MEDIA_CODECS, VRAMLedger
from sentinel.inference import gpu as gpu_mod
from sentinel.inference.live import CaptureReader
from sentinel.inference.pipeline import DetectionPipeline
from sentinel.inference.tamper_cuda import TamperForensicsStage
from sentinel.inference.zero_copy_decode import (
    CapturedGPUFrame,
    DecodeCapabilities,
    DecodeTransferStats,
    ZeroCopyFrameSource,
    benchmark_decode_pipeline,
    dlpack_surface_to_rgb_chw,
    select_decode_backend,
)


class _FakeCapture:
    """Deterministic OpenCV-like capture yielding synthetic BGR frames."""

    def __init__(self, frames: list[np.ndarray], *, fail_on_release: bool = False) -> None:
        self._frames = list(frames)
        self._idx = 0
        self.released = False
        self._fail_on_release = fail_on_release

    def isOpened(self) -> bool:
        return not self.released

    def read(self) -> tuple[bool, np.ndarray | None]:
        if self._idx >= len(self._frames):
            return False, None
        frame = self._frames[self._idx]
        self._idx += 1
        return True, frame

    def release(self) -> None:
        self.released = True
        if self._fail_on_release:
            raise RuntimeError("simulated capture release error")


class _MockGPUBus:
    """In-memory GPU tensor bus mock applying privacy masks without D2H copies."""

    def __init__(self) -> None:
        self.ingested: list[tuple[int, int | None, tuple[int, ...]]] = []
        self._frames: dict[tuple[int, int | None], torch.Tensor] = {}
        self.privacy_masks: dict[int, torch.Tensor] = {}

    def set_privacy_mask_tensor(self, camera_id: int, mask_1hw: torch.Tensor) -> None:
        self.privacy_masks[int(camera_id)] = mask_1hw

    def ingest_dlpack(
        self,
        camera_id: int,
        dlpack_surface,
        *,
        pix_fmt: str = "rgb",
        height: int | None = None,
        width: int | None = None,
        seq: int | None = None,
    ) -> torch.Tensor:
        rgb = dlpack_surface_to_rgb_chw(
            dlpack_surface, pix_fmt=pix_fmt, height=height, width=width
        )
        mask = self.privacy_masks.get(int(camera_id))
        if mask is not None:
            rgb = (rgb * mask).contiguous()
        self.ingested.append((int(camera_id), seq, tuple(rgb.shape)))
        self._frames[(int(camera_id), seq)] = rgb
        self._frames[(int(camera_id), None)] = rgb
        return rgb

    def get_frame_rgb_gpu(self, camera_id: int, *, expected_seq: int | None = None):
        return self._frames.get((int(camera_id), expected_seq))

    def prepare_yolo_batch(self, camera_ids, imgsz: int = 64, *, fp16: bool = False):
        tensors = []
        for cid in camera_ids:
            rgb = self._frames[(int(cid), None)]
            resized = torch.nn.functional.interpolate(
                rgb.unsqueeze(0).float(),
                size=(imgsz, imgsz),
                mode="bilinear",
                align_corners=False,
            ).squeeze(0)
            tensors.append(resized / 255.0)
        out = torch.stack(tensors, dim=0)
        return out.half() if fp16 else out


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, object] = {}

    def set(self, key: str, value, ex: int | None = None) -> None:
        self.store[key] = value

    def get(self, key: str):
        return self.store.get(key)

    def rpush(self, key: str, value) -> None:
        self.store.setdefault(key, []).append(value)  # type: ignore[union-attr]

    def ltrim(self, key: str, start: int, end: int) -> None:
        pass

    def expire(self, key: str, ttl: int) -> None:
        pass

    def close(self) -> None:
        pass


# ── Backend selection tests ──────────────────────────────────────────────────


def test_decode_backend_selection_never_picks_pynvvideocodec_on_jetson():
    jetson_caps = DecodeCapabilities(
        is_jetson=True,
        has_pynvvideocodec=True,  # even if falsely reported, must stay rejected on Orin
        has_gstreamer_nvmm=True,
        has_nvjpeg=False,
        has_cuda=True,
        has_gstreamer_nvmm_dlpack=True,
    )
    assert select_decode_backend("rtsp", "auto", caps=jetson_caps) == "gstreamer_nvmm_dlpack"
    assert select_decode_backend("rtsp", "pynvvideocodec", caps=jetson_caps) == "gstreamer_nvmm_dlpack"

    jetson_no_gst = DecodeCapabilities(
        is_jetson=True,
        has_pynvvideocodec=True,
        has_gstreamer_nvmm=False,
        has_nvjpeg=False,
    )
    assert select_decode_backend("rtsp", "auto", caps=jetson_no_gst) == "ffmpeg_pinned"

    dgpu_caps = DecodeCapabilities(
        is_jetson=False,
        has_pynvvideocodec=True,
        has_gstreamer_nvmm=False,
        has_nvjpeg=True,
        has_cuda=True,
    )
    assert select_decode_backend("rtsp", "auto", caps=dgpu_caps) == "pynvvideocodec"
    assert select_decode_backend("usb", "auto", caps=dgpu_caps, codec="mjpeg") == "nvjpeg"
    assert select_decode_backend("usb", "auto", caps=dgpu_caps, codec="yuyv") == "ffmpeg_pinned"
    assert select_decode_backend("rtsp", "nvjpeg", caps=dgpu_caps) == "nvjpeg"
    assert select_decode_backend("rtsp", "opencv_cpu", caps=dgpu_caps) == "opencv_cpu"

    # x86 dGPU with nvjpeg only (no PyNvVideoCodec)
    dgpu_nvjpeg_only = DecodeCapabilities(
        is_jetson=False,
        has_pynvvideocodec=False,
        has_gstreamer_nvmm=False,
        has_nvjpeg=True,
        has_cuda=True,
    )
    assert select_decode_backend("usb", "auto", caps=dgpu_nvjpeg_only, codec="mjpeg") == "nvjpeg"
    assert select_decode_backend("rtsp", "auto", caps=dgpu_nvjpeg_only, codec="h264") == "ffmpeg_pinned"

    # CPU-only host
    cpu_only = DecodeCapabilities(
        is_jetson=False,
        has_pynvvideocodec=False,
        has_gstreamer_nvmm=False,
        has_nvjpeg=False,
        has_cuda=False,
    )
    assert select_decode_backend("rtsp", "auto", caps=cpu_only) == "ffmpeg_pinned"
    assert select_decode_backend("rtsp", "pynvvideocodec", caps=cpu_only) == "ffmpeg_pinned"
    assert select_decode_backend("usb", "nvjpeg", caps=cpu_only, codec="mjpeg") == "ffmpeg_pinned"
    assert select_decode_backend("rtsp", "opencv_cpu", caps=cpu_only) == "opencv_cpu"

    cfg = InferenceConfig()
    assert cfg.decode_backend == "auto"
    assert cfg.nvdec_max_surfaces <= 3
    assert InferenceConfig(decode_backend="opencv_cpu").decode_backend == "opencv_cpu"


# ── DLPack conversion tests ──────────────────────────────────────────────────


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


# ── Zero D2H copy proof & lazy D2H accounting ────────────────────────────────


def test_zero_d2h_copy_proof_through_gpu_mask_and_pipeline(tmp_path):
    """GPU-only CapturedGPUFrame passes mask + tensor bus + pipeline with ZERO D2H copies."""
    h, w = 32, 48
    gpu_tensor = torch.full((3, h, w), 180, dtype=torch.uint8)
    stats = DecodeTransferStats(backend_selected="pynvvideocodec")
    gpu_frame = CapturedGPUFrame(
        frame=None,
        seq=7,
        ts=1000.0,
        monotonic_pts_ns=7_000_000,
        gpu_rgb_chw=gpu_tensor,
        annexb_packets=[b"\x00\x00\x00\x01\x65idr"],
        backend_used="pynvvideocodec",
        transfer_stats=stats,
    )

    # repr() must NOT materialize CPU BGR
    assert "has_cpu_bgr=False" in repr(gpu_frame)
    assert gpu_frame.has_cpu_bgr is False
    assert gpu_frame.has_gpu_frame is True
    assert gpu_frame.frame_hw == (h, w)

    # Privacy-mask + GPU tensor bus consumer (no ensure_cpu_bgr call)
    bus = _MockGPUBus()
    mask = torch.ones((1, h, w), dtype=torch.uint8)
    mask[:, :8, :8] = 0
    bus.set_privacy_mask_tensor(5, mask)

    cfg = SentinelConfig()
    cfg.storage.clips_dir = str(tmp_path / "clips")
    cfg.storage.logs_dir = str(tmp_path / "logs")
    cfg.storage.models_dir = str(tmp_path / "models")
    cfg.inference.decode_backend = "pynvvideocodec"
    cfg.inference.input_size = 64

    pipeline = DetectionPipeline(
        camera_id=5,
        tenant_id=1,
        source_uri="rtsp://127.0.0.1/cam5",
        source_type="rtsp",
        config=cfg,
        save_clips=False,
    )
    pipeline.redis_client = _FakeRedis()
    pipeline.trace._redis = pipeline.redis_client
    pipeline.gpu_bus = bus
    pipeline.tamper_stage = TamperForensicsStage()

    try:
        # 1. Build detector input directly from GPU tensor (through privacy mask + bus)
        det_tensor = pipeline.build_detector_input(gpu_frame, seq=gpu_frame.seq)
        assert isinstance(det_tensor, torch.Tensor)
        assert tuple(det_tensor.shape) == (1, 3, 64, 64)
        masked_rgb = bus.get_frame_rgb_gpu(5, expected_seq=7)
        assert masked_rgb is not None
        assert int(masked_rgb[:, 2, 2].sum().item()) == 0
        assert int(masked_rgb[:, 20, 20].sum().item()) > 0

        # 2. Run process_result with empty detections (tamper + tracker + perception)
        empty_result = SimpleNamespace(boxes=[], names={0: "person"})
        pipeline.process_result(
            None,
            empty_result,
            seq=gpu_frame.seq,
            capture_ts=gpu_frame.ts,
            gpu_rgb_chw=gpu_frame.gpu_rgb_chw,
            captured=gpu_frame,
        )

        # Proof: ZERO D2H bytes copied, ZERO host copies, active gpu_zero_copy!
        assert gpu_frame.has_cpu_bgr is False
        assert stats.d2h_bytes_copied == 0
        assert stats.h2d_bytes_copied == 0
        assert stats.host_copies_count == 0
        assert stats.zero_copy_frames == 1
        assert stats.frames_decoded == 1
        assert stats.decode_mode == "gpu_zero_copy"
        assert stats.zero_copy_active is True
    finally:
        pipeline.shutdown()


def test_lazy_d2h_accounting_and_caching():
    """First ensure_cpu_bgr() records H*W*3 bytes & 1 copy; second call uses cache."""
    h, w = 24, 36
    rgb = torch.zeros((3, h, w), dtype=torch.uint8)
    rgb[0, :, :] = 10   # R
    rgb[1, :, :] = 20   # G
    rgb[2, :, :] = 30   # B

    stats = DecodeTransferStats(backend_selected="pynvvideocodec")
    gf = CapturedGPUFrame(
        seq=1,
        ts=123.0,
        gpu_rgb_chw=rgb,
        backend_used="pynvvideocodec",
        transfer_stats=stats,
    )
    assert stats.d2h_bytes_copied == 0
    assert stats.host_copies_count == 0
    assert stats.decode_mode == "gpu_zero_copy"
    assert stats.zero_copy_active is True

    # First materialization
    bgr1 = gf.ensure_cpu_bgr()
    assert isinstance(bgr1, np.ndarray)
    assert bgr1.shape == (h, w, 3)
    assert bgr1.dtype == np.uint8
    # Verify RGB -> BGR channel ordering
    assert tuple(int(v) for v in bgr1[0, 0]) == (30, 20, 10)
    assert stats.d2h_bytes_copied == h * w * 3
    assert stats.host_copies_count == 1
    assert stats.decode_mode == "gpu_lazy_d2h"
    assert stats.zero_copy_active is False

    # Second call + legacy .frame property must return cached object with no extra copy
    bgr2 = gf.ensure_cpu_bgr()
    bgr3 = gf.frame
    assert bgr2 is bgr1
    assert bgr3 is bgr1
    assert stats.d2h_bytes_copied == h * w * 3
    assert stats.host_copies_count == 1


def test_legacy_frame_property_triggers_single_lazy_d2h():
    h, w = 16, 20
    rgb = torch.full((3, h, w), 77, dtype=torch.uint8)
    stats = DecodeTransferStats(backend_selected="nvjpeg")
    gf = CapturedGPUFrame(
        seq=2,
        ts=200.0,
        gpu_rgb_chw=rgb,
        backend_used="nvjpeg",
        transfer_stats=stats,
    )
    arr = gf.frame
    assert arr.shape == (h, w, 3)
    assert stats.d2h_bytes_copied == h * w * 3
    assert stats.host_copies_count == 1
    assert stats.decode_mode == "gpu_lazy_d2h"
    assert stats.zero_copy_active is False


# ── Backend implementations & honest fallback telemetry ──────────────────────


def test_ffmpeg_pinned_honestly_records_h2d_host_copy_fallback():
    h, w = 20, 30
    frames = [
        np.full((h, w, 3), 50, dtype=np.uint8),
        np.full((h, w, 3), 100, dtype=np.uint8),
    ]
    fake_cap = _FakeCapture(frames)
    src = ZeroCopyFrameSource(
        camera_id=10,
        source_uri="rtsp://127.0.0.1/fallback",
        source_type="rtsp",
        requested_backend="ffmpeg_pinned",
        capture_factory=lambda _u, _t: fake_cap,
    )
    with src:
        f1 = src.read_next()
        f2 = src.read_next()
        f3 = src.read_next()

    assert f1 is not None and f2 is not None and f3 is None
    assert f1.backend_used == "ffmpeg_pinned"
    assert f1.gpu_rgb_chw is not None and tuple(f1.gpu_rgb_chw.shape) == (3, h, w)
    assert fake_cap.released is True

    snap = src.stats.to_dict()
    assert snap["frames_decoded"] == 2
    assert snap["h2d_bytes_copied"] == 2 * h * w * 3
    assert snap["zero_copy_frames"] == 0
    assert snap["zero_copy_active"] is False
    assert snap["decode_mode"] == "host_copy_fallback"
    assert snap["backend_selected"] == "ffmpeg_pinned"


def test_nvjpeg_gpu_zero_copy_and_honest_cpu_fallback():
    h, w = 16, 24
    bgr_img = np.full((h, w, 3), 120, dtype=np.uint8)
    ok, enc = cv2.imencode(".jpg", bgr_img)
    assert ok
    jpeg_bytes = enc.tobytes()

    # 1. Mocked GPU nvjpeg decode -> true zero-copy (lazy D2H)
    dgpu_caps = DecodeCapabilities(
        is_jetson=False, has_nvjpeg=True, has_cuda=True
    )
    src_gpu = ZeroCopyFrameSource(
        camera_id=11,
        source_uri="mjpeg://cam11",
        source_type="usb",
        requested_backend="nvjpeg",
        codec="mjpeg",
        caps=dgpu_caps,
        jpeg_packet_source=lambda: [jpeg_bytes, jpeg_bytes],
        nvjpeg_decode_fn=lambda _raw: torch.full((3, h, w), 120, dtype=torch.uint8),
    )
    with src_gpu:
        gf1 = src_gpu.read_next()
        gf2 = src_gpu.read_next()
        assert gf1 is not None and gf2 is not None
        assert gf1.has_cpu_bgr is False
        assert gf2.has_cpu_bgr is False
        assert src_gpu.stats.zero_copy_frames == 2
        assert src_gpu.stats.d2h_bytes_copied == 0
        assert src_gpu.stats.h2d_bytes_copied == 0
        assert src_gpu.stats.decode_mode == "gpu_zero_copy"
        assert src_gpu.stats.zero_copy_active is True

    # 2. When GPU nvjpeg decode raises/unavailable -> honest host_copy_fallback
    def _failing_gpu_decode(_raw):
        raise RuntimeError("CUDA nvjpeg unavailable")

    src_fb = ZeroCopyFrameSource(
        camera_id=12,
        source_uri="mjpeg://cam12",
        source_type="usb",
        requested_backend="nvjpeg",
        codec="mjpeg",
        caps=dgpu_caps,
        jpeg_packet_source=lambda: [jpeg_bytes],
        nvjpeg_decode_fn=_failing_gpu_decode,
    )
    with src_fb:
        fb_frame = src_fb.read_next()
        assert fb_frame is not None
        assert fb_frame.backend_used == "ffmpeg_pinned"
        assert src_fb.stats.h2d_bytes_copied == h * w * 3
        assert src_fb.stats.zero_copy_active is False
        assert src_fb.stats.decode_mode == "host_copy_fallback"
        assert src_fb.stats.status_detail == "nvjpeg_unavailable_fallback"


def test_gstreamer_nvmm_dlpack_reports_unavailable_on_host_and_fails_over():
    """On hosts lacking Jetson NVMM EGL/DLPack, fail over honestly instead of empty iter(())."""
    h, w = 16, 16
    fake_cap = _FakeCapture([np.zeros((h, w, 3), dtype=np.uint8)])
    # GStreamer plugin present, but Jetson NVMM EGL/DLPack bridge absent on host
    caps = DecodeCapabilities(
        is_jetson=True,
        has_gstreamer_nvmm=True,
        has_gstreamer_nvmm_dlpack=False,
        has_cuda=False,
    )
    src = ZeroCopyFrameSource(
        camera_id=13,
        source_uri="rtsp://127.0.0.1/jetson",
        source_type="rtsp",
        requested_backend="gstreamer_nvmm_dlpack",
        caps=caps,
        capture_factory=lambda _u, _t: fake_cap,
    )
    with src:
        frame = src.read_next()
        assert frame is not None  # Did NOT silently return empty iter(())
        assert frame.backend_used == "ffmpeg_pinned"
        snap = src.stats.to_dict()
        assert snap["status_detail"] == "unavailable_on_host"
        assert snap["decode_mode"] == "host_copy_fallback"
        assert snap["zero_copy_active"] is False
        assert snap["h2d_bytes_copied"] == h * w * 3


# ── VRAM SLOT_MEDIA_CODECS cleanup on normal & exception paths ───────────────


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


def test_vram_media_codecs_released_on_context_exit_and_errors():
    ledger = VRAMLedger(total_memory_mb=8192, device_index=0)

    # 1. Exception inside `with` block must release SLOT_MEDIA_CODECS
    def _gen():
        yield CapturedGPUFrame(
            frame=None,
            seq=1,
            ts=1.0,
            gpu_rgb_chw=torch.zeros((3, 8, 8), dtype=torch.uint8),
            backend_used="pynvvideocodec",
        )

    with pytest.raises(RuntimeError, match="consumer boom"):
        with ZeroCopyFrameSource(
            camera_id=21,
            source_uri="rtsp://127.0.0.1/err1",
            vram_ledger=ledger,
            surface_budget_mb=40,
            frame_generator=_gen,
        ) as src:
            assert src.read_next() is not None
            assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 40
            raise RuntimeError("consumer boom")
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0

    # 2. Exception during _ensure_open() after reserve must release SLOT_MEDIA_CODECS
    def _broken_gen():
        raise OSError("demuxer init failed")

    src_err = ZeroCopyFrameSource(
        camera_id=22,
        source_uri="rtsp://127.0.0.1/err2",
        vram_ledger=ledger,
        surface_budget_mb=48,
        frame_generator=_broken_gen,
    )
    with pytest.raises(OSError, match="demuxer init failed"):
        src_err.read_next()
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0

    # 3. Exception during underlying capture.release() must STILL release SLOT_MEDIA_CODECS
    failing_cap = _FakeCapture(
        [np.zeros((8, 8, 3), dtype=np.uint8)], fail_on_release=True
    )
    src_rel = ZeroCopyFrameSource(
        camera_id=23,
        source_uri="rtsp://127.0.0.1/err3",
        requested_backend="ffmpeg_pinned",
        vram_ledger=ledger,
        surface_budget_mb=36,
        capture_factory=lambda _u, _t: failing_cap,
    )
    assert src_rel.read_next() is not None
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 36
    src_rel.close()
    assert ledger.slot(SLOT_MEDIA_CODECS).allocated_mb == 0


# ── Benchmark helper tests ───────────────────────────────────────────────────


def test_benchmark_decode_pipeline_zero_copy_lazy_and_fallback():
    h, w = 16, 16

    # 1. Zero-copy GPU-only consumer
    def _gpu_gen():
        for i in range(1, 6):
            yield CapturedGPUFrame(
                frame=None,
                seq=i,
                ts=float(i),
                gpu_rgb_chw=torch.full((3, h, w), i, dtype=torch.uint8),
                backend_used="pynvvideocodec",
            )

    with ZeroCopyFrameSource(
        camera_id=30,
        source_uri="rtsp://127.0.0.1/bench-zc",
        frame_generator=_gpu_gen,
        caps=DecodeCapabilities(has_pynvvideocodec=True, has_cuda=True),
    ) as src_zc:
        rep_zc = benchmark_decode_pipeline(src_zc, warmup=2)

    assert rep_zc["frames_total"] == 5
    assert rep_zc["warmup_frames"] == 2
    assert rep_zc["measured_frames"] == 3
    assert rep_zc["fps"] > 0
    assert rep_zc["d2h_bytes_copied"] == 0
    assert rep_zc["h2d_bytes_copied"] == 0
    assert rep_zc["host_copies_count"] == 0
    assert rep_zc["zero_copy_frames"] == 5
    assert rep_zc["decode_mode"] == "gpu_zero_copy"
    assert rep_zc["zero_copy_active"] is True

    # 2. Lazy D2H consumer explicitly reading ensure_cpu_bgr()
    with ZeroCopyFrameSource(
        camera_id=31,
        source_uri="rtsp://127.0.0.1/bench-lazy",
        frame_generator=_gpu_gen,
        caps=DecodeCapabilities(has_pynvvideocodec=True, has_cuda=True),
    ) as src_lazy:
        rep_lazy = benchmark_decode_pipeline(
            src_lazy, warmup=1, consumer=lambda f: f.ensure_cpu_bgr()
        )

    assert rep_lazy["frames_total"] == 5
    assert rep_lazy["d2h_bytes_copied"] == 5 * h * w * 3
    assert rep_lazy["host_copies_count"] == 5
    assert rep_lazy["decode_mode"] == "gpu_lazy_d2h"
    assert rep_lazy["zero_copy_active"] is False

    # 3. Host-copy fallback (ffmpeg_pinned)
    fake_cap = _FakeCapture([np.zeros((h, w, 3), dtype=np.uint8) for _ in range(4)])
    with ZeroCopyFrameSource(
        camera_id=32,
        source_uri="rtsp://127.0.0.1/bench-fb",
        requested_backend="ffmpeg_pinned",
        capture_factory=lambda _u, _t: fake_cap,
    ) as src_fb:
        rep_fb = benchmark_decode_pipeline(src_fb, warmup=1)

    assert rep_fb["frames_total"] == 4
    assert rep_fb["h2d_bytes_copied"] == 4 * h * w * 3
    assert rep_fb["zero_copy_frames"] == 0
    assert rep_fb["decode_mode"] == "host_copy_fallback"
    assert rep_fb["zero_copy_active"] is False


# ── Runtime wiring & truthful capabilities ───────────────────────────────────


def test_run_all_pipelines_factory_and_decode_telemetry_status():
    from scripts.run_all_pipelines import (
        CameraDefinition,
        CameraRuntime,
        aggregate_decode_telemetry,
        build_zero_copy_source_for_camera,
    )

    cfg = SentinelConfig()
    cfg.inference.decode_backend = "auto"
    dgpu_caps = DecodeCapabilities(has_pynvvideocodec=True, has_cuda=True)

    cam_def = CameraDefinition(
        camera_id=1,
        tenant_id=1,
        source_uri="rtsp://127.0.0.1/c1",
        source_type="rtsp",
        zones=[],
        profile_config={},
    )
    zc = build_zero_copy_source_for_camera(cam_def, cfg, caps=dgpu_caps)
    assert zc is not None
    assert zc.backend == "pynvvideocodec"
    zc.close()

    # Opt-out via opencv_cpu returns None
    cfg_cpu = SentinelConfig()
    cfg_cpu.inference.decode_backend = "opencv_cpu"
    assert build_zero_copy_source_for_camera(cam_def, cfg_cpu, caps=dgpu_caps) is None

    # Publish decode_telemetry into sentinel:inference:status
    def _gen():
        yield CapturedGPUFrame(
            frame=None,
            seq=1,
            ts=10.0,
            gpu_rgb_chw=torch.zeros((3, 16, 16), dtype=torch.uint8),
            backend_used="pynvvideocodec",
        )

    src = ZeroCopyFrameSource(
        camera_id=1,
        source_uri="rtsp://127.0.0.1/c1",
        caps=dgpu_caps,
        frame_generator=_gen,
    )
    assert src.read_next() is not None
    reader = CaptureReader(
        camera_id=1,
        source_uri="rtsp://127.0.0.1/c1",
        source_type="rtsp",
        zero_copy_source=src,
    )
    rt = CameraRuntime(definition=cam_def, pipeline=SimpleNamespace(), reader=reader)  # type: ignore[arg-type]
    telemetry = aggregate_decode_telemetry({1: rt}, cfg, caps=dgpu_caps)
    assert telemetry["backend_selected"] == "pynvvideocodec"
    assert telemetry["decode_mode"] == "gpu_zero_copy"
    assert telemetry["zero_copy_active"] is True
    assert telemetry["d2h_bytes_copied"] == 0
    assert telemetry["h2d_bytes_copied"] == 0
    assert telemetry["host_copies_count"] == 0

    fake_redis = _FakeRedis()
    gpu_mod.publish_status(fake_redis, "running", decode_telemetry=telemetry)
    published = gpu_mod.read_status(fake_redis.store[gpu_mod.STATUS_KEY])
    assert published is not None
    assert published["decode_telemetry"]["backend_selected"] == "pynvvideocodec"
    assert published["decode_telemetry"]["zero_copy_active"] is True
    src.close()


def test_capability_manifest_zero_copy_decode_is_truthful(monkeypatch):
    from sentinel.inference import zero_copy_decode as zc_mod

    # 1. CPU-only host -> ready=False
    monkeypatch.setattr(
        zc_mod,
        "detect_decode_capabilities",
        lambda: DecodeCapabilities(
            is_jetson=False,
            has_pynvvideocodec=False,
            has_gstreamer_nvmm=False,
            has_nvjpeg=False,
            has_cuda=False,
        ),
    )
    cfg = SentinelConfig()
    manifest_cpu = capability_manifest(cfg)
    caps_cpu = {c["key"]: c for c in manifest_cpu["capabilities"]}
    assert "zero_copy_decode" in caps_cpu
    assert caps_cpu["zero_copy_decode"]["ready"] is False
    assert "fallback" in (caps_cpu["zero_copy_decode"]["reason"] or "").lower()

    # 2. dGPU with PyNvVideoCodec + CUDA -> ready=True
    monkeypatch.setattr(
        zc_mod,
        "detect_decode_capabilities",
        lambda: DecodeCapabilities(
            is_jetson=False,
            has_pynvvideocodec=True,
            has_gstreamer_nvmm=False,
            has_nvjpeg=True,
            has_cuda=True,
        ),
    )
    manifest_gpu = capability_manifest(cfg)
    caps_gpu = {c["key"]: c for c in manifest_gpu["capabilities"]}
    assert caps_gpu["zero_copy_decode"]["ready"] is True
    assert caps_gpu["zero_copy_decode"]["reason"] is None

    # 3. Explicit opencv_cpu opt-out -> ready=False even on dGPU
    cfg_opt_out = SentinelConfig()
    cfg_opt_out.inference.decode_backend = "opencv_cpu"
    caps_opt_out = {c["key"]: c for c in capability_manifest(cfg_opt_out)["capabilities"]}
    assert caps_opt_out["zero_copy_decode"]["ready"] is False
    assert "opencv_cpu" in (caps_opt_out["zero_copy_decode"]["reason"] or "")


# ── Existing GPU bus & CaptureReader E2E tests ───────────────────────────────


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


def test_capture_reader_zero_copy_reconnects_after_initial_offline_camera():
    """Live zero-copy sources must reset and reconnect when an offline camera comes online."""
    attempts = 0

    class _OfflineCapture:
        def isOpened(self) -> bool:
            return False

        def release(self) -> None:
            pass

    def _capture_factory(_uri: str, _stype: str):
        nonlocal attempts
        attempts += 1
        if attempts < 2:
            return _OfflineCapture()
        return _FakeCapture([np.full((16, 16, 3), 77, dtype=np.uint8)])

    src = ZeroCopyFrameSource(
        camera_id=9,
        source_uri="rtsp://127.0.0.1/reconnect",
        source_type="rtsp",
        requested_backend="ffmpeg_pinned",
        capture_factory=_capture_factory,
    )
    assert src.can_reconnect is True

    reader = CaptureReader(
        camera_id=9,
        source_uri="rtsp://127.0.0.1/reconnect",
        source_type="rtsp",
        zero_copy_source=src,
        initial_backoff_s=0.02,
        max_backoff_s=0.05,
    )
    reader.start()
    latest = None
    for _ in range(100):
        latest = reader.take_new(0)
        if latest is not None:
            break
        threading.Event().wait(0.02)
    reader.stop()
    reader.join(timeout=2.0)

    assert attempts >= 2
    assert latest is not None
    assert latest.frame.shape == (16, 16, 3)
