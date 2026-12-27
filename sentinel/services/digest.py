"""Daily digest generator — aggregates yesterday's activity into a summary report."""

from __future__ import annotations

import html
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.alert import Alert
from sentinel.models.camera import Camera

logger = logging.getLogger("sentinel.services.digest")


async def generate_digest(
    tenant_id: int,
    session: AsyncSession,
    hours: int = 24,
) -> dict[str, Any]:
    """Generate a daily digest summary for the given tenant.

    Returns a dictionary with aggregated stats suitable for formatting
    into email/Telegram messages.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)

    # Total alerts by severity
    severity_result = await session.execute(
        select(Alert.severity, func.count(Alert.id))
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= cutoff)
        .group_by(Alert.severity)
    )
    alerts_by_severity = {row[0]: row[1] for row in severity_result.all()}

    # Total alerts by type
    type_result = await session.execute(
        select(Alert.alert_type, func.count(Alert.id))
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= cutoff)
        .group_by(Alert.alert_type)
    )
    alerts_by_type = {row[0]: row[1] for row in type_result.all()}

    # Alerts by camera
    camera_result = await session.execute(
        select(Alert.camera_id, func.count(Alert.id))
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= cutoff)
        .group_by(Alert.camera_id)
    )
    alerts_by_camera = {row[0]: row[1] for row in camera_result.all()}

    # Busiest hour
    bind = session.get_bind()
    hour_expr = (
        func.extract("hour", Alert.created_at)
        if bind is not None and bind.dialect.name == "postgresql"
        else func.strftime("%H", Alert.created_at)
    )
    hour_result = await session.execute(
        select(
            hour_expr.label("hour"),
            func.count(Alert.id).label("count"),
        )
        .where(Alert.tenant_id == tenant_id, Alert.created_at >= cutoff)
        .group_by("hour")
        .order_by(func.count(Alert.id).desc())
        .limit(1)
    )
    busiest_hour_row = hour_result.first()
    busiest_hour = (
        {"hour": int(busiest_hour_row[0]), "count": busiest_hour_row[1]}
        if busiest_hour_row and busiest_hour_row[0] is not None
        else None
    )

    # Camera count (only active, non-deleted cameras)
    cam_result = await session.execute(
        select(func.count(Camera.id)).where(
            Camera.tenant_id == tenant_id,
            Camera.deleted_at.is_(None),
            Camera.is_enabled.is_(True),
        )
    )
    total_cameras = cam_result.scalar() or 0

    # Unreviewed alerts
    unreviewed_result = await session.execute(
        select(func.count(Alert.id)).where(
            Alert.tenant_id == tenant_id,
            Alert.created_at >= cutoff,
            Alert.status == "new",
        )
    )
    unreviewed = unreviewed_result.scalar() or 0

    total_alerts = sum(alerts_by_severity.values())

    return {
        "period_hours": hours,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_alerts": total_alerts,
        "unreviewed_alerts": unreviewed,
        "alerts_by_severity": alerts_by_severity,
        "alerts_by_type": alerts_by_type,
        "alerts_by_camera": alerts_by_camera,
        "busiest_hour": busiest_hour,
        "total_cameras": total_cameras,
    }


def format_digest_text(digest: dict[str, Any]) -> str:
    """Format digest data into a human-readable text message."""
    lines = [
        "📊 Sentinel Daily Digest",
        f"Period: Last {digest['period_hours']} hours",
        "",
        f"Total Alerts: {digest['total_alerts']}",
        f"Unreviewed: {digest['unreviewed_alerts']}",
    ]

    if digest["alerts_by_severity"]:
        lines.append("")
        lines.append("By Severity:")
        for sev, count in sorted(digest["alerts_by_severity"].items()):
            emoji = {"critical": "🚨", "high": "⚠️", "medium": "📋", "low": "ℹ️"}.get(
                sev, "📊"
            )
            lines.append(f"  {emoji} {sev.title()}: {count}")

    if digest["alerts_by_type"]:
        lines.append("")
        lines.append("By Type:")
        for atype, count in sorted(
            digest["alerts_by_type"].items(), key=lambda x: x[1], reverse=True
        ):
            lines.append(f"  • {atype.replace('_', ' ').title()}: {count}")

    if digest["busiest_hour"]:
        h = digest["busiest_hour"]["hour"]
        c = digest["busiest_hour"]["count"]
        lines.append("")
        lines.append(f"Busiest Hour: {h:02d}:00-{h+1:02d}:00 ({c} alerts)")

    lines.append("")
    lines.append(f"Cameras Active: {digest['total_cameras']}")
    lines.append("")
    lines.append("— Sentinel AI by Horizon Services")

    return "\n".join(lines)


def format_digest_html(digest: dict[str, Any]) -> str:
    """Format digest data into an HTML email body."""
    esc = lambda value: html.escape(str(value), quote=True)  # noqa: E731
    severity_rows = ""
    for sev, count in sorted(digest.get("alerts_by_severity", {}).items()):
        color = {
            "critical": "#dc2626",
            "high": "#ea580c",
            "medium": "#ca8a04",
            "low": "#2563eb",
        }.get(sev, "#6b7280")
        severity_rows += f"""
        <tr>
            <td style="padding:6px 12px;"><span style="background:{color};color:white;padding:2px 8px;border-radius:10px;font-size:11px;">{esc(str(sev).upper())}</span></td>
            <td style="padding:6px 12px;font-weight:600;">{esc(count)}</td>
        </tr>"""

    type_rows = ""
    for atype, count in sorted(
        digest.get("alerts_by_type", {}).items(), key=lambda x: x[1], reverse=True
    ):
        type_rows += f"""
        <tr>
            <td style="padding:6px 12px;">{esc(str(atype).replace('_', ' ').title())}</td>
            <td style="padding:6px 12px;font-weight:600;">{esc(count)}</td>
        </tr>"""

    busiest = ""
    if digest.get("busiest_hour"):
        h = int(digest["busiest_hour"]["hour"])
        c = digest["busiest_hour"]["count"]
        busiest = f"""
        <div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:12px 16px;margin-top:16px;">
            <strong>Busiest Hour:</strong> {h:02d}:00–{h+1:02d}:00 ({esc(c)} alerts)
        </div>"""

    return f"""<!DOCTYPE html>
<html>
<body style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;margin:0;padding:20px;background:#f3f4f6;">
<div style="max-width:520px;margin:0 auto;background:white;border-radius:12px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,0.1);">
<div style="background:linear-gradient(135deg,#1e40af,#7c3aed);color:white;padding:20px 24px;">
<h2 style="margin:0;font-size:20px;">📊 Daily Digest</h2>
<p style="margin:4px 0 0;opacity:0.85;font-size:13px;">Last {esc(digest['period_hours'])} hours summary</p>
</div>
<div style="padding:24px;">
<div style="display:flex;gap:12px;margin-bottom:20px;">
<div style="flex:1;background:#f8fafc;border-radius:8px;padding:12px;text-align:center;">
<div style="font-size:24px;font-weight:700;color:#1e293b;">{esc(digest['total_alerts'])}</div>
<div style="font-size:11px;color:#64748b;margin-top:2px;">Total Alerts</div>
</div>
<div style="flex:1;background:#fef2f2;border-radius:8px;padding:12px;text-align:center;">
<div style="font-size:24px;font-weight:700;color:#dc2626;">{esc(digest['unreviewed_alerts'])}</div>
<div style="font-size:11px;color:#64748b;margin-top:2px;">Unreviewed</div>
</div>
<div style="flex:1;background:#f0f9ff;border-radius:8px;padding:12px;text-align:center;">
<div style="font-size:24px;font-weight:700;color:#2563eb;">{esc(digest['total_cameras'])}</div>
<div style="font-size:11px;color:#64748b;margin-top:2px;">Cameras</div>
</div>
</div>
<h3 style="font-size:14px;color:#475569;margin:16px 0 8px;">By Severity</h3>
<table style="width:100%;border-collapse:collapse;font-size:13px;">{severity_rows}</table>
<h3 style="font-size:14px;color:#475569;margin:16px 0 8px;">By Type</h3>
<table style="width:100%;border-collapse:collapse;font-size:13px;">{type_rows}</table>
{busiest}
</div>
<div style="padding:12px 24px;background:#f9fafb;text-align:center;font-size:12px;color:#9ca3af;">
Sentinel AI &mdash; Edge Surveillance &amp; Analytics by Horizon Services
</div>
</div>
</body>
</html>"""
