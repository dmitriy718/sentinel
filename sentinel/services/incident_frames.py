"""Shared tenant-scoped retained keyframe extractor for incidents.

Used by post-incident Edge VLM triage (Rank 21) and GDPR/FOIA DisclosurePacks
(Rank 27) to load authorized retained snapshots and video keyframes strictly
within tenant storage boundaries without importing any biometric modules.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
import logging
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # sentinel-core (API/worker) container omits OpenCV
    cv2 = None  # type: ignore[assignment]
import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.provenance import resolve_tenant_clip_path
from sentinel.config import SentinelConfig, load_config
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.utils.tenant_scope import assert_tenant_match, tenant_select

logger = logging.getLogger("sentinel.services.incident_frames")

_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"})
_VIDEO_EXTENSIONS = frozenset({".mp4", ".mkv", ".avi", ".mov", ".webm", ".m4v", ".ts"})
_MAX_IMAGE_BYTES = 64 * 1024 * 1024
_MAX_ENCRYPTED_MEDIA_BYTES = 128 * 1024 * 1024
_MAX_SEQUENTIAL_VIDEO_SCAN = 300


@dataclass
class IncidentFrame:
    """Authorized, tenant-scoped retained keyframe extracted for an incident."""

    frame_bgr: np.ndarray
    alert_id: int
    source_path: str
    frame_index: int = 0
    face_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)


@dataclass
class RawEncodedFrame:
    """Fallback encoded image bytes when both OpenCV and ffmpeg are unavailable."""

    encoded_bytes: bytes
    mime_type: str
    alert_id: int
    source_path: str
    frame_index: int = 0
    face_boxes: list[tuple[int, int, int, int]] = field(default_factory=list)
    frame_bgr: np.ndarray | None = None


class IncidentFrameList(list[IncidentFrame | RawEncodedFrame]):
    """List of retained incident frames with optional ``unavailable_reason`` metadata."""

    def __init__(
        self,
        iterable: Sequence[IncidentFrame | RawEncodedFrame] = (),
        *,
        unavailable_reason: str | None = None,
    ) -> None:
        super().__init__(iterable)
        self.unavailable_reason: str | None = unavailable_reason


@dataclass(frozen=True)
class _AlertMediaSpec:
    alert_id: int
    candidate_paths: tuple[str, ...]
    face_boxes: tuple[tuple[int, int, int, int], ...]


def _parse_face_boxes(metadata: Any) -> tuple[tuple[int, int, int, int], ...]:
    if not isinstance(metadata, dict):
        return ()
    raw_boxes = (
        metadata.get("face_boxes")
        or metadata.get("redaction_boxes")
        or metadata.get("faces")
        or ()
    )
    if not isinstance(raw_boxes, (list, tuple)):
        return ()
    parsed: list[tuple[int, int, int, int]] = []
    for item in raw_boxes:
        if isinstance(item, (list, tuple)) and len(item) == 4:
            try:
                x1, y1, x2, y2 = (int(round(float(v))) for v in item)
            except (TypeError, ValueError):
                continue
            if x2 > x1 and y2 > y1:
                parsed.append((x1, y1, x2, y2))
        elif isinstance(item, dict):
            try:
                x1 = int(round(float(item["x1"])))
                y1 = int(round(float(item["y1"])))
                x2 = int(round(float(item["x2"])))
                y2 = int(round(float(item["y2"])))
            except (KeyError, TypeError, ValueError):
                continue
            if x2 > x1 and y2 > y1:
                parsed.append((x1, y1, x2, y2))
    return tuple(parsed)


def _collect_alert_media_candidates(alert: Alert, clips: Sequence[AlertClip]) -> tuple[str, ...]:
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(raw: Any) -> None:
        if isinstance(raw, str):
            cleaned = raw.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                candidates.append(cleaned)

    _add(getattr(alert, "snapshot_path", None))
    for clip in clips:
        _add(getattr(clip, "thumbnail_path", None))
    for clip in clips:
        _add(getattr(clip, "clip_path", None))
        _add(getattr(clip, "file_path", None))
    _add(getattr(alert, "clip_path", None))

    meta = getattr(alert, "metadata_", None)
    if isinstance(meta, dict):
        _add(meta.get("snapshot_path"))
        _add(meta.get("thumbnail_path"))
        _add(meta.get("clip_path"))

    return tuple(candidates)


def _has_symlink_inside_root(candidate: Path, clips_root: Path) -> bool:
    """Return True if ``candidate`` or any component below ``clips_root`` is a symlink."""
    try:
        if candidate.is_symlink():
            return True
        resolved_root = clips_root.resolve()
        cur = candidate
        while True:
            if cur.is_symlink():
                return True
            if cur == clips_root or cur.parent == cur:
                break
            try:
                if cur.resolve() == resolved_root:
                    break
            except OSError:
                return True
            cur = cur.parent
    except OSError:
        return True
    return False


def _resolve_authorized_media_path(
    raw_path: str,
    *,
    clips_dir: str,
    tenant_id: int,
    environment: str,
) -> Path | None:
    clips_root = Path(clips_dir)
    attempts = [Path(raw_path)]
    if not Path(raw_path).is_absolute():
        attempts.append(clips_root / raw_path)

    for candidate in attempts:
        if _has_symlink_inside_root(candidate, clips_root):
            continue
        resolved = resolve_tenant_clip_path(
            str(candidate),
            clips_dir=clips_dir,
            tenant_id=tenant_id,
            environment=environment,
        )
        if resolved is not None and resolved.is_file():
            return resolved
    return None


def _logical_suffix(path: Path) -> str:
    suffixes = [s.lower() for s in path.suffixes]
    if suffixes and suffixes[-1] == ".enc":
        return suffixes[-2] if len(suffixes) >= 2 else ""
    return suffixes[-1] if suffixes else ""


def _decrypt_media_bytes_if_needed(path: Path, raw_bytes: bytes) -> tuple[bytes, bool]:
    """Decrypt Fernet/media_crypto payloads transparently when encrypted."""
    is_enc_suffix = path.suffix.lower() == ".enc"
    looks_fernet = raw_bytes.startswith(b"gAAAAA")
    if not is_enc_suffix and not looks_fernet:
        return raw_bytes, False

    try:
        from sentinel.utils import media_crypto  # type: ignore[attr-defined]  # noqa: PLC0415

        decrypt_fn = getattr(media_crypto, "decrypt_media_bytes", None) or getattr(
            media_crypto, "decrypt_bytes", None
        )
        if callable(decrypt_fn):
            return bytes(decrypt_fn(raw_bytes)), True
    except ImportError:
        pass
    except Exception:
        logger.debug("media_crypto decryption failed for %s", path, exc_info=True)
        return b"", True

    try:
        from cryptography.fernet import Fernet  # noqa: PLC0415
        from sentinel.utils.security import get_device_keys  # noqa: PLC0415

        for key in get_device_keys():
            try:
                return Fernet(key).decrypt(raw_bytes), True
            except Exception:
                continue
    except Exception:
        logger.debug("Fernet media decryption failed for %s", path, exc_info=True)
    return b"", True


def _parse_ppm_to_bgr(ppm_bytes: bytes) -> np.ndarray | None:
    """Parse a binary P6 PPM payload into an HxWx3 uint8 BGR numpy array."""
    if not ppm_bytes or not ppm_bytes.startswith(b"P6"):
        return None
    n = len(ppm_bytes)
    pos = 0
    tokens: list[bytes] = []
    while len(tokens) < 4 and pos < n:
        ch = ppm_bytes[pos : pos + 1]
        if ch in b" \t\r\n":
            pos += 1
            continue
        if ch == b"#":
            nl = ppm_bytes.find(b"\n", pos)
            if nl == -1:
                return None
            pos = nl + 1
            continue
        start = pos
        while pos < n and ppm_bytes[pos : pos + 1] not in b" \t\r\n#":
            pos += 1
        tokens.append(ppm_bytes[start:pos])
    if len(tokens) != 4 or tokens[0] != b"P6":
        return None
    try:
        width = int(tokens[1])
        height = int(tokens[2])
        maxval = int(tokens[3])
    except ValueError:
        return None
    if width <= 0 or height <= 0 or maxval != 255:
        return None
    # PPM specification requires a single whitespace separator after maxval.
    if pos >= n or ppm_bytes[pos : pos + 1] not in b" \t\r\n":
        return None
    pos += 1
    expected = width * height * 3
    if n - pos < expected:
        return None
    rgb = np.frombuffer(ppm_bytes, dtype=np.uint8, count=expected, offset=pos).reshape(
        (height, width, 3)
    )
    return rgb[:, :, ::-1].copy()


def _decode_image_frame_ffmpeg(data: bytes) -> np.ndarray | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not data:
        return None
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-vcodec",
                "ppm",
                "pipe:1",
            ],
            input=data,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return _parse_ppm_to_bgr(proc.stdout)


def _sniff_image_mime(data: bytes) -> str | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def _load_raw_encoded_image(path: Path) -> tuple[bytes, str] | None:
    try:
        size = path.stat().st_size
        if size <= 0 or size > _MAX_IMAGE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    data, _ = _decrypt_media_bytes_if_needed(path, raw)
    if not data:
        return None
    mime = _sniff_image_mime(data)
    if mime is None:
        return None
    return data, mime


def _decode_image_frame(path: Path) -> np.ndarray | None:
    try:
        size = path.stat().st_size
        if size <= 0 or size > _MAX_IMAGE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None

    data, was_encrypted = _decrypt_media_bytes_if_needed(path, raw)
    if not data:
        return None

    if cv2 is None:
        return _decode_image_frame_ffmpeg(data)

    buf = np.frombuffer(data, dtype=np.uint8)
    frame = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if frame is None and not was_encrypted:
        frame = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if frame is None or frame.ndim != 3 or frame.shape[0] <= 0 or frame.shape[1] <= 0:
        return None
    return frame


def _extract_video_keyframes_ffmpeg(
    video_path: Path,
    max_count: int,
) -> list[tuple[int, np.ndarray]]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or max_count <= 0:
        return []
    cap_frames = min(_MAX_SEQUENTIAL_VIDEO_SCAN, max(max_count * 8, max_count))
    with tempfile.TemporaryDirectory(prefix="sentinel_vlm_ff_") as tmp_dir:
        out_pattern = str(Path(tmp_dir) / "frame_%04d.ppm")
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(video_path),
                    "-frames:v",
                    str(cap_frames),
                    "-f",
                    "image2",
                    out_pattern,
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if proc.returncode != 0:
            return []
        ppm_files = sorted(Path(tmp_dir).glob("frame_*.ppm"))
        if not ppm_files:
            return []
        count = min(max_count, len(ppm_files))
        if count == 1:
            picks = [0]
        else:
            picks = sorted(
                {round(i * (len(ppm_files) - 1) / (count - 1)) for i in range(count)}
            )
        results: list[tuple[int, np.ndarray]] = []
        for idx in picks:
            try:
                frame = _parse_ppm_to_bgr(ppm_files[idx].read_bytes())
            except OSError:
                continue
            if frame is not None and frame.ndim == 3 and frame.size > 0:
                results.append((idx, frame))
        return results


def _extract_video_keyframes_from_capture(
    video_path: Path,
    max_count: int,
) -> list[tuple[int, np.ndarray]]:
    if max_count <= 0:
        return []
    if cv2 is None:
        return _extract_video_keyframes_ffmpeg(video_path, max_count)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        cap.release()
        return []

    results: list[tuple[int, np.ndarray]] = []
    try:
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        if total_frames > 0:
            count = min(max_count, total_frames)
            if count == 1:
                indices = [0]
            else:
                indices = sorted(
                    {int(round(i * (total_frames - 1) / (count - 1))) for i in range(count)}
                )
            for idx in indices:
                cap.set(cv2.CAP_PROP_POS_FRAMES, float(idx))
                ok, frame = cap.read()
                if ok and frame is not None and frame.ndim == 3 and frame.size > 0:
                    results.append((idx, frame))

        if not results:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0.0)
            sequential: list[tuple[int, np.ndarray]] = []
            idx = 0
            while idx < _MAX_SEQUENTIAL_VIDEO_SCAN:
                ok, frame = cap.read()
                if not ok or frame is None:
                    break
                if frame.ndim == 3 and frame.size > 0:
                    sequential.append((idx, frame))
                idx += 1
            if sequential:
                count = min(max_count, len(sequential))
                if count == 1:
                    results = [sequential[0]]
                else:
                    picks = sorted(
                        {
                            int(round(i * (len(sequential) - 1) / (count - 1)))
                            for i in range(count)
                        }
                    )
                    results = [sequential[p] for p in picks]
    except Exception:
        logger.debug("Video keyframe decode failed for %s", video_path, exc_info=True)
        return []
    finally:
        cap.release()
    return results


def _decode_video_keyframes(path: Path, max_count: int) -> list[tuple[int, np.ndarray]]:
    try:
        size = path.stat().st_size
        if size <= 0:
            return []
    except OSError:
        return []

    if path.suffix.lower() == ".enc":
        if size > _MAX_ENCRYPTED_MEDIA_BYTES:
            return []
        try:
            raw = path.read_bytes()
        except OSError:
            return []
        data, _ = _decrypt_media_bytes_if_needed(path, raw)
        if not data:
            return []
        inner_suffix = _logical_suffix(path) or ".mp4"
        with tempfile.TemporaryDirectory(prefix="sentinel_vlm_") as tmp_dir:
            tmp_file = Path(tmp_dir) / f"clip{inner_suffix}"
            fd = os.open(tmp_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            return _extract_video_keyframes_from_capture(tmp_file, max_count)

    return _extract_video_keyframes_from_capture(path, max_count)


def _extract_incident_frames_sync(
    specs: Sequence[_AlertMediaSpec],
    *,
    clips_dir: str,
    tenant_id: int,
    environment: str,
    max_frames: int,
) -> IncidentFrameList:
    if max_frames <= 0 or not specs:
        return IncidentFrameList()

    seen_resolved: set[Path] = set()
    resolved_per_alert: list[tuple[_AlertMediaSpec, list[Path]]] = []
    for spec in specs:
        alert_paths: list[Path] = []
        for raw_path in spec.candidate_paths:
            resolved = _resolve_authorized_media_path(
                raw_path,
                clips_dir=clips_dir,
                tenant_id=tenant_id,
                environment=environment,
            )
            if resolved is None or resolved in seen_resolved:
                continue
            seen_resolved.add(resolved)
            alert_paths.append(resolved)
        if alert_paths:
            resolved_per_alert.append((spec, alert_paths))

    if not resolved_per_alert:
        return IncidentFrameList()

    collected: list[IncidentFrame | RawEncodedFrame] = []
    total_alerts = len(resolved_per_alert)
    opencv_blocked = False
    no_decoder_backend = cv2 is None and shutil.which("ffmpeg") is None

    for idx, (spec, paths) in enumerate(resolved_per_alert):
        remaining_total = max_frames - len(collected)
        if remaining_total <= 0:
            break
        remaining_alerts = total_alerts - idx
        alert_quota = max(1, int(math.ceil(remaining_total / float(remaining_alerts))))
        alert_collected = 0

        for media_path in paths:
            remaining_for_alert = min(alert_quota - alert_collected, max_frames - len(collected))
            if remaining_for_alert <= 0:
                break

            ext = _logical_suffix(media_path)
            if ext in _IMAGE_EXTENSIONS:
                frame = _decode_image_frame(media_path)
                if frame is not None:
                    collected.append(
                        IncidentFrame(
                            frame_bgr=frame,
                            alert_id=spec.alert_id,
                            source_path=str(media_path),
                            frame_index=0,
                            face_boxes=list(spec.face_boxes),
                        )
                    )
                    alert_collected += 1
                elif no_decoder_backend:
                    raw_img = _load_raw_encoded_image(media_path)
                    if raw_img is not None and not spec.face_boxes:
                        raw_bytes, mime_type = raw_img
                        collected.append(
                            RawEncodedFrame(
                                encoded_bytes=raw_bytes,
                                mime_type=mime_type,
                                alert_id=spec.alert_id,
                                source_path=str(media_path),
                                frame_index=0,
                                face_boxes=[],
                            )
                        )
                        alert_collected += 1
                    else:
                        opencv_blocked = True
            elif ext in _VIDEO_EXTENSIONS:
                if no_decoder_backend:
                    opencv_blocked = True
                    continue
                keyframes = _decode_video_keyframes(media_path, remaining_for_alert)
                for frame_idx, frame in keyframes:
                    if len(collected) >= max_frames or alert_collected >= alert_quota:
                        break
                    collected.append(
                        IncidentFrame(
                            frame_bgr=frame,
                            alert_id=spec.alert_id,
                            source_path=str(media_path),
                            frame_index=frame_idx,
                            face_boxes=list(spec.face_boxes),
                        )
                    )
                    alert_collected += 1
            else:
                # Unknown extension: try image decode first, then video decode.
                frame = _decode_image_frame(media_path)
                if frame is not None:
                    collected.append(
                        IncidentFrame(
                            frame_bgr=frame,
                            alert_id=spec.alert_id,
                            source_path=str(media_path),
                            frame_index=0,
                            face_boxes=list(spec.face_boxes),
                        )
                    )
                    alert_collected += 1
                elif no_decoder_backend:
                    raw_img = _load_raw_encoded_image(media_path)
                    if raw_img is not None and not spec.face_boxes:
                        raw_bytes, mime_type = raw_img
                        collected.append(
                            RawEncodedFrame(
                                encoded_bytes=raw_bytes,
                                mime_type=mime_type,
                                alert_id=spec.alert_id,
                                source_path=str(media_path),
                                frame_index=0,
                                face_boxes=[],
                            )
                        )
                        alert_collected += 1
                    else:
                        opencv_blocked = True
                else:
                    keyframes = _decode_video_keyframes(media_path, remaining_for_alert)
                    for frame_idx, vf in keyframes:
                        if len(collected) >= max_frames or alert_collected >= alert_quota:
                            break
                        collected.append(
                            IncidentFrame(
                                frame_bgr=vf,
                                alert_id=spec.alert_id,
                                source_path=str(media_path),
                                frame_index=frame_idx,
                                face_boxes=list(spec.face_boxes),
                            )
                        )
                        alert_collected += 1

    reason = "opencv_unavailable_in_container" if (not collected and opencv_blocked) else None
    return IncidentFrameList(collected, unavailable_reason=reason)


async def load_incident_retained_frames(
    session: AsyncSession,
    incident: Incident,
    *,
    tenant_id: int,
    max_frames: int = 4,
    config: SentinelConfig | None = None,
) -> IncidentFrameList:
    """Load up to ``max_frames`` authorized retained BGR keyframes for ``incident``.

    Strictly enforces tenant ownership on both the incident and every linked alert
    and confines all media paths to the tenant's clip storage root.
    """
    assert_tenant_match(incident, tenant_id, resource="incident")

    limit = int(max_frames)
    if limit <= 0:
        return IncidentFrameList()

    join_rows = (
        await session.execute(
            select(IncidentAlert.alert_id)
            .where(IncidentAlert.incident_id == incident.id)
            .order_by(IncidentAlert.alert_id.asc())
        )
    ).scalars().all()

    candidate_alert_ids: list[int] = []
    seen_alert_ids: set[int] = set()
    for raw_id in (*join_rows, *(incident.alert_ids or [])):
        try:
            aid = int(raw_id)
        except (TypeError, ValueError):
            continue
        if aid > 0 and aid not in seen_alert_ids:
            seen_alert_ids.add(aid)
            candidate_alert_ids.append(aid)

    if not candidate_alert_ids:
        return IncidentFrameList()

    alerts = (
        await session.execute(
            tenant_select(Alert, tenant_id, Alert.id.in_(candidate_alert_ids))
            .order_by(Alert.created_at.asc(), Alert.id.asc())
        )
    ).scalars().all()
    if not alerts:
        return IncidentFrameList()

    authorized_alert_ids = [int(a.id) for a in alerts]
    clip_rows = (
        await session.execute(
            select(AlertClip)
            .where(AlertClip.alert_id.in_(authorized_alert_ids))
            .order_by(AlertClip.created_at.asc(), AlertClip.id.asc())
        )
    ).scalars().all()

    clips_by_alert: dict[int, list[AlertClip]] = {}
    for clip in clip_rows:
        if getattr(clip, "recording_status", None) == "deleted":
            continue
        clips_by_alert.setdefault(int(clip.alert_id), []).append(clip)

    specs: list[_AlertMediaSpec] = []
    for alert in alerts:
        aid = int(alert.id)
        candidates = _collect_alert_media_candidates(alert, clips_by_alert.get(aid, ()))
        if not candidates:
            continue
        specs.append(
            _AlertMediaSpec(
                alert_id=aid,
                candidate_paths=candidates,
                face_boxes=_parse_face_boxes(getattr(alert, "metadata_", None)),
            )
        )

    if not specs:
        return IncidentFrameList()

    cfg = config if config is not None else load_config()
    return await asyncio.to_thread(
        _extract_incident_frames_sync,
        specs,
        clips_dir=cfg.storage.clips_dir,
        tenant_id=int(tenant_id),
        environment=str(cfg.environment),
        max_frames=limit,
    )
