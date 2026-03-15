"""Tests for notification dispatcher, rate limiting, and HTML templates."""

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


def test_route_medium_returns_channels():
    """Medium severity returns channels (caller handles delay)."""
    dispatcher = NotificationDispatcher()
    prefs = {"email": {"enabled": True}, "telegram": {"enabled": True}}
    channels = dispatcher.get_channels("medium", prefs)
    assert set(channels) == {"email", "telegram"}


def test_medium_is_delayed():
    dispatcher = NotificationDispatcher()
    assert dispatcher.is_delayed("medium") is True
    assert dispatcher.is_delayed("high") is False
    assert dispatcher.is_delayed("critical") is False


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


def test_format_message_with_clip_url():
    dispatcher = NotificationDispatcher()
    msg = dispatcher.format_message(
        alert_type="weapon",
        severity="critical",
        camera_name="Lobby",
        confidence=0.95,
        clip_url="https://sentinel.local:8443/clips/1/1/abc.mp4",
    )
    assert "https://sentinel.local:8443/clips/1/1/abc.mp4" in msg


def test_format_html_email():
    dispatcher = NotificationDispatcher()
    html = dispatcher.format_html_email(
        alert_type="intrusion",
        severity="high",
        camera_name="Front Door",
        confidence=0.92,
    )
    assert "<!DOCTYPE html>" in html
    assert "Intrusion" in html
    assert "Front Door" in html
    assert "#ea580c" in html  # high severity color


def test_format_html_email_with_thumbnail():
    dispatcher = NotificationDispatcher()
    html = dispatcher.format_html_email(
        alert_type="weapon",
        severity="critical",
        camera_name="Entrance",
        confidence=0.98,
        thumbnail_cid="alert-thumbnail",
    )
    assert "cid:alert-thumbnail" in html


def test_format_html_email_with_clip_url():
    dispatcher = NotificationDispatcher()
    html = dispatcher.format_html_email(
        alert_type="loiter",
        severity="medium",
        camera_name="Parking",
        confidence=0.75,
        clip_url="https://example.com/clip.mp4",
    )
    assert "View Clip" in html
    assert "https://example.com/clip.mp4" in html


def test_sms_rate_limiting():
    dispatcher = NotificationDispatcher(sms_cooldown_s=60.0)

    # First SMS should not be rate-limited
    assert dispatcher.should_rate_limit(user_id=1, channel="sms", alert_type="intrusion") is False
    # Second SMS within cooldown should be rate-limited
    assert dispatcher.should_rate_limit(user_id=1, channel="sms", alert_type="intrusion") is True


def test_sms_rate_limiting_different_types():
    dispatcher = NotificationDispatcher(sms_cooldown_s=60.0)

    assert dispatcher.should_rate_limit(user_id=1, channel="sms", alert_type="intrusion") is False
    # Different alert type is not rate-limited
    assert dispatcher.should_rate_limit(user_id=1, channel="sms", alert_type="weapon") is False


def test_email_not_rate_limited():
    dispatcher = NotificationDispatcher()

    # Email is never rate-limited by the dispatcher
    assert dispatcher.should_rate_limit(user_id=1, channel="email", alert_type="intrusion") is False
    assert dispatcher.should_rate_limit(user_id=1, channel="email", alert_type="intrusion") is False


def test_telegram_not_rate_limited():
    dispatcher = NotificationDispatcher()
    assert dispatcher.should_rate_limit(user_id=1, channel="telegram", alert_type="intrusion") is False
    assert dispatcher.should_rate_limit(user_id=1, channel="telegram", alert_type="intrusion") is False
