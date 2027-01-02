from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from app.domain.models import (
    Lead,
    Message,
    SOURCE_SITE,
    SOURCE_TELEGRAM,
    STATUS_COMPLETED,
    STATUS_IN_PROGRESS,
    utc_now_iso,
)
from app.domain.validation import (
    contains_profanity,
    deadline_in_past,
    deadline_too_far,
    describe_area_problem,
    describe_phone_problem,
    looks_like_contact_nickname,
    normalize_area,
    normalize_contact_name,
    normalize_customer_name,
    normalize_deadline,
    normalize_event_id,
    normalize_object,
    normalize_phone,
    normalize_username,
    strict_object,
)
from app.llm.fallback import extract_phone_from_text, strip_phone_candidates
from app.formatting import (
    format_comment,
    format_confirmation,
    format_manager_notification,
)
from app.guardrails import check_bot_reply
from app.llm.base import Extraction, Extractor, sanitize_bot_reply
from app.llm.fallback import rule_extract
from app.llm.prompts import GREETING, next_question
from app.notify import ManagerNotifier
from app.security import BLOCKED_MESSAGE, detect_injection, injection_refusal
from app.store import LeadStore
from app.trello.client import TrelloClient

logger = logging.getLogger(__name__)

_BACKREF_RE = re.compile(
    r"(уже\s+(дал|дала|давал|давала|говорил|говорила|писал|писала|сказал|сказала|отправлял|"
    r"отправляла|называл|называла|указывал|указывала)|смотри\s+выше|см\.?\s*выше|"
    r"выше\s+(писал|писала|говорил|говорила|сказал|сказала)|в\s+предыдущ\w*|до\s+этого|"
    r"ранее\s+(говорил|писала|писал|давал)|я\s+же\s+(говорил|писала|писал|давал|сказал))",
    re.IGNORECASE,
)
_PRICE_INTENT_RE = re.compile(
    r"(цен\w*|стоимост\w*|скидк\w*|акци\w*|расценк\w*|прайс\w*|дороже|дешевле|рубл\w*|"
    r"\bруб\b|₽|сколько\s+(это\s+|же\s+|будет\s+)?стоит)",
    re.IGNORECASE,
)
PRICE_REPLY = "Стоимость рассчитает менеджер после заявки."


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
        manager_chat_ids: list[int] | None = None,
        sync_interval_sec: float = 20.0,
        side_effects_wait_sec: float = 5.0,
    ):
        self.store = store
        self.trello = trello
        self.notifier = notifier
        self.extractor = extractor
        if manager_chat_ids is None:
            manager_chat_ids = list(getattr(notifier, "chat_ids", []) or [])
        self.manager_chat_ids = list(dict.fromkeys(manager_chat_ids))
        self.sync_interval_sec = sync_interval_sec
        self.side_effects_wait_sec = side_effects_wait_sec
        self._side_effects_in_progress: set[str] = set()
        self._bg_tasks: set[asyncio.Task[Any]] = set()

    # ------------------------------------------------------------------ Telegram entry points

    async def start_new(
        self, telegram_user_id: int, username: str | None, name: str | None = None
    ) -> tuple[Lead, str]:
        latest = self.store.get_latest_lead_for_user(telegram_user_id)
        if latest is not None and latest.manual_mode:
            self.store.update_lead(latest.id, manual_mode=False, closed_at=utc_now_iso())
            self.store.audit(latest.id, "manual_off", "system", "client started new lead")
            self.store.add_message(
                latest.id, "system", "event", "Клиент начал новую заявку, диалог с менеджером завершён."
            )
            await self._kick_side_effects(latest.id)
        lead = self.store.create_lead(
            source=SOURCE_TELEGRAM,
            telegram_user_id=telegram_user_id,
            telegram_username=normalize_username(username),
            name=None,
        )
        self.store.audit(lead.id, "lead_created", "client", "telegram")
        reply = f"{GREETING} {next_question(lead)}"
        self.store.add_message(lead.id, "bot", "text", reply)
        return lead, reply

    def is_blocked(self, telegram_user_id: int, username: str | None = None) -> bool:
        return self.store.is_user_blocked(telegram_user_id, username)

    async def start_or_resume(
        self, telegram_user_id: int, username: str | None, name: str | None = None
    ) -> tuple[Lead, str]:
        lead = self.store.get_latest_lead_for_user(telegram_user_id)
        if lead is not None and lead.status == STATUS_COMPLETED and not lead.is_closed:
            if lead.manual_mode:
                reply = (
                    "Заявка уже создана, с вами работает менеджер. "
                    "Напишите ваш вопрос здесь, менеджер увидит сообщение."
                )
            else:
                reply = (
                    "Заявка уже создана, карточка передана менеджеру. Менеджер скоро свяжется с вами. "
                    "Если нужно что-то дополнить или изменить, напишите здесь, сообщения передадим менеджеру."
                )
            self.store.add_message(lead.id, "bot", "text", reply)
            return lead, reply
        if lead is not None and lead.status != STATUS_COMPLETED and not lead.is_closed:
            question = next_question(lead)
            reply = f"Продолжим оформление заявки. {question}".strip()
            self.store.add_message(lead.id, "bot", "text", reply)
            return lead, reply
        return await self.start_new(telegram_user_id, username)

    def get_or_create_lead_for_user(
        self, telegram_user_id: int, username: str | None, name: str | None = None
    ) -> Lead:
        lead = self.store.get_latest_lead_for_user(telegram_user_id)
        if lead is None or lead.is_closed:
            lead = self.store.create_lead(
                source=SOURCE_TELEGRAM,
                telegram_user_id=telegram_user_id,
                telegram_username=normalize_username(username),
                name=None,
            )
            self.store.audit(lead.id, "lead_created", "client", "telegram")
        return lead

    async def handle_client_message(
        self,
        lead_id: str,
        text: str,
        kind: str = "text",
        event_id: str | None = None,
        alt_text: str | None = None,
    ) -> str | None:
        lead = self.store.get_lead(lead_id)
        if lead is None:
            raise ValueError(f"Lead not found: {lead_id}")
        if lead.is_closed:
            return None
        if lead.telegram_user_id and self.store.is_user_blocked(
            lead.telegram_user_id, lead.telegram_username
        ):
            return None
        if event_id:
            if not self.store.register_event("telegram", event_id, lead_id, "accepted"):
                self.store.audit(lead_id, "duplicate_ignored", "system", f"telegram:{event_id}")
                return None
        clean_text = (text or "").strip()
        if not clean_text:
            return next_question(lead) or "Напишите, пожалуйста, сообщение текстом."
        clean_text = clean_text[:4000]

        is_first_message = self.store.count_messages(lead.id) == 0
        missing_before = lead.missing_fields()
        expected_before = missing_before[0] if missing_before else None
        client_msg = self.store.add_message(lead.id, "client", kind, clean_text)
        injection_match = detect_injection(clean_text) or (
            detect_injection(alt_text) if alt_text else None
        )
        if injection_match:
            logger.warning("Possible prompt injection in lead %s", lead.id)
            return await self._handle_injection(lead, clean_text)

        # Human-in-the-loop: manager took the dialog, bot forwards messages to the manager.
        if lead.manual_mode:
            self.store.audit(lead.id, "client_message_manual", "client", kind)
            await self._kick_side_effects(lead.id)
            await self._forward_client_message_to_manager(
                lead, clean_text, kind, message_id=client_msg.id
            )
            return None

        if lead.status == STATUS_COMPLETED:
            # Bot is silent after the card is created. Messages accumulate and are
            # forwarded to the manager when they take the lead.
            self.store.audit(lead.id, "client_message_after_completion", "client", kind)
            await self._kick_side_effects(lead.id)
            return None

        valid_phone_in_message = extract_phone_from_text(clean_text) or (
            extract_phone_from_text(alt_text) if alt_text else None
        )
        phone_issue = None
        if not valid_phone_in_message:
            phone_issue = describe_phone_problem(clean_text) or (
                describe_phone_problem(alt_text) if alt_text else None
            )
        hint: str | None = None
        area_problem = (
            describe_area_problem(clean_text)
            or (describe_area_problem(alt_text) if alt_text else None)
        ) if expected_before == "area_m2" and lead.area_m2 is None else None
        if deadline_in_past(clean_text):
            hint = "past_deadline"
        elif expected_before == "deadline" and deadline_too_far(clean_text):
            hint = "far_deadline"
        elif phone_issue:
            hint = f"invalid_phone|{phone_issue[1]}"
        elif area_problem:
            hint = "bad_area"
        elif expected_before == "name" and re.search(
            r"(для себя|себе|мне|это для меня)", clean_text, re.IGNORECASE
        ):
            hint = "self_lead"
        elif kind == "voice" and expected_before in ("name", "phone"):
            hint = "voice"

        history = self.store.list_messages(lead.id)
        previous_client = [m for m in history[:-1] if m.role == "client"]
        back_reference = bool(_BACKREF_RE.search(clean_text)) or (
            bool(_BACKREF_RE.search(alt_text)) if alt_text else False
        )
        recovered = self._recover_from_history(lead, previous_client, back_reference)
        if recovered:
            self.store.audit(
                lead.id, "history_recovered", "system", ",".join(sorted(recovered))
            )
        if back_reference and hint is None:
            hint = "back_reference"
        extraction = await self._extract(
            lead, history[:-1], clean_text, hint=hint, alt_text=alt_text
        )
        if kind == "voice":
            voice_phone = normalize_phone(
                extraction.phone
                or extract_phone_from_text(clean_text)
                or (extract_phone_from_text(alt_text) if alt_text else None)
            )
            if voice_phone:
                extraction.phone = voice_phone
            if extraction.transcript and client_msg.id is not None:
                transcript = extraction.transcript
                if voice_phone:
                    if re.search(r"\+?\d[\d\s\-()]{8,}\d", transcript):
                        transcript = re.sub(
                            r"\+?\d[\d\s\-()]{8,}\d", voice_phone, transcript, count=1
                        )
                    phone_digits = re.sub(r"\D", "", voice_phone)
                    if phone_digits not in re.sub(r"\D", "", transcript):
                        transcript = transcript.rstrip() + f" Телефон: {voice_phone}."
                self.store.update_message_text(client_msg.id, transcript)
        deadline_candidate = (
            normalize_deadline(extraction.deadline) if extraction.deadline else None
        )
        past_deadline = deadline_in_past(clean_text) or bool(
            deadline_candidate and deadline_in_past(deadline_candidate)
        )
        if alt_text:
            past_deadline = past_deadline or deadline_in_past(alt_text) or bool(
                deadline_candidate and deadline_in_past(deadline_candidate)
            )
        far_deadline = deadline_too_far(clean_text) or bool(
            deadline_candidate and deadline_too_far(deadline_candidate)
        )
        if alt_text:
            far_deadline = far_deadline or deadline_too_far(alt_text)
        # The model sometimes echoes the saved contact nickname back as the customer name
        # on later messages (e.g. a phone-only message). Only accept it when the client
        # actually mentioned it in the current message.
        if (
            extraction.name
            and lead.name is None
            and lead.contact_name
            and not self._mentioned_in_current(extraction.name, clean_text, alt_text)
            and normalize_contact_name(extraction.name)
            and normalize_contact_name(extraction.name).lower().replace("ё", "е")
            == normalize_contact_name(lead.contact_name).lower().replace("ё", "е")
        ):
            extraction.name = None
        self._apply_extraction(lead, extraction)
        generated = self._clean_llm_reply(lead, extraction.reply)
        # The guardrails drop any generated talk about prices or discounts. A client
        # asking about them still deserves an answer instead of a bare next question.
        if not generated and _PRICE_INTENT_RE.search(clean_text):
            generated = PRICE_REPLY

        # If the client gave a nickname or role instead of a real customer name,
        # clarify once with mild humor; accept it as contact_name meanwhile.
        if expected_before == "name" and lead.name is None and not back_reference:
            candidate = extraction.contact_name
            if candidate and not self._mentioned_in_current(candidate, clean_text, alt_text):
                candidate = None
            if not candidate and not detect_injection(clean_text) and not contains_profanity(clean_text) and not (
                extraction.object_type or extraction.area_m2 is not None or extraction.deadline
            ):
                # Only a short address form counts ("Дартвейдер", "дядя Петя"), never a sentence.
                raw = strip_phone_candidates(clean_text).strip(" ,.;:-")
                if (
                    raw
                    and "?" not in raw
                    and "для себя" not in raw.lower()
                    and "себе" not in raw.lower().split()
                    and looks_like_contact_nickname(raw)
                ):
                    candidate = normalize_contact_name(raw)
            if candidate:
                if not lead.name_clarify_asked:
                    self.store.update_lead(
                        lead.id, name_clarify_asked=True, contact_name=candidate
                    )
                    lead.name_clarify_asked = True
                    lead.contact_name = candidate
                    self.store.audit(
                        lead.id, "name_clarify", "system", f"nickname={candidate}"
                    )
                    if generated and self._reply_is_request(generated):
                        reply = generated
                    else:
                        lowered_candidate = candidate.lower()
                        role_stems = (
                            "дяд", "тёт", "тет", "мам", "пап", "жен", "муж", "сын", "доч",
                            "брат", "сестр", "секретар",
                        )
                        if any(lowered_candidate.startswith(stem) for stem in role_stems):
                            reply = (
                                f"Хорошо, контактное лицо записал: {candidate}. "
                                "А на кого оформить заявку: имя, ФИО или название организации?"
                            )
                        else:
                            reply = (
                                f"{candidate} - интересный вариант :), но для заявки нужно "
                                "настоящее имя, ФИО или название организации. Как записать заказчика?"
                            )
                        if lead.phone is None:
                            reply += " И телефон для связи, пожалуйста."
                    reply = self._with_greeting_if_needed(reply, is_first_message)
                    self.store.add_message(lead.id, "bot", "text", reply)
                    return reply
                # Client insisted on the nickname after one clarification: accept it.
                accepted = normalize_contact_name(candidate)
                if accepted:
                    self.store.update_lead(lead.id, name=accepted)
                    lead.name = accepted
                    self.store.audit(lead.id, "name_clarify_accepted", "system", accepted)

        if phone_issue:
            raw_num, reason = phone_issue
            explanation = (
                f"Номер {raw_num} не подходит: {reason}. "
                "Проверьте, пожалуйста, цифры и напишите номер ещё раз."
            )
            gen_low = generated.lower()
            gen_ok = bool(
                generated
                and self._reply_is_request(generated)
                and any(
                    word in gen_low
                    for word in ("не подходит", "не похож", "неверн", "код", "проверьте", "ошиб", "некоррект")
                )
                and any(word in gen_low for word in ("номер", "телефон", "цифр"))
            )
            if lead.phone and lead.is_complete():
                reply = explanation + f" Оставляю прежний номер {lead.phone}."
            elif lead.phone is None:
                reply = generated if gen_ok else explanation
            else:
                question = next_question(lead)
                reply = generated if gen_ok else explanation
                if question and question not in reply:
                    reply = f"{reply} {question}"
            reply = self._with_greeting_if_needed(reply, is_first_message)[:900]
            self.store.add_message(lead.id, "bot", "text", reply)
            return reply

        history_ack = self._history_ack(lead, recovered, back_reference)

        if lead.is_complete():
            if self.store.try_mark_completed(lead.id):
                reply = format_confirmation(lead)
                if history_ack:
                    reply = f"{history_ack} {reply}"
                self.store.add_message(lead.id, "bot", "text", reply)
                self.store.audit(lead.id, "lead_completed", "system", f"source={lead.source}")
                await self._kick_side_effects(lead.id)
                return reply
            # Another concurrent update completed this lead first.
            return format_confirmation(lead)

        if expected_before == "deadline" and lead.deadline is None and past_deadline:
            gen_low = generated.lower()
            past_markers = ("прошл", "позади", "минул", "неактуальн", "уже было", "ушл", "поздн")
            if (
                generated
                and self._reply_is_request(generated)
                and any(word in gen_low for word in past_markers)
            ):
                reply = generated
            else:
                reply = (
                    "Смотрю, эта дата уже прошла. На какой срок тогда ориентируемся? "
                    "Например, до конца января или в течение пары месяцев."
                )
            reply = self._with_greeting_if_needed(reply, is_first_message)
            self.store.add_message(lead.id, "bot", "text", reply)
            return reply

        if expected_before == "deadline" and lead.deadline is None and far_deadline:
            gen_low = generated.lower()
            far_markers = ("далёк", "далек", "далеко", "слишком", "нереальн", "ближайш", "реальн")
            if (
                generated
                and self._reply_is_request(generated)
                and any(word in gen_low for word in far_markers)
            ):
                reply = generated
            else:
                if deadline_candidate:
                    shown = deadline_candidate[0].upper() + deadline_candidate[1:]
                    reply = (
                        f"{shown} - слишком далёкий срок, такую дату не запишу. "
                        "Давайте выберем срок в пределах двух месяцев: например, до конца января "
                        "или в течение пары месяцев."
                    )
                else:
                    reply = (
                        "Это слишком далёкий срок, такую дату не запишу. "
                        "Давайте выберем срок в пределах двух месяцев: например, до конца января "
                        "или в течение пары месяцев."
                    )
            reply = self._with_greeting_if_needed(reply, is_first_message)
            self.store.add_message(lead.id, "bot", "text", reply)
            return reply

        if expected_before == "area_m2" and lead.area_m2 is None and area_problem:
            gen_low = generated.lower()
            area_markers = ("мал", "ошиб", "уточн", "площад", "провер")
            if (
                generated
                and self._reply_is_request(generated)
                and any(word in gen_low for word in area_markers)
            ):
                reply = generated
            else:
                reply = (
                    f"{area_problem[1]}. Уточните, пожалуйста, площадь в квадратных метрах."
                )
            reply = self._with_greeting_if_needed(reply, is_first_message)
            self.store.add_message(lead.id, "bot", "text", reply)
            return reply

        question = next_question(lead)
        if kind == "voice" and lead.phone is None and expected_before in ("name", "phone"):
            question = (
                "Кажется, номер я расслышал неточно. Напишите его, пожалуйста, цифрами "
                "или продиктуйте ещё раз чуть медленнее."
            )
        if expected_before == "deadline" and lead.deadline is None:
            question = (
                "Уточните, пожалуйста, срок: например, до 25 января, "
                "в течение месяца или срочно."
            )
        if (
            expected_before == "name"
            and lead.name is None
            and re.search(r"(для себя|себе|мне|это для меня)", clean_text, re.IGNORECASE)
        ):
            question = "Хорошо! Тогда напишите, пожалуйста, ваше имя или ФИО и телефон для связи."
        if generated:
            if self._reply_asks_missing(lead, generated) and self._reply_is_request(generated):
                reply = generated
            else:
                reply = f"{generated} {question}".strip()
        else:
            reply = question
        if history_ack:
            reply = f"{history_ack} {reply}".strip()
        reply = self._with_greeting_if_needed(reply, is_first_message)
        self.store.add_message(lead.id, "bot", "text", reply)
        return reply

    def _recover_from_history(
        self, lead: Lead, previous_client: list[Message], back_reference: bool
    ) -> dict[str, str]:
        """Re-read earlier client messages (text and voice transcripts) to recover missing fields."""
        recovered: dict[str, str] = {}
        if lead.phone is None:
            for message in reversed(previous_client):
                phone = extract_phone_from_text(message.text)
                if phone:
                    recovered["phone"] = phone
                    break
        updates: dict[str, object] = {}
        if "phone" in recovered:
            phone = normalize_phone(recovered["phone"])
            if phone and phone != lead.phone:
                lead.phone = phone
                updates["phone"] = phone
            else:
                recovered.pop("phone", None)
        for field in ("name", "contact_name", "object_type", "area_m2", "deadline"):
            if field not in recovered:
                continue
            if field == "name":
                value = normalize_customer_name(recovered[field])
            elif field == "contact_name":
                value = normalize_contact_name(recovered[field])
            elif field == "object_type":
                value = strict_object(recovered[field])
            elif field == "area_m2":
                value = normalize_area(recovered[field])
            else:
                value = normalize_deadline(recovered[field])
                if value and (deadline_in_past(value) or deadline_too_far(value)):
                    value = None
            if value is None or getattr(lead, field) == value:
                recovered.pop(field, None)
                continue
            setattr(lead, field, value)
            updates[field] = value
        if updates:
            self.store.update_lead(lead.id, **updates)
        return recovered

    @staticmethod
    def _history_ack(lead: Lead, recovered: dict[str, str], back_reference: bool) -> str:
        if not recovered:
            if back_reference:
                return "Да, вижу, вы уже писали это выше."
            return ""
        parts: list[str] = []
        if "phone" in recovered and lead.phone:
            parts.append(f"номер {lead.phone}")
        if "name" in recovered and lead.name:
            parts.append(f"заказчик {lead.name}")
        if "contact_name" in recovered and lead.contact_name:
            parts.append(f"контакт {lead.contact_name}")
        if "object_type" in recovered and lead.object_type:
            parts.append(f"объект {lead.object_type}")
        if "area_m2" in recovered and lead.area_m2 is not None:
            parts.append(f"метраж {lead.area_m2:g} м²")
        if "deadline" in recovered and lead.deadline:
            parts.append(f"срок {lead.deadline}")
        if not parts:
            return "Да, вижу, вы уже писали это выше."
        return "Да, вижу в переписке выше: " + ", ".join(parts) + "."

    def _clean_llm_reply(self, lead: Lead, raw_reply: str | None) -> str:
        base = sanitize_bot_reply(raw_reply) or ""
        if not base:
            return ""
        violations = check_bot_reply(base)
        if violations:
            logger.warning(
                "LLM reply dropped by guardrails for lead %s: %s",
                lead.id,
                ", ".join(violations),
            )
            self.store.audit(lead.id, "guardrail_violation", "system", "; ".join(violations))
            return ""
        if self._has_false_claim(lead, base):
            logger.warning("LLM reply dropped: false claim about saved field for lead %s", lead.id)
            self.store.audit(lead.id, "llm_false_claim", "system", base[:120])
            return ""
        return base

    @staticmethod
    def _has_false_claim(lead: Lead, reply: str) -> bool:
        claim_words = (
            "записал", "записала", "сохранил", "сохранила", "поправил", "поправила",
            "исправил", "исправила", "принял", "приняла",
        )
        checks = (
            (("номер", "телефон"), lead.phone is not None),
            (("имя", "заказчик", "контакт"), lead.name is not None or lead.contact_name is not None),
            (("площад", "метраж", "квадрат"), lead.area_m2 is not None),
            (("срок",), lead.deadline is not None),
            (("объект",), lead.object_type is not None),
        )
        rejection_markers = (
            "не подходит", "не похож", "не является", "неверн", "ошиб", "проверьте",
            "поправьте", "уточните", "не могу записать", "не получается", "некорректн",
        )
        for sentence in re.split(r"[.!?]+", reply):
            low = sentence.lower()
            has_claim = any(word in low for word in claim_words)
            if has_claim:
                for keywords, is_filled in checks:
                    if any(keyword in low for keyword in keywords) and not is_filled:
                        return True
            for chunk in re.findall(r"\+?\d[\d\s\-()]{8,}\d", sentence):
                digits = re.sub(r"\D", "", chunk)
                if len(digits) < 10:
                    continue
                normalized = normalize_phone(digits)
                if normalized is not None and normalized == lead.phone:
                    continue
                if not has_claim and any(marker in low for marker in rejection_markers):
                    continue
                return True
        return False

    @staticmethod
    def _reply_is_request(reply: str) -> bool:
        low = reply.lower()
        if "?" in reply:
            return True
        return any(
            word in low
            for word in (
                "напишите", "укажите", "оставьте", "продиктуйте", "сообщите", "скажите",
                "подскажите", "назовите", "давайте",
            )
        )

    @staticmethod
    def _mentioned_in_current(candidate: str, text: str, alt_text: str | None = None) -> bool:
        words = [w.lower().replace("ё", "е") for w in re.findall(r"[A-Za-zА-Яа-яЁё]{3,}", candidate)]
        haystack = (text + " " + (alt_text or "")).lower().replace("ё", "е")
        if not words:
            return candidate.lower().replace("ё", "е") in haystack
        return all(word[:4] in haystack for word in words)

    @staticmethod
    def _reply_asks_missing(lead: Lead, reply: str) -> bool:
        low = reply.lower()
        missing = lead.missing_fields()
        if "name" in missing and any(
            word in low
            for word in ("имя", "фио", "организац", "обращ", "заказчик", "как к вам", "как вас", "представ")
        ):
            return True
        if "phone" in missing and any(
            word in low for word in ("телефон", "номер", "звон", "цифр", "связ")
        ):
            return True
        if "object_type" in missing and any(
            word in low for word in ("объект", "квартир", "дом", "офис", "помещен")
        ):
            return True
        if "area_m2" in missing and any(
            word in low for word in ("площад", "метр", "квадрат", "размер")
        ):
            return True
        if "deadline" in missing and any(
            word in low for word in ("срок", "когда", "дат", "январ", "месяц", "дн")
        ):
            return True
        return False

    @staticmethod
    def _with_greeting_if_needed(reply: str, is_first_message: bool) -> str:
        text = reply.strip()
        if is_first_message and not text.lower().startswith(("здравствуй", "привет", "добрый")):
            text = f"{GREETING} {text}"
        return text[:900]

    # ------------------------------------------------------------------ Website entry point

    async def create_site_lead(
        self,
        *,
        name: str,
        phone: str,
        object_type: str,
        area_m2: Any,
        deadline: str,
        event_id: str | None = None,
    ) -> Lead:
        norm_event_id = normalize_event_id(event_id)
        if norm_event_id:
            existing_id = self.store.get_event_lead_id("site", norm_event_id)
            if existing_id:
                existing = self.store.get_lead(existing_id)
                if existing is not None:
                    self.store.audit(existing.id, "duplicate_ignored", "system", f"site:{norm_event_id}")
                    return existing

        norm_name = normalize_customer_name(name)
        norm_phone = normalize_phone(phone)
        norm_object = strict_object(object_type)
        norm_area = normalize_area(area_m2)
        norm_deadline = normalize_deadline(deadline)
        errors: list[str] = []
        if not norm_name:
            errors.append("Укажите имя, ФИО или организацию")
        if not norm_phone:
            errors.append("Укажите корректный телефон")
        if not norm_object:
            errors.append("Выберите объект")
        if norm_area is None:
            errors.append("Укажите метраж числом от 3 до 5000")
        if not norm_deadline:
            errors.append("Укажите срок")
        elif deadline_in_past(norm_deadline):
            errors.append("Укажите будущий срок")
        elif deadline_too_far(norm_deadline):
            errors.append("Укажите срок не дальше двух месяцев")
        if errors:
            raise LeadValidationError("; ".join(errors))

        lead = self.store.create_lead(source=SOURCE_SITE, name=norm_name)
        if norm_event_id:
            if not self.store.register_event("site", norm_event_id, lead.id, "accepted"):
                self.store.delete_lead(lead.id)
                existing_id = self.store.get_event_lead_id("site", norm_event_id)
                existing = self.store.get_lead(existing_id) if existing_id else None
                if existing is not None:
                    self.store.audit(existing.id, "duplicate_ignored", "system", f"site:{norm_event_id}")
                    return existing
                raise LeadValidationError("Повторная заявка уже обработана")
        self.store.audit(lead.id, "lead_created", "site", f"event={norm_event_id or 'none'}")

        lead.contact_name = norm_name
        lead.object_type = norm_object
        lead.area_m2 = norm_area
        lead.deadline = norm_deadline
        lead.phone = norm_phone
        self.store.update_lead(
            lead.id,
            name=lead.name,
            contact_name=lead.contact_name,
            object_type=lead.object_type,
            area_m2=lead.area_m2,
            deadline=lead.deadline,
            phone=lead.phone,
        )
        form_text = (
            "Заявка с сайта\n"
            f"Заказчик: {lead.name}\n"
            f"Телефон: {lead.phone}\n"
            f"Объект: {lead.object_type}\n"
            f"Метраж: {lead.area_m2:g} м²\n"
            f"Срок: {lead.deadline}"
        )
        self.store.add_message(lead.id, "client", "form", form_text)
        self.store.try_mark_completed(lead.id)
        self.store.audit(lead.id, "lead_completed", "system", "source=site")
        await self._kick_side_effects(lead.id)
        return self.store.get_lead(lead.id) or lead

    # ------------------------------------------------------------------ manager / HITL

    def _manager_name_for_chat(self, manager_chat_id: int) -> str:
        try:
            index = self.manager_chat_ids.index(manager_chat_id)
        except ValueError:
            return "Менеджер"
        return f"Менеджер {index + 1}"

    async def take_lead(self, lead_id: str, manager_chat_id: int) -> str:
        lead = self.store.get_lead(lead_id)
        if lead is None:
            return "Заявка не найдена."
        if lead.is_closed:
            return "Заявка уже закрыта."
        if lead.manual_mode and lead.manager_chat_id and str(lead.manager_chat_id) != str(manager_chat_id):
            return "Заявка уже в работе у другого менеджера."
        previous_owner = lead.manager_chat_id
        manager_name = (
            self._manager_name_for_chat(manager_chat_id)
            if manager_chat_id in self.manager_chat_ids
            else (lead.manager_name or "Менеджер")
        )
        self.store.update_lead(
            lead.id, manager_chat_id=str(manager_chat_id), manager_name=manager_name
        )
        lead.manager_chat_id = str(manager_chat_id)
        lead.manager_name = manager_name
        if previous_owner and str(previous_owner) != str(manager_chat_id):
            self.store.audit(
                lead.id, "manager_reassigned", f"manager:{manager_chat_id}", f"from={previous_owner}"
            )
        await self._set_manual_mode(lead, manager_chat_id, manager_name)
        await self._mark_notifications_taken(lead, manager_name)
        return (
            f"Заявка {lead.name or lead.phone or lead.id[:8]} взята в работу. "
            "Пишите ответы сюда или отвечайте на сообщения клиента. /done - вернуть боту."
        )

    async def _mark_notifications_taken(self, lead: Lead, manager_name: str) -> None:
        links = self.store.get_manager_links_for_lead(lead.id)
        if not links:
            return
        text = format_manager_notification(lead, lead.trello_card_url, manager_name)
        text = f"{text}\n\nВзята в работу: {manager_name}"
        owner_chat_id = int(lead.manager_chat_id) if lead.manager_chat_id else None
        for chat_id, message_id in links:
            try:
                await self.notifier.edit_manager_notification(
                    chat_id,
                    message_id,
                    text,
                    lead_id=lead.id,
                    show_finish_button=(chat_id == owner_chat_id),
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to update manager notification: %s", type(exc).__name__)

    async def _mark_notifications_finished(self, lead: Lead) -> None:
        links = self.store.get_manager_links_for_lead(lead.id)
        if not links:
            return
        text = format_manager_notification(lead, lead.trello_card_url, lead.manager_name)
        text = f"{text}\n\nДиалог завершён, заявка закрыта."
        for chat_id, message_id in links:
            try:
                await self.notifier.edit_manager_notification(
                    chat_id, message_id, text, lead_id=lead.id, show_finish_button=False
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("Failed to update finished notification: %s", type(exc).__name__)

    async def _set_manual_mode(self, lead: Lead, manager_chat_id: int, manager_name: str) -> None:
        was_manual = lead.manual_mode
        self.store.update_lead(
            lead.id,
            manual_mode=True,
            manager_chat_id=str(manager_chat_id),
            manager_name=manager_name,
            manager_taken_at=lead.manager_taken_at or utc_now_iso(),
        )
        lead.manual_mode = True
        lead.manager_chat_id = str(manager_chat_id)
        lead.manager_name = manager_name
        if was_manual:
            return
        self.store.audit(lead.id, "manager_taken", f"manager:{manager_chat_id}", manager_name)
        if lead.telegram_user_id:
            await self.notifier.send_client_message(
                int(lead.telegram_user_id), "С вами на связи менеджер."
            )
        self.store.add_message(
            lead.id, "system", "event", f"Заявка взята в работу: {manager_name}."
        )
        await self._forward_pending_client_messages(lead)
        await self._kick_side_effects(lead.id)

    async def handle_manager_message(
        self,
        manager_chat_id: int,
        text: str,
        *,
        reply_to_message_id: int | None = None,
        event_id: str | None = None,
        manager_name: str | None = None,
    ) -> str | None:
        clean_text = (text or "").strip()
        if not clean_text:
            return None
        if event_id:
            if not self.store.register_event("manager", event_id, None, "accepted"):
                return None
        lead: Lead | None = None
        if reply_to_message_id:
            lead_id = self.store.get_link_lead_id(manager_chat_id, reply_to_message_id)
            if lead_id:
                lead = self.store.get_lead(lead_id)
        if lead is None:
            manual_leads = self.store.list_manual_leads_for_chat(manager_chat_id)
            if len(manual_leads) == 1:
                lead = manual_leads[0]
            elif len(manual_leads) > 1:
                return "У вас несколько заявок в работе. Ответьте на сообщение конкретного клиента."
            else:
                return "Нет активной заявки. Нажмите «Взять в работу» в уведомлении о новой заявке."
        if lead.is_closed:
            return "Заявка уже закрыта."
        if lead.manual_mode and lead.manager_chat_id and str(lead.manager_chat_id) != str(manager_chat_id):
            return "Заявка уже в работе у другого менеджера."
        if not lead.manual_mode:
            owner_name = (
                self._manager_name_for_chat(manager_chat_id)
                if manager_chat_id in self.manager_chat_ids
                else (manager_name or lead.manager_name or "Менеджер")
            )
            previous_owner = lead.manager_chat_id
            self.store.update_lead(
                lead.id, manager_chat_id=str(manager_chat_id), manager_name=owner_name
            )
            lead.manager_chat_id = str(manager_chat_id)
            lead.manager_name = owner_name
            if previous_owner and str(previous_owner) != str(manager_chat_id):
                self.store.audit(
                    lead.id, "manager_reassigned", f"manager:{manager_chat_id}", f"from={previous_owner}"
                )
            await self._set_manual_mode(lead, manager_chat_id, owner_name)
            await self._mark_notifications_taken(lead, owner_name)
        self.store.add_message(lead.id, "manager", "text", clean_text)
        self.store.audit(lead.id, "manager_message", f"manager:{manager_chat_id}", clean_text[:100])
        await self._kick_side_effects(lead.id)
        if lead.telegram_user_id:
            delivered = await self.notifier.send_client_message(
                int(lead.telegram_user_id), clean_text
            )
            if not delivered:
                return "Сообщение сохранено в карточке, но не доставлено клиенту (возможно, он заблокировал бота)."
            return None
        return (
            "Клиент пришёл с сайта, сообщение сохранено в карточке. "
            f"Свяжитесь с ним по телефону {lead.phone or ''}."
        )

    async def finish_manual_dialog(
        self,
        manager_chat_id: int,
        reply_to_message_id: int | None = None,
        lead_id: str | None = None,
    ) -> str:
        lead: Lead | None = None
        if lead_id:
            lead = self.store.get_lead(lead_id)
        if lead is None and reply_to_message_id:
            linked_id = self.store.get_link_lead_id(manager_chat_id, reply_to_message_id)
            if linked_id:
                lead = self.store.get_lead(linked_id)
        if lead is None:
            manual_leads = self.store.list_manual_leads_for_chat(manager_chat_id)
            if len(manual_leads) == 1:
                lead = manual_leads[0]
            elif len(manual_leads) > 1:
                return "У вас несколько заявок в работе. Ответьте /done на сообщение конкретного клиента."
            else:
                return "Нет активной заявки."
        if lead.is_closed:
            return "Заявка уже закрыта."
        if not lead.manual_mode:
            return "Заявка уже не в ручном режиме."
        if lead.manager_chat_id and str(lead.manager_chat_id) != str(manager_chat_id):
            return "Заявка в работе у другого менеджера."
        self.store.update_lead(lead.id, manual_mode=False, closed_at=utc_now_iso())
        lead.manual_mode = False
        lead.closed_at = utc_now_iso()
        self.store.audit(lead.id, "manual_off", f"manager:{manager_chat_id}", "dialog closed")
        self.store.add_message(
            lead.id,
            "system",
            "event",
            f"Диалог завершён, заявка закрыта. Менеджер: {lead.manager_name or 'Менеджер'}.",
        )
        if lead.telegram_user_id:
            await self.notifier.send_client_message(
                int(lead.telegram_user_id),
                "Диалог с менеджером завершён. Спасибо за обращение!",
            )
        await self._kick_side_effects(lead.id)
        await self._mark_notifications_finished(lead)
        return "Диалог завершён, заявка закрыта. Клиенту отправлено уведомление."

    async def _forward_client_message_to_manager(
        self, lead: Lead, text: str, kind: str, message_id: int | None = None
    ) -> None:
        if not lead.manager_chat_id:
            return
        try:
            chat_id = int(lead.manager_chat_id)
        except ValueError:
            return
        who = f"Клиент {lead.name}" if lead.name else "Клиент"
        label = " (голосовое, расшифровка)" if kind == "voice" else ""
        try:
            sent_id = await self.notifier.send_manager_message(
                chat_id, f"{who}{label}: {text}"[:4000]
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to forward client message to manager: %s", type(exc).__name__)
            return
        if sent_id:
            self.store.add_manager_link(chat_id, int(sent_id), lead.id)
            if message_id:
                self.store.mark_message_forwarded(message_id)

    async def _forward_pending_client_messages(self, lead: Lead) -> None:
        """Send messages the client wrote after the card was created to the manager."""
        if not lead.manager_chat_id or not lead.telegram_user_id:
            return
        try:
            chat_id = int(lead.manager_chat_id)
        except ValueError:
            return
        pending = self.store.list_unforwarded_client_messages(lead.id)
        if not pending:
            return
        who = f"Клиент {lead.name}" if lead.name else "Клиент"
        forwarded = 0
        for message in pending:
            if message.kind == "form":
                if message.id is not None:
                    self.store.mark_message_forwarded(message.id)
                continue
            label = " (голосовое, расшифровка)" if message.kind == "voice" else ""
            try:
                sent_id = await self.notifier.send_manager_message(
                    chat_id,
                    f"{who} (сообщение после заявки){label}: {message.text}"[:4000],
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Failed to forward queued client message to manager: %s", type(exc).__name__
                )
                continue
            if sent_id:
                self.store.add_manager_link(chat_id, int(sent_id), lead.id)
                if message.id is not None:
                    self.store.mark_message_forwarded(message.id)
                forwarded += 1
        self.store.audit(
            lead.id,
            "post_completion_forwarded",
            f"manager:{chat_id}",
            f"messages={forwarded}/{len(pending)}",
        )

    # ------------------------------------------------------------------ security: injections and blacklist

    async def _handle_injection(self, lead: Lead, clean_text: str) -> str:
        user_id = lead.telegram_user_id
        username = lead.telegram_username
        attempts = (
            self.store.register_injection_attempt(user_id, username)
            if user_id is not None
            else 1
        )
        self.store.audit(lead.id, "injection_detected", "system", clean_text[:120])
        if attempts < 2:
            if not lead.injection_flag:
                self.store.update_lead(lead.id, injection_flag=True)
                lead.injection_flag = True
            self.store.audit(lead.id, "injection_refused", "system", f"attempt={attempts}")
            # Calm refusal, then back to the lead. No strikes or bans are mentioned.
            reply = injection_refusal(
                "" if lead.manual_mode else next_question(lead), clean_text
            )
            self.store.add_message(lead.id, "bot", "text", reply)
            await self._notify_security_warning(lead, clean_text)
            if lead.trello_card_id:
                await self._update_card(lead)
            await self._kick_side_effects(lead.id)
            logger.warning("Prompt injection refused for lead %s", lead.id)
            return reply

        if user_id is not None:
            self.store.block_user(user_id, username, "prompt_injection")
            logger.warning("User %s blocked after repeated prompt injection", user_id)
        self.store.update_lead(lead.id, injection_flag=True, blocked_flag=True)
        lead.injection_flag = True
        lead.blocked_flag = True
        self.store.audit(
            lead.id,
            "user_blocked",
            "system",
            f"username={username or '-'} user_id={user_id or '-'} reason=prompt_injection",
        )
        self.store.add_message(
            lead.id,
            "system",
            "event",
            "Аккаунт заблокирован: повторная попытка промпт-инъекции. "
            f"Пользователь: @{username or 'без username'} (id {user_id or '?'}).",
        )
        self.store.add_message(lead.id, "bot", "text", BLOCKED_MESSAGE)
        if self.store.try_mark_completed(lead.id):
            self.store.audit(lead.id, "lead_completed", "system", "reason=security_block")
        lead = self.store.get_lead(lead.id) or lead
        await self._ensure_card(lead)
        lead = self.store.get_lead(lead.id) or lead
        if lead.trello_card_id:
            await self._update_card(lead)
            await self._sync_comments(lead)
        alert_sent = await self._notify_security_block(lead, username, user_id)
        if alert_sent and lead.trello_card_id:
            self.store.update_lead(lead.id, notified=True)
            lead.notified = True
        return BLOCKED_MESSAGE

    async def _update_card(self, lead: Lead) -> None:
        if not lead.trello_card_id:
            return
        updater = getattr(self.trello, "update_card", None)
        if updater is None:
            return
        try:
            await updater(lead.trello_card_id, lead)
        except Exception as exc:  # noqa: BLE001
            logger.error("Trello card update failed for lead %s: %s", lead.id, type(exc).__name__)

    async def _notify_security_warning(self, lead: Lead, clean_text: str) -> None:
        if not self.manager_chat_ids:
            return
        uname = f"@{lead.telegram_username}" if lead.telegram_username else "без username"
        snippet = re.sub(r"\s+", " ", clean_text).strip()[:120]
        text = (
            f"Клиент {uname} (Telegram ID {lead.telegram_user_id or '?'}) попытался сбить бота, "
            f"прислал сообщение с инъекцией:\n«{snippet}»\n"
            "Клиенту отправлен отказ, бот продолжил заявку как обычно. "
            "О клиента не предупреждаем: повторится ещё раз, аккаунт уйдёт в блок."
        )
        for chat_id in self.manager_chat_ids:
            try:
                await self.notifier.send_manager_message(chat_id, text)
                self.store.audit(lead.id, "security_warning_sent", "system", f"chat={chat_id}")
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Failed to send security warning to manager chat %s: %s",
                    chat_id,
                    type(exc).__name__,
                )

    async def _notify_security_block(
        self, lead: Lead, username: str | None, user_id: int | None
    ) -> bool:
        if not self.manager_chat_ids:
            return False
        uname = f"@{username}" if username else "без username"
        card_part = lead.trello_card_url or "создаётся"
        text = (
            f"Аккаунт заблокирован: {uname} (Telegram ID {user_id or '?'}).\n"
            "Причина: повторная попытка взлома бота.\n"
            f"Карточка: {card_part}, помечена как ОПАСНЫЙ КОНТАКТ.\n"
            "Бот для этого пользователя отключён."
        )
        all_sent = True
        for chat_id in self.manager_chat_ids:
            try:
                sent_id = await self.notifier.send_manager_message(chat_id, text)
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Failed to send security block alert to manager chat %s: %s",
                    chat_id,
                    type(exc).__name__,
                )
                all_sent = False
                continue
            if sent_id:
                self.store.audit(lead.id, "security_block_sent", "system", f"chat={chat_id}")
            else:
                all_sent = False
        return all_sent

    # ------------------------------------------------------------------ extraction

    async def _extract(
        self,
        lead: Lead,
        history: list[Message],
        text: str,
        hint: str | None = None,
        alt_text: str | None = None,
    ) -> Extraction:
        if self.extractor is not None:
            try:
                return await self.extractor.extract(
                    lead, history, text, hint=hint, alt_text=alt_text
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "LLM extraction failed for lead %s: %s; using rule fallback",
                    lead.id,
                    type(exc).__name__,
                )
                self.store.audit(lead.id, "llm_fallback", "system", type(exc).__name__)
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
            if (
                deadline
                and not deadline_in_past(deadline)
                and not deadline_too_far(deadline)
                and deadline != lead.deadline
            ):
                lead.deadline = deadline
                updates["deadline"] = deadline
        if extraction.name:
            name = normalize_customer_name(extraction.name)
            if name and name != lead.name:
                lead.name = name
                updates["name"] = name
        if extraction.contact_name:
            contact_name = normalize_contact_name(extraction.contact_name)
            if contact_name and contact_name != lead.contact_name:
                lead.contact_name = contact_name
                updates["contact_name"] = contact_name
        if extraction.phone:
            phone = normalize_phone(extraction.phone)
            if phone and phone != lead.phone:
                lead.phone = phone
                updates["phone"] = phone
        if updates:
            self.store.update_lead(lead.id, **updates)
            self.store.audit(lead.id, "fields_updated", "system", ",".join(sorted(updates)))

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
            if lead is None or lead.status != STATUS_COMPLETED:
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
        self.store.audit(lead.id, "card_created", "system", card_id)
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
        if not self.manager_chat_ids:
            logger.error("MANAGER_CHAT_ID is not configured; manager notification skipped")
            self.store.audit(lead.id, "notify_skipped", "system", "no manager chats")
            return
        chat_id, manager_name = self.store.assign_manager(lead.id, self.manager_chat_ids)
        if not chat_id:
            logger.error("Failed to assign manager for lead %s", lead.id)
            return
        lead.manager_chat_id = str(chat_id)
        lead.manager_name = manager_name
        self.store.audit(lead.id, "manager_assigned", "system", f"{manager_name} chat={chat_id}")
        text = format_manager_notification(lead, lead.trello_card_url, manager_name)
        all_sent = True
        for target_chat in self.manager_chat_ids:
            if self.store.has_manager_link(lead.id, target_chat):
                continue
            try:
                message_id = await self.notifier.send_manager_notification(
                    target_chat, text, lead.trello_card_url, lead.id
                )
            except Exception as exc:  # noqa: BLE001
                logger.error(
                    "Manager notification failed for lead %s chat %s: %s",
                    lead.id,
                    target_chat,
                    type(exc).__name__,
                )
                all_sent = False
                continue
            if message_id:
                self.store.add_manager_link(target_chat, int(message_id), lead.id)
                self.store.audit(lead.id, "notified", "system", f"chat={target_chat}")
            else:
                all_sent = False
        if all_sent:
            self.store.update_lead(lead.id, notified=True)
            lead.notified = True
        else:
            logger.error("Manager notification was not delivered to all chats for lead %s", lead.id)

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
