"""Selective GPU/Tensor PrivacyRedactor & verifiable DisclosurePack ZIP export (F4.18 / Rank 27)."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import math
import os
from pathlib import Path, PurePosixPath
import tempfile
from typing import Any
import zipfile

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # sentinel-core (API/worker) container omits OpenCV
    cv2 = None  # type: ignore[assignment]
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
import numpy as np
try:
    import torch  # type: ignore[import-not-found]
except ImportError:  # sentinel-core (API/worker) container omits PyTorch
    torch = None  # type: ignore[assignment]

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

DISCLOSURE_SCHEMA_VERSION = "2.0"
REDACTION_METHOD_PIXEL_BLOCK = "pixel_block"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MAX_ZIP_ENTRY_BYTES = 128 * 1024 * 1024
_MAX_ZIP_TOTAL_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True)
class FrameRedactionStats:
    """Pixel-level accounting for a single redacted frame."""

    redacted_region_count: int
    exempt_region_count: int
    redacted_pixel_count: int
    width: int
    height: int


@dataclass(frozen=True)
class DisclosureVerificationReport:
    """Independent verification result for a signed DisclosurePack ZIP archive."""

    valid: bool
    zip_path: str
    zip_sha256: str | None = None
    manifest_sha256: str | None = None
    schema_version: str | None = None
    pack_id: int | str | None = None
    incident_id: int | None = None
    tenant_id: int | None = None
    epoch_id: int | None = None
    redaction_method: str | None = None
    pixel_block: int | None = None
    total_frames: int = 0
    verified_frames: int = 0
    total_redacted_regions: int = 0
    signature_valid: bool = False
    frames_valid: bool = False
    errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "zip_path": self.zip_path,
            "zip_sha256": self.zip_sha256,
            "manifest_sha256": self.manifest_sha256,
            "schema_version": self.schema_version,
            "pack_id": self.pack_id,
            "incident_id": self.incident_id,
            "tenant_id": self.tenant_id,
            "epoch_id": self.epoch_id,
            "redaction_method": self.redaction_method,
            "pixel_block": self.pixel_block,
            "total_frames": self.total_frames,
            "verified_frames": self.verified_frames,
            "total_redacted_regions": self.total_redacted_regions,
            "signature_valid": self.signature_valid,
            "frames_valid": self.frames_valid,
            "errors": list(self.errors),
        }


def _normalize_boxes(
    boxes: Sequence[tuple[int, int, int, int]] | None,
    width: int,
    height: int,
) -> list[tuple[int, int, int, int]]:
    """Clip raw ``(x1, y1, x2, y2)`` boxes to image bounds and drop degenerate boxes."""
    out: list[tuple[int, int, int, int]] = []
    for raw in boxes or ():
        x1, y1, x2, y2 = (int(v) for v in raw)
        x1 = max(0, min(width, x1))
        x2 = max(0, min(width, x2))
        y1 = max(0, min(height, y1))
        y2 = max(0, min(height, y2))
        if x2 <= x1 or y2 <= y1:
            continue
        out.append((x1, y1, x2, y2))
    return out


def _is_safe_zip_member(info: zipfile.ZipInfo) -> tuple[bool, str | None]:
    """Reject path traversal, absolute paths, drive specs, backslashes, and symlinks."""
    name = info.filename
    if not name or "\x00" in name:
        return False, f"Invalid ZIP member name: {name!r}"
    if name.startswith("/") or name.startswith("\\") or "\\" in name:
        return False, f"Unsafe path separator in ZIP member: {name!r}"
    posix = PurePosixPath(name)
    if posix.is_absolute():
        return False, f"Absolute ZIP member path rejected: {name!r}"
    for part in posix.parts:
        if part in ("..", "") or ":" in part:
            return False, f"Path traversal or drive component in ZIP member: {name!r}"
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0o120000:
        return False, f"Symlink ZIP member rejected: {name!r}"
    if info.file_size < 0 or info.file_size > _MAX_ZIP_ENTRY_BYTES:
        return False, f"ZIP member exceeds size limit: {name!r}"
    return True, None


class PrivacyRedactor:
    """Demand-gated selective block pixelation with pixel-level exempt mask subtraction."""

    redaction_method: str = REDACTION_METHOD_PIXEL_BLOCK

    def __init__(self, *, pixel_block: int = 16) -> None:
        self.pixel_block = max(4, int(pixel_block))

    def build_redaction_mask(
        self,
        width: int,
        height: int,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> tuple[
        np.ndarray,
        np.ndarray,
        list[tuple[int, int, int, int]],
        list[tuple[int, int, int, int]],
    ]:
        """Build exact pixel-level boolean masks: ``redact_mask = union(redact) - union(exempt)``."""
        r_boxes = _normalize_boxes(redact_boxes, width, height)
        e_boxes = _normalize_boxes(exempt_boxes, width, height)
        exempt_mask = np.zeros((height, width), dtype=bool)
        for x1, y1, x2, y2 in e_boxes:
            exempt_mask[y1:y2, x1:x2] = True
        redact_mask = np.zeros((height, width), dtype=bool)
        for x1, y1, x2, y2 in r_boxes:
            redact_mask[y1:y2, x1:x2] = True
        redact_mask &= ~exempt_mask
        return redact_mask, exempt_mask, r_boxes, e_boxes

    def redact_tensor_chw(
        self,
        tensor_chw: torch.Tensor,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> torch.Tensor:
        """Apply exact masked ``pixel_block x pixel_block`` cell averaging on a ``(3, H, W)`` tensor."""
        if tensor_chw.ndim != 3 or tensor_chw.shape[0] != 3:
            raise ValueError(f"Expected (3, H, W) tensor, got {tuple(tensor_chw.shape)}")
        src = tensor_chw.clone()
        out = src.clone()
        _, h, w = out.shape
        r_boxes = _normalize_boxes(redact_boxes, w, h)
        if not r_boxes:
            return out
        e_boxes = _normalize_boxes(exempt_boxes, w, h)
        exempt_mask = torch.zeros((h, w), dtype=torch.bool, device=out.device)
        for x1, y1, x2, y2 in e_boxes:
            exempt_mask[y1:y2, x1:x2] = True

        block = self.pixel_block
        is_float = out.is_floating_point()
        int_info = None if is_float else torch.iinfo(out.dtype)

        for x1, y1, x2, y2 in r_boxes:
            box_mask = ~exempt_mask[y1:y2, x1:x2]
            if e_boxes and not bool(box_mask.any().item()):
                continue
            rh, rw = y2 - y1, x2 - x1
            ny = math.ceil(rh / block)
            nx = math.ceil(rw / block)
            ph = ny * block
            pw = nx * block

            mask_f = box_mask.to(dtype=torch.float32)
            padded_mask = torch.zeros((ph, pw), dtype=torch.float32, device=out.device)
            padded_mask[:rh, :rw] = mask_f

            padded_roi = torch.zeros((3, ph, pw), dtype=torch.float32, device=out.device)
            padded_roi[:, :rh, :rw] = src[:, y1:y2, x1:x2].to(dtype=torch.float32) * mask_f.unsqueeze(0)

            cell_sum = padded_roi.reshape(3, ny, block, nx, block).sum(dim=(2, 4))
            cell_cnt = padded_mask.reshape(ny, block, nx, block).sum(dim=(1, 3)).clamp(min=1.0)
            cell_mean = cell_sum / cell_cnt.unsqueeze(0)

            if is_float:
                cell_vals = cell_mean.clamp(0.0, 255.0).to(dtype=out.dtype)
            else:
                assert int_info is not None
                cell_vals = (
                    torch.round(cell_mean)
                    .clamp(float(int_info.min), float(int_info.max))
                    .to(dtype=out.dtype)
                )

            pixelated = (
                cell_vals.repeat_interleave(block, dim=1)
                .repeat_interleave(block, dim=2)[:, :rh, :rw]
            )
            out[:, y1:y2, x1:x2] = torch.where(box_mask.unsqueeze(0), pixelated, out[:, y1:y2, x1:x2])
        return out

    def redact_frame_with_stats(
        self,
        frame_bgr: np.ndarray,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> tuple[np.ndarray, FrameRedactionStats]:
        """Redact bystander regions using exact pixel-level mask subtraction and return stats."""
        src = np.array(frame_bgr, copy=True)
        if src.ndim not in (2, 3) or src.shape[0] <= 0 or src.shape[1] <= 0:
            raise ValueError(f"Expected 2D or 3D image array, got shape {src.shape}")
        out = src.copy()
        h, w = src.shape[:2]
        redact_mask, exempt_mask, r_boxes, e_boxes = self.build_redaction_mask(
            w, h, redact_boxes=redact_boxes, exempt_boxes=exempt_boxes
        )
        block = self.pixel_block
        is_int = np.issubdtype(out.dtype, np.integer)
        int_info = np.iinfo(out.dtype) if is_int else None
        effective_regions = 0
        is_2d = src.ndim == 2
        channels = 1 if is_2d else src.shape[2]

        for x1, y1, x2, y2 in r_boxes:
            box_mask = ~exempt_mask[y1:y2, x1:x2]
            if not box_mask.any():
                continue
            effective_regions += 1
            roi = src[y1:y2, x1:x2]
            if is_2d:
                roi_3d = roi[:, :, None]
            else:
                roi_3d = roi
            rh, rw = roi_3d.shape[:2]
            ny = math.ceil(rh / block)
            nx = math.ceil(rw / block)
            ph = ny * block
            pw = nx * block

            mask_f = box_mask.astype(np.float32)
            padded_mask = np.zeros((ph, pw), dtype=np.float32)
            padded_mask[:rh, :rw] = mask_f

            padded_roi = np.zeros((ph, pw, channels), dtype=np.float32)
            padded_roi[:rh, :rw, :] = roi_3d.astype(np.float32) * mask_f[:, :, None]

            cell_sum = padded_roi.reshape(ny, block, nx, block, channels).sum(axis=(1, 3))
            cell_cnt = padded_mask.reshape(ny, block, nx, block).sum(axis=(1, 3))
            cell_mean = cell_sum / np.maximum(cell_cnt[:, :, None], 1.0)

            if is_int:
                assert int_info is not None
                cell_vals = np.clip(np.rint(cell_mean), int_info.min, int_info.max).astype(out.dtype)
            else:
                cell_vals = cell_mean.astype(out.dtype)

            pixelated = np.repeat(np.repeat(cell_vals, block, axis=0), block, axis=1)[:rh, :rw, :]
            if is_2d:
                roi_out = out[y1:y2, x1:x2]
                roi_out[box_mask] = pixelated[:, :, 0][box_mask]
            else:
                roi_out = out[y1:y2, x1:x2]
                roi_out[box_mask] = pixelated[box_mask]

        stats = FrameRedactionStats(
            redacted_region_count=effective_regions,
            exempt_region_count=len(e_boxes),
            redacted_pixel_count=int(redact_mask.sum()),
            width=w,
            height=h,
        )
        return out, stats

    def redact_frame(
        self,
        frame_bgr: np.ndarray,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> np.ndarray:
        """Redact bystander regions on a BGR frame while keeping exempt pixels untouched."""
        out, _ = self.redact_frame_with_stats(
            frame_bgr, redact_boxes=redact_boxes, exempt_boxes=exempt_boxes
        )
        return out


def _fsync_directory(directory: Path) -> None:
    """Best-effort fsync of a parent directory after atomic ``os.replace``."""
    try:
        dir_fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        pass


def build_disclosure_pack_zip(
    output_zip_path: Path,
    *,
    incident_id: int,
    legal_basis: str,
    recipient_identifier: str,
    raw_frames_bgr: Sequence[np.ndarray],
    redact_boxes_per_frame: Sequence[Sequence[tuple[int, int, int, int]]] | None = None,
    exempt_boxes_per_frame: Sequence[Sequence[tuple[int, int, int, int]]] | None = None,
    redactor: PrivacyRedactor | None = None,
    rot: HardwareRootOfTrust | None = None,
    pack_id: int | str | None = None,
    tenant_id: int | None = None,
) -> dict[str, Any]:
    """Produce a signed, atomically written DisclosurePack ZIP archive with zero recipient PII."""
    if not raw_frames_bgr:
        raise ValueError("raw_frames_bgr must contain at least one frame")

    output_zip_path = Path(output_zip_path)
    signer = rot or global_hardware_rot
    proc = redactor or PrivacyRedactor()
    recipient_sha = hashlib.sha256(recipient_identifier.strip().encode("utf-8")).hexdigest()
    output_zip_path.parent.mkdir(parents=True, exist_ok=True)

    frame_entries: list[dict[str, Any]] = []
    png_blobs: list[tuple[str, bytes]] = []
    total_redacted_regions = 0
    total_redacted_pixels = 0

    for idx, frame in enumerate(raw_frames_bgr):
        r_boxes = (
            redact_boxes_per_frame[idx]
            if redact_boxes_per_frame is not None and idx < len(redact_boxes_per_frame)
            else ()
        )
        e_boxes = (
            exempt_boxes_per_frame[idx]
            if exempt_boxes_per_frame is not None and idx < len(exempt_boxes_per_frame)
            else ()
        )
        redacted, stats = proc.redact_frame_with_stats(
            frame, redact_boxes=r_boxes, exempt_boxes=e_boxes
        )
        ok, buf = cv2.imencode(".png", redacted)
        if not ok:
            raise RuntimeError(f"Failed to encode redacted frame {idx + 1}")
        raw_png = buf.tobytes()
        fname = f"frame_{idx + 1:04d}_redacted.png"
        png_blobs.append((fname, raw_png))
        total_redacted_regions += stats.redacted_region_count
        total_redacted_pixels += stats.redacted_pixel_count
        frame_entries.append(
            {
                "frame_index": idx,
                "filename": fname,
                "sha256": hashlib.sha256(raw_png).hexdigest(),
                "redacted_region_count": stats.redacted_region_count,
                "exempt_region_count": stats.exempt_region_count,
                "redacted_pixel_count": stats.redacted_pixel_count,
                "width": stats.width,
                "height": stats.height,
            }
        )

    created_at = datetime.now(timezone.utc).isoformat()
    vault_lock = getattr(getattr(signer, "vault", None), "_lock", None) or nullcontext()
    with vault_lock:
        epoch_id = int(signer.current_epoch_id)
        pub_pem = str(signer.public_key_pem)
        pub_fp = str(signer.public_key_fingerprint)
        manifest: dict[str, Any] = {
            "schema_version": DISCLOSURE_SCHEMA_VERSION,
            "pack_id": pack_id,
            "incident_id": int(incident_id),
            "tenant_id": int(tenant_id) if tenant_id is not None else None,
            "legal_basis": str(legal_basis),
            "recipient_sha256": recipient_sha,
            "created_at": created_at,
            "epoch_id": epoch_id,
            "redaction_method": proc.redaction_method,
            "pixel_block": int(proc.pixel_block),
            "total_frames": len(frame_entries),
            "total_redacted_regions": total_redacted_regions,
            "total_redacted_pixels": total_redacted_pixels,
            "frames": frame_entries,
        }
        manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        sig_raw = signer.sign_bytes(manifest_bytes)

    sig_b64 = base64.b64encode(sig_raw).decode("ascii")
    manifest_signature = {
        "algorithm": "Ed25519",
        "epoch_id": epoch_id,
        "public_key_fingerprint": pub_fp,
        "manifest_sha256": manifest_sha256,
        "signature_b64": sig_b64,
        "signed_at": created_at,
    }
    manifest_signature_bytes = json.dumps(
        manifest_signature, sort_keys=True, indent=2
    ).encode("utf-8")
    pub_pem_bytes = pub_pem.encode("utf-8")

    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(output_zip_path.parent),
        prefix=f".{output_zip_path.name}.",
        suffix=".tmp",
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            with zipfile.ZipFile(fh, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("manifest.json", manifest_bytes)
                zf.writestr("manifest_signature.json", manifest_signature_bytes)
                zf.writestr("public_key.pem", pub_pem_bytes)
                for fname, blob in png_blobs:
                    zf.writestr(fname, blob)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, output_zip_path)
        _fsync_directory(output_zip_path.parent)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    zip_sha = hashlib.sha256(output_zip_path.read_bytes()).hexdigest()
    return {
        "pack_id": pack_id,
        "incident_id": int(incident_id),
        "tenant_id": int(tenant_id) if tenant_id is not None else None,
        "recipient_sha256": recipient_sha,
        "redacted_sha256": zip_sha,
        "zip_sha256": zip_sha,
        "manifest_sha256": manifest_sha256,
        "c2pa_manifest_sha256": manifest_sha256,
        "archive_path": str(output_zip_path),
        "epoch_id": epoch_id,
        "total_frames": len(frame_entries),
        "total_redacted_regions": total_redacted_regions,
        "total_redacted_pixels": total_redacted_pixels,
        "redaction_method": proc.redaction_method,
        "pixel_block": int(proc.pixel_block),
    }


def _load_ed25519_public_key(pem_bytes: bytes) -> tuple[ed25519.Ed25519PublicKey, str]:
    loaded = serialization.load_pem_public_key(pem_bytes)
    if not isinstance(loaded, ed25519.Ed25519PublicKey):
        raise ValueError("Public key is not an Ed25519 key")
    canonical_pem = loaded.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return loaded, canonical_pem


def _read_zip_member_bounded(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    max_bytes: int,
    *,
    remaining_total: int,
) -> bytes:
    """Stream-read a ZIP member with hard decompressed byte limits (anti zip-bomb)."""
    limit = min(int(max_bytes), int(remaining_total))
    if limit < 0:
        raise ValueError("Total uncompressed ZIP size exceeds safety limit")
    chunks: list[bytes] = []
    total = 0
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError(f"ZIP member {info.filename!r} exceeds decompressed size limit")
            chunks.append(chunk)
    return b"".join(chunks)


def _sha256_file_bounded(path: Path, max_bytes: int) -> str:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Archive exceeds maximum allowed file size")
            digest.update(chunk)
    return digest.hexdigest()


def verify_disclosure_pack_zip(
    zip_path: str | Path,
    *,
    public_key_pem: bytes | str | None = None,
    expected_zip_sha256: str | None = None,
    expected_manifest_sha256: str | None = None,
    rot: HardwareRootOfTrust | None = None,
    allow_self_signed_bundle: bool = False,
) -> DisclosureVerificationReport:
    """Independently verify a signed DisclosurePack ZIP archive.

    Checks ZIP structure (rejecting path traversal, symlinks, duplicates, zip-bombs, and
    unexpected entries), Ed25519 signature over canonical ``manifest.json``, pinned public
    key or KeyVault epoch enrollment (failing closed when neither is supplied unless
    ``allow_self_signed_bundle=True``), and every exported PNG's SHA-256 digest and image
    dimensions.
    """
    path = Path(zip_path)
    errors: list[str] = []

    if not path.is_file():
        return DisclosureVerificationReport(
            valid=False,
            zip_path=str(path),
            errors=(f"Disclosure pack archive does not exist: {path}",),
        )

    try:
        archive_size = path.stat().st_size
    except OSError as exc:
        return DisclosureVerificationReport(
            valid=False,
            zip_path=str(path),
            errors=(f"Failed to stat archive: {exc}",),
        )
    if archive_size > _MAX_ZIP_TOTAL_BYTES:
        return DisclosureVerificationReport(
            valid=False,
            zip_path=str(path),
            errors=(
                f"Archive size {archive_size} exceeds safety limit {_MAX_ZIP_TOTAL_BYTES} bytes",
            ),
        )

    try:
        zip_sha256 = _sha256_file_bounded(path, _MAX_ZIP_TOTAL_BYTES)
    except (OSError, ValueError) as exc:
        return DisclosureVerificationReport(
            valid=False,
            zip_path=str(path),
            errors=(f"Failed to read archive: {exc}",),
        )

    if expected_zip_sha256 and not hmac.compare_digest(
        zip_sha256.lower(), expected_zip_sha256.lower()
    ):
        errors.append("Archive SHA-256 does not match expected digest")

    try:
        zf_ctx = zipfile.ZipFile(path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        return DisclosureVerificationReport(
            valid=False,
            zip_path=str(path),
            zip_sha256=zip_sha256,
            errors=(*errors, f"Invalid ZIP archive: {exc}"),
        )

    manifest_sha256: str | None = None
    schema_version: str | None = None
    pack_id: int | str | None = None
    incident_id: int | None = None
    tenant_id: int | None = None
    epoch_id: int | None = None
    redaction_method: str | None = None
    pixel_block: int | None = None
    total_frames = 0
    verified_frames = 0
    total_redacted_regions = 0
    signature_valid = False
    frames_valid = False

    with zf_ctx as zf:
        infos = zf.infolist()
        info_by_name: dict[str, zipfile.ZipInfo] = {}
        seen_names: set[str] = set()
        total_uncompressed = 0
        for info in infos:
            ok, reason = _is_safe_zip_member(info)
            if not ok and reason:
                errors.append(reason)
            if info.filename in seen_names:
                errors.append(f"Duplicate ZIP member rejected: {info.filename!r}")
            seen_names.add(info.filename)
            info_by_name[info.filename] = info
            total_uncompressed += max(0, info.file_size)
        if total_uncompressed > _MAX_ZIP_TOTAL_BYTES:
            errors.append("Total uncompressed ZIP size exceeds safety limit")

        required = ("manifest.json", "manifest_signature.json", "public_key.pem")
        for req in required:
            if req not in seen_names:
                errors.append(f"Missing required archive member: {req}")

        if errors:
            return DisclosureVerificationReport(
                valid=False,
                zip_path=str(path),
                zip_sha256=zip_sha256,
                errors=tuple(errors),
            )

        decompressed_used = 0
        try:
            manifest_bytes = _read_zip_member_bounded(
                zf,
                info_by_name["manifest.json"],
                _MAX_ZIP_ENTRY_BYTES,
                remaining_total=_MAX_ZIP_TOTAL_BYTES - decompressed_used,
            )
            decompressed_used += len(manifest_bytes)
            sig_doc_bytes = _read_zip_member_bounded(
                zf,
                info_by_name["manifest_signature.json"],
                _MAX_ZIP_ENTRY_BYTES,
                remaining_total=_MAX_ZIP_TOTAL_BYTES - decompressed_used,
            )
            decompressed_used += len(sig_doc_bytes)
            bundle_pub_pem_bytes = _read_zip_member_bounded(
                zf,
                info_by_name["public_key.pem"],
                65536,
                remaining_total=_MAX_ZIP_TOTAL_BYTES - decompressed_used,
            )
            decompressed_used += len(bundle_pub_pem_bytes)
        except ValueError as exc:
            return DisclosureVerificationReport(
                valid=False,
                zip_path=str(path),
                zip_sha256=zip_sha256,
                errors=(str(exc),),
            )

        manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
        if expected_manifest_sha256 and not hmac.compare_digest(
            manifest_sha256.lower(), expected_manifest_sha256.lower()
        ):
            errors.append("manifest.json SHA-256 does not match expected digest")

        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("manifest.json must decode to a JSON object")
        except Exception as exc:
            errors.append(f"Failed to parse manifest.json: {exc}")
            manifest = {}

        try:
            sig_doc = json.loads(sig_doc_bytes.decode("utf-8"))
            if not isinstance(sig_doc, dict):
                raise ValueError("manifest_signature.json must decode to a JSON object")
        except Exception as exc:
            errors.append(f"Failed to parse manifest_signature.json: {exc}")
            sig_doc = {}

        schema_version = (
            str(manifest.get("schema_version"))
            if manifest.get("schema_version") is not None
            else None
        )
        if schema_version != DISCLOSURE_SCHEMA_VERSION:
            errors.append(
                f"Unsupported manifest schema_version: expected {DISCLOSURE_SCHEMA_VERSION!r}, got {schema_version!r}"
            )

        pack_id = manifest.get("pack_id")
        raw_inc_id = manifest.get("incident_id")
        if isinstance(raw_inc_id, int) and not isinstance(raw_inc_id, bool):
            incident_id = raw_inc_id
        else:
            errors.append("manifest.json missing integer incident_id")

        raw_tenant_id = manifest.get("tenant_id")
        if raw_tenant_id is not None:
            if isinstance(raw_tenant_id, int) and not isinstance(raw_tenant_id, bool):
                tenant_id = raw_tenant_id
            else:
                errors.append("manifest.json has invalid tenant_id")

        raw_epoch = manifest.get("epoch_id")
        if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool):
            epoch_id = raw_epoch
        else:
            errors.append("manifest.json missing integer epoch_id")

        redaction_method = (
            str(manifest.get("redaction_method"))
            if manifest.get("redaction_method") is not None
            else None
        )
        if redaction_method != REDACTION_METHOD_PIXEL_BLOCK:
            errors.append(
                f"Invalid redaction_method: expected {REDACTION_METHOD_PIXEL_BLOCK!r}, got {redaction_method!r}"
            )

        raw_pb = manifest.get("pixel_block")
        if isinstance(raw_pb, int) and not isinstance(raw_pb, bool) and raw_pb >= 4:
            pixel_block = raw_pb
        else:
            errors.append(f"Invalid pixel_block in manifest.json: {raw_pb!r}")

        # Verify Ed25519 signature over raw manifest.json bytes
        sig_errors_before = len(errors)
        if sig_doc.get("algorithm") != "Ed25519":
            errors.append(f"Unsupported signature algorithm: {sig_doc.get('algorithm')!r}")

        sig_manifest_sha = sig_doc.get("manifest_sha256")
        if not isinstance(sig_manifest_sha, str) or not hmac.compare_digest(
            sig_manifest_sha.lower(), manifest_sha256.lower()
        ):
            errors.append("manifest_signature.json manifest_sha256 mismatch")

        sig_epoch = sig_doc.get("epoch_id")
        if (
            epoch_id is not None
            and isinstance(sig_epoch, int)
            and not isinstance(sig_epoch, bool)
            and sig_epoch != epoch_id
        ):
            errors.append("Epoch mismatch between manifest.json and manifest_signature.json")

        sig_raw: bytes | None = None
        sig_b64 = sig_doc.get("signature_b64")
        if isinstance(sig_b64, str) and sig_b64:
            try:
                sig_raw = base64.b64decode(sig_b64, validate=True)
            except Exception as exc:
                errors.append(f"Invalid base64 signature: {exc}")
        else:
            errors.append("Missing signature_b64 in manifest_signature.json")

        verify_key: ed25519.Ed25519PublicKey | None = None
        canonical_pem: str | None = None
        try:
            bundle_key, bundle_canonical_pem = _load_ed25519_public_key(bundle_pub_pem_bytes)
            if public_key_pem is not None:
                pinned_bytes = (
                    public_key_pem.encode("utf-8")
                    if isinstance(public_key_pem, str)
                    else bytes(public_key_pem)
                )
                verify_key, canonical_pem = _load_ed25519_public_key(pinned_bytes)
                if bundle_canonical_pem != canonical_pem:
                    errors.append("Bundled public_key.pem does not match pinned public key")
            elif rot is not None or allow_self_signed_bundle:
                verify_key, canonical_pem = bundle_key, bundle_canonical_pem
            else:
                errors.append(
                    "No pinned public_key_pem or enrolled KeyVault (rot) supplied; "
                    "refusing untrusted self-signed bundle key"
                )
        except Exception as exc:
            errors.append(f"Failed to load Ed25519 public key: {exc}")

        if canonical_pem is not None:
            actual_fp = hashlib.sha256(canonical_pem.encode("utf-8")).hexdigest()
            sig_fp = sig_doc.get("public_key_fingerprint")
            if isinstance(sig_fp, str) and sig_fp and not hmac.compare_digest(
                actual_fp.lower(), sig_fp.lower()
            ):
                errors.append("public_key_fingerprint mismatch")
            if rot is not None and public_key_pem is None:
                if not rot.vault.is_enrolled_public_key_pem(
                    canonical_pem,
                    epoch_id=epoch_id,
                    expected_fingerprint=actual_fp,
                ):
                    errors.append(
                        "Bundled public_key.pem is not enrolled in appliance KeyVault ledger"
                    )

        if verify_key is not None and sig_raw is not None:
            try:
                verify_key.verify(sig_raw, manifest_bytes)
                if len(errors) == sig_errors_before:
                    signature_valid = True
            except InvalidSignature:
                errors.append("Ed25519 signature verification failed for manifest.json")
            except Exception as exc:
                errors.append(f"Ed25519 signature verification error: {exc}")

        # Verify frame entries and every PNG hash + decode
        frame_errors_before = len(errors)
        frames = manifest.get("frames")
        raw_total_frames = manifest.get("total_frames")
        if not isinstance(frames, list) or len(frames) == 0:
            errors.append("manifest.json must list at least one redacted frame")
            frames = []
        if (
            not isinstance(raw_total_frames, int)
            or isinstance(raw_total_frames, bool)
            or raw_total_frames != len(frames)
        ):
            errors.append(
                f"total_frames mismatch: manifest declares {raw_total_frames!r} vs {len(frames)} entries"
            )
        else:
            total_frames = raw_total_frames

        expected_members = set(required)
        summed_regions = 0
        for idx, entry in enumerate(frames):
            if not isinstance(entry, dict):
                errors.append(f"Frame entry {idx} is not an object")
                continue
            fname = entry.get("filename")
            expected_sha = entry.get("sha256")
            if not isinstance(fname, str) or not fname.endswith(".png") or "/" in fname:
                errors.append(f"Frame entry {idx} has invalid filename: {fname!r}")
                continue
            if not isinstance(expected_sha, str) or len(expected_sha) != 64:
                errors.append(f"Frame entry {fname!r} missing valid sha256")
                continue
            expected_members.add(fname)
            if fname not in seen_names:
                errors.append(f"Missing frame PNG in archive: {fname}")
                continue
            try:
                png_bytes = _read_zip_member_bounded(
                    zf,
                    info_by_name[fname],
                    _MAX_ZIP_ENTRY_BYTES,
                    remaining_total=_MAX_ZIP_TOTAL_BYTES - decompressed_used,
                )
            except ValueError as exc:
                errors.append(str(exc))
                break
            decompressed_used += len(png_bytes)
            actual_sha = hashlib.sha256(png_bytes).hexdigest()
            if not hmac.compare_digest(actual_sha.lower(), expected_sha.lower()):
                errors.append(f"SHA-256 mismatch for {fname}")
                continue
            if not png_bytes.startswith(_PNG_MAGIC):
                errors.append(f"Archive member {fname} is not a valid PNG")
                continue
            decoded = cv2.imdecode(np.frombuffer(png_bytes, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            if decoded is None:
                errors.append(f"Archive member {fname} failed PNG decode")
                continue
            dh, dw = decoded.shape[:2]
            ew = entry.get("width")
            eh = entry.get("height")
            if (
                not isinstance(ew, int)
                or isinstance(ew, bool)
                or not isinstance(eh, int)
                or isinstance(eh, bool)
                or dw != ew
                or dh != eh
            ):
                errors.append(
                    f"Dimension mismatch for {fname}: expected {ew}x{eh}, got {dw}x{dh}"
                )
                continue
            r_cnt = entry.get("redacted_region_count")
            if not isinstance(r_cnt, int) or isinstance(r_cnt, bool) or r_cnt < 0:
                errors.append(f"Invalid redacted_region_count for {fname}: {r_cnt!r}")
                continue
            summed_regions += r_cnt
            verified_frames += 1

        raw_total_regions = manifest.get("total_redacted_regions")
        if (
            not isinstance(raw_total_regions, int)
            or isinstance(raw_total_regions, bool)
            or raw_total_regions != summed_regions
        ):
            errors.append(
                f"total_redacted_regions mismatch: manifest declares {raw_total_regions!r} vs {summed_regions}"
            )
        else:
            total_redacted_regions = raw_total_regions

        unexpected = sorted(seen_names - expected_members)
        if unexpected:
            errors.append(f"Unexpected archive members present: {unexpected}")

        frames_valid = (
            len(errors) == frame_errors_before
            and total_frames > 0
            and verified_frames == total_frames
        )

    valid = len(errors) == 0 and signature_valid and frames_valid
    return DisclosureVerificationReport(
        valid=valid,
        zip_path=str(path),
        zip_sha256=zip_sha256,
        manifest_sha256=manifest_sha256,
        schema_version=schema_version,
        pack_id=pack_id,
        incident_id=incident_id,
        tenant_id=tenant_id,
        epoch_id=epoch_id,
        redaction_method=redaction_method,
        pixel_block=pixel_block,
        total_frames=total_frames,
        verified_frames=verified_frames,
        total_redacted_regions=total_redacted_regions,
        signature_valid=signature_valid,
        frames_valid=frames_valid,
        errors=tuple(errors),
    )
