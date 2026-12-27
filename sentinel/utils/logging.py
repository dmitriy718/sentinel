"""Structured JSON logging configuration."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE)
_RTSP_CRED_RE = re.compile(r"(rtsps?://[^/\s:@?#]+):([^/\s?#]+)@", re.IGNORECASE)
_TELEGRAM_BOT_RE = re.compile(r"(/bot)[0-9]+:[A-Za-z0-9_\-]+(/)")


def _redact_secrets(text: str) -> str:
    text = _BEARER_RE.sub(r"\1<redacted>", text)
    text = _RTSP_CRED_RE.sub(r"\1:***@", text)
    text = _TELEGRAM_BOT_RE.sub(r"\1<redacted>\2", text)
    return text


class JSONFormatter(logging.Formatter):
    """Formats log records as single-line JSON."""

    def format(self, record: logging.LogRecord) -> str:
        log_data = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": _redact_secrets(record.getMessage()),
        }

        # Include extra fields if provided
        for key in ("component", "camera_id", "tenant_id", "alert_id", "track_id", "request_id"):
            value = getattr(record, key, None)
            if value is not None:
                log_data[key] = value

        if record.exc_info and record.exc_info[1]:
            log_data["exception"] = _redact_secrets(self.formatException(record.exc_info))

        return json.dumps(log_data)


def setup_logging(
    name: str = "sentinel",
    level: int = logging.INFO,
    log_file: Path | str | None = "/mnt/sentinel-data/logs/sentinel.log",
) -> logging.Logger:
    """Configure structured JSON logging.

    Args:
        name: Logger name.
        level: Logging level.
        log_file: Path to log file. None for stderr only.

    Returns:
        Configured logger.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)

    # Avoid adding handlers if already configured
    if logger.handlers:
        return logger

    formatter = JSONFormatter()

    # Always log to stderr
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # Optionally log to file (bounded rotation: 25 MiB x 5 backups)
    if log_file is not None:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path,
            maxBytes=25 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger
