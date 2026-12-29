from __future__ import annotations

import logging
from typing import Protocol

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)


class ManagerNotifier(Protocol):
    async def send_manager_notification(
        self, chat_id: int, text: str, card_url: str | None, lead_id: str
    ) -> int | None: ...

    async def send_manager_message(self, chat_id: int, text: str) -> int | None: ...

    async def edit_manager_notification(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        lead_id: str | None = None,
        show_finish_button: bool = False,
    ) -> bool: ...

    async def send_client_message(self, client_chat_id: int, text: str) -> bool: ...


class TelegramNotifier:
    def __init__(self, bot: Bot, chat_ids: list[int]):
        self.bot = bot
        self.chat_ids = chat_ids

    async def send_manager_notification(
        self, chat_id: int, text: str, card_url: str | None, lead_id: str
    ) -> int | None:
        buttons = [InlineKeyboardButton(text="Взять в работу", callback_data=f"take:{lead_id}")]
        if card_url:
            buttons.append(InlineKeyboardButton(text="Карточка Trello", url=card_url))
        markup = InlineKeyboardMarkup(inline_keyboard=[buttons])
        try:
            message = await self.bot.send_message(
                chat_id=chat_id, text=text[:4000], reply_markup=markup
            )
            return int(message.message_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to notify manager chat %s: %s", chat_id, type(exc).__name__)
            return None

    async def send_manager_message(self, chat_id: int, text: str) -> int | None:
        try:
            message = await self.bot.send_message(chat_id=chat_id, text=text[:4000])
            return int(message.message_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to send manager message to chat %s: %s", chat_id, type(exc).__name__)
            return None

    async def edit_manager_notification(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        lead_id: str | None = None,
        show_finish_button: bool = False,
    ) -> bool:
        markup = None
        if show_finish_button and lead_id:
            markup = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="Завершить диалог", callback_data=f"finish:{lead_id}")]
                ]
            )
        try:
            await self.bot.edit_message_text(
                chat_id=chat_id, message_id=message_id, text=text[:4000], reply_markup=markup
            )
            if not show_finish_button:
                try:
                    await self.bot.edit_message_reply_markup(
                        chat_id=chat_id, message_id=message_id, reply_markup=None
                    )
                except Exception:  # noqa: BLE001
                    pass
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "Failed to edit manager notification in chat %s: %s", chat_id, type(exc).__name__
            )
            return False

    async def send_client_message(self, client_chat_id: int, text: str) -> bool:
        try:
            await self.bot.send_message(chat_id=client_chat_id, text=text[:4000])
            return True
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to send client message to chat %s: %s", client_chat_id, type(exc).__name__)
            return False
