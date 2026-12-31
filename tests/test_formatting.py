from __future__ import annotations

from app.domain.models import Lead, Message
from app.formatting import (
    contact_display,
    format_card_description,
    format_card_title,
    format_comment,
    format_confirmation,
    format_manager_notification,
)


def _lead(**overrides) -> Lead:
    base = dict(
        id="l1",
        source="telegram",
        telegram_user_id=42,
        telegram_username="ivan",
        name="Иван",
        object_type="квартира",
        area_m2=45.0,
        deadline="срочно",
        phone="+7 911 403-50-75",
        created_at="2026-12-29T13:30:00+00:00",
    )
    base.update(overrides)
    return Lead(**base)


def test_card_title_and_description() -> None:
    lead = _lead()
    assert format_card_title(lead) == "Заявка: Иван, квартира, 45 м²"
    desc = format_card_description(lead)
    assert "Источник: Telegram" in desc
    assert "Заказчик: Иван" in desc
    assert "Telegram: @ivan" in desc
    assert "Telegram ID" not in desc
    assert "Телефон: +7 911 403-50-75" in desc
    assert "Объект: квартира" in desc
    assert "Метраж: 45 м²" in desc
    assert "Срок: срочно" in desc
    assert "Создана: 29.12.2026 16:30" in desc
    assert "Пометка" not in desc


def test_description_and_notification_add_injection_note() -> None:
    lead = _lead(injection_flag=True)
    assert "Пометка: в переписке была попытка сбить бота" in format_card_description(lead)
    notification = format_manager_notification(lead, "https://trello.com/c/x")
    assert "Новая заявка: Telegram" in notification
    assert "Заказчик: Иван" in notification
    assert "Telegram: @ivan" in notification
    assert "Телефон: +7 911 403-50-75" in notification
    assert "Карточка Trello: https://trello.com/c/x" in notification
    assert "Пометка: в переписке была попытка сбить бота" in notification


def test_notification_without_card_url() -> None:
    note = format_manager_notification(_lead(), None)
    assert "Карточка Trello: создаётся, повторим автоматически" in note


def test_blocked_contact_card_and_notification_are_visually_distinct() -> None:
    lead = _lead(blocked_flag=True, injection_flag=True, name="Хакер", telegram_username="hacker")
    title = format_card_title(lead)
    assert title.startswith("ОПАСНЫЙ КОНТАКТ:")
    assert "@hacker" in title
    desc = format_card_description(lead)
    assert desc.startswith("ВНИМАНИЕ: ОПАСНЫЙ КОНТАКТ")
    assert "заблокирован" in desc.lower()
    assert "Пометка: в переписке была попытка сбить бота" not in desc
    note = format_manager_notification(lead, "https://trello.com/c/x")
    assert note.startswith("ОПАСНЫЙ КОНТАКТ: аккаунт заблокирован")
    assert "заблокирован" in note.lower()
    assert "https://trello.com/c/x" in note


def test_confirmation_and_contacts() -> None:
    lead = _lead()
    assert contact_display(lead) == "Иван"
    confirmation = format_confirmation(lead)
    assert "Спасибо, Иван!" in confirmation
    assert "Объект: квартира" in confirmation
    assert "Метраж: 45 м²" in confirmation
    assert "Срок: срочно" in confirmation
    assert "Телефон: +7 911 403-50-75" in confirmation

    no_name = _lead(name=None, telegram_username=None)
    assert contact_display(no_name) == "+7 911 403-50-75"
    assert format_confirmation(no_name).startswith("Спасибо! Заявка принята.")


def test_format_comment() -> None:
    base = dict(lead_id="l1", created_at="2026-12-29T13:30:00+00:00")
    assert format_comment(Message(id=1, role="client", kind="text", text="Привет", **base)) == "Клиент: Привет"
    assert (
        format_comment(Message(id=2, role="client", kind="voice", text="Квартира 40", **base))
        == "Клиент (голосовое, расшифровка): Квартира 40"
    )
    assert format_comment(Message(id=3, role="bot", kind="text", text="Вопрос?", **base)) == "Бот: Вопрос?"
    assert format_comment(Message(id=5, role="manager", kind="text", text="Здравствуйте", **base)) == "Менеджер: Здравствуйте"
    assert format_comment(Message(id=6, role="system", kind="event", text="Заявка закрыта.", **base)) == "Заявка закрыта."
    assert (
        format_comment(Message(id=4, role="client", kind="form", text="Заявка с сайта\nИмя: Анна", **base))
        == "Заявка с сайта\nИмя: Анна"
    )
