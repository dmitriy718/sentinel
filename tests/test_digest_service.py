"""Tests for digest service — format_digest_text() and format_digest_html()."""

import pytest
from sentinel.services.digest import format_digest_text, format_digest_html


def _empty_digest():
    return {
        "period_hours": 24,
        "generated_at": "2026-03-16T00:00:00",
        "total_alerts": 0,
        "unreviewed_alerts": 0,
        "alerts_by_severity": {},
        "alerts_by_type": {},
        "alerts_by_camera": {},
        "busiest_hour": None,
        "total_cameras": 2,
    }


def _populated_digest():
    return {
        "period_hours": 24,
        "generated_at": "2026-03-16T12:00:00",
        "total_alerts": 15,
        "unreviewed_alerts": 3,
        "alerts_by_severity": {"critical": 2, "high": 5, "medium": 8},
        "alerts_by_type": {"intrusion": 7, "person": 5, "vehicle": 3},
        "alerts_by_camera": {1: 10, 2: 5},
        "busiest_hour": {"hour": 14, "count": 6},
        "total_cameras": 2,
    }


# --- format_digest_text ---

def test_text_empty_digest():
    text = format_digest_text(_empty_digest())
    assert "Total Alerts: 0" in text


def test_text_populated_digest():
    text = format_digest_text(_populated_digest())
    assert "Total Alerts: 15" in text
    assert "Unreviewed: 3" in text


def test_text_header_present():
    text = format_digest_text(_empty_digest())
    assert "Sentinel Daily Digest" in text


def test_text_footer_present():
    text = format_digest_text(_empty_digest())
    assert "Horizon Services" in text


def test_text_busiest_hour_present():
    text = format_digest_text(_populated_digest())
    assert "Busiest Hour:" in text
    assert "14:00" in text


def test_text_busiest_hour_absent():
    text = format_digest_text(_empty_digest())
    assert "Busiest Hour:" not in text


# --- format_digest_html ---

def test_html_valid_structure():
    html = format_digest_html(_populated_digest())
    assert html.startswith("<!DOCTYPE html>")
    assert "</html>" in html


def test_html_severity_colors():
    html = format_digest_html(_populated_digest())
    assert "#dc2626" in html  # critical
    assert "#ea580c" in html  # high


def test_html_total_counts():
    html = format_digest_html(_populated_digest())
    assert ">15<" in html  # total_alerts
    assert ">3<" in html   # unreviewed


def test_html_empty_digest():
    html = format_digest_html(_empty_digest())
    assert "<!DOCTYPE html>" in html
    assert ">0<" in html  # total_alerts = 0
