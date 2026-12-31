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
    if lead.contact_name:
        return lead.contact_name
    if lead.name:
        return lead.name
    if lead.telegram_username:
        return f"@{lead.telegram_username}"
    if lead.phone:
        return lead.phone
    return "без имени"


def _contact_lines(lead: Lead) -> list[str]:
    lines: list[str] = []
    if lead.name:
        lines.append(f"Заказчик: {lead.name}")
    if lead.contact_name and (not lead.name or lead.contact_name.lower() != lead.name.lower()):
        lines.append(f"Контакт: {lead.contact_name}")
    return lines


def format_card_title(lead: Lead) -> str:
    contact = (
        lead.name
        or (f"@{lead.telegram_username}" if lead.telegram_username else None)
        or lead.phone
        or "клиент"
    )
    if lead.blocked_flag:
        if lead.name and lead.telegram_username:
            who = f"{lead.name} (@{lead.telegram_username})"
        elif lead.name:
            who = lead.name
        elif lead.telegram_username:
            who = f"@{lead.telegram_username}"
        elif lead.phone:
            who = lead.phone
        elif lead.telegram_user_id:
            who = f"id {lead.telegram_user_id}"
        else:
            who = "неизвестный"
        return f"ОПАСНЫЙ КОНТАКТ: {who}"[:120]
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
    lines: list[str] = []
    if lead.blocked_flag:
        lines.extend(
            [
                "ВНИМАНИЕ: ОПАСНЫЙ КОНТАКТ",
                "Причина: повторная попытка промпт-инъекции или взлома. Пользователь заблокирован.",
                "",
            ]
        )
    lines.append(f"Источник: {lead.source_label}")
    lines.extend(_contact_lines(lead))
    lines.append(f"Телефон: {lead.phone or 'не указан'}")
    if lead.telegram_username:
        lines.append(f"Telegram: @{lead.telegram_username}")
    elif lead.blocked_flag and lead.telegram_user_id:
        lines.append(f"Telegram ID: {lead.telegram_user_id}")
    lines.extend(
        [
            f"Объект: {lead.object_type or 'не указан'}",
            f"Метраж: {format_area(lead.area_m2)}",
            f"Срок: {lead.deadline or 'не указан'}",
            f"Создана: {format_created_at(lead.created_at)}",
        ]
    )
    if lead.injection_flag and not lead.blocked_flag:
        lines.append("")
        lines.append(
            "Пометка: в переписке была попытка сбить бота. "
            "Текст клиента обработан как данные, поля проверены автоматически."
        )
    return "\n".join(lines)


def format_manager_notification(
    lead: Lead, card_url: str | None, manager_name: str | None = None
) -> str:
    if lead.blocked_flag:
        lines = ["ОПАСНЫЙ КОНТАКТ: аккаунт заблокирован", ""]
    else:
        lines = [f"Новая заявка: {lead.source_label}", ""]
    lines.extend(_contact_lines(lead))
    if lead.phone:
        lines.append(f"Телефон: {lead.phone}")
    if lead.telegram_username:
        lines.append(f"Telegram: @{lead.telegram_username}")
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
    if lead.blocked_flag:
        lines.append("Причина: повторная попытка промпт-инъекции или взлома. Аккаунт заблокирован.")
    elif lead.injection_flag:
        lines.append("Пометка: в переписке была попытка сбить бота, обработана как данные.")
    return "\n".join(lines)


def format_confirmation(lead: Lead) -> str:
    addr = lead.contact_name or lead.name
    greeting = f"Спасибо, {addr}!" if addr else "Спасибо!"
    lines = [f"{greeting} Заявка принята."]
    if lead.name:
        lines.append(f"Заказчик: {lead.name}")
    if lead.contact_name and (not lead.name or lead.contact_name.lower() != lead.name.lower()):
        lines.append(f"Контакт: {lead.contact_name}")
    lines.extend(
        [
            f"Объект: {lead.object_type}",
            f"Метраж: {format_area(lead.area_m2)}",
            f"Срок: {lead.deadline}",
            f"Телефон: {lead.phone}",
            "Менеджер свяжется с вами в ближайшее время.",
        ]
    )
    return "\n".join(lines)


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
