"""Early Warning notification text and outbox rows.

* Text uses catalog display labels ("Knife-like object near hand",
  "Person down — welfare check", ...), never raw percentages, never identity,
  and never a banned word (asserted at format time).
* Pattern alerts notify on every enabled channel of each active user (the
  generic dispatcher drops ``low``; a calibrated early warning notifies at
  ``low`` by design). The hourly per-user/channel budget applies, except
  welfare and critical, which bypass it up to
  ``catalog.BUDGET_BYPASS_CAP_PER_CAMERA_HOUR`` alerts per camera-hour.
* An escalation re-notifies: existing outbox rows for that alert are reset to
  pending (the outbox is unique per alert/user/channel).
* Settings changes notify the tenant's owners via an ``info`` Alert of type
  ``pattern_settings`` (rendered by the same formatter).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from html import escape

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.alert import Alert, AlertNotification
from sentinel.models.user import User
from sentinel.notifications.preferences import decrypt_preferences
from sentinel.patterns import catalog

logger = logging.getLogger("sentinel.patterns.notify")

SETTINGS_ALERT_TYPE = "pattern_settings"
DEFAULT_HOURLY_BUDGET = 60

STAGE_LABELS: dict[str, str] = {
    catalog.STAGE_EARLY_WARNING: "Early warning (watch live)",
    catalog.STAGE_ALERT: "Alert (verify on live view)",
    catalog.STAGE_CRITICAL: "Critical (verify on live view)",
    catalog.STAGE_WELFARE: "Welfare check",
    catalog.STAGE_INFO: "Info",
}

_BANNED = re.compile(r"\b(" + "|".join(catalog.BANNED_WORDS) + r")\b", re.IGNORECASE)


class BannedWordError(ValueError):
    pass


def assert_clean(text: str) -> str:
    """Raise if operator-facing pattern text contains a banned word."""
    match = _BANNED.search(text)
    if match:
        raise BannedWordError(f"banned word in pattern copy: {match.group(0)!r}")
    return text


def handles(alert_type: str | None) -> bool:
    return catalog.is_pattern_alert_type(alert_type) or alert_type == SETTINGS_ALERT_TYPE


def _when(timestamp: datetime | None) -> str:
    timestamp = timestamp or datetime.now(timezone.utc)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _lines(alert: Alert, camera_name: str) -> tuple[str, list[tuple[str, str]], str]:
    meta = alert.metadata_ or {}
    if alert.alert_type == SETTINGS_ALERT_TYPE:
        title = "Sentinel Early Warning: settings changed"
        rows = [
            ("Camera", camera_name),
            ("Change", str(meta.get("summary") or "settings updated")),
            ("By", str(meta.get("changed_by_role") or "a user")),
            ("Time", _when(alert.created_at)),
        ]
        return title, rows, "Review the Early Warning settings if you did not expect this change."
    pattern = str(meta.get("pattern") or alert.alert_type.split(":", 1)[-1])
    stage = str(meta.get("stage") or "")
    label = catalog.display_label(pattern)
    if meta.get("delayed"):
        label += " (delayed)"
    rows = [
        ("Event", label),
        ("Stage", STAGE_LABELS.get(stage, stage.replace("_", " "))),
        ("Camera", camera_name),
        ("Time", _when(alert.created_at)),
    ]
    if int(meta.get("escalations") or 0) > 0:
        rows.append(("Update", "Escalated from an earlier event on this camera"))
    note = (
        "Uncalibrated event score; check the live view before acting. " + catalog.SOP_FOOTER
        if not meta.get("calibrated")
        else "Check the live view before acting. " + catalog.SOP_FOOTER
    )
    return "Sentinel Early Warning", rows, note


def format_pattern_message(alert: Alert, camera_name: str) -> str:
    title, rows, note = _lines(alert, camera_name)
    text = "\n".join([title, *(f"{k}: {v}" for k, v in rows), note])
    return assert_clean(text)


def format_pattern_html(alert: Alert, camera_name: str, thumbnail_cid: str | None = None) -> str:
    title, rows, note = _lines(alert, camera_name)
    assert_clean(" ".join([title, note, *(f"{k} {v}" for k, v in rows)]))
    body = "".join(
        f'<tr><td style="padding:6px 0;color:#6b7280;width:100px;">{escape(k)}</td>'
        f'<td style="padding:6px 0;font-weight:600;">{escape(v)}</td></tr>'
        for k, v in rows
    )
    thumb = (
        f'<img src="cid:{escape(thumbnail_cid, quote=True)}" alt="Event thumbnail" style="max-width:100%;">'
        if thumbnail_cid
        else ""
    )
    return (
        "<!DOCTYPE html><html><body style=\"font-family:sans-serif;background:#f3f4f6;padding:20px;\">"
        "<div style=\"max-width:480px;margin:0 auto;background:white;border-radius:12px;padding:24px;\">"
        f"<h2 style=\"margin:0 0 12px;font-size:18px;\">{escape(title)}</h2>"
        f"<table style=\"width:100%;border-collapse:collapse;font-size:14px;\">{body}</table>{thumb}"
        f"<p style=\"font-size:12px;color:#6b7280;\">{escape(note)}</p></div></body></html>"
    )


def _enabled_channels(preferences: dict) -> list[str]:
    return [name for name, cfg in preferences.items() if isinstance(cfg, dict) and cfg.get("enabled")]


def _budget(preferences: dict, channel: str) -> int:
    cfg = preferences.get(channel, {})
    value = cfg.get("hourly_budget", DEFAULT_HOURLY_BUDGET) if isinstance(cfg, dict) else DEFAULT_HOURLY_BUDGET
    return value if isinstance(value, int) else DEFAULT_HOURLY_BUDGET


async def bypass_count_last_hour(session: AsyncSession, camera_id: int, *, exclude_alert_id: int | None) -> int:
    """Welfare/critical pattern alerts on this camera that notified in the last hour."""
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    query = (
        select(func.count(func.distinct(Alert.id)))
        .join(AlertNotification, AlertNotification.alert_id == Alert.id)
        .where(
            Alert.camera_id == camera_id,
            Alert.alert_type.like("pattern:%"),
            (Alert.severity == "critical") | (Alert.alert_type == catalog.alert_type_for("person_down")),
            Alert.created_at >= since,
        )
    )
    if exclude_alert_id is not None:
        query = query.where(Alert.id != exclude_alert_id)
    return int((await session.execute(query)).scalar_one() or 0)


async def queue_pattern_notifications(
    session: AsyncSession,
    alert: Alert,
    *,
    stage: str,
    renotify: bool = False,
    notifications_enabled: bool = True,
) -> int:
    """Add (or reset, on escalation) outbox rows inside the caller's transaction."""
    if not notifications_enabled:
        return 0
    users = (
        await session.execute(
            select(User).where(User.tenant_id == alert.tenant_id, User.is_active.is_(True))
        )
    ).scalars().all()
    if not users:
        return 0
    bypass = False
    if stage in catalog.BUDGET_BYPASS_STAGES and alert.camera_id is not None:
        used = await bypass_count_last_hour(session, alert.camera_id, exclude_alert_id=alert.id)
        bypass = used < catalog.BUDGET_BYPASS_CAP_PER_CAMERA_HOUR
    recent: dict[tuple[int, str], int] = {}
    if not bypass:
        rows = await session.execute(
            select(AlertNotification.user_id, AlertNotification.channel, func.count(AlertNotification.id))
            .join(Alert, Alert.id == AlertNotification.alert_id)
            .where(
                AlertNotification.user_id.in_([u.id for u in users]),
                Alert.created_at >= datetime.now(timezone.utc) - timedelta(hours=1),
                AlertNotification.delivery_status != "failed",
                AlertNotification.alert_id != alert.id,
            )
            .group_by(AlertNotification.user_id, AlertNotification.channel)
        )
        recent = {(r[0], r[1]): int(r[2]) for r in rows.all()}
    existing = {
        (n.user_id, n.channel): n
        for n in (
            await session.execute(select(AlertNotification).where(AlertNotification.alert_id == alert.id))
        ).scalars()
    }
    now = datetime.now(timezone.utc)
    queued = 0
    for user in users:
        preferences = decrypt_preferences(user.notification_prefs or {})
        for channel in _enabled_channels(preferences):
            if not bypass and recent.get((user.id, channel), 0) >= _budget(preferences, channel):
                logger.info("Pattern notification budget reached for user=%s channel=%s", user.id, channel)
                continue
            row = existing.get((user.id, channel))
            if row is not None:
                if not renotify:
                    continue
                row.status, row.delivery_status = "queued", "pending"
                row.retry_count, row.next_attempt_at, row.last_error, row.sent_at = 0, now, None, None
            else:
                session.add(
                    AlertNotification(
                        alert_id=alert.id, user_id=user.id, channel=channel, status="queued",
                        delivery_status="pending", next_attempt_at=now,
                    )
                )
            queued += 1
    return queued


async def notify_owners_of_settings_change(
    session: AsyncSession,
    *,
    tenant_id: int,
    camera_id: int | None,
    actor: User,
    summary: str,
) -> Alert:
    """Record an ``info`` settings alert and queue it for every active owner."""
    alert = Alert(
        tenant_id=tenant_id,
        camera_id=camera_id,
        alert_type=SETTINGS_ALERT_TYPE,
        severity="info",
        confidence=1.0,
        bbox=None,
        metadata_={"kind": "settings_change", "summary": assert_clean(summary)[:300],
                   "changed_by_role": actor.role, "changed_by": actor.id},
        created_at=datetime.now(timezone.utc),
    )
    session.add(alert)
    await session.flush()
    owners = (
        await session.execute(
            select(User).where(User.tenant_id == tenant_id, User.role == "owner", User.is_active.is_(True))
        )
    ).scalars().all()
    now = datetime.now(timezone.utc)
    for owner in owners:
        for channel in _enabled_channels(decrypt_preferences(owner.notification_prefs or {})):
            session.add(
                AlertNotification(alert_id=alert.id, user_id=owner.id, channel=channel, status="queued",
                                  delivery_status="pending", next_attempt_at=now)
            )
    return alert
