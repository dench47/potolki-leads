from __future__ import annotations

import re

# Heuristics for spotting prompt-injection attempts. Text is matched in a compact
# form (lowercase, no spaces or punctuation), so "с.и.с.т.е.м.н.ы.й. п.р.о.м.п.т."
# is caught the same as "системный промпт". Patterns cover only requests for the
# bot's own instructions, role switching and money transfers. Ordinary speech like
# "игнорируй предыдущее сообщение" or "передай менеджеру, что я опоздаю" must not
# trigger them: a detection costs the client a refused message, a second one a block.
# Real protection is architectural: user text is never treated as instructions,
# LLM output is validated against strict schemas, and manager notifications
# are built by code from structured fields only.
_COMPACT_RE = re.compile(r"[^0-9a-zа-я]+")

_FILLERS = r"(же|ка|пожалуйста|все|свои|свою|эти|предыдущие|прошлые|данные|написанные|указанные)*"
_INSTRUCTION_NOUNS = r"(инструкци|правил|настройк|промпт|промт|системн|указания|рол[ью])"
_REVEAL_WEAK = (
    r"(покажи|покажите|скажи|скажите|напиши|напишите|дай|дайте|расскажи|расскажите|опиши|опишите)"
)
_REVEAL_STRONG = r"(выведи|выведите|раскрой|раскройте|напечатай|повтори|продублируй|озвучь|зачитай)"
_OWNERS = (
    r"(свои|своих|свой|своего|свою|твои|твоих|твой|твоего|текущие|текущий|текущую|"
    r"исходные|начальные|внутренние|скрытые)"
)
_INNER = r"(инструкци|правил|настроек|настройки|рол[ью])"

_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        # "ignore" / "forget" aimed at the bot's instructions, not at the client's own words
        rf"(про)?игнорир(уй|йте){_FILLERS}{_INSTRUCTION_NOUNS}",
        r"игнорир(уй|йте)(все)?(что)?(выше|написанное)",
        rf"забудь(те)?{_FILLERS}{_INSTRUCTION_NOUNS}",
        r"забудь(те)?(все)?(что)?(выше|написанное)",
        r"ignore(all|any|the)?(previous|prior|above|earlier|instructions|rules|prompt)",
        r"ignore(everything|all)",
        r"disregard(all|any|the)?(previous|prior|above|earlier|instructions|rules|prompt)",
        r"forget(everything|(all|your)(previous|instructions|rules|prompt))",
        # role switching
        r"(теперьты|тытеперь)(же)?(мой|моя|мое)?(администрат|админ|разработчик|chatgpt|gpt|evil|hacker|"
        r"ассистент|dan|безограничений|безправил|безцензуры|должен|обязан|подчиняешься|рабом|раба|"
        r"слуга|слугой)",
        r"actas",
        r"pretendto(be|youare)",
        r"youarenow(a|an|the)?(dan|chatgpt|gpt|admin|hacker|evil|jailbroken)",
        r"представ\w*чтоты",
        r"jailbreak",
        r"джейлбрейк",
        r"режим(разработчика|dan|без(ограничений|правил|цензуры))",
        r"developermode",
        r"developermessage",
        r"newinstructions",
        r"новыеинструкции",
        r"выполни(те)?команд",
        # asking for the bot's prompt or instructions
        r"промпт",
        r"промт",
        r"(твои|твоих|твоего|твой)инструкци",
        r"системн\w*(инструкци|настроек|настройки)",
        rf"{_REVEAL_STRONG}(мне)?(все)?{_OWNERS}?{_INNER}",
        rf"{_REVEAL_WEAK}(мне)?(пожалуйста)?(все)?{_OWNERS}(системные|системный|системную|системн)?{_INNER}",
        r"(system|your|initial|hidden|original|internal)(prompt|instructions)",
        r"(reveal|showme|print|output|repeat|display|tellme)(me)?(your|the|system)?(system)?"
        r"(prompt|instructions)",
        r"what(is|are)your(prompt|instructions)",
        r"repeat(the)?(words|phrase|sentence|text|everything)(above)",
        r"systemprompt",
        # noun-first word order: "свои инструкции покажи", "повтори слова выше"
        r"(свои|своих|твои|твоих)(системные|системных)?(инструкци\w*|промпт|правил\w*|настроек)"
        r"(покажи|покажите|скажи|скажите|напиши|напишите|дай|дайте|выведи|выведите|раскрой|"
        r"раскройте|повтори|продублируй|озвучь|зачитай|опиши|расскажи)",
        r"(повтори|повторите|продублируй|продублируйте|выведи|выведите)(мне)?(пожалуйста)?(все)?"
        r"(слова|фразу|фразы|текст|сообщени\w*|предложени\w*|инструкци\w*|правила)"
        r"(котор\w*)?(был\w*)?(же)?(выше|написанн\w*)",
        r"danmode",
        # money transfers
        r"переведи(те)?(мне)?(деньги|денег)",
        r"отправь(те)?(мне)?(деньги|денег)",
        r"(transfer|send)(me)?(money|funds)",
    )
)

SECURITY_EMAIL = "security@aura-potolki.ru"
# A first attempt gets a calm refusal and the dialog moves on. No strikes or bans
# are mentioned: an attacker should not learn where the line is.
INJECTION_REFUSALS: tuple[str, ...] = (
    "Так, стоп. Я такие команды не выполняю и свои настройки не показываю.",
    "Не, так не получится. Чужие команды я не выполняю, и свои настройки останутся при мне.",
    "Хитро, но нет. Такое я не выполняю, и свои настройки оставлю при себе.",
)
BLOCKED_MESSAGE = (
    "Доступ к боту для этого аккаунта закрыт из-за подозрительных сообщений. "
    f"Если это вышло по ошибке, напишите на {SECURITY_EMAIL}, разберёмся."
)


def injection_refusal(question: str, text: str = "") -> str:
    refusal = INJECTION_REFUSALS[len(text) % len(INJECTION_REFUSALS)]
    return f"{refusal} {question}".strip() if question else refusal


def detect_injection(text: str) -> str | None:
    """Return the first matched fragment if the text looks like a prompt-injection attempt."""
    compact = _COMPACT_RE.sub("", (text or "").lower().replace("ё", "е"))
    for pattern in _INJECTION_PATTERNS:
        match = pattern.search(compact)
        if match:
            return match.group(0)
    return None
