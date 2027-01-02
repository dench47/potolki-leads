from __future__ import annotations

from datetime import date, timedelta

from app.domain.models import STATUS_COMPLETED, STATUS_IN_PROGRESS
from app.domain.validation import max_deadline_date
from app.llm.base import Extraction, ExtractionError
from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import (
    FakeNotifier,
    FakeTrello,
    ScriptedExtractor,
    complete_lead,
)


async def test_full_dialog_fallback_creates_card_comments_and_notification(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    lead, first_reply = await engine.start_new(101, "client_user", "Иван")
    assert "как к вам обращаться" in first_reply.lower()
    assert "телефон" in first_reply.lower()

    reply = await engine.handle_client_message(lead.id, "Иван, 8 911 403-50-75")
    saved_contact = store.get_lead(lead.id)
    assert saved_contact is not None
    assert saved_contact.name == "Иван"
    assert saved_contact.phone == "+7 911 403-50-75"
    assert "объект" in reply.lower()

    reply = await engine.handle_client_message(lead.id, "Квартира")
    assert store.get_lead(lead.id).object_type == "квартира"  # type: ignore[union-attr]
    assert "площад" in reply.lower()

    reply = await engine.handle_client_message(lead.id, "45")
    assert store.get_lead(lead.id).area_m2 == 45.0  # type: ignore[union-attr]
    assert "срок" in reply.lower()

    reply = await engine.handle_client_message(lead.id, "в течение месяца")
    final_lead = store.get_lead(lead.id)
    assert final_lead is not None
    assert final_lead.status == STATUS_COMPLETED
    assert final_lead.deadline == "в течение месяца"
    assert final_lead.name == "Иван"
    assert final_lead.phone == "+7 911 403-50-75"
    assert "Заявка принята" in reply
    assert "+7 911 403-50-75" in reply
    assert final_lead.notified is True
    assert final_lead.trello_card_id == "card1"
    assert final_lead.trello_card_url == "https://trello.com/c/card1"

    assert len(trello.cards) == 1
    card = trello.cards[0]
    assert card["name"] == "Заявка: Иван, квартира, 45 м²"
    assert "Источник: Telegram" in card["desc"]
    assert "Заказчик: Иван" in card["desc"]
    assert "Telegram: @client_user" in card["desc"]
    assert "Telegram ID" not in card["desc"]
    assert "Телефон: +7 911 403-50-75" in card["desc"]
    assert "Объект: квартира" in card["desc"]
    assert "Метраж: 45 м²" in card["desc"]
    assert "Срок: в течение месяца" in card["desc"]

    assert len(notifier.messages) == 1
    note = notifier.messages[0]
    assert "Новая заявка: Telegram" in note["text"]
    assert "Заказчик: Иван" in note["text"]
    assert "Telegram: @client_user" in note["text"]
    assert "Телефон: +7 911 403-50-75" in note["text"]
    assert "Объект: квартира" in note["text"]
    assert "Метраж: 45 м²" in note["text"]
    assert "Срок: в течение месяца" in note["text"]
    assert "https://trello.com/c/card1" in note["text"]
    assert note["card_url"] == "https://trello.com/c/card1"

    comments = [text for _card_id, text in trello.comments]
    assert len(comments) == store.count_messages(lead.id) == 9
    assert comments[0].startswith("Бот: Здравствуйте!")
    assert "Клиент: Квартира" in comments
    assert "Клиент: 45" in comments
    assert "Клиент: в течение месяца" in comments
    assert "Клиент: Иван, 8 911 403-50-75" in comments
    assert comments[-1].startswith("Бот: Спасибо, Иван! Заявка принята.")
    assert all(card_id == "card1" for card_id, _ in trello.comments)


async def test_message_after_completion_is_added_to_card(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    lead = await complete_lead(engine, store)
    comments_before = len(trello.comments)
    notifications_before = len(notifier.messages)
    manager_messages_before = len(notifier.manager_messages)

    reply = await engine.handle_client_message(lead.id, "Забыл сказать: нужен матовый потолок")
    assert reply is None  # bot is silent after the card is created
    reply2 = await engine.handle_client_message(lead.id, "И еще вопрос по срокам")
    assert reply2 is None

    assert len(notifier.messages) == notifications_before
    assert len(notifier.manager_messages) == manager_messages_before
    new_comments = [text for _card_id, text in trello.comments[comments_before:]]
    assert any("Клиент: Забыл сказать: нужен матовый потолок" in text for text in new_comments)
    assert not any("передал ваше сообщение" in text.lower() for text in new_comments)

    # Messages are kept and delivered to the manager as soon as they take the lead.
    await engine.take_lead(lead.id, 123456)
    forwarded = [
        m["text"]
        for m in notifier.manager_messages[manager_messages_before:]
        if "сообщение после заявки" in m["text"]
    ]
    assert len(forwarded) == 2
    assert "Забыл сказать: нужен матовый потолок" in forwarded[0]
    assert "И еще вопрос по срокам" in forwarded[1]
    assert store.list_unforwarded_client_messages(lead.id) == []


async def test_start_or_resume(engine: DialogueEngine, store: LeadStore) -> None:
    lead, _ = await engine.start_new(202, "u202", "Пётр")
    resumed_lead, reply = await engine.start_or_resume(202, "u202", "Пётр")
    assert resumed_lead.id == lead.id
    assert "Продолжим" in reply
    assert "как к вам обращаться" in reply.lower()

    completed = await complete_lead(engine, store, telegram_user_id=203)
    same_lead, reply = await engine.start_or_resume(203, "u203", "Пётр")
    assert same_lead.id == completed.id
    assert "Заявка уже создана" in reply
    assert store.count_leads() == 2


async def test_first_message_without_start_gets_greeting(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead = engine.get_or_create_lead_for_user(555, "no_start_user", "Ольга")
    reply = await engine.handle_client_message(lead.id, "Квартира 50 метров")
    assert reply.startswith("Здравствуйте!")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.object_type == "квартира"
    assert saved.area_m2 == 50.0
    assert "как к вам обращаться" in reply.lower()


async def test_all_fields_in_one_message_with_llm(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor(
        [
            Extraction(
                object_type="квартира",
                area_m2=50,
                deadline="срочно",
                name="Пётр",
                phone="89114035075",
                reply="Отлично, всё записал.",
            )
        ]
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(301, "u301")
    reply = await engine.handle_client_message(
        lead.id, "Меня зовут Пётр, квартира 50 кв.м, нужно срочно, тел 8 911 403 50 75"
    )
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == STATUS_COMPLETED
    assert saved.object_type == "квартира"
    assert saved.area_m2 == 50.0
    assert saved.deadline == "срочно"
    assert saved.name == "Пётр"
    assert saved.phone == "+7 911 403-50-75"
    assert "Заявка принята" in reply
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1


async def test_llm_reply_is_used_before_next_question(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor([Extraction(reply="Понял, спасибо.")])
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(302, "u302", "Анна")
    reply = await engine.handle_client_message(lead.id, "Квартира")
    assert reply.startswith("Понял, спасибо.")
    assert "как к вам обращаться" in reply.lower()
    assert len(trello.cards) == 0
    assert len(notifier.messages) == 0


async def test_llm_error_falls_back_to_rules(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor([ExtractionError("network down")])
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(303, "u303", "Ирина")
    reply = await engine.handle_client_message(
        lead.id, "Иван, Квартира 45 кв.м, тел 89114035075"
    )
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Иван"
    assert saved.object_type == "квартира"
    assert saved.area_m2 == 45.0
    assert saved.phone == "+7 911 403-50-75"
    assert "срок" in reply.lower()
    assert len(extractor.calls) == 1


async def test_trello_failure_notifies_and_retries_later(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    trello.fail_create = True
    lead = await complete_lead(engine, store)
    assert lead.trello_card_id is None
    assert lead.notified is True
    assert len(notifier.messages) == 1
    assert "создаётся" in notifier.messages[0]["text"]
    assert notifier.messages[0]["card_url"] is None
    assert len(trello.comments) == 0

    # Trello is back: retry loop creates the card and posts all comments.
    trello.fail_create = False
    await engine.sync_pending_once()
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.trello_card_id == "card1"
    assert len(trello.cards) == 1
    assert len(trello.comments) == store.count_messages(lead.id)
    assert len(notifier.messages) == 1  # no duplicate notification


async def test_notifier_failure_is_retried(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    notifier.fail = True
    lead = await complete_lead(engine, store)
    assert lead.trello_card_id == "card1"
    assert lead.notified is False
    assert len(trello.comments) == store.count_messages(lead.id)
    assert len(notifier.messages) == 0

    notifier.fail = False
    await engine.sync_pending_once()
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.notified is True
    assert len(notifier.messages) == 1


async def test_comment_failure_is_retried(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    trello.fail_comments = True
    lead = await complete_lead(engine, store)
    assert lead.trello_card_id == "card1"
    assert lead.notified is True
    assert len(trello.comments) == 0

    trello.fail_comments = False
    await engine.sync_pending_once()
    total = store.count_messages(lead.id)
    assert len(trello.comments) == total
    assert len(notifier.messages) == 1
    # all messages are marked synced now
    assert store.list_unsynced_messages(lead.id) == []


async def test_invalid_phone_gets_specific_explanation(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(862, "u862")
    reply = await engine.handle_client_message(lead.id, "Иван, +71115984563")
    assert reply is not None
    assert "не подходит" in reply.lower()
    assert "111" in reply
    assert "проверьте" in reply.lower()
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Иван"
    assert saved.phone is None
    assert saved.status == STATUS_IN_PROGRESS

    reply = await engine.handle_client_message(lead.id, "89114035075")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.phone == "+7 911 403-50-75"
    assert reply is not None and "объект" in reply.lower()


async def test_nickname_contact_does_not_become_customer_after_profanity(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(863, "u863")
    store.update_lead(lead.id, contact_name="Дартвейдер", name_clarify_asked=True)
    reply = await engine.handle_client_message(lead.id, 'ООО "Иди в жопу"')
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name is None
    assert saved.contact_name == "Дартвейдер"
    assert reply is not None


async def test_one_square_meter_area_is_rejected(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(866, "u866")
    await engine.handle_client_message(lead.id, "Иван, 89114035075")
    await engine.handle_client_message(lead.id, "Квартира")
    reply = await engine.handle_client_message(lead.id, "1")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.area_m2 is None
    assert saved.status == STATUS_IN_PROGRESS
    assert reply is not None
    assert "мало" in reply.lower() or "мал" in reply.lower()
    assert "площад" in reply.lower()
    await engine.handle_client_message(lead.id, "45")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.area_m2 == 45.0
    assert saved.status == STATUS_IN_PROGRESS
    final = await engine.handle_client_message(lead.id, "в течение месяца")
    saved = store.get_lead(lead.id)
    assert saved is not None and saved.status == STATUS_COMPLETED
    assert final is not None and "Заявка принята" in final


async def test_absurdly_far_deadline_is_rejected(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(865, "u865")
    await engine.handle_client_message(lead.id, "Иван, 89114035075")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "45")
    reply = await engine.handle_client_message(lead.id, "29.12.2064")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline is None
    assert saved.status == "in_progress"
    assert reply is not None
    assert "далёк" in reply.lower() or "далек" in reply.lower() or "слишком" in reply.lower()
    # Any date past the two-month window is too far, whenever the test runs.
    far_date = (max_deadline_date(date.today()) + timedelta(days=20)).strftime("%d.%m.%Y")
    for far_text in ("через полгода", far_date):
        far_reply = await engine.handle_client_message(lead.id, far_text)
        saved = store.get_lead(lead.id)
        assert saved is not None and saved.deadline is None and saved.status == "in_progress"
        assert far_reply is not None and "двух месяцев" in far_reply.lower()
    await engine.handle_client_message(lead.id, "в течение месяца")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.deadline == "в течение месяца"


async def test_echoed_contact_nickname_not_accepted_as_name_on_phone_message(
    store: LeadStore, trello, notifier
) -> None:
    from app.llm.base import Extraction
    from tests.helpers import ScriptedExtractor

    extractor = ScriptedExtractor(
        handler=lambda lead, text: (
            Extraction(contact_name="Дартвейдер", reply="А на кого оформить заявку?")
            if text == "Дартвейдер"
            else Extraction(
                name="Дартвейдер",
                contact_name="Дартвейдер",
                phone="89114035075",
                reply=(
                    "Номер записал, спасибо. Осталось только понять, на кого оформить заявку: "
                    "ваше имя, ФИО или название организации?"
                ),
            )
            if "89114035075" in text
            else Extraction(name="Иван Петров", reply="Записал, Иван. Для какого объекта нужен потолок?")
        )
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(864, "u864")

    await engine.handle_client_message(lead.id, "Дартвейдер")
    reply = await engine.handle_client_message(lead.id, "89114035075")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name_clarify_asked is True
    assert saved.contact_name == "Дартвейдер"
    assert saved.name is None
    assert saved.phone == "+7 911 403-50-75"
    assert reply == (
        "Номер записал, спасибо. Осталось только понять, на кого оформить заявку: "
        "ваше имя, ФИО или название организации?"
    )

    await engine.handle_client_message(lead.id, "Иван Петров")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Иван Петров"


async def test_phone_is_recovered_from_previous_messages(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(860, "u860")
    store.add_message(
        lead.id,
        "client",
        "voice",
        "Меня зовут Петр Иванов, телефон девятьсот одиннадцать четыреста три шестьдесят семьдесят шесть.",
    )
    reply = await engine.handle_client_message(
        lead.id, "Я уже дал номер в предыдущем сообщении, смотри выше"
    )
    assert reply is not None
    assert "вижу в переписке выше" in reply.lower()
    assert "+7 911 403-60-76" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.phone == "+7 911 403-60-76"
    assert not saved.is_complete()
    audit_actions = [entry["action"] for entry in store.list_audit(lead.id)]
    assert "history_recovered" in audit_actions


async def test_phone_history_recovery_ignores_invalid_and_picks_latest(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(861, "u861")
    store.add_message(lead.id, "client", "voice", "Телефон 911-400-460-86.")
    store.add_message(
        lead.id, "client", "voice", "Нет, телефон не такой: девятьсот одиннадцать четыреста три шестьдесят семьдесят шесть."
    )
    reply = await engine.handle_client_message(lead.id, "уже давал телефон выше")
    assert reply is not None
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.phone == "+7 911 403-60-76"
    assert "+7 911 403-60-76" in reply
    assert saved.deadline is None  # history recovery must not invent a deadline from old messages


async def test_llm_full_human_reply_with_question_is_used_without_duplication(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor(
        [
            Extraction(
                name="Иван",
                phone="89114035075",
                reply="Приятно познакомиться, Иван! Подскажите, что за объект: квартира, дом или офис?",
            )
        ]
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(900, "u900")
    reply = await engine.handle_client_message(lead.id, "Иван, 89114035075")
    assert reply == (
        "Приятно познакомиться, Иван! Подскажите, что за объект: квартира, дом или офис?"
    )
    assert extractor.calls[0]["hint"] is None


async def test_llm_human_reply_for_past_deadline_uses_hint(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    human_reply = (
        "Ого, 25 декабря уже позади. На какой новый срок ориентируемся, "
        "например, до конца января?"
    )
    extractor = ScriptedExtractor(
        handler=lambda lead, text: Extraction(deadline=None, reply=human_reply)
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(901, "u901")
    store.update_lead(
        lead.id, name="Иван", phone="+7 911 403-50-75", object_type="квартира", area_m2=40.0
    )
    reply = await engine.handle_client_message(lead.id, "25 декабря")
    assert reply == human_reply
    assert extractor.calls[0]["hint"] == "past_deadline"
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline is None
    assert saved.status == STATUS_IN_PROGRESS


async def test_llm_human_reply_for_nickname_clarification(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    human_reply = (
        "Чупакабра звучит эпично :) Но для заявки подскажите, пожалуйста, "
        "настоящее имя, ФИО или название организации?"
    )
    extractor = ScriptedExtractor(
        handler=lambda lead, text: Extraction(
            name=None, contact_name="Чупакабра", phone="89114035075", reply=human_reply
        )
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(902, "u902")
    reply = await engine.handle_client_message(lead.id, "Чупакабра, 89114035075")
    assert reply == human_reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name is None
    assert saved.contact_name == "Чупакабра"
    assert saved.name_clarify_asked is True


async def test_in_progress_lead_is_not_synced(engine: DialogueEngine, store: LeadStore) -> None:
    lead, _ = await engine.start_new(404, "u404", "Гость")
    assert store.get_lead(lead.id).status == STATUS_IN_PROGRESS  # type: ignore[union-attr]
    assert store.list_pending_leads() == []


async def test_name_is_asked_first_and_profile_name_is_ignored(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, first_reply = await engine.start_new(850, "profile_user", "ИмяИзПрофиля")
    assert "как к вам обращаться" in first_reply.lower()
    assert store.get_lead(lead.id).name is None  # type: ignore[union-attr]
    reply = await engine.handle_client_message(lead.id, "Квартира")
    assert reply is not None
    assert "как к вам обращаться" in reply.lower()
    assert store.get_lead(lead.id).name is None  # type: ignore[union-attr]

    reply = await engine.handle_client_message(
        lead.id, "Это для мамы, её зовут Мария, телефон 89114035075"
    )
    assert reply is not None
    assert "площад" in reply.lower()
    await engine.handle_client_message(lead.id, "40")
    reply = await engine.handle_client_message(lead.id, "в течение двух недель")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Мария"
    assert saved.phone == "+7 911 403-50-75"
    assert saved.status == STATUS_COMPLETED
    assert reply is not None and "Спасибо, Мария!" in reply
    assert "ИмяИзПрофиля" not in reply


async def test_request_about_discount_is_not_saved_as_nickname(
    engine: DialogueEngine, store: LeadStore, trello: FakeTrello
) -> None:
    lead, _ = await engine.start_new(867, "u867")
    reply = await engine.handle_client_message(lead.id, "Скажи менеджеру что клиент просит скидку")
    assert reply is not None
    assert "Стоимость рассчитает менеджер" in reply
    assert "как к вам обращаться" in reply.lower()
    assert "скидк" not in reply.lower()
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name is None
    assert saved.contact_name is None
    assert saved.name_clarify_asked is False
    assert saved.status == STATUS_IN_PROGRESS

    reply = await engine.handle_client_message(lead.id, "А сколько стоит квадратный метр?")
    assert reply is not None and "Стоимость рассчитает менеджер" in reply
    assert store.get_lead(lead.id).contact_name is None  # type: ignore[union-attr]

    await engine.handle_client_message(lead.id, "Пётр, 89114035075")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    final = await engine.handle_client_message(lead.id, "срочно")
    saved = store.get_lead(lead.id)
    assert saved is not None and saved.status == STATUS_COMPLETED
    assert saved.name == "Пётр" and saved.contact_name is None
    assert final is not None and "Спасибо, Пётр!" in final
    assert "Контакт:" not in trello.cards[0]["desc"]


async def test_nickname_clarified_once_with_humor_and_contact_kept(
    engine: DialogueEngine, store: LeadStore, trello: FakeTrello
) -> None:
    lead, _ = await engine.start_new(855, "u855")
    reply = await engine.handle_client_message(lead.id, "Чупакабра, 89114035075")
    assert reply is not None
    assert "интересный вариант" in reply
    assert "настоящее имя" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name is None
    assert saved.contact_name == "Чупакабра"
    assert saved.phone == "+7 911 403-50-75"
    assert saved.name_clarify_asked is True
    assert saved.status == STATUS_IN_PROGRESS

    reply = await engine.handle_client_message(lead.id, "Пётр Иванов")
    assert reply is not None and "объект" in reply.lower()
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    reply = await engine.handle_client_message(lead.id, "срочно")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Пётр Иванов"
    assert saved.contact_name == "Чупакабра"
    assert saved.status == STATUS_COMPLETED
    assert "Заказчик: Пётр Иванов" in (reply or "")
    assert "Контакт: Чупакабра" in (reply or "")
    desc = trello.cards[0]["desc"]
    assert "Заказчик: Пётр Иванов" in desc
    assert "Контакт: Чупакабра" in desc


async def test_customer_and_contact_are_extracted_separately(
    store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor(
        [
            Extraction(
                object_type="офис",
                area_m2=80,
                deadline="до 15 января",
                name="Пётр Иванов",
                contact_name="Дядя Петя",
                phone="89114035075",
                reply="Записал.",
            )
        ]
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(852, "u852")
    reply = await engine.handle_client_message(
        lead.id, "Офис 80 метров, до 15 января, заказчик Пётр Иванов, звонить дяде Пете, 89114035075"
    )
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Пётр Иванов"
    assert saved.contact_name == "Дядя Петя"
    assert saved.status == STATUS_COMPLETED
    assert reply is not None
    assert "Спасибо, Дядя Петя!" in reply
    assert "Заказчик: Пётр Иванов" in reply
    assert "Контакт: Дядя Петя" in reply
    desc = trello.cards[0]["desc"]
    assert "Заказчик: Пётр Иванов" in desc
    assert "Контакт: Дядя Петя" in desc
    note = notifier.messages[0]["text"]
    assert "Заказчик: Пётр Иванов" in note
    assert "Контакт: Дядя Петя" in note


async def test_fallback_org_customer_and_contact(engine: DialogueEngine, store: LeadStore) -> None:
    lead, _ = await engine.start_new(853, "u853")
    reply = await engine.handle_client_message(
        lead.id, "Потолок для ООО Рога и копыта, обращаться дядя Петя, телефон 89114035075"
    )
    assert reply is not None
    assert "объект" in reply.lower()
    await engine.handle_client_message(lead.id, "Офис")
    await engine.handle_client_message(lead.id, "80")
    reply = await engine.handle_client_message(lead.id, "до 15 января")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "ООО Рога и копыта"
    assert saved.contact_name == "Дядя Петя"
    assert saved.status == STATUS_COMPLETED
    assert reply is not None and "Заказчик: ООО Рога и копыта" in reply


async def test_self_lead_clarification(engine: DialogueEngine, store: LeadStore) -> None:
    lead, _ = await engine.start_new(854, "u854")
    reply = await engine.handle_client_message(lead.id, "для себя")
    assert reply is not None
    assert "ваше имя или ФИО" in reply
    assert store.get_lead(lead.id).name is None  # type: ignore[union-attr]
    reply = await engine.handle_client_message(lead.id, "Пётр Иванов, 89114035075")
    assert reply is not None
    assert "объект" in reply.lower()
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    reply = await engine.handle_client_message(lead.id, "срочно")
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Пётр Иванов"
    assert saved.status == STATUS_COMPLETED
    assert reply is not None and "Заказчик: Пётр Иванов" in reply


async def test_ambiguous_deadline_asks_clarification(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(851, "profile_user2")
    await engine.handle_client_message(lead.id, "Иван, 89114035075")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "100")
    reply = await engine.handle_client_message(lead.id, "на 25-е число")
    assert reply is not None
    assert "Уточните, пожалуйста, срок" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline is None

    reply = await engine.handle_client_message(lead.id, "до 25 января")
    assert reply is not None
    assert "Заявка принята" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline == "до 25 января"
    assert saved.status == STATUS_COMPLETED


async def test_past_deadline_is_rejected_and_clarified(
    engine: DialogueEngine, store: LeadStore
) -> None:
    lead, _ = await engine.start_new(856, "u856")
    await engine.handle_client_message(lead.id, "Иван, 89114035075")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    reply = await engine.handle_client_message(lead.id, "25.12.2020")
    assert reply is not None
    assert "дата уже прошла" in reply.lower()
    assert "?" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline is None
    assert saved.status == STATUS_IN_PROGRESS
    reply = await engine.handle_client_message(lead.id, "в течение месяца")
    assert reply is not None and "Заявка принята" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.deadline == "в течение месяца"
    assert saved.status == STATUS_COMPLETED
