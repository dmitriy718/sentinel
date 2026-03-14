"""Tests for structured logging setup."""

import json
import logging

from sentinel.utils.logging import setup_logging


def test_setup_logging_returns_logger():
    """setup_logging returns a configured logger."""
    logger = setup_logging("test_sentinel_returns", log_file=None)
    assert isinstance(logger, logging.Logger)
    assert logger.name == "test_sentinel_returns"


def test_json_log_format(capfd):
    """Log output is valid JSON with expected fields."""
    logger = setup_logging("test_json_format", log_file=None)
    logger.info("test message")

    captured = capfd.readouterr()
    for line in captured.err.strip().split("\n"):
        if "test message" in line:
            data = json.loads(line)
            assert data["message"] == "test message"
            assert "timestamp" in data
            assert data["level"] == "INFO"
            break
    else:
        raise AssertionError("Expected JSON log line not found in output")
