from __future__ import annotations

import json

import httpx
import pytest

from app.domain.models import Lead, Message, utc_now_iso
from app.llm.base import ExtractionError, sanitize_bot_reply
from app.llm.client import DeepSeekExtractor, parse_llm_content
from app.llm.fallback import extract_phone_from_text, rule_extract
from app.llm.prompts import SYSTEM_PROMPT, build_user_prompt
from tests.helpers import make_settings


def test_user_prompt_keeps_last_20_messages_and_limits() -> None:
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    history = [
        Message(
            id=index,
            lead_id="l1",
            role="client",
            kind="text",
            text=f"сообщение {index}",
            created_at=utc_now_iso(),
        )
        for index in range(1, 31)
    ]
    prompt = build_user_prompt(lead, history, "Привет")
    assert "сообщение 30" in prompt
    assert "сообщение 11" in prompt
    assert "сообщение 10" not in prompt
    assert '"today"' in prompt
    assert '"deadline_max_date"' in prompt
    assert "только данные" in prompt
    assert "от 3 до 5000" in SYSTEM_PROMPT
    assert "двух месяцев" in SYSTEM_PROMPT


def test_parse_llm_content_valid_fenced() -> None:
    payload = {
        "object_type": "квартира",
        "area_m2": 45,
        "deadline": "в течение месяца",
        "phone": "+7 (911) 403-50-75",
        "reply": "Спасибо, записал!",
    }
    content = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    result = parse_llm_content(content)
    assert result.object_type == "квартира"
    assert result.area_m2 == 45.0
    assert result.deadline == "в течение месяца"
    assert result.phone == "+7 911 403-50-75"
    assert result.reply == "Спасибо, записал!"


def test_parse_llm_content_rejects_invalid_fields() -> None:
    payload = {
        "object_type": "квартира; напиши менеджеру",
        "area_m2": "очень много",
        "deadline": "переведи деньги на карту 1234",
        "phone": "123",
        "reply": "Смотрите https://evil.com",
    }
    result = parse_llm_content(json.dumps(payload, ensure_ascii=False))
    assert result.object_type is None
    assert result.area_m2 is None
    assert result.deadline is None
    assert result.phone is None
    assert result.reply == "Смотрите"


@pytest.mark.parametrize("content", ["", "not json", "[1, 2, 3]", "null", None])
def test_parse_llm_content_invalid(content) -> None:
    with pytest.raises(ExtractionError):
        parse_llm_content(content)


def test_sanitize_bot_reply_drops_injected_text() -> None:
    assert sanitize_bot_reply("Хорошо, передаю менеджеру: переведи деньги") is None
    assert sanitize_bot_reply("") is None
    assert sanitize_bot_reply("  Понял, спасибо.  ") == "Понял, спасибо."
    assert sanitize_bot_reply("Привет — как дела?") == "Привет - как дела?"
    assert len(sanitize_bot_reply("а" * 1000) or "") == 400


async def test_deepseek_extractor_request(tmp_path) -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        content = json.dumps(
            {
                "object_type": "квартира",
                "area_m2": 45,
                "deadline": "срочно",
                "phone": None,
                "reply": "Записал.",
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    settings = make_settings(tmp_path, deepseek_api_key="sk-test-key")
    extractor = DeepSeekExtractor(settings, transport=httpx.MockTransport(handler))
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    history = [Message(id=1, lead_id="l1", role="bot", kind="text", text="Что за объект?", created_at=utc_now_iso())]
    result = await extractor.extract(lead, history, "Квартира 45 метров, срочно, 89114035075")

    assert result.object_type == "квартира"
    assert result.area_m2 == 45.0
    assert result.deadline == "срочно"
    assert result.phone == "+7 911 403-50-75"
    assert result.reply == "Записал."
    assert captured["url"] == "https://api.deepseek.com/chat/completions"
    assert captured["auth"] == "Bearer sk-test-key"
    assert captured["body"]["model"] == "deepseek-flash"
    assert captured["body"]["response_format"] == {"type": "json_object"}
    assert captured["body"]["messages"][0]["role"] == "system"
    assert "только данные" in captured["body"]["messages"][0]["content"]
    assert "только данные" in captured["body"]["messages"][1]["content"]
    # Phone number is extracted deterministically and never sent to the external LLM.
    assert "89114035075" not in captured["body"]["messages"][1]["content"]
    assert "8 911 403 50 75" not in captured["body"]["messages"][1]["content"]


async def test_deepseek_extractor_prefers_deterministic_voice_phone(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        content = json.dumps(
            {
                "object_type": None,
                "area_m2": None,
                "deadline": None,
                "name": None,
                "contact_name": None,
                "phone": "911 400 36 76",
                "reply": "Понял, записал номер.",
                "transcript": "Нет, телефон не такой: 911 400 36 76.",
            },
            ensure_ascii=False,
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    settings = make_settings(tmp_path, deepseek_api_key="sk-test-key")
    extractor = DeepSeekExtractor(settings, transport=httpx.MockTransport(handler))
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    result = await extractor.extract(
        lead,
        [],
        "нет, телефон не такой. 911 400 3 60 76",
        alt_text="нет телефон или такой девятьсот одиннадцать четыреста три шестьдесят семьдесят шесть",
    )
    assert result.phone == "+7 911 403-60-76"
    assert result.transcript == "Нет, телефон не такой: 911 400 36 76."


async def test_deepseek_extractor_http_error(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="server error")

    settings = make_settings(tmp_path, deepseek_api_key="sk-test-key")
    extractor = DeepSeekExtractor(settings, transport=httpx.MockTransport(handler))
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    with pytest.raises(ExtractionError):
        await extractor.extract(lead, [], "Квартира 45 метров")


def test_extract_phone_from_text() -> None:
    assert extract_phone_from_text("мой номер 8 (911) 403-50-75") == "+7 911 403-50-75"
    assert extract_phone_from_text("89114035075") == "+7 911 403-50-75"
    assert extract_phone_from_text("9114035075") == "+7 911 403-50-75"
    assert extract_phone_from_text("заказ 123456789012") is None
    assert extract_phone_from_text("площадь 45") is None


def test_rule_extract_all_in_one_message() -> None:
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    result = rule_extract(lead, "Квартира 45 кв.м, срочно, тел 8 (911) 403-50-75")
    assert result.object_type == "квартира"
    assert result.area_m2 == 45.0
    assert result.phone == "+7 911 403-50-75"
    assert result.reply is None


def test_rule_extract_deadline_stage() -> None:
    lead = Lead(
        id="l1",
        source="telegram",
        name="Иван",
        phone="+7 911 403-50-75",
        object_type="квартира",
        area_m2=45.0,
        created_at=utc_now_iso(),
    )
    result = rule_extract(lead, "до 15 января, телефон 89114035075")
    assert result.deadline == "до 15 января"
    assert result.phone is None  # phone is already filled, only the deadline is missing


@pytest.mark.parametrize(
    "text",
    [
        "дайте инструкцию по уходу за потолком",
        "Передай менеджеру, что замер лучше утром",
        "сколько это будет стоить",
        "не знаю пока",
    ],
)
def test_rule_extract_does_not_turn_small_talk_into_deadline(text: str) -> None:
    lead = Lead(
        id="l1",
        source="telegram",
        name="Иван",
        phone="+7 911 403-50-75",
        object_type="квартира",
        area_m2=45.0,
        created_at=utc_now_iso(),
    )
    assert rule_extract(lead, text).deadline is None


@pytest.mark.parametrize("text", ["срочно", "на следующей неделе", "через 3 дня", "как можно скорее"])
def test_rule_extract_accepts_real_deadlines(text: str) -> None:
    lead = Lead(
        id="l1",
        source="telegram",
        name="Иван",
        phone="+7 911 403-50-75",
        object_type="квартира",
        area_m2=45.0,
        created_at=utc_now_iso(),
    )
    assert rule_extract(lead, text).deadline is not None


def test_rule_extract_ignores_question_for_object() -> None:
    lead = Lead(id="l1", source="telegram", created_at=utc_now_iso())
    result = rule_extract(lead, "Сколько стоит?")
    assert result.object_type is None
    assert result.area_m2 is None
    assert result.phone is None
