"""Edge VLM forensic incident triage with 8 GB co-residency guard & privacy masking (F4.07)."""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
import contextlib
import inspect
import ipaddress
import re
import shutil
import subprocess
from typing import Any
from urllib.parse import urlparse

try:
    import cv2  # type: ignore[import-not-found]
except ImportError:  # sentinel-core (API/worker) container omits OpenCV
    cv2 = None  # type: ignore[assignment]
import httpx
import numpy as np

from sentinel.gpu_runtime.vram_ledger import VRAMAllocationError, VRAMLedger
from sentinel.patterns import catalog

_BANNED_PATTERN = re.compile(r"\b(" + "|".join(catalog.BANNED_WORDS) + r")\b", re.IGNORECASE)

_LOCAL_VLM_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "vlm-worker"})
_VALID_SEVERITIES = ("info", "low", "medium", "high", "critical")
_SEVERITY_RANK = {name: idx for idx, name in enumerate(_VALID_SEVERITIES)}
_BATCH_PARAM_NAMES = frozenset({"frames", "images", "batch", "frames_bgr"})


def validate_local_vlm_endpoint(endpoint_url: str) -> str:
    """Enforce zero-cloud invariant: VLM inference runs strictly locally or on internal Docker service."""
    cleaned = str(endpoint_url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"Invalid local VLM endpoint URL: {endpoint_url!r}")
    host = parsed.hostname.lower()
    if host in _LOCAL_VLM_HOSTS:
        return cleaned
    try:
        addr = ipaddress.ip_address(host)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if addr.is_unspecified or addr.is_link_local or addr.is_multicast:
            raise ValueError(
                f"Cloud or external VLM endpoint blocked (local-only): {endpoint_url!r}"
            )
        if (
            addr.is_loopback
            or addr in ipaddress.ip_network("172.16.0.0/12")
            or addr in ipaddress.ip_network("10.0.0.0/8")
        ):
            return cleaned
    except ValueError as exc:
        if "blocked (local-only)" in str(exc):
            raise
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


def _normalize_severity(raw: Any) -> str:
    cleaned = str(raw or "medium").strip().lower()
    return cleaned if cleaned in _SEVERITY_RANK else "medium"


def _extract_response_summary(data: dict[str, Any]) -> str | None:
    direct = data.get("summary")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first = choices[0]
        if isinstance(first, dict):
            msg = first.get("message")
            if isinstance(msg, dict) and isinstance(msg.get("content"), str) and msg["content"].strip():
                return msg["content"].strip()
    message = data.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), str) and message["content"].strip():
        return message["content"].strip()
    response_text = data.get("response")
    if isinstance(response_text, str) and response_text.strip():
        return response_text.strip()
    return None


def _is_batch_inference_fn(fn: Callable[..., dict[str, Any]]) -> bool:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    if not params:
        return False
    first = params[0]
    if first.name.lower() in _BATCH_PARAM_NAMES:
        return True
    ann = str(first.annotation) if first.annotation is not inspect.Parameter.empty else ""
    return "Sequence" in ann or "list[" in ann.lower()


def _encode_bgr_ffmpeg_jpeg(frame: np.ndarray) -> bytes | None:
    """Encode an HxWx3 uint8 BGR array to JPEG via ffmpeg when OpenCV is absent."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    if frame.ndim != 3 or frame.shape[2] != 3 or frame.shape[0] <= 0 or frame.shape[1] <= 0:
        return None
    arr = np.ascontiguousarray(frame, dtype=np.uint8)
    h, w = int(arr.shape[0]), int(arr.shape[1])
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "bgr24",
                "-s",
                f"{w}x{h}",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-q:v",
                "4",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            input=arr.tobytes(),
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout or not proc.stdout.startswith(b"\xff\xd8\xff"):
        return None
    return proc.stdout


def _encode_raw_bytes_ffmpeg_jpeg(raw_bytes: bytes) -> bytes | None:
    """Transcode non-JPEG image bytes (e.g. PNG) to JPEG via ffmpeg when OpenCV is absent."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not raw_bytes:
        return None
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "pipe,crypto",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-q:v",
                "4",
                "-f",
                "image2pipe",
                "-vcodec",
                "mjpeg",
                "pipe:1",
            ],
            input=raw_bytes,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout or not proc.stdout.startswith(b"\xff\xd8\xff"):
        return None
    return proc.stdout


def _encode_frames_jpeg_b64_checked(frames: Sequence[Any]) -> tuple[list[str], str | None]:
    encoded: list[str] = []
    opencv_missing = False
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), 85] if cv2 is not None else None

    for frame in frames:
        if isinstance(frame, (bytes, bytearray)):
            raw = bytes(frame)
            if raw.startswith(b"\xff\xd8\xff"):
                encoded.append(base64.b64encode(raw).decode("ascii"))
                continue
            if cv2 is not None and encode_params is not None:
                arr = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
                if arr is not None and arr.size > 0:
                    ok, buf = cv2.imencode(".jpg", arr, encode_params)
                    if ok and buf is not None and buf.size > 0:
                        encoded.append(base64.b64encode(buf.tobytes()).decode("ascii"))
                continue
            jpg = _encode_raw_bytes_ffmpeg_jpeg(raw)
            if jpg:
                encoded.append(base64.b64encode(jpg).decode("ascii"))
            else:
                opencv_missing = True
            continue

        if not isinstance(frame, np.ndarray) or frame.ndim < 2 or frame.size == 0:
            continue

        if cv2 is not None and encode_params is not None:
            ok, buf = cv2.imencode(".jpg", frame, encode_params)
            if not ok or buf is None or buf.size == 0:
                continue
            encoded.append(base64.b64encode(buf.tobytes()).decode("ascii"))
        else:
            jpg = _encode_bgr_ffmpeg_jpeg(frame)
            if jpg:
                encoded.append(base64.b64encode(jpg).decode("ascii"))
            else:
                opencv_missing = True

    if encoded:
        return encoded, None
    if opencv_missing:
        return [], "opencv_unavailable_for_frame_encoding"
    return [], "frame_encoding_failed"


def _encode_frames_jpeg_b64(frames: Sequence[Any]) -> list[str]:
    encoded, _err = _encode_frames_jpeg_b64_checked(frames)
    return encoded


class EdgeVLMTriageService:
    """Co-resident-safe offline VLM triage for recorded incidents (never runs in live loop)."""

    def __init__(
        self,
        *,
        vram_ledger: VRAMLedger | None = None,
        gpu_coordinator: Any | None = None,
        vram_budget_mb: int = 2048,
        local_endpoint: str | None = None,
        model_id: str = "local-vlm",
        max_frames: int = 4,
        timeout_s: float = 30.0,
        inference_fn: Callable[..., dict[str, Any]] | None = None,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.vram_ledger = vram_ledger
        self.gpu_coordinator = gpu_coordinator
        self.vram_budget_mb = max(256, int(vram_budget_mb))
        self.local_endpoint = (
            validate_local_vlm_endpoint(local_endpoint) if local_endpoint else None
        )
        self.model_id = str(model_id or "local-vlm").strip() or "local-vlm"
        self.max_frames = max(1, min(8, int(max_frames)))
        self.timeout_s = max(0.5, float(timeout_s))
        self.inference_fn = inference_fn
        self._http_transport = http_transport

    @property
    def _inference_fn(self) -> Callable[..., dict[str, Any]] | None:
        return self.inference_fn

    @_inference_fn.setter
    def _inference_fn(self, value: Callable[..., dict[str, Any]] | None) -> None:
        self.inference_fn = value

    def _prepare_masked_frames(
        self,
        frames: Sequence[Any],
        *,
        face_boxes: Sequence[tuple[int, int, int, int]] | None = None,
        per_frame_face_boxes: Sequence[Sequence[tuple[int, int, int, int]] | None] | None = None,
    ) -> tuple[list[Any], bool, bool]:
        masked: list[Any] = []
        any_masked = False
        unmaskable_raw = False
        global_boxes = list(face_boxes or ())
        for idx, item in enumerate(frames):
            if len(masked) >= self.max_frames:
                break
            item_boxes: list[tuple[int, int, int, int]] = []
            raw_bytes: bytes | None = None
            arr: Any = None
            if hasattr(item, "frame_bgr") or hasattr(item, "encoded_bytes"):
                arr = getattr(item, "frame_bgr", None)
                maybe_raw = getattr(item, "encoded_bytes", None)
                if isinstance(maybe_raw, (bytes, bytearray)) and maybe_raw:
                    raw_bytes = bytes(maybe_raw)
                raw_item_boxes = getattr(item, "face_boxes", None)
                if raw_item_boxes:
                    item_boxes.extend(raw_item_boxes)
            elif isinstance(item, (bytes, bytearray)):
                raw_bytes = bytes(item) if item else None
            else:
                arr = item
            if per_frame_face_boxes and idx < len(per_frame_face_boxes) and per_frame_face_boxes[idx]:
                item_boxes.extend(per_frame_face_boxes[idx] or ())
            if global_boxes:
                item_boxes.extend(global_boxes)

            if isinstance(arr, np.ndarray) and arr.ndim >= 2 and arr.size > 0:
                masked.append(mask_face_boxes(arr, item_boxes or None))
                any_masked = any_masked or bool(item_boxes)
            elif raw_bytes is not None:
                if item_boxes:
                    # Privacy fail-closed: never forward unmasked raw bytes when face boxes exist.
                    unmaskable_raw = True
                    continue
                masked.append(raw_bytes)
        return masked, any_masked, unmaskable_raw

    def _run_callable_inference(
        self,
        masked_frames: Sequence[np.ndarray],
        prompt: str,
    ) -> tuple[str, str, int, str]:
        assert self.inference_fn is not None
        if _is_batch_inference_fn(self.inference_fn):
            raw = dict(self.inference_fn(list(masked_frames), prompt))
            summary = _extract_response_summary(raw) or ""
            severity = _normalize_severity(raw.get("severity_hint"))
            model_id = str(raw.get("model_id") or raw.get("model") or self.model_id)
            return summary, severity, len(masked_frames), model_id

        summaries: list[str] = []
        best_severity = "info"
        model_id = self.model_id
        evaluated = 0
        for frame in masked_frames:
            raw = dict(self.inference_fn(frame, prompt))
            evaluated += 1
            text = _extract_response_summary(raw) or ""
            if text and text not in summaries:
                summaries.append(text)
            sev = _normalize_severity(raw.get("severity_hint"))
            if _SEVERITY_RANK[sev] > _SEVERITY_RANK[best_severity]:
                best_severity = sev
            if raw.get("model_id") or raw.get("model"):
                model_id = str(raw.get("model_id") or raw.get("model"))
        if evaluated == 0:
            best_severity = "medium"
        return " ".join(summaries), best_severity, evaluated, model_id

    def _dispatch_local_http(
        self,
        incident_id: int,
        endpoint: str,
        masked_frames: Sequence[Any],
        prompt: str,
    ) -> tuple[dict[str, Any] | None, str | None, int]:
        encoded_images, encode_error = _encode_frames_jpeg_b64_checked(masked_frames)
        if not encoded_images:
            return None, encode_error or "frame_encoding_failed", 0

        payload = {
            "incident_id": int(incident_id),
            "model": self.model_id,
            "prompt": prompt,
            "images_b64": encoded_images,
            "frame_count": len(encoded_images),
        }
        client_kwargs: dict[str, Any] = {
            "trust_env": False,
            "follow_redirects": False,
            "timeout": self.timeout_s,
        }
        if self._http_transport is not None:
            client_kwargs["transport"] = self._http_transport

        try:
            with httpx.Client(**client_kwargs) as client:
                response = client.post(endpoint, json=payload)
        except httpx.TimeoutException:
            return None, "local_vlm_timeout", 0
        except (httpx.HTTPError, OSError) as exc:
            return None, f"local_vlm_http_error:{type(exc).__name__}", 0

        if response.status_code < 200 or response.status_code >= 300:
            return None, f"local_vlm_http_{response.status_code}", 0

        try:
            data = response.json()
        except ValueError:
            return None, "malformed_local_vlm_response", 0

        if not isinstance(data, dict):
            return None, "malformed_local_vlm_response", 0

        summary = _extract_response_summary(data)
        if not summary:
            return None, "missing_summary_in_vlm_response", 0

        return (
            {
                "summary": summary,
                "severity_hint": _normalize_severity(data.get("severity_hint")),
                "model_id": str(data.get("model_id") or data.get("model") or self.model_id),
            },
            None,
            len(encoded_images),
        )

    def triage_incident(
        self,
        incident_id: int,
        *,
        frames: Sequence[Any],
        prompt: str = "Summarize observable physical objects and spatial movement neutrally.",
        face_boxes: Sequence[tuple[int, int, int, int]] | None = None,
        per_frame_face_boxes: Sequence[Sequence[tuple[int, int, int, int]] | None] | None = None,
        suspend_mode: bool = False,
        pause_deadline_s: float = 5.0,
    ) -> dict[str, Any]:
        """Run isolated post-incident VLM triage if VRAM policy allows."""
        masked_frames, any_masked, unmaskable_raw = self._prepare_masked_frames(
            frames,
            face_boxes=face_boxes,
            per_frame_face_boxes=per_frame_face_boxes,
        )
        if not masked_frames:
            if unmaskable_raw:
                return {
                    "status": "failed",
                    "reason": "opencv_unavailable_for_frame_encoding",
                    "incident_id": int(incident_id),
                    "frames_evaluated": 0,
                    "model_id": self.model_id,
                    "vram_exclusive": bool(suspend_mode),
                }
            return {
                "status": "unavailable",
                "reason": getattr(frames, "unavailable_reason", None) or "no_frames",
                "incident_id": int(incident_id),
                "frames_evaluated": 0,
                "model_id": self.model_id,
                "vram_exclusive": bool(suspend_mode),
            }

        if self.inference_fn is None and self.local_endpoint is None:
            return {
                "status": "unavailable",
                "reason": "no_local_vlm_runner_configured",
                "incident_id": int(incident_id),
                "frames_evaluated": 0,
                "model_id": self.model_id,
                "vram_exclusive": bool(suspend_mode),
            }

        validated_endpoint: str | None = None
        if self.inference_fn is None:
            assert self.local_endpoint is not None
            validated_endpoint = validate_local_vlm_endpoint(self.local_endpoint)

        if suspend_mode and self.gpu_coordinator is None:
            return {
                "status": "skipped_vram_exclusive",
                "reason": "gpu_coordinator_required_for_suspend",
                "incident_id": int(incident_id),
                "frames_evaluated": 0,
                "model_id": self.model_id,
                "vram_exclusive": True,
            }

        with contextlib.ExitStack() as stack:
            if self.vram_ledger is not None:
                try:
                    if suspend_mode:
                        stack.enter_context(
                            self.vram_ledger.suspend_for_exclusive(
                                self.gpu_coordinator,
                                requester=f"edge-vlm-incident-{int(incident_id)}",
                                reason=f"incident_{int(incident_id)}_vlm_triage",
                                deadline_s=pause_deadline_s,
                                redis_client=getattr(self.gpu_coordinator, "redis", None),
                                gpu_uuid=getattr(self.gpu_coordinator, "gpu_uuid", None),
                            )
                        )
                    self.vram_ledger.allocate_vlm(
                        "edge_vlm",
                        self.vram_budget_mb,
                        suspend_mode=suspend_mode,
                    )
                    stack.callback(self.vram_ledger.release_vlm, "edge_vlm")
                except VRAMAllocationError as exc:
                    return {
                        "status": "skipped_vram_exclusive",
                        "reason": str(exc),
                        "incident_id": int(incident_id),
                        "frames_evaluated": 0,
                        "model_id": self.model_id,
                        "vram_exclusive": bool(suspend_mode),
                    }

            if self.inference_fn is not None:
                try:
                    raw_summary, severity_hint, evaluated_count, model_id = (
                        self._run_callable_inference(masked_frames, prompt)
                    )
                except Exception as exc:
                    return {
                        "status": "failed",
                        "reason": f"inference_fn_error:{type(exc).__name__}",
                        "incident_id": int(incident_id),
                        "frames_evaluated": 0,
                        "model_id": self.model_id,
                        "vram_exclusive": bool(suspend_mode),
                    }
                return {
                    "status": "completed",
                    "incident_id": int(incident_id),
                    "summary": redact_banned_words(raw_summary),
                    "severity_hint": severity_hint,
                    "frames_evaluated": int(evaluated_count),
                    "model_id": model_id,
                    "vram_exclusive": bool(suspend_mode),
                    "anonymized_faces": any_masked,
                }

            assert validated_endpoint is not None
            parsed, error_reason, evaluated_count = self._dispatch_local_http(
                incident_id,
                validated_endpoint,
                masked_frames,
                prompt,
            )
            if error_reason is not None or parsed is None:
                return {
                    "status": "failed",
                    "reason": error_reason or "local_vlm_dispatch_failed",
                    "incident_id": int(incident_id),
                    "frames_evaluated": 0,
                    "model_id": self.model_id,
                    "vram_exclusive": bool(suspend_mode),
                }

            return {
                "status": "completed",
                "incident_id": int(incident_id),
                "summary": redact_banned_words(parsed["summary"]),
                "severity_hint": parsed["severity_hint"],
                "frames_evaluated": int(evaluated_count),
                "model_id": parsed["model_id"],
                "vram_exclusive": bool(suspend_mode),
                "anonymized_faces": any_masked,
            }
