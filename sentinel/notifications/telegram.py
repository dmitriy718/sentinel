"""Telegram notification channel."""

from __future__ import annotations

import logging
from pathlib import Path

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

        if clip_path and Path(clip_path).exists():
            with open(clip_path, "rb") as video:
                await bot.send_video(chat_id=chat_id, video=video, caption=text[:1024])
        elif thumbnail_path and Path(thumbnail_path).exists():
            with open(thumbnail_path, "rb") as photo:
                await bot.send_photo(chat_id=chat_id, photo=photo, caption=text[:1024])
        else:
            await bot.send_message(chat_id=chat_id, text=text)

        logger.info(f"Telegram sent to {chat_id}")
        return True
    except Exception as e:
        logger.error(f"Telegram send failed: {e}")
        return False
