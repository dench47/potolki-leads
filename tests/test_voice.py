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


async def test_voice_transcript_goes_to_card_as_voice_comment(
    engine: DialogueEngine,
    store: LeadStore,
    trello: FakeTrello,
    notifier: FakeNotifier,
) -> None:
    lead, _ = await engine.start_new(707, "voice_user", "Анна")
    await engine.handle_client_message(lead.id, "Квартира 40 метров", kind="voice")
    await engine.handle_client_message(lead.id, "в течение месяца")
    await engine.handle_client_message(lead.id, "89114035075")

    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == "completed"
    assert saved.object_type == "квартира"
    assert saved.area_m2 == 40.0
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1
    comments = [text for _card_id, text in trello.comments]
    voice_comments = [c for c in comments if c.startswith("Клиент (голосовое, расшифровка):")]
    assert voice_comments == ["Клиент (голосовое, расшифровка): Квартира 40 метров"]
    assert any("Метраж: 40 м²" in c for c in comments if c.startswith("Бот: Спасибо"))
