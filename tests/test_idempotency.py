from __future__ import annotations

from app.services.engine import DialogueEngine
from tests.helpers import FakeNotifier, FakeTrello


async def test_telegram_event_id_prevents_double_processing(
    engine: DialogueEngine, store, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    lead, _ = await engine.start_new(600, "u600")
    reply1 = await engine.handle_client_message(lead.id, "Квартира", event_id="tg:600:1")
    reply2 = await engine.handle_client_message(lead.id, "Квартира", event_id="tg:600:1")
    assert reply1 is not None
    assert reply2 is None
    assert store.count_messages(lead.id) == 3  # greeting + client message + bot reply
    audit_actions = [entry["action"] for entry in store.list_audit(lead.id)]
    assert "duplicate_ignored" in audit_actions


async def test_site_event_id_returns_existing_lead(
    engine: DialogueEngine, store, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    first = await engine.create_site_lead(
        name="Анна",
        phone="89114035075",
        object_type="квартира",
        area_m2=30,
        deadline="срочно",
        event_id="web-dup-1",
    )
    second = await engine.create_site_lead(
        name="Анна",
        phone="89114035075",
        object_type="квартира",
        area_m2=30,
        deadline="срочно",
        event_id="web-dup-1",
    )
    assert second.id == first.id
    assert store.count_leads() == 1
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1
    assert store.count_messages(first.id) == 1
    audit_actions = [entry["action"] for entry in store.list_audit(first.id)]
    assert "duplicate_ignored" in audit_actions
