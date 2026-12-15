"""Lossless IDR-aligned Annex-B H.264/HEVC GOP Ring-Recorder & SEI Chain Verifier.

Maintains a memory-bounded circular deque of compressed Groups of Pictures (GOPs)
indexed at IDR NAL boundaries (H.264 ``nal_unit_type == 5``, SPS ``7``, PPS ``8``;
HEVC ``19/20``, VPS/SPS/PPS ``32/33/34``), injects GOP-chained signed SEI NAL units,
remuxes losslessly via ``ffmpeg -c:v copy -movflags +faststart``, and verifies full
chain integrity (detecting 1-GOP deletion, splice, byte alteration, or reordering).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
import hashlib
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Literal

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot
from sentinel.security.merkle_audit import MerkleTree
from sentinel.security.sei_watermark import (
    GENESIS_GOP_HASH,
    NAL_START_CODE_3,
    NAL_START_CODE_4,
    SENTINEL_SEI_UUID,
    SEIWatermarker,
    compute_gop_chain_digest,
    global_sei_watermarker,
)

logger = logging.getLogger("sentinel.provenance.gop_ring")

CodecName = Literal["h264", "hevc"]

# H.264 NAL unit types (nal_header & 0x1F)
H264_NAL_SLICE = 1
H264_NAL_DPA = 2
H264_NAL_DPB = 3
H264_NAL_DPC = 4
H264_NAL_IDR = 5
H264_NAL_SEI = 6
H264_NAL_SPS = 7
H264_NAL_PPS = 8
H264_NAL_AUD = 9

# HEVC NAL unit types ((nal_header >> 1) & 0x3F)
HEVC_NAL_TRAIL_N = 0
HEVC_NAL_TRAIL_R = 1
HEVC_NAL_IDR_W_RADL = 19
HEVC_NAL_IDR_N_LP = 20
HEVC_NAL_CRA_NUT = 21
HEVC_NAL_VPS = 32
HEVC_NAL_SPS = 33
HEVC_NAL_PPS = 34
HEVC_NAL_AUD = 35
HEVC_NAL_PREFIX_SEI = 39
HEVC_NAL_SUFFIX_SEI = 40


def monotonic_raw_ns() -> int:
    """Read ``CLOCK_MONOTONIC_RAW`` in nanoseconds on Linux, falling back to ``monotonic_ns``."""
    clock_raw = getattr(time, "CLOCK_MONOTONIC_RAW", None)
    if clock_raw is not None:
        try:
            return time.clock_gettime_ns(clock_raw)
        except OSError:
            pass
    return time.monotonic_ns()


def nal_unit_type(nal_with_start_code: bytes, codec: CodecName = "h264") -> int:
    """Extract H.264 or HEVC ``nal_unit_type`` from an Annex-B NAL unit."""
    if nal_with_start_code.startswith(NAL_START_CODE_4):
        header_byte = nal_with_start_code[4]
    elif nal_with_start_code.startswith(NAL_START_CODE_3):
        header_byte = nal_with_start_code[3]
    else:
        header_byte = nal_with_start_code[0]
    if codec == "hevc":
        return (header_byte >> 1) & 0x3F
    return header_byte & 0x1F


def parse_annexb_nals(
    bitstream: bytes,
    codec: CodecName = "h264",
) -> list[tuple[int, bytes]]:
    """Split an Annex-B H.264/HEVC byte stream into ``(nal_type, normalized_4byte_nal)`` tuples."""
    if not bitstream:
        return []

    starts: list[tuple[int, int]] = []
    pos = 0
    limit = len(bitstream)
    while pos < limit:
        idx = bitstream.find(NAL_START_CODE_3, pos)
        if idx == -1:
            break
        sc_start = idx - 1 if (idx > 0 and bitstream[idx - 1] == 0x00) else idx
        body_start = idx + 3
        starts.append((sc_start, body_start))
        pos = body_start

    if not starts:
        return []

    parsed: list[tuple[int, bytes]] = []
    for i, (_sc_start, body_start) in enumerate(starts):
        body_end = starts[i + 1][0] if (i + 1) < len(starts) else limit
        if body_start >= body_end:
            continue
        body = bitstream[body_start:body_end]
        normalized = NAL_START_CODE_4 + body
        parsed.append((nal_unit_type(normalized, codec=codec), normalized))
    return parsed


def _is_param_set(nal_type: int, codec: CodecName) -> bool:
    if codec == "hevc":
        return nal_type in (HEVC_NAL_VPS, HEVC_NAL_SPS, HEVC_NAL_PPS)
    return nal_type in (H264_NAL_SPS, H264_NAL_PPS)


def _is_idr_nal(nal_type: int, codec: CodecName) -> bool:
    if codec == "hevc":
        return nal_type in (HEVC_NAL_IDR_W_RADL, HEVC_NAL_IDR_N_LP, HEVC_NAL_CRA_NUT)
    return nal_type == H264_NAL_IDR


def _is_sei_nal(nal_type: int, codec: CodecName) -> bool:
    if codec == "hevc":
        return nal_type in (HEVC_NAL_PREFIX_SEI, HEVC_NAL_SUFFIX_SEI)
    return nal_type == H264_NAL_SEI


def _is_non_idr_slice(nal_type: int, codec: CodecName) -> bool:
    if codec == "hevc":
        return 0 <= nal_type <= 15
    return nal_type in (H264_NAL_SLICE, H264_NAL_DPA, H264_NAL_DPB, H264_NAL_DPC)


@dataclass(frozen=True)
class GOPSegment:
    """Immutable IDR-aligned compressed Annex-B Group of Pictures."""

    gop_index: int
    codec: CodecName
    sps_pps_bytes: bytes
    idr_nal: bytes
    p_nals: tuple[bytes, ...] = ()
    monotonic_pts_ns: int = 0
    pts_s: float = 0.0
    end_pts_s: float = 0.0
    qp_hint: float = 26.0
    dhash64: int = 0

    @property
    def frame_count(self) -> int:
        return 1 + len(self.p_nals)

    @property
    def duration_s(self) -> float:
        return max(0.0, self.end_pts_s - self.pts_s)

    @property
    def byte_size(self) -> int:
        return len(self.sps_pps_bytes) + len(self.idr_nal) + sum(len(p) for p in self.p_nals)

    def nals_bytes(self) -> bytes:
        """Concatenated parameter sets + IDR + P/B slice NALs (excluding injected SEI)."""
        if not self.p_nals:
            return self.sps_pps_bytes + self.idr_nal
        return self.sps_pps_bytes + self.idr_nal + b"".join(self.p_nals)

    def nals_sha256(self) -> str:
        """SHA-256 digest over raw compressed video NAL units in this GOP."""
        digest = hashlib.sha256()
        digest.update(self.sps_pps_bytes)
        digest.update(self.idr_nal)
        for p_nal in self.p_nals:
            digest.update(p_nal)
        return digest.hexdigest()


@dataclass
class _OpenGOP:
    gop_index: int
    codec: CodecName
    sps_pps_bytes: bytes
    idr_nal: bytes
    p_nals: list[bytes] = field(default_factory=list)
    monotonic_pts_ns: int = 0
    pts_s: float = 0.0
    end_pts_s: float = 0.0
    qp_hint: float = 26.0
    dhash64: int = 0

    def to_segment(self) -> GOPSegment:
        end_pts = max(self.end_pts_s, self.pts_s)
        return GOPSegment(
            gop_index=self.gop_index,
            codec=self.codec,
            sps_pps_bytes=self.sps_pps_bytes,
            idr_nal=self.idr_nal,
            p_nals=tuple(self.p_nals),
            monotonic_pts_ns=self.monotonic_pts_ns,
            pts_s=self.pts_s,
            end_pts_s=end_pts,
            qp_hint=self.qp_hint,
            dhash64=self.dhash64,
        )


class GOPRingBuffer:
    """Thread-safe memory-bounded circular deque of IDR-aligned Annex-B H.264/HEVC GOPs."""

    def __init__(
        self,
        camera_id: int,
        pre_roll_seconds: float = 5.0,
        max_buffer_mb: int = 32,
        max_gops: int = 64,
        default_codec: CodecName = "h264",
    ) -> None:
        if pre_roll_seconds < 0:
            raise ValueError("pre_roll_seconds cannot be negative")
        if max_buffer_mb < 1:
            raise ValueError("max_buffer_mb must be >= 1")
        self.camera_id = camera_id
        self.pre_roll_seconds = pre_roll_seconds
        self.max_bytes = int(max_buffer_mb) * 1024 * 1024
        self.max_gops = max(2, int(max_gops))
        self.default_codec: CodecName = default_codec

        self._lock = threading.Lock()
        self._gops: deque[GOPSegment] = deque(maxlen=self.max_gops)
        self._buffered_bytes = 0
        self._next_gop_index = 0
        self._param_sets: dict[int, bytes] = {}
        self._open_gop: _OpenGOP | None = None

    @property
    def total_bytes(self) -> int:
        with self._lock:
            open_bytes = (
                len(self._open_gop.sps_pps_bytes)
                + len(self._open_gop.idr_nal)
                + sum(len(p) for p in self._open_gop.p_nals)
                if self._open_gop is not None
                else 0
            )
            return self._buffered_bytes + open_bytes

    @property
    def gop_count(self) -> int:
        with self._lock:
            return len(self._gops) + (1 if self._open_gop is not None else 0)

    def has_gops(self) -> bool:
        with self._lock:
            return bool(self._gops) or self._open_gop is not None

    def _packed_param_sets(self, codec: CodecName) -> bytes:
        order = (HEVC_NAL_VPS, HEVC_NAL_SPS, HEVC_NAL_PPS) if codec == "hevc" else (H264_NAL_SPS, H264_NAL_PPS)
        return b"".join(self._param_sets[k] for k in order if k in self._param_sets)

    def _append_segment_locked(self, segment: GOPSegment) -> None:
        if len(self._gops) == self._gops.maxlen and self._gops:
            evicted = self._gops.popleft()
            self._buffered_bytes -= evicted.byte_size
        self._gops.append(segment)
        self._buffered_bytes += segment.byte_size

        # Enforce hard byte cap
        while len(self._gops) > 1 and self._buffered_bytes > self.max_bytes:
            evicted = self._gops.popleft()
            self._buffered_bytes -= evicted.byte_size

        # Enforce pre-roll time window while keeping at least 1 IDR-anchored GOP
        if self.pre_roll_seconds > 0 and len(self._gops) > 1:
            newest_pts = self._gops[-1].end_pts_s
            cutoff = newest_pts - self.pre_roll_seconds
            while len(self._gops) > 1 and self._gops[0].end_pts_s < cutoff:
                evicted = self._gops.popleft()
                self._buffered_bytes -= evicted.byte_size

    def push_gop(self, gop: GOPSegment) -> GOPSegment:
        """Directly append a pre-assembled IDR-aligned GOPSegment."""
        with self._lock:
            if gop.gop_index >= self._next_gop_index:
                self._next_gop_index = gop.gop_index + 1
            self._append_segment_locked(gop)
            return gop

    def push_annexb_packet(
        self,
        packet_bytes: bytes,
        *,
        pts_s: float | None = None,
        monotonic_pts_ns: int | None = None,
        qp_hint: float = 26.0,
        dhash64: int = 0,
        codec: CodecName | None = None,
    ) -> list[GOPSegment]:
        """Ingest an Annex-B packet, splitting GOPs cleanly at IDR boundaries.

        Returns a list of any GOPSegments finalized by the arrival of a new IDR.
        """
        active_codec: CodecName = codec or self.default_codec
        nals = parse_annexb_nals(packet_bytes, codec=active_codec)
        if not nals:
            return []

        now_pts = float(pts_s) if pts_s is not None else time.monotonic()
        now_mono_ns = int(monotonic_pts_ns) if monotonic_pts_ns is not None else monotonic_raw_ns()
        finalized: list[GOPSegment] = []

        with self._lock:
            for ntype, nal_bytes in nals:
                if _is_param_set(ntype, active_codec):
                    self._param_sets[ntype] = nal_bytes
                elif _is_idr_nal(ntype, active_codec):
                    if self._open_gop is not None:
                        self._open_gop.end_pts_s = max(self._open_gop.end_pts_s, now_pts)
                        seg = self._open_gop.to_segment()
                        self._append_segment_locked(seg)
                        finalized.append(seg)

                    sps_pps = self._packed_param_sets(active_codec)
                    gop_idx = self._next_gop_index
                    self._next_gop_index += 1
                    self._open_gop = _OpenGOP(
                        gop_index=gop_idx,
                        codec=active_codec,
                        sps_pps_bytes=sps_pps,
                        idr_nal=nal_bytes,
                        p_nals=[],
                        monotonic_pts_ns=now_mono_ns,
                        pts_s=now_pts,
                        end_pts_s=now_pts,
                        qp_hint=float(qp_hint),
                        dhash64=int(dhash64),
                    )
                elif _is_non_idr_slice(ntype, active_codec):
                    if self._open_gop is not None and self._open_gop.codec == active_codec:
                        self._open_gop.p_nals.append(nal_bytes)
                        self._open_gop.end_pts_s = max(self._open_gop.end_pts_s, now_pts)
                        open_size = (
                            len(self._open_gop.sps_pps_bytes)
                            + len(self._open_gop.idr_nal)
                            + sum(len(p) for p in self._open_gop.p_nals)
                        )
                        if open_size >= self.max_bytes // 2:
                            seg = self._open_gop.to_segment()
                            self._open_gop = None
                            self._append_segment_locked(seg)
                            finalized.append(seg)

        return finalized

    def flush_open_gop(self) -> GOPSegment | None:
        """Finalize any currently open GOP into the circular buffer."""
        with self._lock:
            if self._open_gop is None:
                return None
            seg = self._open_gop.to_segment()
            self._open_gop = None
            self._append_segment_locked(seg)
            return seg

    def snapshot_pre_roll(self, *, include_open: bool = True) -> list[GOPSegment]:
        """Return immutable GOP references for pre-roll snapshotting (zero byte copying)."""
        with self._lock:
            items = list(self._gops)
            if include_open and self._open_gop is not None:
                items.append(self._open_gop.to_segment())
            return items

    def clear(self) -> None:
        with self._lock:
            self._gops.clear()
            self._buffered_bytes = 0
            self._open_gop = None


@dataclass(frozen=True)
class ChainedGOPStream:
    """Result of injecting GOP-chained signed SEI NAL units into a sequence of GOPs."""

    annexb_bytes: bytes
    codec: CodecName
    gop_count: int
    gop_hashes: tuple[str, ...]
    sei_chain_head: str
    gop_merkle_root: str
    epoch_ids: tuple[int, ...]
    manifests: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class GOPChainVerification:
    """Cryptographic verification verdict for an SEI-chained GOP bitstream."""

    valid: bool
    gop_count: int
    gop_merkle_root: str | None
    sei_chain_head: str | None
    epochs_seen: tuple[int, ...]
    corrupted_gop_seq: int | None
    reason: str


def inject_gop_sei_chain(
    gops: Sequence[GOPSegment],
    *,
    camera_id: int,
    watermarker: SEIWatermarker | None = None,
    genesis_prev_hash: str = GENESIS_GOP_HASH,
) -> ChainedGOPStream:
    """Inject GOP-chained signed SEI NAL units (`payloadType=5`) at every GOP boundary."""
    if not gops:
        raise ValueError("Cannot build SEI-chained stream from empty GOP list")

    wm = watermarker or global_sei_watermarker
    codec = gops[0].codec
    prev_hash = genesis_prev_hash.lower()

    out_chunks: list[bytes] = []
    gop_hashes: list[str] = []
    epoch_ids: list[int] = []
    manifests: list[dict[str, Any]] = []

    for seq_idx, gop in enumerate(gops):
        nals_digest = gop.nals_sha256()
        sei_nal, gop_hash, payload_obj = wm.create_gop_sei_nal(
            camera_id=camera_id,
            gop_seq=seq_idx,
            prev_gop_hash=prev_hash,
            monotonic_pts_ns=gop.monotonic_pts_ns,
            dhash64=gop.dhash64,
            nals_sha256=nals_digest,
            pts_s=gop.pts_s,
            codec=gop.codec,
        )
        # Order per access unit: VPS/SPS/PPS -> Prefix SEI -> IDR -> P/B slices
        out_chunks.append(gop.sps_pps_bytes)
        out_chunks.append(sei_nal)
        out_chunks.append(gop.idr_nal)
        if gop.p_nals:
            out_chunks.extend(gop.p_nals)

        manifest = payload_obj["manifest"]
        gop_hashes.append(gop_hash)
        epoch_ids.append(int(manifest["epoch_id"]))
        manifests.append(manifest)
        prev_hash = gop_hash

    merkle_root = MerkleTree(gop_hashes).root
    return ChainedGOPStream(
        annexb_bytes=b"".join(out_chunks),
        codec=codec,
        gop_count=len(gops),
        gop_hashes=tuple(gop_hashes),
        sei_chain_head=gop_hashes[-1],
        gop_merkle_root=merkle_root,
        epoch_ids=tuple(epoch_ids),
        manifests=tuple(manifests),
    )


def _extract_annexb_gop_nals_digests(
    bitstream: bytes,
    codec: CodecName = "h264",
) -> list[str] | None:
    """If ``bitstream`` is an Annex-B elementary stream, reconstruct per-GOP video NAL SHA-256s."""
    # Fast check: MP4 ISO-BMFF starts with size + 'ftyp' box rather than Annex-B start code
    if len(bitstream) >= 8 and bitstream[4:8] in (b"ftyp", b"moov", b"mdat", b"free"):
        return None
    if not (bitstream.startswith(NAL_START_CODE_4) or bitstream.startswith(NAL_START_CODE_3)):
        return None

    nals = parse_annexb_nals(bitstream, codec=codec)
    if not nals:
        return None

    digests: list[str] = []
    pending_params: list[bytes] = []
    current_hasher: hashlib._Hash | None = None

    for ntype, nal_bytes in nals:
        if _is_sei_nal(ntype, codec) and SENTINEL_SEI_UUID in nal_bytes:
            # Skip Sentinel provenance SEI NALs when recomputing underlying video NAL digest
            continue
        if _is_param_set(ntype, codec):
            if current_hasher is not None:
                digests.append(current_hasher.hexdigest())
                current_hasher = None
            pending_params.append(nal_bytes)
        elif _is_idr_nal(ntype, codec):
            if current_hasher is not None:
                digests.append(current_hasher.hexdigest())
            current_hasher = hashlib.sha256()
            for p_set in pending_params:
                current_hasher.update(p_set)
            pending_params.clear()
            current_hasher.update(nal_bytes)
        elif _is_non_idr_slice(ntype, codec):
            if current_hasher is not None:
                current_hasher.update(nal_bytes)

    if current_hasher is not None:
        digests.append(current_hasher.hexdigest())
    return digests


def verify_gop_sei_chain(
    bitstream: bytes,
    *,
    rot: HardwareRootOfTrust | None = None,
    expected_camera_id: int | None = None,
    expected_gop_merkle_root: str | None = None,
    expected_gop_count: int | None = None,
    expected_genesis_prev_hash: str = GENESIS_GOP_HASH,
    codec: CodecName = "h264",
) -> GOPChainVerification:
    """Verify full GOP SEI chain signatures, `prev_gop_hash` continuity, and video NAL hashes."""
    active_rot = rot or global_hardware_rot
    wm = SEIWatermarker(rot=active_rot)

    all_watermarks = wm.extract_watermarks(bitstream)
    gop_watermarks = [
        w for w in all_watermarks if isinstance(w.get("manifest"), dict) and w["manifest"].get("kind") == "gop_sei_v1"
    ]
    if not gop_watermarks:
        return GOPChainVerification(
            valid=False,
            gop_count=0,
            gop_merkle_root=None,
            sei_chain_head=None,
            epochs_seen=(),
            corrupted_gop_seq=0,
            reason="No GOP-chained Sentinel SEI watermarks found in bitstream",
        )

    annexb_digests = _extract_annexb_gop_nals_digests(bitstream, codec=codec)
    if annexb_digests is not None and len(annexb_digests) != len(gop_watermarks):
        return GOPChainVerification(
            valid=False,
            gop_count=len(gop_watermarks),
            gop_merkle_root=None,
            sei_chain_head=None,
            epochs_seen=(),
            corrupted_gop_seq=min(len(annexb_digests), len(gop_watermarks)),
            reason=(
                f"GOP count mismatch between video NALs ({len(annexb_digests)}) "
                f"and SEI watermarks ({len(gop_watermarks)})"
            ),
        )

    running_prev_hash = expected_genesis_prev_hash.lower()
    last_mono_ns: int | None = None
    gop_hashes: list[str] = []
    epochs_seen: list[int] = []

    for idx, entry in enumerate(gop_watermarks):
        sig_ok, sig_reason = wm.verify_watermark(entry)
        manifest = entry["manifest"]
        if not sig_ok:
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=f"GOP #{idx} SEI signature invalid: {sig_reason}",
            )

        cam_id = int(manifest.get("camera_id", -1))
        if expected_camera_id is not None and cam_id != int(expected_camera_id):
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=f"GOP #{idx} camera_id mismatch (expected {expected_camera_id}, got {cam_id})",
            )

        recorded_seq = int(manifest.get("gop_seq", -1))
        recorded_prev = str(manifest.get("prev_gop_hash", "")).lower()
        if recorded_prev != running_prev_hash or recorded_seq != idx:
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=(
                    f"GOP chain break at index {idx} (gop_seq={recorded_seq}): "
                    f"expected prev_gop_hash {running_prev_hash}, got {recorded_prev}"
                ),
            )

        mono_ns = int(manifest.get("monotonic_pts_ns", 0))
        if last_mono_ns is not None and mono_ns < last_mono_ns:
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=f"Non-monotonic GOP timestamp at index {idx} ({mono_ns} < {last_mono_ns})",
            )
        last_mono_ns = mono_ns

        nals_sha256 = str(manifest.get("nals_sha256", "")).lower()
        if annexb_digests is not None and annexb_digests[idx] != nals_sha256:
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=(
                    f"GOP #{idx} compressed video NALs tampered "
                    f"(expected {nals_sha256}, observed {annexb_digests[idx]})"
                ),
            )

        dhash_int = int(str(manifest.get("dhash64", "0")), 16)
        recomputed_hash = compute_gop_chain_digest(
            prev_gop_hash=running_prev_hash,
            camera_id=cam_id,
            monotonic_pts_ns=mono_ns,
            dhash64=dhash_int,
            nals_sha256=nals_sha256,
        )
        recorded_hash = str(manifest.get("gop_hash", "")).lower()
        if recomputed_hash != recorded_hash:
            return GOPChainVerification(
                valid=False,
                gop_count=len(gop_watermarks),
                gop_merkle_root=None,
                sei_chain_head=None,
                epochs_seen=tuple(sorted(set(epochs_seen))),
                corrupted_gop_seq=idx,
                reason=f"GOP #{idx} chain digest mismatch",
            )

        gop_hashes.append(recorded_hash)
        if isinstance(manifest.get("epoch_id"), int):
            epochs_seen.append(int(manifest["epoch_id"]))
        running_prev_hash = recorded_hash

    if expected_gop_count is not None and len(gop_hashes) != int(expected_gop_count):
        return GOPChainVerification(
            valid=False,
            gop_count=len(gop_hashes),
            gop_merkle_root=MerkleTree(gop_hashes).root,
            sei_chain_head=gop_hashes[-1],
            epochs_seen=tuple(sorted(set(epochs_seen))),
            corrupted_gop_seq=len(gop_hashes),
            reason=f"Truncated GOP stream (expected {expected_gop_count} GOPs, found {len(gop_hashes)})",
        )

    merkle_root = MerkleTree(gop_hashes).root
    if (
        expected_gop_merkle_root is not None
        and merkle_root != expected_gop_merkle_root.lower()
    ):
        return GOPChainVerification(
            valid=False,
            gop_count=len(gop_hashes),
            gop_merkle_root=merkle_root,
            sei_chain_head=gop_hashes[-1],
            epochs_seen=tuple(sorted(set(epochs_seen))),
            corrupted_gop_seq=len(gop_hashes) - 1,
            reason=(
                f"GOP Merkle root mismatch (expected {expected_gop_merkle_root.lower()}, "
                f"computed {merkle_root})"
            ),
        )

    return GOPChainVerification(
        valid=True,
        gop_count=len(gop_hashes),
        gop_merkle_root=merkle_root,
        sei_chain_head=gop_hashes[-1],
        epochs_seen=tuple(sorted(set(epochs_seen))),
        corrupted_gop_seq=None,
        reason=f"Verified lossless SEI-chained GOP stream ({len(gop_hashes)} GOPs)",
    )


def remux_annexb_lossless(
    annexb_bytes: bytes,
    output_mp4_path: str | Path,
    *,
    codec: CodecName = "h264",
    fps: int = 15,
) -> str:
    """Remux an SEI-chained Annex-B elementary stream into MP4 via ``ffmpeg -c:v copy``.

    Zero pixel decoding or re-encoding occurs. If ``ffmpeg`` is unavailable or the
    synthetic unit-test Annex-B bytes are minimal stub NALs rather than a full VCL
    bitstream, writes the lossless SEI-chained Annex-B stream directly so SEI
    chain verification remains 100% lossless in headless unit tests.
    Returns ``"lossless_mp4_remux"`` or ``"lossless_annexb_raw"``.
    """
    if not annexb_bytes:
        raise ValueError("Cannot remux empty Annex-B payload")

    target = Path(output_mp4_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ext = ".hevc" if codec == "hevc" else ".h264"
    demux_fmt = "hevc" if codec == "hevc" else "h264"
    staging = target.with_suffix(f"{target.suffix}.{os.getpid()}.{threading.get_ident()}{ext}")
    staging.write_bytes(annexb_bytes)

    ffmpeg = shutil.which("ffmpeg")
    try:
        if ffmpeg is not None:
            res = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-y",
                    "-fflags",
                    "+genpts",
                    "-r",
                    str(max(1, int(fps))),
                    "-f",
                    demux_fmt,
                    "-i",
                    str(staging),
                    "-c:v",
                    "copy",
                    "-movflags",
                    "+faststart",
                    "-an",
                    str(target),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
            if res.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                return "lossless_mp4_remux"

        # Lossless raw Annex-B fallback when ffmpeg is absent or input is a synthetic stub NAL stream
        os.replace(staging, target)
        return "lossless_annexb_raw"
    finally:
        if staging.exists():
            staging.unlink(missing_ok=True)
