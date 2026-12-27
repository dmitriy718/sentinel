"""Smart clip compression — re-encode H.264 clips to H.265 in background."""

from __future__ import annotations

import logging
import os
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger("sentinel.storage.compression")


def compress_clip(
    input_path: str,
    output_path: str | None = None,
    crf: int = 28,
    delete_original: bool = True,
    *,
    clips_dir: str | None = None,
    tenant_id: int | None = None,
    protected_paths: set[str] | None = None,
) -> tuple[str, int, int] | None:
    """Re-encode a clip from H.264 (mp4v) to H.265 using FFmpeg.

    Args:
        input_path: Path to the original MP4 clip.
        output_path: Path for compressed output. Defaults to replacing original.
        crf: Constant Rate Factor (18=high quality, 28=good, 35=low). Default 28.
        delete_original: If True and output_path differs, delete original after success.
        clips_dir: Optional root directory enforcing path containment.
        tenant_id: Optional tenant ID enforcing tenant subdirectory containment.
        protected_paths: Optional set of sealed/evidence paths that must never be rewritten.

    Returns:
        (output_path, original_size, compressed_size) or None on failure.
    """
    if not 18 <= crf <= 40:
        raise ValueError("crf must be between 18 and 40")
    raw_src = Path(input_path)
    if raw_src.is_symlink():
        logger.warning("Refusing to compress symlink clip: %s", raw_src.name)
        return None
    src = raw_src.resolve()
    if not src.is_file():
        logger.warning("Clip not found: %s", input_path)
        return None

    allowed_root: Path | None = None
    if clips_dir is not None:
        base = Path(clips_dir).resolve()
        if tenant_id is not None:
            if isinstance(tenant_id, bool) or not isinstance(tenant_id, int) or tenant_id < 1:
                raise ValueError("tenant_id must be a positive integer")
            allowed_root = (base / str(tenant_id)).resolve()
        else:
            allowed_root = base
        if src == allowed_root or not src.is_relative_to(allowed_root):
            logger.warning("Refusing to compress clip outside allowed storage root: %s", src.name)
            return None

    if protected_paths:
        resolved_protected = {str(Path(p).resolve()) for p in protected_paths if p}
        if str(src) in resolved_protected:
            logger.warning("Refusing to compress protected evidence clip: %s", src.name)
            return None

    src_stat = src.stat()
    if (stat.S_IMODE(src_stat.st_mode) & 0o222) == 0:
        logger.warning("Refusing to compress read-only/sealed clip: %s", src.name)
        return None

    original_size = src_stat.st_size

    if output_path is None:
        dst = src.with_suffix(".h265.mp4")
    else:
        raw_dst = Path(output_path)
        if raw_dst.is_symlink():
            logger.warning("Refusing to write compressed output to symlink: %s", raw_dst.name)
            return None
        dst = raw_dst.resolve()
    if allowed_root is not None and (dst == allowed_root or not dst.is_relative_to(allowed_root)):
        raise ValueError("output_path escapes allowed storage root")
    if dst == src:
        raise ValueError("output_path must differ from input_path")
    executable = shutil.which("ffmpeg")
    if executable is None:
        logger.error("FFmpeg is unavailable; clip left unchanged")
        return None
    dst.parent.mkdir(parents=True, exist_ok=True)
    temporary = dst.with_name(f".{dst.name}.{uuid.uuid4().hex}.part.mp4")
    temporary.unlink(missing_ok=True)

    try:
        result = subprocess.run(
            [
                executable, "-nostdin", "-y",
                "-protocol_whitelist", "file",
                "-i", str(src),
                "-c:v", "libx265",
                "-crf", str(crf),
                "-preset", "medium",
                "-tag:v", "hvc1",
                "-an",  # no audio
                str(temporary),
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )

        if result.returncode != 0:
            logger.error(f"FFmpeg failed: {result.stderr[:500]}")
            return None

        if not temporary.is_file() or temporary.stat().st_size == 0:
            logger.error("FFmpeg did not produce a valid output")
            return None
        compressed_size = temporary.stat().st_size
        if compressed_size >= original_size:
            logger.info("Compression did not reduce %s; original retained", src.name)
            return str(src), original_size, original_size
        os.replace(temporary, dst)
        ratio = compressed_size / original_size if original_size > 0 else 1.0

        logger.info(
            f"Compressed {src.name}: {original_size / 1024:.0f}KB -> "
            f"{compressed_size / 1024:.0f}KB ({ratio:.0%})"
        )

        # Replace original with compressed version
        if delete_original and dst != src:
            os.replace(dst, src)
            return str(src), original_size, compressed_size

        return str(dst), original_size, compressed_size

    except subprocess.TimeoutExpired:
        logger.error(f"FFmpeg timeout compressing {input_path}")
        temporary.unlink(missing_ok=True)
        return None
    except (OSError, subprocess.SubprocessError):
        logger.exception("Clip compression failed for %s", src.name)
        return None
    finally:
        temporary.unlink(missing_ok=True)


def compress_all_clips(
    clips_dir: str,
    crf: int = 28,
    skip_already_compressed: bool = True,
    *,
    tenant_id: int | None = None,
    protected_paths: set[str] | None = None,
) -> dict:
    """Compress all uncompressed clips in the clips directory.

    Returns summary dict with counts and space saved.
    """
    clips_path = Path(clips_dir)
    if tenant_id is not None:
        clips_path = clips_path / str(tenant_id)
    if not clips_path.exists() or clips_path.is_symlink():
        return {"compressed": 0, "skipped": 0, "failed": 0, "bytes_saved": 0}

    compressed = 0
    skipped = 0
    failed = 0
    bytes_saved = 0

    for clip_file in clips_path.rglob("*.mp4"):
        if clip_file.is_symlink():
            skipped += 1
            continue
        if skip_already_compressed and ".h265" in clip_file.name:
            skipped += 1
            continue

        result = compress_clip(
            str(clip_file),
            crf=crf,
            clips_dir=clips_dir,
            tenant_id=tenant_id,
            protected_paths=protected_paths,
        )
        if result:
            _, original, new_size = result
            bytes_saved += original - new_size
            compressed += 1
        else:
            failed += 1

    logger.info(
        f"Compression complete: {compressed} compressed, {skipped} skipped, "
        f"{failed} failed, {bytes_saved / 1024 / 1024:.1f} MB saved"
    )

    return {
        "compressed": compressed,
        "skipped": skipped,
        "failed": failed,
        "bytes_saved": bytes_saved,
    }


def estimate_storage_days(
    clips_dir: str,
    alerts_per_day: int = 10,
    clip_duration_s: int = 30,
    avg_clip_size_mb: float = 2.0,
) -> dict:
    """Estimate how many days of clips the storage can hold.

    Args:
        clips_dir: Clips directory path (uses its filesystem for disk stats).
        alerts_per_day: Expected alerts per day.
        clip_duration_s: Average clip duration in seconds.
        avg_clip_size_mb: Average compressed clip size in MB.

    Returns:
        Dict with storage estimates.
    """
    import psutil

    clips_path = Path(clips_dir)
    clips_path.mkdir(parents=True, exist_ok=True)

    disk = psutil.disk_usage(str(clips_path))
    free_gb = disk.free / (1024 ** 3)
    total_gb = disk.total / (1024 ** 3)
    used_gb = disk.used / (1024 ** 3)

    # Current clips usage
    clips_size = sum(
        f.stat().st_size
        for f in clips_path.rglob("*")
        if not f.is_symlink() and f.is_file()
    )
    clips_gb = clips_size / (1024 ** 3)

    daily_storage_mb = alerts_per_day * avg_clip_size_mb
    daily_storage_gb = daily_storage_mb / 1024

    days_remaining = free_gb / daily_storage_gb if daily_storage_gb > 0 else 999

    return {
        "disk_total_gb": round(total_gb, 1),
        "disk_used_gb": round(used_gb, 1),
        "disk_free_gb": round(free_gb, 1),
        "clips_used_gb": round(clips_gb, 3),
        "daily_estimate_mb": round(daily_storage_mb, 1),
        "days_remaining": int(days_remaining),
        "alerts_per_day_assumed": alerts_per_day,
    }
