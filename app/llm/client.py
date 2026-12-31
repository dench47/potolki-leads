from __future__ import annotations

import json
import re

import httpx

from app.config import Settings
from app.domain.models import Lead, Message
from app.domain.validation import (
    normalize_area,
    normalize_contact_name,
    normalize_customer_name,
    normalize_deadline,
    normalize_phone,
    strict_object,
)
from app.llm.base import (
    Extraction,
    ExtractionError,
    Extractor,
    sanitize_bot_reply,
    sanitize_transcript,
)
from app.llm.fallback import extract_phone_from_text, strip_phone_candidates
from app.llm.prompts import SYSTEM_PROMPT, build_user_prompt

_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_llm_content(content: object) -> Extraction:
    if not isinstance(content, str) or not content.strip():
        raise ExtractionError("Empty LLM content")
    cleaned = _FENCE_RE.sub("", content.strip()).strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        raise ExtractionError("LLM content is not valid JSON") from None
    if not isinstance(data, dict):
        raise ExtractionError("LLM JSON is not an object")
    return Extraction(
        object_type=strict_object(data.get("object_type")),
        area_m2=normalize_area(data.get("area_m2")),
        deadline=normalize_deadline(data.get("deadline")),
        name=normalize_customer_name(data.get("name")),
        contact_name=normalize_contact_name(data.get("contact_name")),
        phone=normalize_phone(data.get("phone")),
        reply=sanitize_bot_reply(data.get("reply")),
        transcript=sanitize_transcript(data.get("transcript")),
    )


class DeepSeekExtractor(Extractor):
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key = settings.deepseek_api_key
        self.base_url = settings.deepseek_base_url.rstrip("/")
        self.model = settings.deepseek_model
        self.timeout = settings.deepseek_timeout_sec
        self._transport = transport

    async def extract(
        self,
        lead: Lead,
        history: list[Message],
        text: str,
        hint: str | None = None,
        alt_text: str | None = None,
    ) -> Extraction:
        detected_phone = extract_phone_from_text(text) or (
            extract_phone_from_text(alt_text) if alt_text else None
        )
        prompt_text = text
        alt_for_prompt = alt_text
        if detected_phone:
            prompt_text = strip_phone_candidates(text).strip(" ,;:-")
            if alt_for_prompt:
                alt_for_prompt = strip_phone_candidates(alt_for_prompt).strip(" ,;:-")
            if not prompt_text:
                prompt_text = "(клиент назвал телефон, цифры скрыты)"
            if alt_text and not alt_for_prompt:
                alt_for_prompt = "(вариант с телефоном, цифры скрыты)"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": build_user_prompt(
                        lead,
                        history,
                        prompt_text,
                        hint,
                        detected_phone=bool(detected_phone),
                        alt_text=alt_for_prompt,
                    ),
                },
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.3,
            "max_tokens": 500,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout, connect=5.0),
                transport=self._transport,
            ) as client:
                response = await client.post(
                    f"{self.base_url}/chat/completions",
                    json=payload,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise ExtractionError(f"DeepSeek request failed: {type(exc).__name__}") from None
        if response.status_code != 200:
            raise ExtractionError(f"DeepSeek HTTP {response.status_code}")
        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise ExtractionError("DeepSeek returned unexpected response shape") from None
        result = parse_llm_content(content)
        # A deterministic phone parse beats LLM guesses (important for dictated digits).
        if detected_phone:
            result.phone = detected_phone
        elif result.phone is None:
            result.phone = (
                extract_phone_from_text(text)
                or (extract_phone_from_text(alt_text) if alt_text else None)
            )
        return result
