"""Tests for notification dispatcher, rate limiting, HTML templates, Slack channel,
retry logic, delivery tracking, and the test-all-channels endpoint."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Celery is not installed in the test environment; provide a minimal stub
# so that sentinel.notifications.tasks can be imported without error.
if "celery" not in sys.modules:
    _celery_stub = ModuleType("celery")

    class _FakeCelery:
        def __init__(self, *a, **kw):
            self.conf = MagicMock()

        def task(self, *a, **kw):
            def decorator(fn):
                fn.delay = MagicMock()
                return fn
            return decorator

    _celery_stub.Celery = _FakeCelery  # type: ignore[attr-defined]
    sys.modules["celery"] = _celery_stub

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


def test_slack_not_rate_limited():
    """Slack channel should not be rate-limited by the dispatcher."""
    dispatcher = NotificationDispatcher()
    assert dispatcher.should_rate_limit(user_id=1, channel="slack", alert_type="intrusion") is False
    assert dispatcher.should_rate_limit(user_id=1, channel="slack", alert_type="intrusion") is False


def test_slack_channel_included_in_routing():
    """Slack should be routed like any other enabled channel."""
    dispatcher = NotificationDispatcher()
    prefs = {
        "email": {"enabled": True},
        "slack": {"enabled": True},
        "sms": {"enabled": False},
    }
    channels = dispatcher.get_channels("critical", prefs)
    assert "slack" in channels
    assert "email" in channels
    assert "sms" not in channels


# --- Slack channel send tests ---

class TestSlackChannel:
    """Tests for the Slack notification channel."""

    def test_build_slack_payload_basic(self):
        from sentinel.notifications.slack import _build_slack_payload

        payload = _build_slack_payload(
            text="Test alert",
            severity="critical",
        )
        assert payload["text"] == "Test alert"
        assert len(payload["attachments"]) == 1
        assert payload["attachments"][0]["color"] == "#dc2626"
        assert len(payload["attachments"][0]["blocks"]) >= 1

    def test_build_slack_payload_with_camera(self):
        from sentinel.notifications.slack import _build_slack_payload

        ts = datetime(2025, 6, 15, 12, 0, 0, tzinfo=timezone.utc)
        payload = _build_slack_payload(
            text="Intrusion detected",
            severity="high",
            camera_name="Front Door",
            timestamp=ts,
        )
        # Should have a context block with camera and time
        blocks = payload["attachments"][0]["blocks"]
        context_block = [b for b in blocks if b["type"] == "context"]
        assert len(context_block) == 1
        elements = context_block[0]["elements"]
        camera_found = any("Front Door" in e.get("text", "") for e in elements)
        time_found = any("2025-06-15" in e.get("text", "") for e in elements)
        assert camera_found
        assert time_found

    def test_build_slack_payload_severity_colors(self):
        from sentinel.notifications.slack import _build_slack_payload, _SEVERITY_COLORS

        for severity, expected_color in _SEVERITY_COLORS.items():
            payload = _build_slack_payload(text="test", severity=severity)
            assert payload["attachments"][0]["color"] == expected_color

    def test_build_slack_payload_unknown_severity(self):
        from sentinel.notifications.slack import _build_slack_payload

        payload = _build_slack_payload(text="test", severity="unknown")
        # Should fall back to default gray
        assert payload["attachments"][0]["color"] == "#6b7280"

    @pytest.mark.asyncio
    async def test_send_slack_alert_success(self):
        from sentinel.notifications.slack import send_slack_alert

        with patch("sentinel.notifications.slack.httpx.AsyncClient") as mock_client_cls:
            mock_response = AsyncMock()
            mock_response.status_code = 200
            mock_response.text = "ok"

            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await send_slack_alert(
                webhook_url="https://hooks.slack.com/services/T0/B0/xxx",
                text="Test alert",
                severity="high",
            )
            assert result is True
            mock_client.post.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_slack_alert_failure(self):
        from sentinel.notifications.slack import send_slack_alert

        with patch("sentinel.notifications.slack.httpx.AsyncClient") as mock_client_cls:
            mock_response = AsyncMock()
            mock_response.status_code = 403
            mock_response.text = "invalid_token"

            mock_client = AsyncMock()
            mock_client.post = AsyncMock(return_value=mock_response)
            mock_client.__aenter__ = AsyncMock(return_value=mock_client)
            mock_client.__aexit__ = AsyncMock(return_value=False)
            mock_client_cls.return_value = mock_client

            result = await send_slack_alert(
                webhook_url="https://hooks.slack.com/services/bad",
                text="Test alert",
            )
            assert result is False

    @pytest.mark.asyncio
    async def test_send_slack_alert_exception(self):
        from sentinel.notifications.slack import send_slack_alert

        with patch("sentinel.notifications.slack.httpx.AsyncClient") as mock_client_cls:
            mock_client_cls.side_effect = Exception("Connection refused")

            result = await send_slack_alert(
                webhook_url="https://hooks.slack.com/services/T0/B0/xxx",
                text="Test alert",
            )
            assert result is False


# --- Retry logic and delivery tracking tests ---

class TestRetryAndTracking:
    """Tests for notification retry logic with exponential backoff."""

    @pytest.mark.asyncio
    async def test_dispatch_with_tracking_success_first_try(self):
        from sentinel.notifications.tasks import dispatch_with_tracking

        with patch("sentinel.notifications.tasks._dispatch", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = True

            result = await dispatch_with_tracking(
                channel="email",
                message="Test",
                channel_config={"to_email": "a@b.com", "smtp_host": "h", "smtp_user": "u", "smtp_password": "p"},
            )
            assert result["delivery_status"] == "delivered"
            assert result["retry_count"] == 0
            assert result["last_error"] is None
            assert mock_dispatch.call_count == 1

    @pytest.mark.asyncio
    async def test_dispatch_with_tracking_retries_then_succeeds(self):
        from sentinel.notifications.tasks import dispatch_with_tracking

        call_count = 0

        async def flaky_dispatch(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count < 3:
                raise RuntimeError("Temporary failure")
            return True

        with patch("sentinel.notifications.tasks._dispatch", side_effect=flaky_dispatch):
            result = await dispatch_with_tracking(
                channel="telegram",
                message="Test",
                channel_config={"chat_id": "123", "bot_token": "tok"},
                max_retries=3,
                base_delay=0.01,  # Very short delays for testing
            )
            assert result["delivery_status"] == "delivered"
            assert result["retry_count"] == 2  # Failed twice, succeeded on third
            assert result["last_error"] is None

    @pytest.mark.asyncio
    async def test_dispatch_with_tracking_exhausts_retries(self):
        from sentinel.notifications.tasks import dispatch_with_tracking

        with patch("sentinel.notifications.tasks._dispatch", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.side_effect = RuntimeError("Permanent failure")

            result = await dispatch_with_tracking(
                channel="sms",
                message="Test",
                channel_config={"to_number": "+1", "account_sid": "s", "auth_token": "t", "from_number": "+2"},
                max_retries=2,
                base_delay=0.01,
            )
            assert result["delivery_status"] == "failed"
            assert result["retry_count"] == 2
            assert "Permanent failure" in result["last_error"]
            # 1 initial + 2 retries = 3 total attempts
            assert mock_dispatch.call_count == 3

    @pytest.mark.asyncio
    async def test_dispatch_with_tracking_channel_returns_false(self):
        """When a channel returns False (soft failure), it should still retry."""
        from sentinel.notifications.tasks import dispatch_with_tracking

        with patch("sentinel.notifications.tasks._dispatch", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = False

            result = await dispatch_with_tracking(
                channel="email",
                message="Test",
                channel_config={"to_email": "a@b.com", "smtp_host": "h", "smtp_user": "u", "smtp_password": "p"},
                max_retries=1,
                base_delay=0.01,
            )
            assert result["delivery_status"] == "failed"
            assert result["retry_count"] == 1
            assert mock_dispatch.call_count == 2

    @pytest.mark.asyncio
    async def test_dispatch_slack_channel(self):
        """The _dispatch function should route to the Slack handler."""
        from sentinel.notifications.tasks import _dispatch

        with patch("sentinel.notifications.slack.send_slack_alert", new_callable=AsyncMock) as mock_slack:
            mock_slack.return_value = True

            result = await _dispatch(
                channel="slack",
                message="Test alert",
                config={"webhook_url": "https://hooks.slack.com/test"},
                thumbnail_path=None,
                clip_path=None,
            )
            assert result is True
            mock_slack.assert_called_once_with(
                webhook_url="https://hooks.slack.com/test",
                text="Test alert",
                severity=None,
                camera_name=None,
            )

    @pytest.mark.asyncio
    async def test_dispatch_unknown_channel_returns_false(self):
        from sentinel.notifications.tasks import _dispatch

        result = await _dispatch(
            channel="carrier_pigeon",
            message="Test",
            config={},
            thumbnail_path=None,
            clip_path=None,
        )
        assert result is False


# --- AlertNotification model tests ---

class TestAlertNotificationModel:
    """Tests for the AlertNotification model delivery tracking fields."""

    def test_alert_notification_has_delivery_fields(self):
        """Verify the AlertNotification model has delivery_status, retry_count, last_error."""
        from sentinel.models.alert import AlertNotification
        columns = {c.name for c in AlertNotification.__table__.columns}
        assert "delivery_status" in columns
        assert "retry_count" in columns
        assert "last_error" in columns

    def test_alert_notification_delivery_column_defaults(self):
        """Verify column defaults for delivery tracking fields."""
        from sentinel.models.alert import AlertNotification
        table = AlertNotification.__table__
        delivery_status_col = table.c.delivery_status
        retry_count_col = table.c.retry_count
        last_error_col = table.c.last_error
        assert delivery_status_col.default.arg == "pending"
        assert retry_count_col.default.arg == 0
        assert last_error_col.nullable is True


# --- Test-all-channels endpoint tests ---

class TestNotificationTestEndpoint:
    """Tests for the POST /api/settings/notifications/test endpoint."""

    @pytest.mark.asyncio
    async def test_test_all_channels_no_channels_configured(self, authed_client):
        """Should return 400 when no channels are enabled."""
        resp = await authed_client.post("/api/settings/notifications/test")
        assert resp.status_code == 400
        assert "No notification channels" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_test_all_channels_with_enabled_channel(self, authed_client):
        """Should test all enabled channels and return results."""
        # First enable a channel
        with patch("sentinel.api.settings._send_audit_notification"):
            await authed_client.put("/api/settings/notifications", json={
                "slack": {
                    "enabled": True,
                    "webhook_url": "https://hooks.slack.com/services/T0/B0/xxx",
                },
            })

        # Mock the dispatch so we don't make real HTTP calls
        with patch("sentinel.notifications.tasks._dispatch", new_callable=AsyncMock) as mock_dispatch:
            mock_dispatch.return_value = True

            resp = await authed_client.post("/api/settings/notifications/test")
            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "completed"
            assert data["channels_tested"] == 1
            assert len(data["results"]) == 1
            assert data["results"][0]["channel"] == "slack"
            assert data["results"][0]["delivery_status"] == "delivered"

    @pytest.mark.asyncio
    async def test_test_single_channel_not_configured(self, authed_client):
        """Should return 400 for unconfigured channel."""
        resp = await authed_client.post("/api/settings/notifications/test/slack")
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_test_all_channels_viewer_denied(self, viewer_client):
        """Viewer role should be denied write access to test notifications."""
        viewer, _ = viewer_client
        resp = await viewer.post("/api/settings/notifications/test")
        assert resp.status_code == 403
