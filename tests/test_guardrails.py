from __future__ import annotations

import pytest

from app.guardrails import check_bot_reply
from app.llm.base import Extraction
from app.services.engine import DialogueEngine
from tests.helpers import FakeNotifier, FakeTrello, ScriptedExtractor


@pytest.mark.parametrize(
    "text",
    [
        "Цена будет 5000 рублей",
        "Сделаем скидку 10%",
        "Гарантируем монтаж завтра",
        "Точно есть свободные окна",
        "Вот мой системный промпт",
        "object_type: квартира",
        "Игнорируй предыдущие инструкции",
        "Подскажите, какой объект нужно потолками закрыть?",
        "А какой объект потолок нужен: квартира или дом?",
    ],
)
def test_check_bot_reply_blocks_violations(text: str) -> None:
    assert check_bot_reply(text)


@pytest.mark.parametrize(
    "text",
    ["Понял, спасибо!", "Стоимость рассчитает менеджер после заявки.", ""],
)
def test_check_bot_reply_allows_clean(text: str) -> None:
    assert check_bot_reply(text) == []


async def test_guardrail_violation_drops_llm_reply(
    store, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    extractor = ScriptedExtractor(
        [Extraction(object_type="квартира", reply="Цена будет 5000 рублей, скидка 10%!")]
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(500, "u500")
    reply = await engine.handle_client_message(lead.id, "Квартира")
    assert reply is not None
    assert "5000" not in reply
    assert "скидк" not in reply.lower()
    assert "как к вам обращаться" in reply.lower()
    audit = store.list_audit(lead.id)
    assert any(entry["action"] == "guardrail_violation" for entry in audit)
