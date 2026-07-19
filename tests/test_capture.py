"""Tests for cross-platform camera capture helpers."""

import pytest

from sentinel.inference.capture import usb_camera_index


@pytest.mark.parametrize(
    ("source_uri", "expected"),
    [
        ("0", 0),
        ("12", 12),
        ("/dev/video0", 0),
        ("/dev/video12", 12),
    ],
)
def test_usb_camera_index(source_uri, expected):
    assert usb_camera_index(source_uri) == expected


def test_usb_camera_index_rejects_invalid_value():
    with pytest.raises(ValueError):
        usb_camera_index("../video0")
