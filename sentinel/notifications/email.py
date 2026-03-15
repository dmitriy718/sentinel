"""Email notification channel via SMTP."""

from __future__ import annotations

import logging
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import aiosmtplib

logger = logging.getLogger("sentinel.notifications.email")


async def send_email_alert(
    to_email: str,
    subject: str,
    body_text: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    from_email: str | None = None,
    thumbnail_path: str | None = None,
    use_tls: bool = True,
) -> bool:
    """Send an alert email with optional thumbnail attachment."""
    if from_email is None:
        from_email = smtp_user

    msg = MIMEMultipart()
    msg["From"] = from_email
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.attach(MIMEText(body_text, "plain"))

    if thumbnail_path and Path(thumbnail_path).exists():
        with open(thumbnail_path, "rb") as f:
            img = MIMEImage(f.read())
            img.add_header("Content-Disposition", "attachment", filename="alert.jpg")
            msg.attach(img)

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp_host,
            port=smtp_port,
            username=smtp_user,
            password=smtp_password,
            use_tls=use_tls,
        )
        logger.info(f"Email sent to {to_email}")
        return True
    except Exception as e:
        logger.error(f"Email send failed: {e}")
        return False
