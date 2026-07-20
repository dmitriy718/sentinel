"""Telegram notification channel."""

from __future__ import annotations

import logging

from sentinel.notifications.media import resolve_attachment

logger = logging.getLogger("sentinel.notifications.telegram")


async def send_telegram_alert(
    chat_id: str,
    text: str,
    bot_token: str,
    thumbnail_path: str | None = None,
    clip_path: str | None = None,
) -> bool:
    """Send a Telegram alert with optional photo/video."""
    try:
        from telegram import Bot

        bot = Bot(token=bot_token)

        clip = resolve_attachment(
            clip_path,
            max_bytes=50 * 1024 * 1024,
            suffixes={".mp4"},
        )
        thumbnail = resolve_attachment(
            thumbnail_path,
            max_bytes=10 * 1024 * 1024,
            suffixes={".jpg", ".jpeg", ".png", ".webp"},
        )
        if clip:
            with clip.open("rb") as video:
                await bot.send_video(chat_id=chat_id, video=video, caption=text[:1024])
        elif thumbnail:
            with thumbnail.open("rb") as photo:
                await bot.send_photo(chat_id=chat_id, photo=photo, caption=text[:1024])
        else:
            await bot.send_message(chat_id=chat_id, text=text)

        logger.info("Telegram notification sent")
        return True
    except Exception as exc:
        logger.error("Telegram send failed: %s", exc)
        return False
