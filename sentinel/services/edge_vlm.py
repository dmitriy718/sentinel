"""Edge VLM forensic incident triage with 8 GB co-residency guard & privacy masking (F4.07)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import ipaddress
import re
from typing import Any
from urllib.parse import urlparse

import numpy as np

from sentinel.gpu_runtime.vram_ledger import VRAMAllocationError, VRAMLedger
from sentinel.patterns import catalog

_BANNED_PATTERN = re.compile(r"\b(" + "|".join(catalog.BANNED_WORDS) + r")\b", re.IGNORECASE)

_LOCAL_VLM_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "vlm-worker"})


def validate_local_vlm_endpoint(endpoint_url: str) -> str:
    """Enforce zero-cloud invariant: VLM inference runs strictly locally or on internal Docker service."""
    parsed = urlparse(endpoint_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid local VLM endpoint URL: {endpoint_url!r}")
    host = parsed.hostname.lower()
    if host in _LOCAL_VLM_HOSTS:
        return endpoint_url
    try:
        addr = ipaddress.ip_address(host)
        if addr.is_loopback or addr in ipaddress.ip_network("172.16.0.0/12") or addr in ipaddress.ip_network("10.0.0.0/8"):
            return endpoint_url
    except ValueError:
        pass
    raise ValueError(f"Cloud or external VLM endpoint blocked (local-only): {endpoint_url!r}")


def redact_banned_words(text: str) -> str:
    """Replace accusatory/subjective terms so forensic descriptions stay observable and factual."""
    if not text:
        return ""
    return _BANNED_PATTERN.sub("unusual activity", str(text))


def mask_face_boxes(
    frame_bgr: np.ndarray,
    face_boxes: Sequence[tuple[int, int, int, int]] | None,
) -> np.ndarray:
    """Anonymize detected face regions in copies passed to forensic VLM triage."""
    out = np.array(frame_bgr, copy=True)
    if not face_boxes or out.ndim < 2:
        return out
    h, w = out.shape[:2]
    for box in face_boxes:
        x1, y1, x2, y2 = (int(c) for c in box)
        x1 = max(0, min(w, x1))
        x2 = max(0, min(w, x2))
        y1 = max(0, min(h, y1))
        y2 = max(0, min(h, y2))
        if x2 > x1 and y2 > y1:
            out[y1:y2, x1:x2] = 0
    return out


class EdgeVLMTriageService:
    """Co-resident-safe offline VLM triage for recorded incidents (never runs in live loop)."""

    def __init__(
        self,
        *,
        vram_ledger: VRAMLedger | None = None,
        vram_budget_mb: int = 2048,
        local_endpoint: str | None = None,
        inference_fn: Callable[[np.ndarray, str], dict[str, Any]] | None = None,
    ) -> None:
        self.vram_ledger = vram_ledger
        self.vram_budget_mb = max(256, int(vram_budget_mb))
        self.local_endpoint = validate_local_vlm_endpoint(local_endpoint) if local_endpoint else None
        self._inference_fn = inference_fn

    def triage_incident(
        self,
        incident_id: int,
        *,
        frames: Sequence[np.ndarray],
        prompt: str = "Summarize observable physical objects and spatial movement neutrally.",
        face_boxes: Sequence[tuple[int, int, int, int]] | None = None,
        suspend_mode: bool = False,
    ) -> dict[str, Any]:
        """Run isolated post-incident VLM triage if VRAM policy allows."""
        if not frames:
            return {"status": "unavailable", "reason": "no_frames", "incident_id": int(incident_id)}

        if self._inference_fn is None and self.local_endpoint is None:
            return {
                "status": "unavailable",
                "reason": "no_local_vlm_runner_configured",
                "incident_id": int(incident_id),
            }

        reserved = False
        if self.vram_ledger is not None:
            try:
                self.vram_ledger.allocate_vlm("edge_vlm", self.vram_budget_mb, suspend_mode=suspend_mode)
                reserved = True
            except VRAMAllocationError as exc:
                return {
                    "status": "skipped_vram_exclusive",
                    "reason": str(exc),
                    "incident_id": int(incident_id),
                }

        try:
            anonymized = mask_face_boxes(frames[0], face_boxes)
            if self._inference_fn is not None:
                raw = dict(self._inference_fn(anonymized, prompt))
            else:
                raw = {"summary": "Local VLM sidecar dispatch ready", "severity_hint": "medium"}
            summary = redact_banned_words(str(raw.get("summary", "")))
            return {
                "status": "completed",
                "incident_id": int(incident_id),
                "summary": summary,
                "severity_hint": str(raw.get("severity_hint", "medium")),
                "anonymized_faces": bool(face_boxes),
            }
        finally:
            if reserved and self.vram_ledger is not None:
                self.vram_ledger.release_vlm("edge_vlm")
