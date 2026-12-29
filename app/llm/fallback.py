from __future__ import annotations

import re

from app.domain.models import Lead
from app.domain.validation import (
    normalize_area,
    normalize_deadline,
    normalize_name,
    normalize_object,
    normalize_phone,
)
from app.llm.base import Extraction

_PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:\+?7|8)?[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)"
)
_AREA_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)", re.IGNORECASE)
_AREA_UNIT_RE = re.compile(r"(кв|м2|м²|квадрат|метр|\bм\b)", re.IGNORECASE)
_GREETING_RE = re.compile(
    r"^(привет|здравствуй\w*|добр\w+\s+(день|вечер|утро)|hello|hi)\b", re.IGNORECASE
)
_NAME_PATTERNS = (
    re.compile(
        r"(?:меня\s+зовут|звут|зовут|мо[её]\s+имя|имя)\s*[:\-]?\s*"
        r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*(?:\s+[A-Za-zА-Яа-яЁё\-]+){0,2})",
        re.IGNORECASE,
    ),
)
_NOT_NAME_RE = re.compile(r"(не знаю|не помню|позже|потом|телефон|номер|какая|какой|сколько)", re.IGNORECASE)


def extract_phone_from_text(text: str) -> str | None:
    for match in _PHONE_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) in (10, 11):
            phone = normalize_phone(digits)
            if phone:
                return phone
    return None


def strip_phone_candidates(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return " " if len(digits) in (10, 11) else match.group(0)

    return _PHONE_CANDIDATE_RE.sub(_replace, text)


def _extract_name(source: str, text_without_phone: str, expected: str | None) -> str | None:
    for pattern in _NAME_PATTERNS:
        for match in pattern.finditer(source):
            candidate = normalize_name(match.group(1))
            if candidate and not _NOT_NAME_RE.search(candidate):
                return candidate
    if expected in ("name", "phone"):
        candidate_source = text_without_phone.strip(" ,;:-")
        if not candidate_source or "?" in candidate_source or re.search(r"\d", candidate_source):
            return None
        candidate = normalize_name(candidate_source)
        if not candidate or _NOT_NAME_RE.search(candidate):
            return None
        words = candidate.split()
        if 1 <= len(words) <= 3:
            return candidate
    return None


def rule_extract(lead: Lead, text: str) -> Extraction:
    """Deterministic fallback used when the LLM is unavailable or returned garbage."""
    result = Extraction()
    source = text or ""
    missing = lead.missing_fields()
    expected = missing[0] if missing else None

    phone = extract_phone_from_text(source)
    if phone and not lead.phone:
        result.phone = phone

    text_without_phone = strip_phone_candidates(source)

    if lead.area_m2 is None:
        if expected == "area_m2" or _AREA_UNIT_RE.search(source):
            match = _AREA_RE.search(text_without_phone)
            if match:
                area = normalize_area(match.group(1))
                if area is not None:
                    result.area_m2 = area

    if lead.object_type is None:
        obj = normalize_object(source)
        if obj is None and expected == "object_type":
            s = text_without_phone.strip().lower()
            if (
                s
                and "?" not in s
                and len(s) <= 40
                and not _GREETING_RE.search(s)
                and not re.search(r"(не знаю|не понял|подскажите|что вы|какие)", s)
                and result.phone is None
                and result.area_m2 is None
            ):
                obj = "другое"
        if obj:
            result.object_type = obj

    if lead.deadline is None and expected == "deadline":
        cleaned = re.sub(
            r"(?i)\b(мой\s+)?(телефон|тел\.?|номер|моб\.?|сот\.?)\s*$",
            "",
            text_without_phone,
        ).strip(" ,;:-")
        cleaned = normalize_deadline(cleaned)
        if cleaned and "?" not in cleaned and re.search(r"[A-Za-zА-Яа-яЁё0-9]", cleaned):
            result.deadline = cleaned

    if lead.name is None:
        name = _extract_name(source, text_without_phone, expected)
        if name:
            result.name = name

    return result
