from __future__ import annotations

import re
from dataclasses import dataclass

from app.domain.models import Lead, Message
from app.security import detect_injection

_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
_SPACES_RE = re.compile(r"\s+")


def sanitize_bot_reply(value: object) -> str | None:
    """Keep LLM replies short and plain. Drop replies that look like injected instructions."""
    if value is None:
        return None
    s = _CTRL_RE.sub(" ", str(value)).replace("\n", " ").replace("\r", " ")
    s = _URL_RE.sub("", s)
    # Long dashes are a tell-tale sign of AI text; use a plain hyphen.
    s = s.replace("—", "-").replace("–", "-")
    s = _SPACES_RE.sub(" ", s).strip()
    if not s or detect_injection(s):
        return None
    return s[:400]


@dataclass
class Extraction:
    object_type: str | None = None
    area_m2: float | None = None
    deadline: str | None = None
    name: str | None = None
    contact_name: str | None = None
    phone: str | None = None
    reply: str | None = None
    transcript: str | None = None


class ExtractionError(Exception):
    pass


def sanitize_transcript(value: object) -> str | None:
    if value is None:
        return None
    s = _CTRL_RE.sub(" ", str(value)).replace("\n", " ").replace("\r", " ")
    s = _SPACES_RE.sub(" ", s).strip()
    return s[:1000] if s else None


class Extractor:
    async def extract(
        self,
        lead: Lead,
        history: list[Message],
        text: str,
        hint: str | None = None,
        alt_text: str | None = None,
    ) -> Extraction:  # pragma: no cover
        raise NotImplementedError
