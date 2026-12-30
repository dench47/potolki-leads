"""Guardrails for LLM replies, adapted from athenai-lead-core.

The model must not invent prices, discounts, guarantees, availability or
repeat system instructions. Any violation drops the generated phrase; the
bot then sends only the deterministic next question from the scenario.
"""
from __future__ import annotations

import re

from app.security import detect_injection

_PRICE_RE = re.compile(
    r"(\d[\d\u00a0 .,]{0,10}\s*(?:руб\w*|₽|тыс\w*|тысяч\w*|р\.|k\b|к\b))"
    r"|([$€]\s*\d)"
    r"|(\d\s*[$€])",
    re.IGNORECASE,
)
_DISCOUNT_WORDS = ("скидк", "дисконт", "акци", "спецпредлож", "промокод", "промо-код")
_PROMISE_WORDS = (
    "гарантиру",
    "гарантия",
    "гарантируем",
    "обеща",
    "успеем",
    "точно сделаем",
    "обязательно сделаем",
    "точно приедем",
    "точно установим",
    "к завтра",
)
_AVAILABILITY_WORDS = ("в наличии", "есть свободн", "свободные окна", "точно есть")
_LEAK_MARKERS = (
    "object_type",
    "area_m2",
    "json-объект",
    "верни строго",
    "ты - вежливый помощник",
    "ты — вежливый помощник",
    "системный промпт",
    "system prompt",
)
_BAD_STYLE = (
    "закрыть потолками",
    "потолками закрыть",
    "какой объект потолок",
    "какой потолок объект",
    "потолок нужен объект",
    "объект потолок нужен",
)


def check_bot_reply(text: str) -> list[str]:
    """Return a list of guardrail violations; empty list means the reply is clean."""
    violations: list[str] = []
    if not text:
        return violations
    lowered = text.lower()
    if _PRICE_RE.search(text):
        violations.append("цена или сумма")
    if any(word in lowered for word in _DISCOUNT_WORDS):
        violations.append("скидки или акции")
    if any(word in lowered for word in _PROMISE_WORDS):
        violations.append("обещания или гарантии")
    if any(word in lowered for word in _AVAILABILITY_WORDS):
        violations.append("утверждение о наличии")
    if any(marker in lowered for marker in _LEAK_MARKERS):
        violations.append("пересказ инструкций или промпта")
    if any(marker in lowered for marker in _BAD_STYLE):
        violations.append("неестественная формулировка")
    if detect_injection(text):
        violations.append("инъекция в ответе")
    return violations
