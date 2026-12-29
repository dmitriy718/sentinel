#!/usr/bin/env python3
"""EdgeLab CI & Sentinel marketing lead-capture service (loopback only).

Stdlib only. Listens on 127.0.0.1:8002; Caddy reverse-proxies
/api/contact, /api/demo-requests, and /api/health to it with X-Para-Visitor-IP.
Appends one validated JSON record per submission to a mode-0600 JSONL file
with bounded LRU per-IP and per-email rate limiting and a hard size ceiling.
Never logs names, emails, or message bodies.
"""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import secrets
import sys
import threading
import time
from typing import Any

os.umask(0o077)

HOST = os.environ.get("EDGELAB_INTAKE_HOST", "127.0.0.1")
PORT = int(os.environ.get("EDGELAB_INTAKE_PORT", "8002"))
LEADS_FILE = os.environ.get("EDGELAB_LEADS_FILE", "/var/lib/edgelab-intake/leads.jsonl")
MAX_BODY = 16 * 1024
MAX_FILE_BYTES = int(os.environ.get("EDGELAB_MAX_FILE_BYTES", str(10 * 1024 * 1024)))
IP_LIMIT = int(os.environ.get("EDGELAB_IP_LIMIT", "5"))
IP_WINDOW_SEC = int(os.environ.get("EDGELAB_IP_WINDOW_SEC", "600"))
EMAIL_LIMIT = int(os.environ.get("EDGELAB_EMAIL_LIMIT", "3"))
EMAIL_WINDOW_SEC = int(os.environ.get("EDGELAB_EMAIL_WINDOW_SEC", "86400"))
LRU_MAX_KEYS = int(os.environ.get("EDGELAB_LRU_MAX_KEYS", "4096"))

ALLOWED_ORIGINS = frozenset(
    o.strip()
    for o in os.environ.get(
        "EDGELAB_ALLOWED_ORIGINS",
        "https://edgelab.horizonsvc.com,https://horizonsvc.com",
    ).split(",")
    if o.strip()
)

CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
EMAIL_RE = re.compile(r"^[^@\s\r\n]{1,128}@[^@\s\r\n]+\.[^@\s\r\n]{2,63}$")

_CONTACT_KEYS = frozenset(
    {
        "name",
        "email",
        "message",
        "organization",
        "company",
        "phone",
        "inquiry_type",
        "subject",
        "consent_contact",
        "source",
    }
)
_DEMO_KEYS = frozenset(
    {
        "name",
        "email",
        "business",
        "company",
        "organization",
        "phone",
        "cameras",
        "camera_count",
        "plan",
        "message",
        "notes",
        "source",
    }
)

_write_lock = threading.Lock()


class BoundedWindowLimiter:
    """Thread-safe bounded LRU sliding-window rate limiter."""

    def __init__(self, limit: int, window_sec: int, max_keys: int = 4096) -> None:
        self.limit = max(1, limit)
        self.window_sec = max(1, window_sec)
        self.max_keys = max(16, max_keys)
        self._hits: OrderedDict[str, list[float]] = OrderedDict()
        self._mu = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        cutoff = ts - self.window_sec
        with self._mu:
            arr = [t for t in self._hits.get(key, []) if t > cutoff]
            if len(arr) >= self.limit:
                self._hits[key] = arr
                self._hits.move_to_end(key)
                return False
            arr.append(ts)
            self._hits[key] = arr
            self._hits.move_to_end(key)
            while len(self._hits) > self.max_keys:
                self._hits.popitem(last=False)
            return True


_ip_limiter = BoundedWindowLimiter(IP_LIMIT, IP_WINDOW_SEC, LRU_MAX_KEYS)
_email_limiter = BoundedWindowLimiter(EMAIL_LIMIT, EMAIL_WINDOW_SEC, LRU_MAX_KEYS)


def _clean_text(val: Any, max_len: int) -> str:
    if val is None:
        return ""
    if not isinstance(val, (str, int, float, bool)):
        raise ValueError("Invalid field type")
    return CONTROL_RE.sub("", str(val)).strip()[:max_len]


def _validate_email(val: Any) -> str:
    cleaned = _clean_text(val, 254).lower()
    if len(cleaned) < 3 or len(cleaned) > 254 or not EMAIL_RE.match(cleaned):
        raise ValueError("Enter a valid email address")
    return cleaned


def _validate_contact(data: dict[str, Any]) -> dict[str, Any]:
    extra = set(data.keys()) - _CONTACT_KEYS
    if extra:
        raise ValueError("Unexpected request fields")
    name = _clean_text(data.get("name"), 120)
    message = _clean_text(data.get("message"), 4000)
    if not name or not message:
        raise ValueError("Name and message are required")
    email = _validate_email(data.get("email"))
    return {
        "kind": "contact",
        "name": name,
        "email": email,
        "message": message,
        "organization": _clean_text(data.get("organization"), 160) or None,
        "company": _clean_text(data.get("company"), 160) or None,
        "phone": _clean_text(data.get("phone"), 40) or None,
        "inquiry_type": _clean_text(data.get("inquiry_type"), 64) or None,
        "subject": _clean_text(data.get("subject"), 200) or None,
        "consent_contact": _clean_text(data.get("consent_contact"), 64) or None,
        "source": _clean_text(data.get("source"), 64) or "direct",
    }


def _validate_demo(data: dict[str, Any]) -> dict[str, Any]:
    extra = set(data.keys()) - _DEMO_KEYS
    if extra:
        raise ValueError("Unexpected request fields")
    name = _clean_text(data.get("name"), 120)
    if not name:
        raise ValueError("Name is required")
    email = _validate_email(data.get("email"))
    return {
        "kind": "demo_request",
        "name": name,
        "email": email,
        "business": _clean_text(data.get("business"), 160) or None,
        "company": _clean_text(data.get("company"), 160) or None,
        "organization": _clean_text(data.get("organization"), 160) or None,
        "phone": _clean_text(data.get("phone"), 40) or None,
        "cameras": _clean_text(data.get("cameras"), 32) or None,
        "camera_count": _clean_text(data.get("camera_count"), 16) or None,
        "plan": _clean_text(data.get("plan"), 64) or None,
        "message": _clean_text(data.get("message"), 2000) or None,
        "notes": _clean_text(data.get("notes"), 2000) or None,
        "source": _clean_text(data.get("source"), 64) or "direct",
    }


def _append_lead(record: dict[str, Any]) -> None:
    parent = os.path.dirname(LEADS_FILE)
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    line = (json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    with _write_lock:
        if os.path.exists(LEADS_FILE) and os.path.getsize(LEADS_FILE) + len(line) > MAX_FILE_BYTES:
            raise OverflowError("Lead store ceiling reached")
        fd = os.open(LEADS_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line)
            os.fsync(fd)
        finally:
            os.close(fd)


class Handler(BaseHTTPRequestHandler):
    server_version = "EdgeLabIntake/1.0"

    def log_message(self, format: str, *args: Any) -> None:
        # Never log request bodies or PII; emit minimal method/status line only.
        return

    def _cors_headers(self) -> None:
        origin = (self.headers.get("Origin") or "").strip()
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, X-Idempotency-Key",
            )

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self._cors_headers()
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            self._send_json(200, {"status": "ok", "service": "edgelab-intake"})
            return
        self._send_json(404, {"detail": "Not found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path not in ("/api/contact", "/api/demo-requests"):
            self._send_json(404, {"detail": "Not found"})
            return

        client_ip = (
            self.headers.get("X-Para-Visitor-IP")
            or self.headers.get("X-Real-IP")
            or self.client_address[0]
        ).strip()[:64]
        if not _ip_limiter.allow(client_ip):
            self._send_json(429, {"detail": "Too many requests. Please try again later."})
            return

        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_json(400, {"detail": "Invalid Content-Length"})
            return
        if length <= 0 or length > MAX_BODY:
            self._send_json(413, {"detail": "Request payload out of bounds"})
            return

        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"detail": "Invalid JSON body"})
            return
        if not isinstance(data, dict):
            self._send_json(400, {"detail": "Expected JSON object"})
            return

        try:
            parsed = _validate_contact(data) if path == "/api/contact" else _validate_demo(data)
        except ValueError as exc:
            self._send_json(422, {"detail": str(exc)})
            return

        if not _email_limiter.allow(parsed["email"]):
            self._send_json(429, {"detail": "Too many submissions for this email today."})
            return

        lead_id = secrets.token_hex(8)
        record = {
            "id": lead_id,
            "received_at": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": _clean_text(self.headers.get("X-Idempotency-Key"), 80) or None,
            **parsed,
        }
        try:
            _append_lead(record)
        except OverflowError:
            sys.stderr.write("edgelab-intake: lead store ceiling reached\n")
            self._send_json(503, {"detail": "Temporarily unavailable"})
            return
        except OSError as exc:
            sys.stderr.write(f"edgelab-intake: write error ({exc.__class__.__name__})\n")
            self._send_json(500, {"detail": "Unable to save request"})
            return

        sys.stdout.write(
            f"edgelab-intake: accepted id={lead_id} kind={parsed['kind']} source={parsed['source']}\n"
        )
        sys.stdout.flush()
        self._send_json(201, {"status": "received", "id": lead_id})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    sys.stdout.write(f"edgelab-intake: listening on {HOST}:{PORT}\n")
    sys.stdout.flush()
    server.serve_forever()


if __name__ == "__main__":
    main()
