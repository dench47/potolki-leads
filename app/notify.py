from __future__ import annotations

import logging
from typing import Protocol

from aiogram import Bot

logger = logging.getLogger(__name__)


class ManagerNotifier(Protocol):
    async def notify_manager(self, text: str, card_url: str | None = None) -> bool: ...


class TelegramNotifier:
    def __init__(self, bot: Bot, chat_ids: list[int]):
        self.bot = bot
        self.chat_ids = chat_ids

    async def notify_manager(self, text: str, card_url: str | None = None) -> bool:
        if not self.chat_ids:
            logger.error("MANAGER_CHAT_ID is not configured; manager notification skipped")
            return False
        sent_any = False
        for chat_id in self.chat_ids:
            try:
                await self.bot.send_message(chat_id=chat_id, text=text[:4000])
                sent_any = True
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to notify manager chat %s: %s", chat_id, type(exc).__name__)
        return sent_any
