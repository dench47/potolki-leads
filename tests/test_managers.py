from __future__ import annotations

from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import FakeNotifier, FakeTrello, complete_lead


def _engine(store: LeadStore, chat_ids: list[int]) -> tuple[DialogueEngine, FakeNotifier, FakeTrello]:
    notifier = FakeNotifier(chat_ids=chat_ids)
    trello = FakeTrello()
    engine = DialogueEngine(
        store, trello, notifier, None, manager_chat_ids=chat_ids, sync_interval_sec=3600
    )
    return engine, notifier, trello


async def test_round_robin_responsible_and_broadcast_to_both_managers(store: LeadStore) -> None:
    engine, notifier, trello = _engine(store, [111, 222])
    lead1 = await complete_lead(engine, store, telegram_user_id=701)
    lead2 = await complete_lead(engine, store, telegram_user_id=702)
    lead3 = await complete_lead(engine, store, telegram_user_id=703)

    assert (lead1.manager_chat_id, lead1.manager_name) == ("111", "Менеджер 1")
    assert (lead2.manager_chat_id, lead2.manager_name) == ("222", "Менеджер 2")
    assert (lead3.manager_chat_id, lead3.manager_name) == ("111", "Менеджер 1")
    # Each lead notification is broadcast to both manager chats, responsible alternates.
    assert [m["chat_id"] for m in notifier.messages] == [111, 222, 111, 222, 111, 222]
    by_lead: dict[str, list[dict]] = {}
    for message in notifier.messages:
        by_lead.setdefault(message["lead_id"], []).append(message)
    assert {chat_ids for lead_id in by_lead for chat_ids in [tuple(m["chat_id"] for m in by_lead[lead_id])]} == {
        (111, 222)
    }
    assert all("Ответственный: Менеджер 1" in m["text"] for m in by_lead[lead1.id])
    assert all("Ответственный: Менеджер 2" in m["text"] for m in by_lead[lead2.id])
    assert all("Ответственный: Менеджер 1" in m["text"] for m in by_lead[lead3.id])
    assert len(trello.cards) == 3

    # Rotation survives an engine restart (stored in SQLite kv).
    engine2, notifier2, _ = _engine(store, [111, 222])
    lead4 = await complete_lead(engine2, store, telegram_user_id=704)
    assert (lead4.manager_chat_id, lead4.manager_name) == ("222", "Менеджер 2")
    assert [m["chat_id"] for m in notifier2.messages] == [111, 222]
    assert all("Ответственный: Менеджер 2" in m["text"] for m in notifier2.messages)


async def test_manager_take_and_reply_to_client(store: LeadStore) -> None:
    engine, notifier, trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=710)
    assert lead.manager_chat_id == "111"
    lead_notifications = [m for m in notifier.messages if m["lead_id"] == lead.id]
    assert len(lead_notifications) == 2

    result = await engine.take_lead(lead.id, 111)
    assert "взята в работу" in result.lower()
    taken = store.get_lead(lead.id)
    assert taken is not None
    assert taken.manual_mode is True
    assert notifier.client_messages[-1][0] == 710
    assert "менеджер" in notifier.client_messages[-1][1].lower()
    # Both manager notifications are marked as taken and buttons are removed;
    # only the owner's message gets the "Завершить диалог" button.
    assert len(notifier.edits) == 2
    assert all("Взята в работу: Менеджер 1" in edit["text"] for edit in notifier.edits)
    assert {edit["chat_id"]: edit["show_finish_button"] for edit in notifier.edits} == {
        111: True,
        222: False,
    }

    # Client message is forwarded to the manager and the bot does not auto-reply.
    reply = await engine.handle_client_message(lead.id, "Когда сможете приехать на замер?")
    assert reply is None
    forwarded = notifier.manager_messages[-1]
    assert forwarded["chat_id"] == 111
    assert "Когда сможете приехать на замер?" in forwarded["text"]
    assert forwarded["text"].startswith("Клиент Иван")
    comments = [text for _card_id, text in trello.comments]
    assert any(c == "Клиент: Когда сможете приехать на замер?" for c in comments)
    assert any(c == "Заявка взята в работу: Менеджер 1." for c in comments)

    # Manager replies to the forwarded message; the client sees a plain message.
    manager_reply = await engine.handle_manager_message(
        111, "Здравствуйте! Завтра в 10:00 удобно?", reply_to_message_id=forwarded["message_id"]
    )
    assert manager_reply is None
    assert notifier.client_messages[-1] == (710, "Здравствуйте! Завтра в 10:00 удобно?")
    comments = [text for _card_id, text in trello.comments]
    assert any(c == "Менеджер: Здравствуйте! Завтра в 10:00 удобно?" for c in comments)

    done = await engine.finish_manual_dialog(111)
    assert "заявка закрыта" in done.lower()
    after = store.get_lead(lead.id)
    assert after is not None
    assert after.manual_mode is False
    assert after.closed_at is not None
    assert notifier.client_messages[-1] == (710, "Диалог с менеджером завершён. Спасибо за обращение!")
    assert any("Диалог завершён, заявка закрыта." in edit["text"] for edit in notifier.edits)
    assert not any(edit["show_finish_button"] for edit in notifier.edits[-2:])
    comments = [text for _card_id, text in trello.comments]
    assert any("Диалог завершён, заявка закрыта. Менеджер: Менеджер 1." == c for c in comments)

    # After /done the client starts a new lead instead of writing into the closed one.
    closed_reply = await engine.handle_client_message(lead.id, "Спасибо, жду звонка")
    assert closed_reply is None
    new_lead = engine.get_or_create_lead_for_user(710, "client_user")
    assert new_lead.id != lead.id
    auto_reply = await engine.handle_client_message(new_lead.id, "Квартира")
    assert auto_reply is not None
    assert "как к вам обращаться" in auto_reply.lower()

    audit_actions = [entry["action"] for entry in store.list_audit(lead.id)]
    assert "manager_taken" in audit_actions
    assert "manager_message" in audit_actions
    assert "manual_off" in audit_actions


async def test_second_manager_can_take_lead_from_notification(store: LeadStore) -> None:
    engine, notifier, _trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=711)
    assert lead.manager_chat_id == "111"  # responsible by round-robin
    second_chat_notification = next(
        m for m in notifier.messages if m["lead_id"] == lead.id and m["chat_id"] == 222
    )

    result = await engine.handle_manager_message(
        222,
        "Добрый день, уточняю детали заказа",
        reply_to_message_id=second_chat_notification["message_id"],
    )
    assert result is None
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.manual_mode is True
    assert saved.manager_chat_id == "222"
    assert saved.manager_name == "Менеджер 2"
    assert notifier.client_messages[-1] == (711, "Добрый день, уточняю детали заказа")
    assert all("Взята в работу: Менеджер 2" in edit["text"] for edit in notifier.edits)
    assert {edit["chat_id"]: edit["show_finish_button"] for edit in notifier.edits} == {
        111: False,
        222: True,
    }
    audit_actions = [entry["action"] for entry in store.list_audit(lead.id)]
    assert "manager_reassigned" in audit_actions


async def test_taken_lead_cannot_be_stolen_by_other_manager(store: LeadStore) -> None:
    engine, notifier, _trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=712)
    await engine.take_lead(lead.id, 111)

    take_result = await engine.take_lead(lead.id, 222)
    assert "уже в работе у другого менеджера" in take_result.lower()
    reply_result = await engine.handle_manager_message(222, "Привет")
    assert "Нет активной заявки" in reply_result
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.manager_chat_id == "111"
    assert saved.manual_mode is True
    assert notifier.client_messages[-1][0] == 712


async def test_manager_message_without_active_lead(store: LeadStore) -> None:
    engine, _notifier, _trello = _engine(store, [111])
    result = await engine.handle_manager_message(111, "Просто текст")
    assert result is not None
    assert "Нет активной заявки" in result
