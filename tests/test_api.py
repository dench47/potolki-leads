from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_api_app
from app.config import Settings
from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import FakeNotifier, FakeTrello


def _client(engine: DialogueEngine, store: LeadStore, settings: Settings) -> TestClient:
    app = create_api_app(engine, store, settings)
    return TestClient(app)


def test_site_api_creates_lead_card_and_notification(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
    settings: Settings,
) -> None:
    with _client(engine, store, settings) as client:
        response = client.post(
            "/api/leads",
            json={
                "name": "Анна",
                "phone": "8 911 403 50 75",
                "object_type": "квартира",
                "area_m2": 32,
                "deadline": "до конца января",
            },
        )
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    lead = store.get_lead(payload["id"])
    assert lead is not None
    assert lead.source == "site"
    assert lead.name == "Анна"
    assert lead.phone == "+7 911 403-50-75"
    assert lead.object_type == "квартира"
    assert lead.area_m2 == 32.0
    assert lead.deadline == "до конца января"
    assert lead.status == "completed"
    assert lead.notified is True

    assert len(trello.cards) == 1
    card = trello.cards[0]
    assert card["name"] == "Заявка: Анна, квартира, 32 м²"
    assert "Источник: Сайт" in card["desc"]
    assert "Имя клиента: Анна" in card["desc"]
    assert "Telegram:" not in card["desc"]

    assert len(notifier.messages) == 1
    note = notifier.messages[0]["text"]
    assert "Новая заявка: Сайт" in note
    assert "Имя клиента: Анна" in note
    assert "Телефон: +7 911 403-50-75" in note
    assert "https://trello.com/c/card1" in note

    comments = [text for _card_id, text in trello.comments]
    assert len(comments) == 1
    assert comments[0].startswith("Заявка с сайта\nИмя: Анна")
    assert "Телефон: +7 911 403-50-75" in comments[0]
    assert "Метраж: 32 м²" in comments[0]


def test_site_api_duplicate_event_id_returns_same_lead(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
    settings: Settings,
) -> None:
    payload = {
        "name": "Анна",
        "phone": "8 911 403 50 75",
        "object_type": "квартира",
        "area_m2": 32,
        "deadline": "до конца января",
        "event_id": "web-api-dup-1",
    }
    with _client(engine, store, settings) as client:
        first = client.post("/api/leads", json=payload)
        second = client.post("/api/leads", json=payload)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert store.count_leads() == 1
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1


def test_site_api_validation_error(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
    settings: Settings,
) -> None:
    with _client(engine, store, settings) as client:
        response = client.post(
            "/api/leads",
            json={
                "name": "Анна",
                "phone": "123",
                "object_type": "квартира",
                "area_m2": 32,
                "deadline": "срочно",
            },
        )
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert "телефон" in body["error"].lower()
    assert store.count_leads() == 0
    assert trello.cards == []
    assert notifier.messages == []


def test_site_api_honeypot_ignores_bot(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
    settings: Settings,
) -> None:
    with _client(engine, store, settings) as client:
        response = client.post(
            "/api/leads",
            json={
                "name": "Bot",
                "phone": "89114035075",
                "object_type": "квартира",
                "area_m2": 32,
                "deadline": "срочно",
                "website": "http://spam.example",
            },
        )
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert store.count_leads() == 0
    assert trello.cards == []
    assert notifier.messages == []


def test_healthz_and_index(
    engine: DialogueEngine,
    store: LeadStore,
    settings: Settings,
) -> None:
    with _client(engine, store, settings) as client:
        health = client.get("/healthz")
        index = client.get("/")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["db"] is True
    assert index.status_code == 200
    assert "заявк" in index.text.lower()
    assert "/api/leads" in index.text
