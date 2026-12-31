from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path

from aiogram import F, Router
from aiogram.enums import ChatAction
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, ChatMemberUpdated, Message

from app.bot.voice import Transcriber
from app.config import Settings
from app.security import BLOCKED_MESSAGE
from app.services.engine import DialogueEngine

logger = logging.getLogger(__name__)

HELP_TEXT = (
    "Я помощник студии натяжных потолков. Приму заявку и передам её менеджеру.\n"
    "Напишите /start, чтобы оставить заявку. Можно писать текстом или голосовыми сообщениями."
)

MANAGER_HELP = (
    "Это чат менеджера. Сюда приходят новые заявки с кнопкой «Взять в работу».\n"
    "После взятия пишите ответы клиенту прямо в этот чат или отвечайте на сообщения клиента.\n"
    "/done - вернуть диалог боту."
)


def create_router(engine: DialogueEngine, transcriber: Transcriber, settings: Settings) -> Router:
    manager_ids = set(settings.manager_chat_ids)
    router = Router(name="potolki_leads")
    if manager_ids:
        router.message.filter(F.chat.type == "private", ~F.chat.id.in_(manager_ids))
    else:
        router.message.filter(F.chat.type == "private")

    async def safe_answer(message: Message, text: str) -> None:
        try:
            await message.answer(text[:4000])
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to send Telegram reply: %s", type(exc).__name__)

    async def typing_loop(chat_id: int, bot) -> None:
        try:
            while True:
                await bot.send_chat_action(chat_id, ChatAction.TYPING)
                await asyncio.sleep(4)
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            return

    @router.message(CommandStart())
    async def handle_start(message: Message) -> None:
        user = message.from_user
        if user is None:
            return
        if engine.is_blocked(user.id, user.username):
            await safe_answer(message, BLOCKED_MESSAGE)
            return
        try:
            _lead, reply = await engine.start_or_resume(user.id, user.username)
        except Exception as exc:  # noqa: BLE001
            logger.error("start handler error: %s", type(exc).__name__)
            reply = "Извините, произошла техническая ошибка. Попробуйте ещё раз через минуту."
        await safe_answer(message, reply)

    @router.message(Command("help"))
    async def handle_help(message: Message) -> None:
        user = message.from_user
        if user is not None and engine.is_blocked(user.id, user.username):
            await safe_answer(message, BLOCKED_MESSAGE)
            return
        await safe_answer(message, HELP_TEXT)

    @router.message(Command("new"))
    async def handle_new(message: Message) -> None:
        user = message.from_user
        if user is None:
            return
        if engine.is_blocked(user.id, user.username):
            await safe_answer(message, BLOCKED_MESSAGE)
            return
        try:
            _lead, reply = await engine.start_new(user.id, user.username)
        except Exception as exc:  # noqa: BLE001
            logger.error("new handler error: %s", type(exc).__name__)
            reply = "Извините, произошла техническая ошибка. Попробуйте ещё раз через минуту."
        await safe_answer(message, reply)

    @router.message(F.voice)
    async def handle_voice(message: Message) -> None:
        user = message.from_user
        if user is None or message.voice is None:
            return
        if engine.is_blocked(user.id, user.username):
            return
        if message.voice.file_size and message.voice.file_size > settings.max_voice_bytes:
            await safe_answer(message, "Голосовое сообщение слишком длинное. Напишите, пожалуйста, текстом.")
            return
        typing_task = asyncio.create_task(typing_loop(message.chat.id, message.bot))
        reply: str | None = None
        try:
            lead = engine.get_or_create_lead_for_user(user.id, user.username)
            file = await message.bot.get_file(message.voice.file_id)
            if not file.file_path:
                raise RuntimeError("Telegram returned empty file path")
            voices_dir = Path(settings.voices_dir)
            voices_dir.mkdir(parents=True, exist_ok=True)
            audio_path = voices_dir / f"{uuid.uuid4().hex}.ogg"
            try:
                await message.bot.download_file(file.file_path, destination=audio_path)
                voice_result = await transcriber.transcribe_detailed(audio_path)
            finally:
                audio_path.unlink(missing_ok=True)
            transcript = (voice_result.text or "").strip()
            if not transcript:
                reply = "Не удалось распознать голосовое сообщение. Напишите, пожалуйста, текстом."
            else:
                reply = await engine.handle_client_message(
                    lead.id,
                    transcript,
                    kind="voice",
                    event_id=f"tg:{user.id}:{message.message_id}",
                    alt_text=voice_result.alt_text,
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("voice handler error: %s", type(exc).__name__)
            reply = "Не получилось обработать голосовое. Напишите, пожалуйста, текстом или повторите чуть позже."
        finally:
            typing_task.cancel()
        if reply:
            await safe_answer(message, reply)

    @router.message(F.text)
    async def handle_text(message: Message) -> None:
        user = message.from_user
        if user is None or not message.text:
            return
        text = message.text.strip()
        if engine.is_blocked(user.id, user.username):
            if text.startswith("/"):
                await safe_answer(message, BLOCKED_MESSAGE)
            return
        if text.startswith("/"):
            await safe_answer(message, HELP_TEXT)
            return
        reply: str | None = None
        try:
            await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
            lead = engine.get_or_create_lead_for_user(user.id, user.username)
            reply = await engine.handle_client_message(
                lead.id,
                text,
                kind="text",
                event_id=f"tg:{user.id}:{message.message_id}",
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("text handler error: %s", type(exc).__name__)
            reply = "Извините, произошла техническая ошибка. Попробуйте ещё раз через минуту."
        if reply:
            await safe_answer(message, reply)

    @router.message()
    async def handle_other(message: Message) -> None:
        user = message.from_user
        if user is not None and engine.is_blocked(user.id, user.username):
            return
        await safe_answer(message, "Я понимаю текст и голосовые сообщения. Напишите, пожалуйста, текстом.")

    return router


def create_manager_router(engine: DialogueEngine, settings: Settings) -> Router:
    manager_ids = set(settings.manager_chat_ids)
    manager_router = Router(name="manager")
    if not manager_ids:
        return manager_router
    manager_router.message.filter(F.chat.id.in_(manager_ids))
    manager_router.callback_query.filter(F.message.chat.id.in_(manager_ids))

    @manager_router.callback_query(F.data.startswith("take:"))
    async def on_take(callback: CallbackQuery) -> None:
        lead_id = (callback.data or "")[5:]
        result = await engine.take_lead(lead_id, callback.message.chat.id)
        try:
            await callback.answer("Взято в работу")
        except Exception:  # noqa: BLE001
            pass
        if isinstance(callback.message, Message):
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:  # noqa: BLE001
                pass
            try:
                await callback.message.answer(result)
            except Exception:  # noqa: BLE001
                pass

    @manager_router.callback_query(F.data.startswith("finish:"))
    async def on_finish(callback: CallbackQuery) -> None:
        lead_id = (callback.data or "")[7:]
        result = await engine.finish_manual_dialog(callback.message.chat.id, lead_id=lead_id)
        try:
            await callback.answer("Готово")
        except Exception:  # noqa: BLE001
            pass
        if isinstance(callback.message, Message):
            try:
                await callback.message.answer(result)
            except Exception:  # noqa: BLE001
                pass

    @manager_router.message(CommandStart())
    async def manager_start(message: Message) -> None:
        await message.answer(MANAGER_HELP)

    @manager_router.message(Command("help"))
    async def manager_help(message: Message) -> None:
        await message.answer(MANAGER_HELP)

    @manager_router.message(Command("done"))
    async def manager_done(message: Message) -> None:
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        try:
            result = await engine.finish_manual_dialog(message.chat.id, reply_to)
        except Exception as exc:  # noqa: BLE001
            logger.error("manager done error: %s", type(exc).__name__)
            result = "Не удалось завершить диалог, попробуйте ещё раз."
        await message.answer(result)

    @manager_router.message(F.text & ~F.text.startswith("/"))
    async def manager_text(message: Message) -> None:
        reply_to = message.reply_to_message.message_id if message.reply_to_message else None
        try:
            result = await engine.handle_manager_message(
                message.chat.id,
                message.text or "",
                reply_to_message_id=reply_to,
                event_id=f"mgr:{message.chat.id}:{message.message_id}",
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("manager text error: %s", type(exc).__name__)
            result = "Не удалось обработать сообщение, попробуйте ещё раз."
        if result:
            await message.answer(result)

    @manager_router.message()
    async def manager_other(message: Message) -> None:
        await message.answer(
            "Пришлите ответ клиенту текстом или нажмите «Взять в работу» в уведомлении."
        )

    return manager_router


def create_group_log_router() -> Router:
    """Logs group chat ids so the manager group id can be found in journalctl."""
    group_router = Router(name="group_log")

    @group_router.my_chat_member()
    async def on_my_chat_member(event: ChatMemberUpdated) -> None:
        logger.info(
            "Bot membership changed: chat_id=%s type=%s title=%s status=%s",
            event.chat.id,
            event.chat.type,
            event.chat.title,
            event.new_chat_member.status,
        )

    @group_router.message(F.chat.type.in_({"group", "supergroup"}))
    async def on_group_message(message: Message) -> None:
        logger.info(
            "Group message seen: chat_id=%s title=%s text=%s",
            message.chat.id,
            message.chat.title,
            (message.text or "")[:60],
        )

    return group_router
