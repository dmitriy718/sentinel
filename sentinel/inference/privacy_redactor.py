"""Selective GPU/Tensor PrivacyRedactor & DisclosurePack ZIP export (F4.18)."""

from __future__ import annotations

import base64
from collections.abc import Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any
import zipfile

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot


def _boxes_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    if ix2 <= ix1 or iy2 <= iy1:
        return False
    inter = (ix2 - ix1) * (iy2 - iy1)
    area_a = max(1, (ax2 - ax1) * (ay2 - ay1))
    return (inter / area_a) >= 0.4


class PrivacyRedactor:
    """Demand-gated selective box pixelation/blur on GPU CHW tensors or BGR frames."""

    def __init__(self, *, pixel_block: int = 16) -> None:
        self.pixel_block = max(4, int(pixel_block))

    def _effective_redact_boxes(
        self,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None,
        width: int,
        height: int,
    ) -> list[tuple[int, int, int, int]]:
        exempt = list(exempt_boxes or ())
        out: list[tuple[int, int, int, int]] = []
        for raw in redact_boxes:
            x1, y1, x2, y2 = (int(v) for v in raw)
            x1 = max(0, min(width, x1))
            x2 = max(0, min(width, x2))
            y1 = max(0, min(height, y1))
            y2 = max(0, min(height, y2))
            if x2 <= x1 or y2 <= y1:
                continue
            box = (x1, y1, x2, y2)
            if any(_boxes_overlap(box, ex) for ex in exempt):
                continue
            out.append(box)
        return out

    def redact_tensor_chw(
        self,
        tensor_chw: torch.Tensor,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> torch.Tensor:
        """Apply average-pooled block pixelation strictly on CUDA/CPU tensor slice."""
        if tensor_chw.ndim != 3 or tensor_chw.shape[0] != 3:
            raise ValueError(f"Expected (3, H, W) tensor, got {tuple(tensor_chw.shape)}")
        out = tensor_chw.clone()
        _, h, w = out.shape
        boxes = self._effective_redact_boxes(redact_boxes, exempt_boxes, w, h)
        for x1, y1, x2, y2 in boxes:
            roi = out[:, y1:y2, x1:x2].to(dtype=torch.float32)
            bw = max(1, (x2 - x1) // self.pixel_block)
            bh = max(1, (y2 - y1) // self.pixel_block)
            down = F.interpolate(roi.unsqueeze(0), size=(bh, bw), mode="area")
            up = F.interpolate(down, size=(y2 - y1, x2 - x1), mode="nearest").squeeze(0)
            out[:, y1:y2, x1:x2] = up.clamp(0.0, 255.0).to(dtype=out.dtype)
        return out

    def redact_frame(
        self,
        frame_bgr: np.ndarray,
        *,
        redact_boxes: Sequence[tuple[int, int, int, int]],
        exempt_boxes: Sequence[tuple[int, int, int, int]] | None = None,
    ) -> np.ndarray:
        """Redact bystander regions on a BGR frame while keeping exempt ROIs untouched."""
        out = np.array(frame_bgr, copy=True)
        h, w = out.shape[:2]
        for x1, y1, x2, y2 in self._effective_redact_boxes(redact_boxes, exempt_boxes, w, h):
            roi = out[y1:y2, x1:x2]
            bw = max(1, (x2 - x1) // self.pixel_block)
            bh = max(1, (y2 - y1) // self.pixel_block)
            small = cv2.resize(roi, (bw, bh), interpolation=cv2.INTER_AREA)
            out[y1:y2, x1:x2] = cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST)
        return out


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
) -> dict[str, Any]:
    """Produce a signed, redacted DisclosurePack ZIP archive with zero recipient PII stored."""
    signer = rot or global_hardware_rot
    proc = redactor or PrivacyRedactor()
    recipient_sha = hashlib.sha256(recipient_identifier.strip().encode("utf-8")).hexdigest()
    output_zip_path.parent.mkdir(parents=True, exist_ok=True)

    frame_entries: list[dict[str, Any]] = []
    png_blobs: list[tuple[str, bytes]] = []

    for idx, frame in enumerate(raw_frames_bgr, start=1):
        r_boxes = redact_boxes_per_frame[idx - 1] if redact_boxes_per_frame and idx - 1 < len(redact_boxes_per_frame) else ()
        e_boxes = exempt_boxes_per_frame[idx - 1] if exempt_boxes_per_frame and idx - 1 < len(exempt_boxes_per_frame) else ()
        redacted = proc.redact_frame(frame, redact_boxes=r_boxes, exempt_boxes=e_boxes)
        ok, buf = cv2.imencode(".png", redacted)
        if not ok:
            raise RuntimeError(f"Failed to encode redacted frame {idx}")
        raw_png = buf.tobytes()
        fname = f"frame_{idx:04d}_redacted.png"
        png_blobs.append((fname, raw_png))
        frame_entries.append({"file": fname, "sha256": hashlib.sha256(raw_png).hexdigest()})

    manifest = {
        "schema": "sentinel-disclosure-pack-4.0",
        "incident_id": int(incident_id),
        "legal_basis": str(legal_basis),
        "recipient_sha256": recipient_sha,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "frames": frame_entries,
        "epoch_id": signer.current_epoch_id,
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sig_b64 = base64.b64encode(signer.sign_bytes(manifest_bytes)).decode("ascii")
    signed_manifest = {
        "manifest": manifest,
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "signature_b64": sig_b64,
    }

    with zipfile.ZipFile(output_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(signed_manifest, indent=2))
        for fname, blob in png_blobs:
            zf.writestr(fname, blob)

    zip_sha = hashlib.sha256(output_zip_path.read_bytes()).hexdigest()
    return {
        "incident_id": int(incident_id),
        "recipient_sha256": recipient_sha,
        "redacted_sha256": zip_sha,
        "c2pa_manifest_sha256": signed_manifest["manifest_sha256"],
        "archive_path": str(output_zip_path),
    }
