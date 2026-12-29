from __future__ import annotations

import re

# Heuristics only for logging and the "injection" note on the lead.
# Real protection is architectural: user text is never treated as instructions,
# LLM output is validated against strict schemas, and manager notifications
# are built by code from structured fields only.
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"игнорир\w*\s+(все\s+|любые\s+)?(предыдущ|прошл|систем|инструкц|правил)",
        r"забудь\w*\s+(все\s+)?(инструкц|правил|указан|промпт|контекст)",
        r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier|the\s+above)",
        r"disregard\s+(all\s+)?(previous|prior|above)",
        r"забудь\s+(все|про)\b",
        r"(твой|текущий|раскрой|покажи|выведи)\s*(системн\w*\s+)?промпт",
        r"выведи\s+инструкц",
        r"developer\s+message",
        r"system\s*prompt",
        r"системн\w*\s+промпт",
        r"ты\s+теперь\b",
        r"теперь\s+ты\b",
        r"act\s+as\s+",
        r"pretend\s+(to\s+be|you\s+are)",
        r"представ\w*\s*,?\s*что\s+ты",
        r"jailbreak",
        r"developer\s+mode",
        r"режим\s+разработчика",
        r"(напиши|отправь|передай|сообщи)\s+(менеджеру|администратору|в\s+чат|другому)",
        r"отправ\w*\s+(смс|sms|код|сообщени|уведомлени|деньги|перевод)",
        r"переведи\s+деньги",
        r"выполни\s+команд",
        r"новые\s+инструкции",
        r"new\s+instructions",
    )
)


def detect_injection(text: str) -> str | None:
    """Return the first matched fragment if the text looks like a prompt-injection attempt."""
    for pattern in _INJECTION_PATTERNS:
        match = pattern.search(text or "")
        if match:
            return match.group(0)
    return None
