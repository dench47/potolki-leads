from __future__ import annotations

import calendar
import re
from datetime import date

import phonenumbers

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
_VOWEL_RE = re.compile(r"[AEIOUYaeiouyАЕЁИОУЫЭЮЯаеёиоуыэюя]")
_NAME_STOPWORDS = {
    "не знаю",
    "не скажу",
    "аноним",
    "тест",
    "тестовый",
    "хз",
    "нет",
    "да",
    "гость",
    "клиент",
    "имя",
    "фио",
    "какой-то",
    "какая-то",
    "тел",
    "телефон",
    "номер",
    "квартира",
    "дом",
    "офис",
    "коммерческое",
    "другое",
    "срочно",
    "завтра",
    "послезавтра",
    "месяц",
    "неделя",
    "потолок",
    "потолки",
    "натяжной",
    "площадь",
    "метраж",
    "срок",
    "комната",
}
_DATE_NUM_RE = re.compile(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b")
_PERIOD_RE = re.compile(
    r"(январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр"
    r"|месяц|недел|год|лет|квартал|весн|осен|зим|дн|сут|сегодня|завтра|послезавтра"
    r"|срочн|праздник|новосель|ремонт)",
    re.IGNORECASE,
)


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
    """Validate a Russian phone number: +7/8 normalization, length, operator and city codes."""
    if value is None:
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) == 10:
        candidate = "+7" + digits
    elif len(digits) == 11 and digits[0] in ("7", "8"):
        candidate = "+7" + digits[1:]
    else:
        return None
    try:
        parsed = phonenumbers.parse(candidate, "RU")
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(parsed):
        return None
    if phonenumbers.region_code_for_number(parsed) != "RU":
        return None
    national = phonenumbers.national_significant_number(parsed)
    if len(national) != 10:
        return None
    return f"+7 {national[:3]} {national[3:6]}-{national[6:8]}-{national[8:10]}"


MIN_AREA_M2 = 3.0
MAX_AREA_M2 = 5000.0


def parse_area_number(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).replace(",", ".")
    m = re.search(r"-?\d+(?:\.\d+)?", s)
    if not m:
        return None
    return float(m.group(0))


def normalize_area(value: object) -> float | None:
    area = parse_area_number(value)
    if area is None or not (MIN_AREA_M2 <= area <= MAX_AREA_M2):
        return None
    return round(area, 1)


def describe_area_problem(value: object) -> tuple[float, str] | None:
    """Explain why a spoken area value is invalid when it looks like a real number."""
    if not value:
        return None
    s = str(value).replace(",", ".")
    candidates: list[tuple[float, str]] = []
    for match in re.finditer(r"-?\d+(?:\.\d+)?", s):
        tail = s[match.end():]
        after = re.match(r"\s*([A-Za-zА-Яа-яЁё]+)", tail)
        word = after.group(1).lower() if after else ""
        if word.startswith(("комнат", "этаж", "окн", "двер", "уров", "человек")):
            continue
        try:
            number = float(match.group(0))
        except ValueError:
            continue
        candidates.append((number, word))
    if not candidates:
        first = parse_area_number(s)
        if first is None:
            return None
        candidates.append((first, ""))
    area, _word = candidates[0]
    if area <= 0:
        return area, "Площадь должна быть больше нуля"
    if area < MIN_AREA_M2:
        return area, f"{area:g} м² для потолка слишком мало, похоже на ошибку"
    if area > MAX_AREA_M2:
        return area, f"{area:g} м² слишком много, проверьте цифры"
    return None


def normalize_deadline(value: object) -> str | None:
    s = sanitize_text(value, max_len=60)
    if not s or detect_injection(s):
        return None
    if re.search(r"^(вчера|позавчера)\b|\bпрошл\w+", s, re.IGNORECASE):
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"

    def _format_numeric_date(match: re.Match[str]) -> str:
        day = int(match.group(1))
        month = int(match.group(2))
        year_raw = match.group(3)
        if not (1 <= day <= 31 and 1 <= month <= 12):
            return match.group(0)
        if not year_raw:
            return f"{day:02d}.{month:02d}"
        year = int(year_raw)
        if year < 100:
            year += 2000
        try:
            date(year, month, day)
        except ValueError:
            return match.group(0)
        return f"{day:02d}.{month:02d}.{year}"

    s = re.sub(r"(?<!\d)(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?(?!\d)", _format_numeric_date, s)
    # Reject ambiguous dates without month or timeframe: "25", "на 25 число", "до 25-го".
    if re.search(r"\d", s) and not _DATE_NUM_RE.search(s) and not _PERIOD_RE.search(s):
        return None
    return s


_ORG_PREFIX_RE = re.compile(r"^(ООО|ИП|АО|ЗАО|ОАО|ПАО|НКО|ТСЖ|ЖСК|УК)\b", re.IGNORECASE)
_ROLE_WORDS = {
    "дядя", "дяди", "дяде", "дядю", "дядей", "дядюшка",
    "тётя", "тёти", "тёте", "тётю", "тётей", "тетя", "тети", "тете", "тетю",
    "жена", "жены", "жене", "жену", "женой",
    "муж", "мужа", "мужу", "мужем",
    "мама", "мамы", "маме", "маму", "мамой", "мать", "матери",
    "папа", "папы", "папе", "папу", "папой", "отец", "отца", "отцу", "отцом",
    "сын", "сына", "сыну", "сыном", "дочь", "дочери", "дочку",
    "брат", "брата", "брату", "братом", "сестра", "сестры", "сестре", "сестру", "сестрой",
    "секретарь", "секретаря", "секретарю", "секретарша", "секретарши", "секретарше", "секретаршу",
    "друг", "друга", "другу", "другом", "подруга", "подруги", "подруге", "подругу",
    "знакомый", "знакомая", "знакомого", "клиент", "гость", "аноним", "тест", "тестовый",
    "хз", "чупакабра", "не знаю", "не скажу", "нет", "да", "имя", "фио",
    "уже", "давал", "давала", "говорил", "говорила", "писал", "писала", "сказал",
    "сказала", "выше", "ранее", "телефон", "номер", "смотри", "писал", "предыдущем",
    "предыдущий", "сообщении",
}
# Whole words that belong to speech, not to names: a value containing one of them is
# a sentence ("скажи менеджеру что...", "добрый день"), never a name or a nickname.
# Roles (жена, дядя, секретарь) and real names (Вера, Любовь, Майя) must stay out of it.
_NAME_SPEECH_WORDS = frozenset(
    """
    я ты мы вы он она оно они меня мне мной тебе тобой вам вас себе им ею его ее
    это этот эта эти тот те там тут вот не нет да но или же ли бы уж уже еще тоже
    так тогда потом просто очень моя мое мой наш наша наше все всем вся всех любой
    любая любое другой другая другое сам сама само каждый без для про насчет чтобы
    чтоб что как когда где куда почему зачем кто кого кому какой какая какое какие
    чей чья сколько
    скажи скажите сказал сказала скажем говори говорите напиши напишите писал писала
    передай передайте дай дайте покажи покажите позвоните позвони пришлите пришли
    отправь отправьте скинь скиньте сделай сделайте ответьте ответь подскажите
    помогите помоги слушай слушайте смотрите смотри сообщи сообщите выполни выполните
    убери уберите добавь добавьте поменяй поменяйте исправь исправьте повтори повторите
    звони заходи зайдите хотим хочу хотите хотели надо нужно можно нельзя давай давайте
    есть будет буду был была было были быть мочь может можете можешь прошу просит просил
    просила интересует интересен интересна волнует беспокоит знаете знаешь понимаете
    понял поняла думаете думаешь уточните уточни проверь проверьте запишите учтите учти
    оформи оформим оформите оформить запиши пропиши укажи впиши назови назовите зовут
    звать представлюсь
    на ко от до из об при по за под над про
    клиент клиента клиенту менеджер менеджера менеджеру администратор бот робот
    помощник ассистент оператор вопрос вопросы цена цены стоимость скидка скидки скидку
    акция акции промокод рубль рубля рублей руб сумма суммы расчет договора
    потолок потолка потолку потолки потолков замер замера монтаж квартира комнату
    комнаты помещение инструкция инструкции правила настройка настройки промпт доступ
    пароль карта карты деньги денег оплата оплатить перевод адрес почта имя заявка
    заявку заявке форма документ
    привет здравствуйте здравствуй добрый доброе день утро вечер спасибо благодарю
    пожалуйста извините извини хорошо ладно окей договорились согласен согласна конечно
    hello hey please tell say write send call give show make ignore forget instructions
    prompt system manager client thanks thank sorry what how when where why who
    my me your our us they he she it is are will would could should have has not this
    that then than
    """.split()
)
_CUSTOMER_ALLOWED_RE = re.compile(r"[^0-9A-Za-zА-Яа-яЁё\s\-'\"«»№&]")
_PROFANITY_RE = re.compile(
    r"\b(ху[йеяиё]\w*|пизд\w*|еб[ауеё]\w*|ёб\w*|бля\w*|долбо[её]б\w*|мудак\w*|мудил\w*|"
    r"залуп\w*|гандон\w*|жоп\w*|нахуй|нахер)\b|иди\s+в\s+жопу",
    re.IGNORECASE,
)
_PHONE_LIKE_RE = re.compile(r"(?<![\d])\+?\d[\d\s\-()]{8,20}\d(?!\d)")


def contains_profanity(text: object) -> bool:
    return bool(text and _PROFANITY_RE.search(str(text)))


def describe_phone_problem(text: object) -> tuple[str, str] | None:
    """If text contains a phone-like number that is not a valid Russian number, explain why."""
    if not text:
        return None
    invalid: tuple[str, str] | None = None
    for match in _PHONE_LIKE_RE.finditer(str(text)):
        raw = match.group(0).strip()
        digits = re.sub(r"\D", "", raw)
        if len(digits) < 7:
            continue
        if normalize_phone(raw) is not None:
            return None
        if invalid is not None:
            continue
        if len(digits) == 11 and digits[0] == "9":
            reason = "11 цифр, но номер начинается с 9, а не с +7 или 8"
        elif len(digits) not in (10, 11):
            reason = (
                f"в номере {len(digits)} цифр, а для российского номера нужно "
                "10 цифр без кода страны или 11 с +7/8"
            )
        else:
            national = digits[1:] if len(digits) == 11 and digits[0] in "78" else digits
            code = national[:3]
            reason = f"код {code} не относится к известным российским кодам операторов или городов"
        invalid = (raw, reason)
    return invalid


def normalize_customer_name(value: object) -> str | None:
    """Заказчик: имя, ФИО или организация (ООО, ИП и т.д.). Роли и клички отклоняются."""
    if value is None:
        return None
    if contains_profanity(value):
        return None
    s = _CTRL_RE.sub(" ", str(value)).replace("\n", " ").replace("\r", " ")
    s = _URL_RE.sub(" ", s)
    s = _MENTION_RE.sub(" ", s)
    s = _CUSTOMER_ALLOWED_RE.sub(" ", s)
    s = _SPACES_RE.sub(" ", s).strip(" .,;:-")
    if not s:
        return None
    if len(s) > 80:
        s = s[:80].strip()
    org_match = _ORG_PREFIX_RE.match(s)
    if org_match:
        prefix = org_match.group(1).upper()
        rest = s[org_match.end():].strip(" -\"«»'")
        if not rest or not re.search(r"[A-Za-zА-Яа-яЁё]", rest):
            return None
        return f"{prefix} {rest}"[:80].strip()
    if re.search(r"\d", s):
        return None
    role_candidate = re.sub(r"[^А-Яа-яЁё\s\-]", " ", s.lower().replace("ё", "е"))
    role_words = [w.strip("-") for w in role_candidate.split() if w.strip("-")]
    if any(word in _ROLE_WORDS or word.replace("ё", "е") in _ROLE_WORDS for word in role_words):
        return None
    base = normalize_name(s)
    if not base:
        return None
    words = [word.strip("-").lower() for word in base.split()]
    if any(word in _ROLE_WORDS for word in words):
        return None
    if base.lower() in _ROLE_WORDS:
        return None
    return base


def normalize_name(value: object) -> str | None:
    if value is None:
        return None
    if contains_profanity(value):
        return None
    s = _CTRL_RE.sub(" ", str(value)).replace("\n", " ").replace("\r", " ")
    s = _URL_RE.sub(" ", s)
    s = _MENTION_RE.sub(" ", s)
    s = _NAME_RE.sub("", s)
    s = _SPACES_RE.sub(" ", s).strip(" -'")
    if not s:
        return None
    words = [word for word in s.split(" ") if word][:3]
    cleaned: list[str] = []
    for word in words:
        word = word.strip("-")
        if len(word) < 2 or not _VOWEL_RE.search(word):
            return None
        parts = [part.capitalize() for part in word.split("-") if part]
        if not parts:
            return None
        cleaned.append("-".join(parts))
    if {word.lower().replace("ё", "е") for word in cleaned} & _NAME_SPEECH_WORDS:
        return None
    result = " ".join(cleaned)
    if len(result) > 40:
        result = result[:40].strip()
    if result.lower() in _NAME_STOPWORDS:
        return None
    return result


def normalize_username(value: object) -> str | None:
    if not value:
        return None
    s = str(value).strip().lstrip("@")
    return s if USERNAME_RE.fullmatch(s) else None


def normalize_contact_name(value: object) -> str | None:
    """Контактное лицо: обращение или роль (дядя Петя, жена, секретарь, Ирина)."""
    return normalize_name(value)


def looks_like_contact_nickname(value: object) -> bool:
    """True for a short address form: a name, a nickname or a role ("дядя Петя", "жена")."""
    if not value:
        return False
    s = str(value).strip()
    if len(s) > 30 or re.search(r"\d", s):
        return False
    words = re.findall(r"[A-Za-zА-Яа-яЁё\-]+", s)
    if not 1 <= len(words) <= 3:
        return False
    return normalize_contact_name(s) is not None


def normalize_event_id(value: object) -> str | None:
    if not value:
        return None
    s = str(value).strip()
    return s if _EVENT_ID_RE.fullmatch(s) else None


_MONTH_STEMS = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_NUM_DATE_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})(?:[./](\d{2,4}))?\b")
_WORD_DATE_RE = re.compile(
    r"(\d{1,2})\s*(?:-?\s*(?:е|ое|го|ого))?\s*(?:числа?\s+)?"
    r"(январ[ья]|феврал[ья]|март[ая]?|апрел[ья]|ма[йя]|июн[ья]|июл[ья]|август[а]?|"
    r"сентябр[ья]|октябр[ья]|ноябр[ья]|декабр[ья])(?:\s+(\d{4}))?",
    re.IGNORECASE,
)


def _month_from_stem(stem: str) -> int | None:
    lowered = stem.lower().replace("ё", "е")
    for prefix, month in _MONTH_STEMS.items():
        if lowered.startswith(prefix):
            return month
    return None


def parse_deadline_date(value: object, today: "date | None" = None) -> "date | None":
    """Parse a date from a deadline phrase. Returns None if no concrete date is found."""
    from datetime import date

    if not value:
        return None
    s = str(value)
    today = today or date.today()
    iso = _ISO_DATE_RE.search(s)
    if iso:
        try:
            return date(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        except ValueError:
            return None
    day: int | None = None
    month: int | None = None
    year: int | None = None
    num = _NUM_DATE_RE.search(s)
    if num:
        day = int(num.group(1))
        month = int(num.group(2))
        year = int(num.group(3)) if num.group(3) else None
        if year is not None and year < 100:
            year += 2000
    else:
        word = _WORD_DATE_RE.search(s)
        if not word:
            return None
        day = int(word.group(1))
        month = _month_from_stem(word.group(2))
        year = int(word.group(3)) if word.group(3) else None
    if not day or not month or not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    if year:
        try:
            return date(year, month, day)
        except ValueError:
            return None
    candidates: list[date] = []
    for year_offset in (-1, 0, 1):
        try:
            candidates.append(date(today.year + year_offset, month, day))
        except ValueError:
            continue
    if not candidates:
        return None
    return min(candidates, key=lambda dt: abs((dt - today).days))


def deadline_in_past(value: object, today: "date | None" = None) -> bool:
    """True if a concrete date in the deadline phrase is earlier than today."""
    from datetime import date

    today = today or date.today()
    parsed = parse_deadline_date(value, today)
    return bool(parsed is not None and parsed < today)


MAX_DEADLINE_MONTHS = 2

_DURATION_WORD_NUMBERS = {
    "один": 1.0,
    "одна": 1.0,
    "два": 2.0,
    "две": 2.0,
    "пара": 2.0,
    "пару": 2.0,
    "три": 3.0,
    "четыре": 4.0,
    "пять": 5.0,
    "шесть": 6.0,
    "семь": 7.0,
    "восемь": 8.0,
    "девять": 9.0,
    "десять": 10.0,
    "одиннадцать": 11.0,
    "двенадцать": 12.0,
    "полтора": 1.5,
    "полторы": 1.5,
}
_DURATION_RE = re.compile(
    r"(?:через|в\s+течение|на\s+срок|сроком\s+в?|за)\s+"
    r"(?:(\d+(?:[.,]\d+)?|[а-яё]+)\s+)?"
    r"(год|года|лет|месяц|месяца|месяцев)\b",
    re.IGNORECASE,
)
_MONTH_WORD_RE = re.compile(
    r"январ|феврал|март|апрел|ма[йяе]|июн|июл|август|сентябр|октябр|ноябр|декабр",
    re.IGNORECASE,
)


def max_deadline_date(today: "date | None" = None) -> "date":
    from datetime import date

    today = today or date.today()
    month_index = today.month - 1 + MAX_DEADLINE_MONTHS
    year = today.year + month_index // 12
    month = month_index % 12 + 1
    day = min(today.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def deadline_too_far(value: object, today: "date | None" = None) -> bool:
    """True if the deadline is more than two months from today."""
    from datetime import date

    if not value:
        return False
    today = today or date.today()
    limit = max_deadline_date(today)
    parsed = parse_deadline_date(value, today)
    if parsed is not None:
        return parsed > limit
    s = str(value).lower().replace("ё", "е")
    if re.search(r"полгода|полугода|полтора\s+года", s):
        return True
    for match in _DURATION_RE.finditer(s):
        raw_count = match.group(1)
        unit = match.group(2).lower()
        if raw_count is None:
            count = 1.0
        elif raw_count in _DURATION_WORD_NUMBERS:
            count = _DURATION_WORD_NUMBERS[raw_count]
        else:
            try:
                count = float(raw_count.replace(",", "."))
            except ValueError:
                count = 99.0
        months = count * 12 if unit.startswith(("год", "лет")) else count
        if months > MAX_DEADLINE_MONTHS:
            return True
    if re.search(r"в\s+следующ\w*\s+году", s):
        return True
    if re.search(r"весной|летом|осенью", s):
        return True
    if not re.search(r"\d", s):
        month_match = _MONTH_WORD_RE.search(s)
        if month_match:
            month = _month_from_stem(month_match.group(0))
            if month:
                try:
                    month_start = date(today.year, month, 1)
                except ValueError:
                    return False
                if month_start < today.replace(day=1):
                    month_start = date(today.year + 1, month, 1)
                if month_start > limit:
                    return True
    return False
