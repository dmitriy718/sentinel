"""Telegram notification channel."""

from __future__ import annotations

import asyncio
import logging

from sentinel.notifications.media import resolve_attachment

logger = logging.getLogger("sentinel.notifications.telegram")
_TELEGRAM_REQUEST_TIMEOUT_S = 30.0
_MAX_TELEGRAM_TEXT_LEN = 4096


async def send_telegram_alert(
    chat_id: str,
    text: str,
    bot_token: str,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
    *,
    tenant_id: int | None = None,
) -> bool:
    """Send a Telegram alert with optional photo/video."""
    try:
        from telegram import Bot

        bot = Bot(token=bot_token)
        safe_text = text[:_MAX_TELEGRAM_TEXT_LEN]

        clip = (
            resolve_attachment(
                clip_path,
                tenant_id=tenant_id,
                max_bytes=50 * 1024 * 1024,
                suffixes={".mp4"},
            )
            if tenant_id is not None
            else None
        )
        thumbnail = (
            resolve_attachment(
                thumbnail_path,
                tenant_id=tenant_id,
                max_bytes=10 * 1024 * 1024,
                suffixes={".jpg", ".jpeg", ".png", ".webp"},
            )
            if tenant_id is not None
            else None
        )
        if clip:
            with clip.open("rb") as video:
                await asyncio.wait_for(
                    bot.send_video(chat_id=chat_id, video=video, caption=safe_text[:1024]),
                    timeout=_TELEGRAM_REQUEST_TIMEOUT_S,
                )
        elif thumbnail:
            with thumbnail.open("rb") as photo:
                await asyncio.wait_for(
                    bot.send_photo(chat_id=chat_id, photo=photo, caption=safe_text[:1024]),
                    timeout=_TELEGRAM_REQUEST_TIMEOUT_S,
                )
        else:
            await asyncio.wait_for(
                bot.send_message(chat_id=chat_id, text=safe_text),
                timeout=_TELEGRAM_REQUEST_TIMEOUT_S,
            )

        logger.info("Telegram notification sent")
        return True
    except Exception as exc:
        logger.error("Telegram send failed: %s", type(exc).__name__)
        return False
