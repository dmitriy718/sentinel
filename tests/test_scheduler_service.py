"""Tests for scheduler service _time_in_range() logic."""

import pytest
from sentinel.services.scheduler import _time_in_range


# --- Normal range (start < end) ---

def test_normal_range_within():
    assert _time_in_range("08:00", "18:00", "12:00") is True


def test_normal_range_at_start_inclusive():
    assert _time_in_range("08:00", "18:00", "08:00") is True


def test_normal_range_at_end_exclusive():
    assert _time_in_range("08:00", "18:00", "18:00") is False


def test_normal_range_before_start():
    assert _time_in_range("08:00", "18:00", "07:59") is False


# --- Overnight range (start > end, e.g. 22:00-06:00) ---

def test_overnight_range_evening():
    assert _time_in_range("22:00", "06:00", "23:30") is True


def test_overnight_range_morning():
    assert _time_in_range("22:00", "06:00", "03:00") is True


def test_overnight_range_outside():
    assert _time_in_range("22:00", "06:00", "12:00") is False


def test_overnight_range_boundary_end():
    assert _time_in_range("22:00", "06:00", "06:00") is False
