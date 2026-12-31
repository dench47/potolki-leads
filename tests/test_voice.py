from __future__ import annotations

from pathlib import Path

from app.bot.voice import FasterWhisperTranscriber
from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import FakeNotifier, FakeTrello, make_settings


class _FakeSegment:
    def __init__(self, text: str):
        self.text = text


class _FakeModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, path: str, **kwargs):
        self.calls.append({"path": path, **kwargs})
        segments = [_FakeSegment(" Здравствуйте "), _FakeSegment(""), _FakeSegment("квартира сорок метров ")]
        return segments, {"language": "ru"}


async def test_faster_whisper_transcriber_uses_ru_local_model(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    transcriber = FasterWhisperTranscriber(settings)
    fake_model = _FakeModel()
    transcriber._model = fake_model  # skip heavy model loading in unit test
    audio = tmp_path / "voice.ogg"
    audio.write_bytes(b"fake audio")
    text = await transcriber.transcribe(audio)
    assert text == "Здравствуйте квартира сорок метров"
    assert fake_model.calls[0]["language"] == "ru"
    assert fake_model.calls[0]["vad_filter"] is True
    assert fake_model.calls[0]["beam_size"] == 1


async def test_voice_transcript_goes_to_card_as_voice_comment(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    lead, _ = await engine.start_new(707, "voice_user")
    await engine.handle_client_message(lead.id, "Квартира 40 метров", kind="voice")
    await engine.handle_client_message(lead.id, "Анна, 89114035075")
    await engine.handle_client_message(lead.id, "в течение месяца")

    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.object_type == "квартира"
    assert saved.area_m2 == 40.0
    assert saved.name == "Анна"
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1
    comments = [text for _card_id, text in trello.comments]
    voice_comments = [c for c in comments if c.startswith("Клиент (голосовое, расшифровка):")]
    assert voice_comments == ["Клиент (голосовое, расшифровка): Квартира 40 метров"]
    assert any("Метраж: 40 м²" in c for c in comments if c.startswith("Бот: Спасибо"))
    assert not any("Я услышал" in c for c in comments)


async def test_voice_without_phone_asks_again_explicitly(
    engine: DialogueEngine, store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    lead, _ = await engine.start_new(708, "voice_user2")
    reply = await engine.handle_client_message(lead.id, "телефон в 811-455", kind="voice")
    assert reply is not None
    assert "Я услышал" not in reply
    assert "номер я расслышал неточно" in reply.lower()
    assert "цифрами" in reply.lower()
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == "in_progress"
    assert saved.phone is None
    assert trello.cards == []
    assert notifier.messages == []

    reply = await engine.handle_client_message(lead.id, "Анна, 89114035075")
    assert reply is not None
    assert "объект" in reply.lower()
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    final_reply = await engine.handle_client_message(lead.id, "в течение месяца")
    assert final_reply is not None
    assert "Заявка принята" in final_reply
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1


async def test_voice_false_phone_claim_is_dropped(store, trello, notifier) -> None:
    from app.llm.base import Extraction
    from app.services.engine import DialogueEngine
    from tests.helpers import ScriptedExtractor

    extractor = ScriptedExtractor(
        handler=lambda lead, text: Extraction(
            name="Пётр Иванов",
            phone=None,
            reply=(
                "Приятно познакомиться, Пётр! Записал номер 911-400-460-86, "
                "а для какого объекта нужен потолок: квартира, дом или офис?"
            ),
        )
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(709, "voice_u3")
    reply = await engine.handle_client_message(
        lead.id, "Меня зовут Петр Иванов. Телефон 911-400-460-86.", kind="voice"
    )
    assert reply is not None
    assert "записал номер" not in reply.lower()
    assert "не подходит" in reply.lower()
    assert "911-400-460-86" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Пётр Иванов"
    assert saved.phone is None


async def test_dual_voice_transcript_is_merged_and_saved(store, trello, notifier) -> None:
    from app.llm.base import Extraction
    from app.services.engine import DialogueEngine
    from tests.helpers import ScriptedExtractor

    merged = "Меня зовут Пётр Иванов, телефон +7 911 404-68-86."
    extractor = ScriptedExtractor(
        handler=lambda lead, text: Extraction(
            name="Пётр Иванов",
            phone="89114046886",
            reply="Приятно познакомиться, Пётр! Для какого объекта нужен потолок: квартира, дом или офис?",
            transcript=merged,
        )
    )
    engine = DialogueEngine(store, trello, notifier, extractor)
    lead, _ = await engine.start_new(710, "voice_u4")
    reply = await engine.handle_client_message(
        lead.id,
        "Меня зовут Петр Иванов. Можно для дипете. Телефон 911-404-460-86.",
        kind="voice",
        alt_text="меня зовут петр иванов можно дядя петя телефон девятьсот одиннадцать четыреста четыре шестьдесят восемьдесят шесть",
    )
    assert reply == (
        "Приятно познакомиться, Пётр! Для какого объекта нужен потолок: квартира, дом или офис?"
    )
    assert extractor.calls[0]["alt_text"].startswith("меня зовут петр иванов")
    messages = store.list_messages(lead.id)
    voice_messages = [m for m in messages if m.kind == "voice"]
    assert len(voice_messages) == 1
    assert voice_messages[0].text == merged
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.name == "Пётр Иванов"
    assert saved.phone == "+7 911 404-68-86"
