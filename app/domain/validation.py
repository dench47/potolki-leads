from __future__ import annotations

import re

from app.domain.models import OBJECT_TYPES
from app.security import detect_injection

_SPACES_RE = re.compile(r"\s+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_MENTION_RE = re.compile(r"@[A-Za-z0-9_]{2,}")
_SAFE_TEXT_RE = re.compile(r"[^0-9A-Za-zА-Яа-яЁё\s.,;:!?()+\-/№°']")
_NAME_RE = re.compile(r"[^A-Za-zА-Яа-яЁё\s\-']")
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def sanitize_text(value: object, max_len: int = 80) -> str | None:
    """Clean a short free-text field: strip URLs, mentions, unsafe symbols and control chars."""
    if value is None:
        return None
    s = str(value)
    s = _CTRL_RE.sub(" ", s)
    s = s.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    s = _URL_RE.sub(" ", s)
    s = _MENTION_RE.sub(" ", s)
    s = _SAFE_TEXT_RE.sub(" ", s)
    s = _SPACES_RE.sub(" ", s).strip(" .,;:-")
    if not s:
        return None
    return s[:max_len].strip()


def strict_object(value: object) -> str | None:
    """Accept only exact whitelist values (for LLM output and site form)."""
    if value is None:
        return None
    s = str(value).strip().lower().replace("ё", "е")
    return s if s in OBJECT_TYPES else None


def normalize_object(value: object) -> str | None:
    """Map a raw Russian phrase to a whitelist object type (used by rule fallback)."""
    if value is None:
        return None
    s = str(value).strip().lower().replace("ё", "е")
    if s in OBJECT_TYPES:
        return s
    if any(k in s for k in ("квартир", "студи", "апартамент", "комнат")):
        return "квартира"
    if any(k in s for k in ("частн", "коттедж", "дач", "загородн", "дом")):
        return "дом"
    if any(k in s for k in ("офис", "кабинет")):
        return "офис"
    if any(k in s for k in ("коммерч", "магазин", "салон", "кафе", "ресторан", "торгов")):
        return "коммерческое"
    if s in ("другое", "другой", "иное", "иной"):
        return "другое"
    return None


def normalize_phone(value: object) -> str | None:
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 11 and digits[0] in ("7", "8"):
        digits = "7" + digits[1:]
    elif len(digits) == 10:
        digits = "7" + digits
    else:
        return None
    if not digits.startswith("7"):
        return None
    return f"+7 {digits[1:4]} {digits[4:7]}-{digits[7:9]}-{digits[9:11]}"


def normalize_area(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        area = float(value)
    else:
        s = str(value).replace(",", ".")
        m = re.search(r"-?\d+(?:\.\d+)?", s)
        if not m:
            return None
        area = float(m.group(0))
    if not (1 <= area <= 5000):
        return None
    return round(area, 1)


def normalize_deadline(value: object) -> str | None:
    s = sanitize_text(value, max_len=60)
    if not s or detect_injection(s):
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return s


def normalize_name(value: object) -> str | None:
    if value is None:
        return None
    s = _CTRL_RE.sub(" ", str(value)).replace("\n", " ").replace("\r", " ")
    s = _URL_RE.sub(" ", s)
    s = _MENTION_RE.sub(" ", s)
    s = _NAME_RE.sub("", s)
    s = _SPACES_RE.sub(" ", s).strip(" -'")
    if not s:
        return None
    return s[:60].strip()


def normalize_username(value: object) -> str | None:
    if not value:
        return None
    s = str(value).strip().lstrip("@")
    return s if USERNAME_RE.fullmatch(s) else None


def normalize_event_id(value: object) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    return s if _EVENT_ID_RE.fullmatch(s) else None
