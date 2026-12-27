"""Memory-bounded pre-roll, lossless Annex-B GOP remuxing, and non-dropping multi-clip recording."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import uuid

try:
    import cv2
except ImportError:
    cv2 = None

try:
    import numpy as np
except ImportError:
    np = None

from sentinel.provenance.gop_ring import (
    GENESIS_GOP_HASH,
    CodecName,
    GOPRingBuffer,
    GOPSegment,
    inject_gop_sei_chain,
    remux_annexb_lossless,
)
from sentinel.security.hardware_rot import global_hardware_rot
from sentinel.security.sei_watermark import SEIWatermarker, global_sei_watermarker

logger = logging.getLogger("sentinel.inference.recorder")

MAX_WRITER_WORKERS = 2
MAX_PENDING_QUEUE = 8


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_chmod_replace(src: Path, dst: Path, mode: int = 0o440) -> None:
    with src.open("rb+") as fh:
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(src, mode)
    os.replace(src, dst)
    try:
        dir_fd = os.open(str(dst.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


@dataclass(frozen=True)
class ClipProvenanceSummary:
    """Attestation summary emitted when a clip finishes lossless GOP remux or fallback encode."""

    clip_path: str
    source_event_ids: frozenset[str]
    remux_mode: str
    gop_count: int
    gop_merkle_root: str
    sei_chain_head: str
    epoch_ids: tuple[int, ...]


@dataclass
class _ActiveRecording:
    clip_path: str
    thumbnail_path: str
    finish_at: float
    frames: list[bytes]
    frame_bytes: int
    source_event_ids: set[str]
    use_gop_remux: bool = False
    gops: list[GOPSegment] = field(default_factory=list)
    gop_bytes: int = 0
    seen_gop_indices: set[int] = field(default_factory=set)
    coalesce: bool = True


class ClipRecorder:
    """Maintain compressed GOP/JPEG pre-roll and write concurrent clips without busy-drops."""

    def __init__(
        self,
        clips_dir: str,
        tenant_id: int,
        camera_id: int,
        pre_roll_seconds: float = 5.0,
        post_roll_seconds: float = 10.0,
        fps: int = 8,
        max_buffer_mb: int = 32,
        completion_callback: Callable[
            [set[str], str, str, float, int, str | None], None
        ]
        | None = None,
        *,
        gop_ring: GOPRingBuffer | None = None,
        watermarker: SEIWatermarker | None = None,
        provenance_callback: Callable[[ClipProvenanceSummary], None] | None = None,
        max_workers: int = MAX_WRITER_WORKERS,
        max_pending: int = MAX_PENDING_QUEUE,
    ):
        if fps < 1 or fps > 30:
            raise ValueError("Recording FPS must be between 1 and 30")
        if pre_roll_seconds < 0 or post_roll_seconds < 0:
            raise ValueError("Recording durations cannot be negative")
        self.clips_dir = Path(clips_dir)
        self.tenant_id = tenant_id
        self.camera_id = camera_id
        self.pre_roll_seconds = pre_roll_seconds
        self.post_roll_seconds = post_roll_seconds
        self.fps = fps
        self._sample_interval = 1.0 / fps
        self._max_buffer_bytes = max_buffer_mb * 1024 * 1024
        self._completion_callback = completion_callback
        self._provenance_callback = provenance_callback
        self._watermarker = watermarker or global_sei_watermarker

        self.gop_ring = gop_ring or GOPRingBuffer(
            camera_id=camera_id,
            pre_roll_seconds=pre_roll_seconds,
            max_buffer_mb=max_buffer_mb,
        )

        max_frames = max(1, int(pre_roll_seconds * fps))
        self._buffer: deque[tuple[float, bytes]] = deque(maxlen=max_frames)
        self._buffer_bytes = 0
        self._last_sample_at = 0.0

        self._active: _ActiveRecording | None = None
        self._concurrent_active: list[_ActiveRecording] = []
        self._max_workers = max(1, int(max_workers))
        self._pending_queue: deque[_ActiveRecording] = deque(maxlen=max(1, int(max_pending)))
        self._writes_in_flight = 0
        self.clips_completed = 0
        self.clips_dropped_busy = 0
        self._provenance_by_clip: dict[str, ClipProvenanceSummary] = {}

        self._closed = False
        self._lock = threading.Lock()
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._executor = ThreadPoolExecutor(
            max_workers=self._max_workers,
            thread_name_prefix=f"clip-writer-{camera_id}",
        )

    @staticmethod
    def _encode_frame(frame: np.ndarray, quality: int = 72) -> bytes | None:
        ok, encoded = cv2.imencode(
            ".jpg",
            frame,
            [cv2.IMWRITE_JPEG_QUALITY, quality],
        )
        return encoded.tobytes() if ok else None

    @property
    def active(self) -> bool:
        """True while any alert clip recording or background clip write is active."""
        with self._lock:
            return (
                self._active is not None
                or bool(self._concurrent_active)
                or self._writes_in_flight > 0
                or bool(self._pending_queue)
            )

    def get_clip_provenance(self, clip_path: str) -> ClipProvenanceSummary | None:
        with self._lock:
            return self._provenance_by_clip.get(clip_path)

    def feed_annexb_packet(
        self,
        packet_bytes: bytes,
        *,
        pts_s: float | None = None,
        monotonic_pts_ns: int | None = None,
        qp_hint: float = 26.0,
        dhash64: int = 0,
        codec: CodecName = "h264",
    ) -> list[GOPSegment]:
        """Ingest compressed Annex-B H.264/HEVC NAL packets into the lossless GOP ring."""
        finalized = self.gop_ring.push_annexb_packet(
            packet_bytes,
            pts_s=pts_s,
            monotonic_pts_ns=monotonic_pts_ns,
            qp_hint=qp_hint,
            dhash64=dhash64,
            codec=codec,
        )
        if finalized:
            for gop in finalized:
                self._advance_active_gops(gop)
        return finalized

    def feed_gop(self, gop: GOPSegment) -> None:
        """Directly feed an IDR-aligned GOPSegment into the lossless GOP ring."""
        self.gop_ring.push_gop(gop)
        self._advance_active_gops(gop)

    def _advance_active_gops(self, gop: GOPSegment) -> None:
        now = time.monotonic()
        ready: list[_ActiveRecording] = []
        with self._lock:
            if self._closed:
                return
            all_active: list[_ActiveRecording] = []
            if self._active is not None:
                all_active.append(self._active)
            all_active.extend(self._concurrent_active)

            remaining_concurrent: list[_ActiveRecording] = []
            for rec in all_active:
                if rec.use_gop_remux and gop.gop_index not in rec.seen_gop_indices:
                    rec.gops.append(gop)
                    rec.gop_bytes += gop.byte_size
                    rec.seen_gop_indices.add(gop.gop_index)
                if now >= rec.finish_at or rec.gop_bytes >= self._max_buffer_bytes:
                    ready.append(rec)
                    if rec is self._active:
                        self._active = None
                elif rec is not self._active:
                    remaining_concurrent.append(rec)
            self._concurrent_active = remaining_concurrent

        for rec in ready:
            self._submit_recording(rec)

    def feed_frame(self, frame: np.ndarray) -> None:
        """Sample and JPEG-compress a frame for bounded fallback pre/post-roll storage."""
        now = time.monotonic()
        if now - self._last_sample_at < self._sample_interval:
            return
        encoded = self._encode_frame(frame)
        if encoded is None:
            logger.warning("Could not encode camera %s frame for clip buffer", self.camera_id)
            return
        self._last_sample_at = now

        ready: list[_ActiveRecording] = []
        with self._lock:
            if self._closed:
                return
            if len(self._buffer) == self._buffer.maxlen and self._buffer:
                self._buffer_bytes -= len(self._buffer[0][1])
            self._buffer.append((now, encoded))
            self._buffer_bytes += len(encoded)
            while self._buffer and self._buffer_bytes > self._max_buffer_bytes:
                _, removed = self._buffer.popleft()
                self._buffer_bytes -= len(removed)

            if self._active is not None:
                if not self._active.use_gop_remux:
                    self._active.frames.append(encoded)
                    self._active.frame_bytes += len(encoded)
                if (
                    now >= self._active.finish_at
                    or self._active.frame_bytes >= self._max_buffer_bytes
                ):
                    ready.append(self._active)
                    self._active = None

            if self._concurrent_active:
                still_open: list[_ActiveRecording] = []
                for rec in self._concurrent_active:
                    if not rec.use_gop_remux:
                        rec.frames.append(encoded)
                        rec.frame_bytes += len(encoded)
                    if now >= rec.finish_at or rec.frame_bytes >= self._max_buffer_bytes:
                        ready.append(rec)
                    else:
                        still_open.append(rec)
                self._concurrent_active = still_open

        for rec in ready:
            self._submit_recording(rec)

    def trigger_recording(
        self,
        trigger_frame: np.ndarray | None = None,
        source_event_id: str | None = None,
        *,
        coalesce_active: bool = True,
    ) -> tuple[str | None, str | None]:
        """Start a bounded clip without dropping overlapping bursts while writers are busy."""
        source_event_id = source_event_id or uuid.uuid4().hex
        with self._lock:
            if self._closed:
                return None, None
            if coalesce_active and self._active is not None:
                self._active.source_event_ids.add(source_event_id)
                return self._active.clip_path, self._active.thumbnail_path

        alert_id = uuid.uuid4().hex[:12]
        date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        clip_dir = (
            self.clips_dir / str(self.tenant_id) / str(self.camera_id) / date_str
        )
        clip_dir.mkdir(parents=True, exist_ok=True)
        clip_path = str(clip_dir / f"{alert_id}.mp4")
        thumbnail_path = str(clip_dir / f"{alert_id}_thumb.jpg")

        use_gop = self.gop_ring.has_gops()
        if trigger_frame is not None:
            thumbnail = self._encode_frame(trigger_frame, quality=85)
            if thumbnail is None:
                logger.error("Could not encode alert thumbnail for camera %s", self.camera_id)
                return None, None
        elif use_gop and np is not None and cv2 is not None:
            placeholder = np.zeros((32, 32, 3), dtype=np.uint8)
            thumbnail = self._encode_frame(placeholder, quality=85)
            if thumbnail is None:
                return None, None
        else:
            return None, None

        temporary = Path(f"{thumbnail_path}.{uuid.uuid4().hex}.tmp")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(thumbnail)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(temporary, 0o440)
            os.replace(temporary, thumbnail_path)
        finally:
            temporary.unlink(missing_ok=True)

        trigger_encoded: bytes | None = None
        if not use_gop:
            if trigger_frame is None:
                Path(thumbnail_path).unlink(missing_ok=True)
                return None, None
            trigger_encoded = self._encode_frame(trigger_frame)
            if trigger_encoded is None:
                Path(thumbnail_path).unlink(missing_ok=True)
                return None, None

        pre_gops = self.gop_ring.snapshot_pre_roll(include_open=True) if use_gop else []

        with self._lock:
            if self._closed:
                Path(thumbnail_path).unlink(missing_ok=True)
                return None, None
            frames: list[bytes] = []
            if not use_gop and trigger_encoded is not None:
                frames = [encoded for _, encoded in self._buffer]
                if not frames or frames[-1] != trigger_encoded:
                    frames.append(trigger_encoded)
            recording = _ActiveRecording(
                clip_path=clip_path,
                thumbnail_path=thumbnail_path,
                finish_at=time.monotonic() + self.post_roll_seconds,
                frames=frames,
                frame_bytes=sum(map(len, frames)),
                source_event_ids={source_event_id},
                use_gop_remux=bool(pre_gops),
                gops=list(pre_gops),
                gop_bytes=sum(g.byte_size for g in pre_gops),
                seen_gop_indices={g.gop_index for g in pre_gops},
                coalesce=coalesce_active,
            )
            if self.post_roll_seconds > 0:
                if coalesce_active and self._active is None:
                    self._active = recording
                else:
                    self._concurrent_active.append(recording)

        if self.post_roll_seconds == 0:
            self._submit_recording(recording)
        return clip_path, thumbnail_path

    def _submit_recording(self, recording: _ActiveRecording) -> None:
        launch_now = False
        evicted: _ActiveRecording | None = None
        with self._lock:
            self._idle_event.clear()
            if self._writes_in_flight < self._max_workers:
                self._writes_in_flight += 1
                launch_now = True
            else:
                if len(self._pending_queue) == self._pending_queue.maxlen:
                    self.clips_dropped_busy += 1
                    evicted = self._pending_queue.popleft()
                    logger.warning(
                        "Pending clip queue saturated (%d); evicting oldest clip %s on camera %s",
                        self._pending_queue.maxlen,
                        evicted.clip_path,
                        self.camera_id,
                    )
                self._pending_queue.append(recording)

        if evicted is not None and self._completion_callback is not None:
            try:
                self._completion_callback(
                    set(evicted.source_event_ids),
                    evicted.clip_path,
                    evicted.thumbnail_path,
                    0.0,
                    0,
                    "Clip writer queue saturated (evicted)",
                )
            except Exception:
                logger.exception(
                    "Evicted clip completion callback failed for camera %s",
                    self.camera_id,
                )

        if launch_now:
            self._dispatch_to_worker(recording)

    def _dispatch_to_worker(self, recording: _ActiveRecording) -> None:
        if recording.use_gop_remux and recording.gops:
            future = self._executor.submit(self._write_gop_clip, recording)
        else:
            future = self._executor.submit(self._write_reencoded_clip, recording)
        future.add_done_callback(lambda fut: self._on_worker_done(recording, fut))

    def _write_reencoded_clip(self, recording: _ActiveRecording) -> None:
        """Encode buffered frames into H.264 MP4 and record truthful clip provenance summary."""
        self._write_clip(recording.clip_path, recording.frames)
        output = Path(recording.clip_path)
        if output.is_file() and output.stat().st_size > 0:
            clip_sha256 = _sha256_file(output)
            try:
                epoch_id = int(global_hardware_rot.vault.current_epoch_id)
            except Exception:
                epoch_id = 0
            summary = ClipProvenanceSummary(
                clip_path=recording.clip_path,
                source_event_ids=frozenset(recording.source_event_ids),
                remux_mode="reencoded_h264",
                gop_count=0,
                gop_merkle_root=clip_sha256,
                sei_chain_head=GENESIS_GOP_HASH,
                epoch_ids=(epoch_id,),
            )
            with self._lock:
                self._provenance_by_clip[recording.clip_path] = summary
                if len(self._provenance_by_clip) > 256:
                    oldest_key = next(iter(self._provenance_by_clip))
                    self._provenance_by_clip.pop(oldest_key, None)
            if self._provenance_callback is not None:
                try:
                    self._provenance_callback(summary)
                except Exception:
                    logger.exception(
                        "Provenance callback failed for camera %s", self.camera_id
                    )

    def _on_worker_done(self, recording: _ActiveRecording, future: Future) -> None:
        exception = future.exception()
        if exception is not None:
            logger.error("Clip writer failed: %s", exception, exc_info=exception)

        next_recording: _ActiveRecording | None = None
        with self._lock:
            if exception is None:
                self.clips_completed += 1
            if self._pending_queue:
                next_recording = self._pending_queue.popleft()
            else:
                self._writes_in_flight -= 1
                if self._writes_in_flight == 0:
                    self._idle_event.set()

        if next_recording is not None:
            try:
                self._dispatch_to_worker(next_recording)
            except RuntimeError:
                with self._lock:
                    self._writes_in_flight = max(0, self._writes_in_flight - 1)
                    if self._writes_in_flight == 0 and not self._pending_queue:
                        self._idle_event.set()

        if self._completion_callback is not None:
            output = Path(recording.clip_path)
            size_bytes = (
                output.stat().st_size
                if exception is None and output.is_file()
                else 0
            )
            if recording.use_gop_remux and recording.gops:
                total_frames = sum(g.frame_count for g in recording.gops)
                duration_s = max(0.1, total_frames / max(1, self.fps))
            else:
                duration_s = len(recording.frames) / self.fps
            try:
                self._completion_callback(
                    set(recording.source_event_ids),
                    recording.clip_path,
                    recording.thumbnail_path,
                    duration_s,
                    size_bytes,
                    str(exception)[:200] if exception is not None else None,
                )
            except Exception:
                logger.exception(
                    "Clip completion callback failed for camera %s",
                    self.camera_id,
                )

    def _write_gop_clip(self, recording: _ActiveRecording) -> None:
        """Inject GOP-chained SEI NAL units and remux Annex-B packets losslessly (`-c:v copy`)."""
        if not recording.gops:
            raise ValueError("Cannot remux GOP clip without GOP segments")

        chained = inject_gop_sei_chain(
            recording.gops,
            camera_id=self.camera_id,
            watermarker=self._watermarker,
        )
        remux_mode = remux_annexb_lossless(
            chained.annexb_bytes,
            recording.clip_path,
            codec=chained.codec,
            fps=self.fps,
        )
        summary = ClipProvenanceSummary(
            clip_path=recording.clip_path,
            source_event_ids=frozenset(recording.source_event_ids),
            remux_mode=remux_mode,
            gop_count=chained.gop_count,
            gop_merkle_root=chained.gop_merkle_root,
            sei_chain_head=chained.sei_chain_head,
            epoch_ids=chained.epoch_ids,
        )
        with self._lock:
            self._provenance_by_clip[recording.clip_path] = summary
            if len(self._provenance_by_clip) > 256:
                oldest_key = next(iter(self._provenance_by_clip))
                self._provenance_by_clip.pop(oldest_key, None)

        if self._provenance_callback is not None:
            try:
                self._provenance_callback(summary)
            except Exception:
                logger.exception(
                    "Provenance callback failed for camera %s", self.camera_id
                )

    def _write_clip(self, clip_path: str, encoded_frames: list[bytes]) -> None:
        """Write compressed frames to MP4, then make it browser-compatible."""
        if not encoded_frames:
            raise ValueError("Cannot write a clip without frames")

        # 1. Try high-performance direct ffmpeg pipe encoding (atomic temp file)
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is not None:
            proc: subprocess.Popen[bytes] | None = None
            tmp_clip = Path(f"{clip_path}.{uuid.uuid4().hex}.tmp.mp4")
            try:
                proc = subprocess.Popen(
                    [
                        ffmpeg,
                        "-nostdin",
                        "-y",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "-framerate",
                        str(self.fps),
                        "-i",
                        "pipe:0",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "ultrafast",
                        "-crf",
                        "28",
                        "-pix_fmt",
                        "yuv420p",
                        "-movflags",
                        "+faststart",
                        "-an",
                        str(tmp_clip),
                    ],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                assert proc.stdin is not None
                for encoded in encoded_frames:
                    proc.stdin.write(encoded)
                proc.stdin.close()
                ret = proc.wait(timeout=30)
                if (
                    ret == 0
                    and tmp_clip.is_file()
                    and tmp_clip.stat().st_size > 0
                ):
                    _fsync_chmod_replace(tmp_clip, Path(clip_path), mode=0o440)
                    logger.info(
                        "Clip saved via ffmpeg pipe: %s (%d KB, %d frames)",
                        clip_path,
                        Path(clip_path).stat().st_size // 1024,
                        len(encoded_frames),
                    )
                    return
            except Exception as e:
                logger.warning(
                    "Direct ffmpeg pipe write failed (%s); trying fallback writer", e
                )
            finally:
                if proc is not None:
                    try:
                        if proc.stdin and not proc.stdin.closed:
                            proc.stdin.close()
                    except Exception:
                        pass
                    if proc.poll() is None:
                        proc.kill()
                        try:
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                tmp_clip.unlink(missing_ok=True)

        # 2. Fallback to OpenCV VideoWriter (never write raw JPEG bytes into a .mp4 path)
        first = cv2.imdecode(
            np.frombuffer(encoded_frames[0], dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        if first is None:
            raise ValueError("Could not decode the first buffered frame")
        height, width = first.shape[:2]
        raw_path = Path(f"{clip_path}.{uuid.uuid4().hex}.raw.mp4")
        writer = None
        for fourcc_code in ("mp4v", "avc1", "MJPG", "XVID"):
            try:
                w = cv2.VideoWriter(
                    str(raw_path),
                    cv2.VideoWriter_fourcc(*fourcc_code),
                    self.fps,
                    (width, height),
                )
                if w.isOpened():
                    writer = w
                    break
            except Exception:
                continue

        if writer is None or not writer.isOpened():
            raw_path.unlink(missing_ok=True)
            raise RuntimeError("Could not initialize OpenCV VideoWriter for clip recording")

        try:
            try:
                for encoded in encoded_frames:
                    frame = cv2.imdecode(
                        np.frombuffer(encoded, dtype=np.uint8),
                        cv2.IMREAD_COLOR,
                    )
                    if frame is None:
                        continue
                    if frame.shape[1] != width or frame.shape[0] != height:
                        frame = cv2.resize(
                            frame, (width, height), interpolation=cv2.INTER_AREA
                        )
                    writer.write(frame)
            finally:
                writer.release()
            self._transcode_to_h264(str(raw_path), clip_path)
        finally:
            raw_path.unlink(missing_ok=True)

        output = Path(clip_path)
        if not output.is_file() or output.stat().st_size == 0:
            raise RuntimeError("Clip writer did not produce a valid output file")
        logger.info(
            "Clip saved: %s (%d KB, %d frames)",
            clip_path,
            output.stat().st_size // 1024,
            len(encoded_frames),
        )

    @staticmethod
    def _transcode_to_h264(src: str, dst: str) -> None:
        """Re-encode a clip atomically using a low-memory ffmpeg process when available."""
        source = Path(src)
        destination = Path(dst)
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg is None:
            logger.info("ffmpeg is unavailable; retaining the MP4V clip")
            if source.is_file():
                _fsync_chmod_replace(source, destination, mode=0o440)
            return
        tmp_dst = Path(f"{dst}.{uuid.uuid4().hex}.tmp.mp4")
        try:
            subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-y",
                    "-i",
                    src,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "28",
                    "-movflags",
                    "+faststart",
                    "-an",
                    str(tmp_dst),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60,
                check=True,
            )
            _fsync_chmod_replace(tmp_dst, destination, mode=0o440)
            source.unlink(missing_ok=True)
        except (
            subprocess.CalledProcessError,
            FileNotFoundError,
            subprocess.TimeoutExpired,
        ) as exc:
            logger.warning("H.264 transcode unavailable (%s); retaining MP4V clip", exc)
            if source.is_file():
                _fsync_chmod_replace(source, destination, mode=0o440)
        finally:
            tmp_dst.unlink(missing_ok=True)

    def shutdown(self, wait: bool = True) -> None:
        """Flush all active and queued clips and close the writer pool."""
        to_flush: list[_ActiveRecording] = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            if self._active is not None:
                to_flush.append(self._active)
                self._active = None
            if self._concurrent_active:
                to_flush.extend(self._concurrent_active)
                self._concurrent_active = []
        for rec in to_flush:
            self._submit_recording(rec)
        if wait:
            self._idle_event.wait(timeout=60.0)
        self._executor.shutdown(wait=wait, cancel_futures=not wait)
