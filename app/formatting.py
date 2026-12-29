from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.domain.models import Lead, Message

MSK = timezone(timedelta(hours=3))


def format_area(area: float | None) -> str:
    if area is None:
        return "не указано"
    if float(area).is_integer():
        return f"{int(area)} м²"
    return f"{area:.1f} м²"


def format_created_at(iso: str | None) -> str:
    if not iso:
        return "неизвестно"
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return iso


def contact_display(lead: Lead) -> str:
    if lead.name:
        return lead.name
    if lead.telegram_username:
        return f"@{lead.telegram_username}"
    if lead.phone:
        return lead.phone
    return "без имени"


def format_card_title(lead: Lead) -> str:
    contact = (
        lead.name
        or (f"@{lead.telegram_username}" if lead.telegram_username else None)
        or lead.phone
        or "клиент"
    )
    tail: list[str] = []
    if lead.object_type:
        tail.append(lead.object_type)
    if lead.area_m2 is not None:
        tail.append(format_area(lead.area_m2))
    title = f"Заявка: {contact}"
    if tail:
        title += ", " + ", ".join(tail)
    return title[:120]


def format_card_description(lead: Lead) -> str:
    lines = [f"Источник: {lead.source_label}"]
    if lead.name:
        lines.append(f"Имя клиента: {lead.name}")
    if lead.telegram_username:
        lines.append(f"Telegram: @{lead.telegram_username}")
    lines.extend(
        [
            f"Телефон: {lead.phone or 'не указан'}",
            f"Объект: {lead.object_type or 'не указан'}",
            f"Метраж: {format_area(lead.area_m2)}",
            f"Срок: {lead.deadline or 'не указан'}",
            f"Создана: {format_created_at(lead.created_at)}",
        ]
    )
    if lead.injection_flag:
        lines.append("")
        lines.append(
            "Пометка: в переписке была попытка сбить бота. "
            "Текст клиента обработан как данные, поля проверены автоматически."
        )
    return "\n".join(lines)


def format_manager_notification(
    lead: Lead, card_url: str | None, manager_name: str | None = None
) -> str:
    lines = [f"Новая заявка: {lead.source_label}", ""]
    if lead.name:
        lines.append(f"Имя клиента: {lead.name}")
    if lead.telegram_username:
        lines.append(f"Telegram: @{lead.telegram_username}")
    if lead.phone:
        lines.append(f"Телефон: {lead.phone}")
    lines.extend(
        [
            f"Объект: {lead.object_type or 'не указан'}",
            f"Метраж: {format_area(lead.area_m2)}",
            f"Срок: {lead.deadline or 'не указан'}",
        ]
    )
    if manager_name:
        lines.append(f"Ответственный: {manager_name}")
    if card_url:
        lines.append(f"Карточка Trello: {card_url}")
    else:
        lines.append("Карточка Trello: создаётся, повторим автоматически")
    if lead.injection_flag:
        lines.append("Пометка: в переписке была попытка сбить бота, обработана как данные.")
    return "\n".join(lines)


def format_confirmation(lead: Lead) -> str:
    greeting = f"Спасибо, {lead.name}!" if lead.name else "Спасибо!"
    return (
        f"{greeting} Заявка принята.\n"
        f"Объект: {lead.object_type}\n"
        f"Метраж: {format_area(lead.area_m2)}\n"
        f"Срок: {lead.deadline}\n"
        f"Телефон: {lead.phone}\n"
        "Менеджер свяжется с вами в ближайшее время."
    )


def format_comment(message: Message) -> str:
    if message.kind in ("form", "event"):
        return message.text[:4000]
    if message.role == "client":
        if message.kind == "voice":
            prefix = "Клиент (голосовое, расшифровка)"
        else:
            prefix = "Клиент"
    elif message.role == "bot":
        prefix = "Бот"
    elif message.role == "manager":
        prefix = "Менеджер"
    else:
        prefix = "Система"
    return f"{prefix}: {message.text[:4000]}"
