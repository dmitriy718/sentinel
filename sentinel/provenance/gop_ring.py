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
import struct
import subprocess
import threading
import time
from typing import Any, Literal
import uuid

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


def _mp4_extract_annexb_video(
    bitstream: bytes,
    codec: CodecName = "h264",
) -> bytes | None:
    """Extract an Annex-B elementary bitstream from an ISO-BMFF MP4 container.

    Uses pure-Python ISO-BMFF ``moov``/``stbl`` + ``mdat`` parsing first (handling
    standard ``avc1``/``avc3``/``hvc1``/``hev1`` tracks cleanly with zero external binary
    dependencies), falling back to ``ffmpeg -c:v copy -bsf:v *_mp4toannexb`` when needed.
    """
    try:
        annexb = _mp4_boxes_to_annexb(bitstream, codec=codec)
        if annexb:
            return annexb
    except Exception:
        pass

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        return None
    bsf = "hevc_mp4toannexb" if codec == "hevc" else "h264_mp4toannexb"
    out_fmt = "hevc" if codec == "hevc" else "h264"
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-f",
                "mp4",
                "-i",
                "pipe:0",
                "-c:v",
                "copy",
                "-bsf:v",
                bsf,
                "-f",
                out_fmt,
                "pipe:1",
            ],
            input=bitstream,
            capture_output=True,
            timeout=15,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
    except Exception:
        pass
    return None


def _iter_iso_boxes(data: bytes, start: int = 0, end: int | None = None):
    limit = len(data) if end is None else min(len(data), end)
    pos = start
    while pos + 8 <= limit:
        size = struct.unpack(">I", data[pos : pos + 4])[0]
        box_type = data[pos + 4 : pos + 8]
        header_len = 8
        if size == 1:
            if pos + 16 > limit:
                break
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            header_len = 16
        elif size == 0:
            size = limit - pos
        if size < header_len or pos + size > limit:
            break
        yield box_type, pos + header_len, pos + size
        pos += size


def _find_iso_box(data: bytes, target: bytes, start: int = 0, end: int | None = None):
    for btype, cstart, cend in _iter_iso_boxes(data, start, end):
        if btype == target:
            return cstart, cend
    return None


def _parse_avcc_param_sets(avcc: bytes) -> tuple[int, list[bytes]]:
    if len(avcc) < 7:
        return 4, []
    nal_len_size = (avcc[4] & 0x03) + 1
    params: list[bytes] = []
    idx = 6
    num_sps = avcc[5] & 0x1F
    for _ in range(num_sps):
        if idx + 2 > len(avcc):
            return nal_len_size, params
        slen = struct.unpack(">H", avcc[idx : idx + 2])[0]
        idx += 2
        if idx + slen > len(avcc):
            return nal_len_size, params
        params.append(avcc[idx : idx + slen])
        idx += slen
    if idx >= len(avcc):
        return nal_len_size, params
    num_pps = avcc[idx]
    idx += 1
    for _ in range(num_pps):
        if idx + 2 > len(avcc):
            break
        plen = struct.unpack(">H", avcc[idx : idx + 2])[0]
        idx += 2
        if idx + plen > len(avcc):
            break
        params.append(avcc[idx : idx + plen])
        idx += plen
    return nal_len_size, params


def _parse_hvcc_param_sets(hvcc: bytes) -> tuple[int, list[bytes]]:
    if len(hvcc) < 23:
        return 4, []
    nal_len_size = (hvcc[21] & 0x03) + 1
    num_arrays = hvcc[22]
    idx = 23
    params: list[bytes] = []
    for _ in range(num_arrays):
        if idx + 3 > len(hvcc):
            break
        num_nals = struct.unpack(">H", hvcc[idx + 1 : idx + 3])[0]
        idx += 3
        for _ in range(num_nals):
            if idx + 2 > len(hvcc):
                break
            nlen = struct.unpack(">H", hvcc[idx : idx + 2])[0]
            idx += 2
            if idx + nlen > len(hvcc):
                break
            params.append(hvcc[idx : idx + nlen])
            idx += nlen
    return nal_len_size, params


def _mp4_boxes_to_annexb(bitstream: bytes, *, codec: CodecName = "h264") -> bytes | None:
    moov = _find_iso_box(bitstream, b"moov")
    if moov is None:
        return None
    for btype, tstart, tend in _iter_iso_boxes(bitstream, *moov):
        if btype != b"trak":
            continue
        mdia = _find_iso_box(bitstream, b"mdia", tstart, tend)
        if mdia is None:
            continue
        hdlr = _find_iso_box(bitstream, b"hdlr", *mdia)
        if hdlr is not None and (hdlr[1] - hdlr[0]) >= 12:
            if bitstream[hdlr[0] + 8 : hdlr[0] + 12] != b"vide":
                continue
        minf = _find_iso_box(bitstream, b"minf", *mdia)
        if minf is None:
            continue
        stbl = _find_iso_box(bitstream, b"stbl", *minf)
        if stbl is None:
            continue

        stsd = _find_iso_box(bitstream, b"stsd", *stbl)
        stsz = _find_iso_box(bitstream, b"stsz", *stbl)
        stsc = _find_iso_box(bitstream, b"stsc", *stbl)
        stco = _find_iso_box(bitstream, b"stco", *stbl)
        co64 = _find_iso_box(bitstream, b"co64", *stbl)
        if not (stsd and stsz and stsc and (stco or co64)):
            continue

        # Parse stsd first video sample entry -> avcC / hvcC
        nal_len_size = 4
        param_sets: list[bytes] = []
        sstart, send = stsd
        if sstart + 8 > send:
            continue
        for etype, estart, eend in _iter_iso_boxes(bitstream, sstart + 8, send):
            if etype in (b"avc1", b"avc3", b"hvc1", b"hev1") and estart + 78 <= eend:
                for ctype, cstart, cend in _iter_iso_boxes(bitstream, estart + 78, eend):
                    if ctype == b"avcC":
                        nal_len_size, param_sets = _parse_avcc_param_sets(bitstream[cstart:cend])
                        break
                    if ctype == b"hvcC":
                        nal_len_size, param_sets = _parse_hvcc_param_sets(bitstream[cstart:cend])
                        break
                break
        if nal_len_size not in (1, 2, 4):
            continue

        # Parse stsz sample sizes
        sz_s, sz_e = stsz
        if sz_s + 12 > sz_e:
            continue
        uniform_size, sample_count = struct.unpack(">II", bitstream[sz_s + 4 : sz_s + 12])
        if uniform_size != 0:
            sample_sizes = [uniform_size] * sample_count
        else:
            if sz_s + 12 + sample_count * 4 > sz_e:
                continue
            sample_sizes = list(
                struct.unpack(f">{sample_count}I", bitstream[sz_s + 12 : sz_s + 12 + sample_count * 4])
            )

        # Parse stco / co64 chunk offsets
        if stco is not None:
            co_s, co_e = stco
            cnt = struct.unpack(">I", bitstream[co_s + 4 : co_s + 8])[0]
            chunk_offsets = list(struct.unpack(f">{cnt}I", bitstream[co_s + 8 : co_s + 8 + cnt * 4]))
        else:
            co_s, co_e = co64  # type: ignore[misc]
            cnt = struct.unpack(">I", bitstream[co_s + 4 : co_s + 8])[0]
            chunk_offsets = list(struct.unpack(f">{cnt}Q", bitstream[co_s + 8 : co_s + 8 + cnt * 8]))

        # Parse stsc run table
        sc_s, sc_e = stsc
        sc_cnt = struct.unpack(">I", bitstream[sc_s + 4 : sc_s + 8])[0]
        runs: list[tuple[int, int]] = []
        for i in range(sc_cnt):
            first_c, spc, _ = struct.unpack(
                ">III", bitstream[sc_s + 8 + i * 12 : sc_s + 20 + i * 12]
            )
            runs.append((first_c, spc))

        out = bytearray()

        sample_idx = 0
        for c_idx_0, offset in enumerate(chunk_offsets):
            c_num = c_idx_0 + 1
            spc = 1
            for first_c, run_spc in runs:
                if first_c <= c_num:
                    spc = run_spc
                else:
                    break
            cursor = offset
            for _ in range(spc):
                if sample_idx >= len(sample_sizes):
                    break
                slen = sample_sizes[sample_idx]
                sample_idx += 1
                sample_end = cursor + slen
                if sample_end > len(bitstream):
                    return None
                sample_nals: list[bytes] = []
                n_pos = cursor
                has_param_in_sample = False
                has_idr_in_sample = False
                while n_pos + nal_len_size <= sample_end:
                    n_size = int.from_bytes(bitstream[n_pos : n_pos + nal_len_size], "big")
                    n_pos += nal_len_size
                    if n_size <= 0 or n_pos + n_size > sample_end:
                        return None
                    raw_nal = bitstream[n_pos : n_pos + n_size]
                    n_pos += n_size
                    norm_nal = NAL_START_CODE_4 + raw_nal
                    ntype = nal_unit_type(norm_nal, codec=codec)
                    if _is_param_set(ntype, codec):
                        has_param_in_sample = True
                    elif _is_idr_nal(ntype, codec):
                        has_idr_in_sample = True
                    sample_nals.append(norm_nal)
                if has_idr_in_sample and not has_param_in_sample:
                    for p_nal in param_sets:
                        out.extend(NAL_START_CODE_4)
                        out.extend(p_nal)
                for sn in sample_nals:
                    out.extend(sn)
                cursor = sample_end
        if sample_idx > 0 and out:
            return bytes(out)
    return None


def _find_start_code(bitstream: bytes, pos: int = 0) -> tuple[int, int] | None:
    """Locate the first Annex-B 3- or 4-byte start code from ``pos``."""
    idx = bitstream.find(NAL_START_CODE_3, pos)
    if idx == -1:
        return None
    sc_start = idx - 1 if (idx > pos and bitstream[idx - 1] == 0x00) else idx
    return sc_start, idx + 3


def _extract_annexb_gop_nals_digests(
    bitstream: bytes,
    codec: CodecName = "h264",
) -> list[str] | None:
    """Reconstruct per-GOP video NAL SHA-256s from Annex-B or ISO-BMFF MP4 streams."""
    if len(bitstream) >= 8 and bitstream[4:8] in (b"ftyp", b"moov", b"mdat", b"free"):
        annexb = _mp4_extract_annexb_video(bitstream, codec=codec)
        if not annexb:
            return None
        bitstream = annexb
    else:
        first_sc = _find_start_code(bitstream, 0)
        if first_sc is None:
            return None
        leading = bitstream[: first_sc[0]]
        if leading.strip(b"\x00"):
            return None
        if first_sc[0] > 0:
            bitstream = bitstream[first_sc[0] :]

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
    if annexb_digests is None:
        return GOPChainVerification(
            valid=False,
            gop_count=len(gop_watermarks),
            gop_merkle_root=None,
            sei_chain_head=None,
            epochs_seen=(),
            corrupted_gop_seq=0,
            reason="Unable to extract verifiable video GOP NAL digests from bitstream",
        )
    if len(annexb_digests) != len(gop_watermarks):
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
        if annexb_digests[idx] != nals_sha256:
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
    nonce = uuid.uuid4().hex
    staging = target.with_suffix(f"{target.suffix}.{os.getpid()}.{nonce}{ext}")
    tmp_mp4 = target.with_suffix(f"{target.suffix}.{os.getpid()}.{nonce}.tmp.mp4")
    fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(annexb_bytes)
        fh.flush()
        os.fsync(fh.fileno())

    def _fsync_chmod_replace(src: Path, dst: Path) -> None:
        with src.open("rb+") as fh:
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(src, 0o440)
        os.replace(src, dst)
        try:
            dir_fd = os.open(str(dst.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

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
                    str(tmp_mp4),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
            if res.returncode == 0 and tmp_mp4.is_file() and tmp_mp4.stat().st_size > 0:
                _fsync_chmod_replace(tmp_mp4, target)
                return "lossless_mp4_remux"

        # Lossless raw Annex-B fallback when ffmpeg is absent or input is a synthetic stub NAL stream
        _fsync_chmod_replace(staging, target)
        return "lossless_annexb_raw"
    finally:
        if tmp_mp4.exists():
            tmp_mp4.unlink(missing_ok=True)
        if staging.exists():
            staging.unlink(missing_ok=True)
