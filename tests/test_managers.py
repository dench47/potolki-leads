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


async def test_round_robin_assigns_leads_to_two_managers(store: LeadStore) -> None:
    engine, notifier, trello = _engine(store, [111, 222])
    lead1 = await complete_lead(engine, store, telegram_user_id=701)
    lead2 = await complete_lead(engine, store, telegram_user_id=702)
    lead3 = await complete_lead(engine, store, telegram_user_id=703)

    assert (lead1.manager_chat_id, lead1.manager_name) == ("111", "Менеджер 1")
    assert (lead2.manager_chat_id, lead2.manager_name) == ("222", "Менеджер 2")
    assert (lead3.manager_chat_id, lead3.manager_name) == ("111", "Менеджер 1")
    assert [m["chat_id"] for m in notifier.messages] == [111, 222, 111]
    assert [m["lead_id"] for m in notifier.messages] == [lead1.id, lead2.id, lead3.id]
    assert "Менеджер: Менеджер 1" in notifier.messages[0]["text"]
    assert "Менеджер: Менеджер 2" in notifier.messages[1]["text"]
    assert len(trello.cards) == 3

    # Rotation survives an engine restart (stored in SQLite kv).
    engine2, notifier2, _ = _engine(store, [111, 222])
    lead4 = await complete_lead(engine2, store, telegram_user_id=704)
    assert lead4.manager_chat_id == "222"
    assert notifier2.messages[0]["chat_id"] == 222


async def test_manager_take_and_reply_to_client(store: LeadStore) -> None:
    engine, notifier, trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=710)
    assert lead.manager_chat_id == "111"
    notification_id = notifier.messages[0]["message_id"]

    result = await engine.take_lead(lead.id, 111)
    assert "взята в работу" in result.lower()
    taken = store.get_lead(lead.id)
    assert taken is not None
    assert taken.manual_mode is True
    assert notifier.client_messages[-1][0] == 710
    assert "менеджер" in notifier.client_messages[-1][1].lower()

    # Client message is forwarded to the manager and the bot does not auto-reply.
    reply = await engine.handle_client_message(lead.id, "Когда сможете приехать на замер?")
    assert reply is None
    forwarded = notifier.manager_messages[-1]
    assert forwarded["chat_id"] == 111
    assert "Когда сможете приехать на замер?" in forwarded["text"]
    assert forwarded["text"].startswith("Клиент Иван")
    comments = [text for _card_id, text in trello.comments]
    assert any(c == "Клиент: Когда сможете приехать на замер?" for c in comments)
    assert any("Менеджер Менеджер 1 взял заявку в работу." == c for c in comments)

    # Manager replies to the forwarded message.
    manager_reply = await engine.handle_manager_message(
        111, "Здравствуйте! Завтра в 10:00 удобно?", reply_to_message_id=forwarded["message_id"]
    )
    assert manager_reply is None
    assert notifier.client_messages[-1] == (710, "Менеджер: Здравствуйте! Завтра в 10:00 удобно?")
    comments = [text for _card_id, text in trello.comments]
    assert any(c == "Менеджер: Здравствуйте! Завтра в 10:00 удобно?" for c in comments)
    # Notification message id is linked too, and retry does not need it.
    assert notification_id

    done = await engine.finish_manual_dialog(111)
    assert "завершён" in done.lower()
    after = store.get_lead(lead.id)
    assert after is not None
    assert after.manual_mode is False

    # After /done the client message gets the normal bot reply again.
    auto_reply = await engine.handle_client_message(lead.id, "Спасибо, жду звонка")
    assert auto_reply is not None
    assert "менеджер" in auto_reply.lower()
    assert notifier.client_messages[-1][1] == "Спасибо! Если появятся ещё вопросы, напишите."

    audit_actions = [entry["action"] for entry in store.list_audit(lead.id)]
    assert "manager_taken" in audit_actions
    assert "manager_message" in audit_actions
    assert "manual_off" in audit_actions


async def test_manager_reply_to_notification_autotakes(store: LeadStore) -> None:
    engine, notifier, _trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=711)
    notification_id = notifier.messages[0]["message_id"]

    result = await engine.handle_manager_message(
        111, "Добрый день, уточняю детали заказа", reply_to_message_id=notification_id
    )
    assert result is None
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.manual_mode is True
    assert notifier.client_messages[-1] == (711, "Менеджер: Добрый день, уточняю детали заказа")


async def test_wrong_manager_cannot_take_or_reply(store: LeadStore) -> None:
    engine, notifier, _trello = _engine(store, [111, 222])
    lead = await complete_lead(engine, store, telegram_user_id=712)
    assert lead.manager_chat_id == "111"

    take_result = await engine.take_lead(lead.id, 222)
    assert "другому менеджеру" in take_result.lower()
    reply_result = await engine.handle_manager_message(222, "Привет")
    assert "Нет активной заявки" in reply_result
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.manual_mode is False


async def test_manager_message_without_active_lead(store: LeadStore) -> None:
    engine, _notifier, _trello = _engine(store, [111])
    result = await engine.handle_manager_message(111, "Просто текст")
    assert result is not None
    assert "Нет активной заявки" in result
