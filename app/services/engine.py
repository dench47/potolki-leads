from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.domain.models import (
    Lead,
    Message,
    SOURCE_SITE,
    SOURCE_TELEGRAM,
    STATUS_COMPLETED,
    STATUS_IN_PROGRESS,
)
from app.domain.validation import (
    normalize_area,
    normalize_deadline,
    normalize_name,
    normalize_object,
    normalize_phone,
    normalize_username,
    strict_object,
)
from app.formatting import (
    format_comment,
    format_confirmation,
    format_manager_notification,
)
from app.llm.base import Extraction, Extractor, sanitize_bot_reply
from app.llm.fallback import rule_extract
from app.llm.prompts import GREETING, next_question
from app.notify import ManagerNotifier
from app.security import detect_injection
from app.store import LeadStore
from app.trello.client import TrelloClient

logger = logging.getLogger(__name__)


class LeadValidationError(ValueError):
    pass


class DialogueEngine:
    def __init__(
        self,
        store: LeadStore,
        trello: TrelloClient,
        notifier: ManagerNotifier,
        extractor: Extractor | None = None,
        *,
        sync_interval_sec: float = 20.0,
        side_effects_wait_sec: float = 5.0,
    ):
        self.store = store
        self.trello = trello
        self.notifier = notifier
        self.extractor = extractor
        self.sync_interval_sec = sync_interval_sec
        self.side_effects_wait_sec = side_effects_wait_sec
        self._side_effects_in_progress: set[str] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ Telegram entry points

    async def start_new(
        self, telegram_user_id: int, username: str | None, name: str | None
    ) -> tuple[Lead, str]:
        lead = self.store.create_lead(
            source=SOURCE_TELEGRAM,
            telegram_user_id=telegram_user_id,
            telegram_username=normalize_username(username),
            name=normalize_name(name),
        )
        reply = f"{GREETING} {next_question(lead)}"
        self.store.add_message(lead.id, "bot", "text", reply)
        return lead, reply

    async def start_or_resume(
        self, telegram_user_id: int, username: str | None, name: str | None
    ) -> tuple[Lead, str]:
        lead = self.store.get_latest_lead_for_user(telegram_user_id)
        if lead is not None and lead.status != STATUS_COMPLETED:
            question = next_question(lead)
            reply = f"Продолжим оформление заявки. {question}".strip()
            self.store.add_message(lead.id, "bot", "text", reply)
            return lead, reply
        return await self.start_new(telegram_user_id, username, name)

    def get_or_create_lead_for_user(
        self, telegram_user_id: int, username: str | None, name: str | None
    ) -> Lead:
        lead = self.store.get_latest_lead_for_user(telegram_user_id)
        if lead is None:
            lead = self.store.create_lead(
                source=SOURCE_TELEGRAM,
                telegram_user_id=telegram_user_id,
                telegram_username=normalize_username(username),
                name=normalize_name(name),
            )
        return lead

    async def handle_client_message(self, lead_id: str, text: str, kind: str = "text") -> str:
        lead = self.store.get_lead(lead_id)
        if lead is None:
            raise ValueError(f"Lead not found: {lead_id}")
        clean_text = (text or "").strip()
        if not clean_text:
            return next_question(lead) or "Напишите, пожалуйста, сообщение текстом."
        clean_text = clean_text[:4000]

        is_first_message = self.store.count_messages(lead.id) == 0
        missing_before = lead.missing_fields()
        expected_before = missing_before[0] if missing_before else None
        self.store.add_message(lead.id, "client", kind, clean_text)
        if detect_injection(clean_text):
            logger.warning("Possible prompt injection in lead %s", lead.id)
            if not lead.injection_flag:
                self.store.update_lead(lead.id, injection_flag=True)
                lead.injection_flag = True

        voice_prefix = ""
        if kind == "voice":
            heard = " ".join(clean_text.split())
            if len(heard) > 300:
                heard = heard[:300].rstrip()
            voice_prefix = f"Я услышал: «{heard}».\n"

        if lead.status == STATUS_COMPLETED:
            reply = voice_prefix + "Спасибо, передал ваше сообщение менеджеру."
            self.store.add_message(lead.id, "bot", "text", reply)
            await self._kick_side_effects(lead.id)
            return reply

        history = self.store.list_messages(lead.id)
        extraction = await self._extract(lead, history[:-1], clean_text)
        self._apply_extraction(lead, extraction)

        if lead.is_complete():
            if self.store.try_mark_completed(lead.id):
                reply = voice_prefix + format_confirmation(lead)
                self.store.add_message(lead.id, "bot", "text", reply)
                await self._kick_side_effects(lead.id)
                return reply
            # Another concurrent update completed this lead first.
            return format_confirmation(lead)

        if kind == "voice" and expected_before == "phone" and lead.phone is None:
            reply = (
                "Не расслышал номер телефона. Продиктуйте, пожалуйста, "
                "ещё раз медленнее или напишите цифрами."
            )
            if is_first_message:
                reply = f"{GREETING} {reply}"
            reply = (voice_prefix + reply)[:900]
            self.store.add_message(lead.id, "bot", "text", reply)
            return reply

        question = next_question(lead)
        base = sanitize_bot_reply(extraction.reply) or ""
        reply = f"{base} {question}".strip() if base else question
        if is_first_message:
            reply = f"{GREETING} {reply}"
        if kind == "voice":
            reply = voice_prefix + reply
        reply = reply[:900]
        self.store.add_message(lead.id, "bot", "text", reply)
        return reply

    # ------------------------------------------------------------------ Website entry point

    async def create_site_lead(
        self,
        *,
        name: str,
        phone: str,
        object_type: str,
        area_m2: Any,
        deadline: str,
    ) -> Lead:
        norm_name = normalize_name(name)
        norm_phone = normalize_phone(phone)
        norm_object = strict_object(object_type)
        norm_area = normalize_area(area_m2)
        norm_deadline = normalize_deadline(deadline)
        errors: list[str] = []
        if not norm_name:
            errors.append("Укажите имя")
        if not norm_phone:
            errors.append("Укажите корректный телефон")
        if not norm_object:
            errors.append("Выберите объект")
        if norm_area is None:
            errors.append("Укажите метраж числом от 1 до 5000")
        if not norm_deadline:
            errors.append("Укажите срок")
        if errors:
            raise LeadValidationError("; ".join(errors))

        lead = self.store.create_lead(source=SOURCE_SITE, name=norm_name)
        lead.object_type = norm_object
        lead.area_m2 = norm_area
        lead.deadline = norm_deadline
        lead.phone = norm_phone
        self.store.update_lead(
            lead.id,
            name=lead.name,
            object_type=lead.object_type,
            area_m2=lead.area_m2,
            deadline=lead.deadline,
            phone=lead.phone,
        )
        form_text = (
            "Заявка с сайта\n"
            f"Имя: {lead.name}\n"
            f"Телефон: {lead.phone}\n"
            f"Объект: {lead.object_type}\n"
            f"Метраж: {lead.area_m2:g} м²\n"
            f"Срок: {lead.deadline}"
        )
        self.store.add_message(lead.id, "client", "form", form_text)
        self.store.try_mark_completed(lead.id)
        await self._kick_side_effects(lead.id)
        return self.store.get_lead(lead.id) or lead

    # ------------------------------------------------------------------ extraction

    async def _extract(self, lead: Lead, history: list[Message], text: str) -> Extraction:
        if self.extractor is not None:
            try:
                return await self.extractor.extract(lead, history, text)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "LLM extraction failed for lead %s: %s; using rule fallback",
                    lead.id,
                    type(exc).__name__,
                )
        return rule_extract(lead, text)

    def _apply_extraction(self, lead: Lead, extraction: Extraction) -> None:
        updates: dict[str, object] = {}
        if extraction.object_type:
            obj = strict_object(extraction.object_type)
            if obj and obj != lead.object_type:
                lead.object_type = obj
                updates["object_type"] = obj
        if extraction.area_m2 is not None:
            area = normalize_area(extraction.area_m2)
            if area is not None and area != lead.area_m2:
                lead.area_m2 = area
                updates["area_m2"] = area
        if extraction.deadline:
            deadline = normalize_deadline(extraction.deadline)
            if deadline and deadline != lead.deadline:
                lead.deadline = deadline
                updates["deadline"] = deadline
        if extraction.phone:
            phone = normalize_phone(extraction.phone)
            if phone and phone != lead.phone:
                lead.phone = phone
                updates["phone"] = phone
        if updates:
            self.store.update_lead(lead.id, **updates)

    # ------------------------------------------------------------------ side effects: Trello + manager notification

    def _on_bg_done(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Background side-effects task failed: %s", type(exc).__name__)

    async def _kick_side_effects(self, lead_id: str, wait_timeout: float | None = None) -> None:
        task = asyncio.create_task(self._run_side_effects(lead_id))
        self._bg_tasks.add(task)
        task.add_done_callback(self._on_bg_done)
        timeout = self.side_effects_wait_sec if wait_timeout is None else wait_timeout
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            logger.warning("Side effects for lead %s continue in background", lead_id)
        except Exception as exc:  # noqa: BLE001
            logger.error("Side effects failed for lead %s: %s", lead_id, type(exc).__name__)

    async def _run_side_effects(self, lead_id: str) -> None:
        if lead_id in self._side_effects_in_progress:
            return
        self._side_effects_in_progress.add(lead_id)
        try:
            lead = self.store.get_lead(lead_id)
            if lead is None:
                return
            await self._ensure_card(lead)
            lead = self.store.get_lead(lead_id)
            if lead is not None and lead.trello_card_id:
                await self._sync_comments(lead)
            lead = self.store.get_lead(lead_id)
            if lead is not None and not lead.notified:
                await self._ensure_notified(lead)
        finally:
            self._side_effects_in_progress.discard(lead_id)

    async def _ensure_card(self, lead: Lead) -> None:
        if lead.trello_card_id:
            return
        try:
            card = await self.trello.create_card(lead)
        except Exception as exc:  # noqa: BLE001
            logger.error("Trello card creation failed for lead %s: %s", lead.id, type(exc).__name__)
            return
        card_id = str(card.get("id") or "")
        if not card_id:
            logger.error("Trello returned empty card id for lead %s", lead.id)
            return
        card_url = str(card.get("url") or "") or None
        self.store.update_lead(lead.id, trello_card_id=card_id, trello_card_url=card_url)
        lead.trello_card_id = card_id
        lead.trello_card_url = card_url

    async def _sync_comments(self, lead: Lead) -> None:
        if not lead.trello_card_id:
            return
        for message in self.store.list_unsynced_messages(lead.id):
            try:
                await self.trello.add_comment(lead.trello_card_id, format_comment(message))
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Trello comment failed for lead %s message %s: %s",
                    lead.id,
                    message.id,
                    type(exc).__name__,
                )
                return
            if message.id is not None:
                self.store.mark_message_synced(message.id)

    async def _ensure_notified(self, lead: Lead) -> None:
        text = format_manager_notification(lead, lead.trello_card_url)
        try:
            delivered = await self.notifier.notify_manager(text, lead.trello_card_url)
        except Exception as exc:  # noqa: BLE001
            logger.error("Manager notification failed for lead %s: %s", lead.id, type(exc).__name__)
            return
        if delivered:
            self.store.update_lead(lead.id, notified=True)
            lead.notified = True
        else:
            logger.error("Manager notification was not delivered for lead %s", lead.id)

    # ------------------------------------------------------------------ retry loop

    async def sync_pending_once(self) -> None:
        for lead in self.store.list_pending_leads():
            await self._run_side_effects(lead.id)

    async def sync_loop(self, stop_event: asyncio.Event) -> None:
        delay = 3.0
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            delay = self.sync_interval_sec
            try:
                await self.sync_pending_once()
            except Exception as exc:  # noqa: BLE001
                logger.error("Sync loop error: %s", type(exc).__name__)
