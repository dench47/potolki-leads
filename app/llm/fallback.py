from __future__ import annotations

import re

from app.domain.models import Lead
from app.domain.validation import (
    normalize_area,
    normalize_contact_name,
    normalize_customer_name,
    normalize_deadline,
    normalize_object,
    normalize_phone,
)
from app.llm.base import Extraction
from app.security import detect_injection

_PHONE_CANDIDATE_RE = re.compile(
    r"(?<!\d)(?:\+?7|8)?[\s\-()]*\d{3}[\s\-()]*\d{3}[\s\-()]*\d{2}[\s\-()]*\d{2}(?!\d)"
)
_AREA_RE = re.compile(r"(-?\d+(?:[.,]\d+)?)", re.IGNORECASE)
_AREA_UNIT_RE = re.compile(r"(кв|м2|м²|квадрат|метр|\bм\b)", re.IGNORECASE)
# A chat line is taken as a deadline only if it mentions a date or a timeframe.
# Otherwise any stray phrase would end up in the lead as its "deadline".
_DEADLINE_HINT_RE = re.compile(
    r"(срочн|скорее|скорей|быстрее|завтра|сегодня|выходн|праздник|новосель|ремонт|"
    r"месяц|недел|год|лет|\bдн[еяий]|суток|квартал|"
    r"январ|феврал|март|апрел|ма[йяе]\b|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"весн|осен|зим|числ\w*|\bдат[ауые]?\b|срок|в\s+течение|ближайш|не\s+тороп|"
    r"\bдо\s+\d|\bчерез\s+\d|\d{1,2}\s*[./-]\s*\d)",
    re.IGNORECASE,
)
_GREETING_RE = re.compile(
    r"^(привет|здравствуй\w*|добр\w+\s+(день|вечер|утро)|hello|hi)\b", re.IGNORECASE
)
_ORG_IN_TEXT_RE = re.compile(
    r"(?:ООО|ИП|АО|ЗАО|ОАО|ПАО)\s+[«\"']?[A-Za-zА-Яа-яЁё0-9][A-Za-zА-Яа-яЁё0-9\s«»\"'&-]{1,60}",
    re.IGNORECASE,
)
_CUSTOMER_PATTERNS = (
    re.compile(
        r"(?:меня\s+зовут|его\s+зовут|е[её]\s+зовут|зовут|мо[её]\s+имя|фио|заказчик)\s*[:\-]?\s*"
        r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*(?:\s+[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*){0,2})",
        re.IGNORECASE,
    ),
)
_CONTACT_PATTERNS = (
    re.compile(
        r"(?:обращаться|зовите|называйте|можно(?:\s+ко\s+мне)?)\s+"
        r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*(?:\s+[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*){0,2})",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:контактное\s+лицо|контакт)\s*[:\-]?\s*"
        r"([A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*(?:\s+[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё\-]*){0,2})",
        re.IGNORECASE,
    ),
)
_NOT_NAME_RE = re.compile(r"(не знаю|не помню|позже|потом|телефон|номер|какая|какой|сколько)", re.IGNORECASE)
_NOT_CONTACT_RE = re.compile(
    r"\b(это|для|её|ее|его|зовут|телефон|тел|номер|потолок|нужен|нужна|квартира|дом|офис|себя|себе|мне)\b",
    re.IGNORECASE,
)


_RU_NUM_WORDS: dict[str, tuple[str, int]] = {
    "ноль": ("zero", 0),
    "один": ("unit", 1),
    "одна": ("unit", 1),
    "два": ("unit", 2),
    "две": ("unit", 2),
    "три": ("unit", 3),
    "четыре": ("unit", 4),
    "пять": ("unit", 5),
    "шесть": ("unit", 6),
    "семь": ("unit", 7),
    "восемь": ("unit", 8),
    "девять": ("unit", 9),
    "десять": ("teen", 10),
    "одиннадцать": ("teen", 11),
    "двенадцать": ("teen", 12),
    "тринадцать": ("teen", 13),
    "четырнадцать": ("teen", 14),
    "пятнадцать": ("teen", 15),
    "шестнадцать": ("teen", 16),
    "семнадцать": ("teen", 17),
    "восемнадцать": ("teen", 18),
    "девятнадцать": ("teen", 19),
    "двадцать": ("tens", 20),
    "тридцать": ("tens", 30),
    "сорок": ("tens", 40),
    "пятьдесят": ("tens", 50),
    "шестьдесят": ("tens", 60),
    "семьдесят": ("tens", 70),
    "восемьдесят": ("tens", 80),
    "девяносто": ("tens", 90),
    "сто": ("hund", 100),
    "двести": ("hund", 200),
    "триста": ("hund", 300),
    "четыреста": ("hund", 400),
    "пятьсот": ("hund", 500),
    "шестьсот": ("hund", 600),
    "семьсот": ("hund", 700),
    "восемьсот": ("hund", 800),
    "девятьсот": ("hund", 900),
}


def _number_tokens_to_digits(tokens: list[tuple[str, int]]) -> str:
    groups: list[int] = []
    current = 0
    for kind, num in tokens:
        if kind == "zero":
            if current:
                groups.append(current)
                current = 0
            groups.append(0)
            continue
        if kind == "hund":
            if current:
                groups.append(current)
            current = num
        elif kind in ("tens", "teen"):
            if current == 0:
                current = num
            elif current >= 100 and current % 100 == 0:
                current += num
            elif 10 <= current <= 90 and current % 10 == 0 and kind == "tens":
                groups.append(current)
                current = num
            else:
                groups.append(current)
                current = num
        else:  # unit
            if current == 0:
                current = num
            elif current % 10 == 0:
                current += num
            else:
                groups.append(current)
                current = num
    if current:
        groups.append(current)
    return "".join(str(group) for group in groups)


def extract_phone_from_words(text: str) -> str | None:
    """Convert dictated Russian number words into a valid phone, e.g.
    'девятьсот одиннадцать четыреста три шестьдесят семьдесят шесть' -> +7 911 403-60-76.
    """
    if not text:
        return None
    tokens: list[tuple[str, int]] = []
    for word in re.findall(r"[а-яе]+", text.lower().replace("ё", "е")):
        if word in _RU_NUM_WORDS:
            tokens.append(_RU_NUM_WORDS[word])
        else:
            if tokens:
                digits = _number_tokens_to_digits(tokens)
                if len(digits) in (10, 11):
                    phone = normalize_phone(digits)
                    if phone:
                        return phone
                tokens = []
    if tokens:
        digits = _number_tokens_to_digits(tokens)
        if len(digits) in (10, 11):
            return normalize_phone(digits)
    return None


def extract_phone_from_text(text: str) -> str | None:
    for match in _PHONE_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if len(digits) in (10, 11):
            phone = normalize_phone(digits)
            if phone:
                return phone
    return extract_phone_from_words(text)


def strip_phone_candidates(text: str) -> str:
    def _replace(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return " " if len(digits) in (10, 11) else match.group(0)

    return _PHONE_CANDIDATE_RE.sub(_replace, text)


def _extract_names(
    source: str, text_without_phone: str, expected: str | None
) -> tuple[str | None, str | None]:
    customer: str | None = None
    contact: str | None = None

    org_match = _ORG_IN_TEXT_RE.search(source)
    if org_match:
        customer = normalize_customer_name(org_match.group(0))

    if customer is None:
        for pattern in _CUSTOMER_PATTERNS:
            for match in pattern.finditer(source):
                candidate = normalize_customer_name(match.group(1))
                if candidate:
                    customer = candidate
                    break
            if customer:
                break

    for pattern in _CONTACT_PATTERNS:
        for match in pattern.finditer(source):
            candidate = normalize_contact_name(match.group(1))
            if (
                candidate
                and not _NOT_NAME_RE.search(candidate)
                and not _NOT_CONTACT_RE.search(candidate)
            ):
                contact = candidate
                break
        if contact:
            break

    if expected in ("name", "phone") and (customer is None or contact is None):
        candidate_source = text_without_phone.strip(" ,;:-")
        if (
            candidate_source
            and "?" not in candidate_source
            and not _GREETING_RE.search(candidate_source)
            and "для себя" not in candidate_source.lower()
            and "себе" not in candidate_source.lower().split()
        ):
            parts = [p.strip(" .;:-") for p in re.split(r"[,;]", candidate_source) if p.strip(" .;:-")]
            for part in parts:
                lower = part.lower()
                if "для себя" in lower or lower in ("себе", "мне", "это для меня"):
                    continue
                if re.search(r"\d", part):
                    continue
                if customer is None:
                    cand = normalize_customer_name(part)
                    if cand and not _NOT_NAME_RE.search(cand):
                        customer = cand
                        continue
                if contact is None:
                    cand = normalize_contact_name(part)
                    if (
                        cand
                        and not _NOT_NAME_RE.search(cand)
                        and not _NOT_CONTACT_RE.search(cand)
                    ):
                        contact = cand
                if customer and contact:
                    break
            if customer is None and contact is None:
                cand = normalize_customer_name(candidate_source)
                if cand and not _NOT_NAME_RE.search(cand):
                    customer = cand
    return customer, contact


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
        if (
            cleaned
            and "?" not in cleaned
            and _DEADLINE_HINT_RE.search(cleaned)
            and re.search(r"[A-Za-zА-Яа-яЁё0-9]", cleaned)
        ):
            result.deadline = cleaned

    if (lead.name is None or lead.contact_name is None) and not detect_injection(source):
        customer, contact = _extract_names(source, text_without_phone, expected)
        if customer and result.name is None:
            result.name = customer
        if contact and result.contact_name is None:
            result.contact_name = contact

    return result
