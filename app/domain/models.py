from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

OBJECT_TYPES: tuple[str, ...] = ("квартира", "дом", "офис", "коммерческое", "другое")
FIELD_ORDER: tuple[str, ...] = ("name", "phone", "object_type", "area_m2", "deadline")

STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"

SOURCE_TELEGRAM = "telegram"
SOURCE_SITE = "site"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Lead:
    id: str
    source: str
    status: str = STATUS_IN_PROGRESS
    telegram_user_id: int | None = None
    telegram_username: str | None = None
    name: str | None = None  # заказчик: имя, ФИО или организация
    contact_name: str | None = None  # контактное лицо: как обращаться / кто на связи
    object_type: str | None = None
    area_m2: float | None = None
    deadline: str | None = None
    phone: str | None = None
    injection_flag: bool = False
    blocked_flag: bool = False
    created_at: str = ""
    completed_at: str | None = None
    trello_card_id: str | None = None
    trello_card_url: str | None = None
    notified: bool = False
    manager_chat_id: str | None = None
    manager_name: str | None = None
    manual_mode: bool = False
    manager_taken_at: str | None = None
    closed_at: str | None = None
    name_clarify_asked: bool = False

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None

    def missing_fields(self) -> list[str]:
        return [f for f in FIELD_ORDER if getattr(self, f) in (None, "")]

    def is_complete(self) -> bool:
        return not self.missing_fields()

    @property
    def source_label(self) -> str:
        return "Сайт" if self.source == SOURCE_SITE else "Telegram"


@dataclass
class Message:
    id: int | None
    lead_id: str
    role: str  # client | bot | manager | system
    kind: str  # text | voice | form | event
    text: str
    created_at: str
    trello_synced: bool = False
    manager_forwarded: bool = False
