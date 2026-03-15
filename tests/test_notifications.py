"""Tests for notification dispatcher and channel routing."""

from sentinel.notifications.dispatcher import NotificationDispatcher


def test_route_critical_all_channels():
    dispatcher = NotificationDispatcher()
    prefs = {
        "email": {"enabled": True},
        "sms": {"enabled": True},
        "telegram": {"enabled": True},
        "whatsapp": {"enabled": False},
    }
    channels = dispatcher.get_channels("critical", prefs)
    assert set(channels) == {"email", "sms", "telegram"}


def test_route_high_preferred_channels():
    dispatcher = NotificationDispatcher()
    prefs = {
        "email": {"enabled": True},
        "sms": {"enabled": False},
        "telegram": {"enabled": True},
        "whatsapp": {"enabled": False},
    }
    channels = dispatcher.get_channels("high", prefs)
    assert set(channels) == {"email", "telegram"}


def test_route_low_no_immediate():
    dispatcher = NotificationDispatcher()
    prefs = {"email": {"enabled": True}, "sms": {"enabled": True}}
    channels = dispatcher.get_channels("low", prefs)
    assert channels == []


def test_route_info_no_immediate():
    dispatcher = NotificationDispatcher()
    prefs = {"email": {"enabled": True}}
    channels = dispatcher.get_channels("info", prefs)
    assert channels == []


def test_format_alert_message():
    dispatcher = NotificationDispatcher()
    msg = dispatcher.format_message(
        alert_type="intrusion",
        severity="high",
        camera_name="Front Door",
        confidence=0.92,
    )
    assert "intrusion" in msg.lower()
    assert "Front Door" in msg
