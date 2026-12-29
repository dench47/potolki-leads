from __future__ import annotations

from pathlib import Path

from app.bot.voice import FasterWhisperTranscriber
from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import FakeNotifier, FakeTrello, make_settings


async def test_faster_whisper_transcriber_runs_worker_subprocess(tmp_path: Path, monkeypatch) -> None:
    settings = make_settings(tmp_path)
    transcriber = FasterWhisperTranscriber(settings)
    calls: dict = {}

    async def fake_run(cmd, cwd, timeout):
        calls["cmd"] = cmd
        calls["cwd"] = cwd
        calls["timeout"] = timeout
        return 0, " Здравствуйте   квартира сорок метров ".encode("utf-8"), b""

    monkeypatch.setattr("app.bot.voice._run_worker_process", fake_run)
    audio = tmp_path / "voice.ogg"
    audio.write_bytes(b"fake audio")
    text = await transcriber.transcribe(audio)
    assert text == "Здравствуйте квартира сорок метров"
    assert calls["cmd"][1:3] == ["-m", "app.bot.voice_worker"]
    assert calls["cmd"][3] == str(audio)
    assert calls["timeout"] == 180.0


async def test_faster_whisper_transcriber_returns_empty_on_worker_failure(tmp_path: Path, monkeypatch) -> None:
    import pytest

    settings = make_settings(tmp_path)
    transcriber = FasterWhisperTranscriber(settings)

    async def failing_run(cmd, cwd, timeout):
        return 1, b"", b"boom"

    monkeypatch.setattr("app.bot.voice._run_worker_process", failing_run)
    audio = tmp_path / "voice.ogg"
    audio.write_bytes(b"fake audio")
    with pytest.raises(RuntimeError):
        await transcriber.transcribe(audio)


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
    assert any(c.startswith("Бот: Я услышал: «Квартира 40 метров».") for c in comments)


async def test_voice_without_phone_asks_again_explicitly(
    engine: DialogueEngine, store: LeadStore, trello: FakeTrello, notifier: FakeNotifier
) -> None:
    lead, _ = await engine.start_new(708, "voice_user2", "Анна")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "40")
    await engine.handle_client_message(lead.id, "в течение месяца")
    reply = await engine.handle_client_message(lead.id, "телефон в 811-455", kind="voice")
    assert reply.startswith("Я услышал: «телефон в 811-455».")
    assert "Не расслышал номер телефона" in reply
    saved = store.get_lead(lead.id)
    assert saved is not None
    assert saved.status == "in_progress"
    assert saved.phone is None
    assert trello.cards == []
    assert notifier.messages == []

    final_reply = await engine.handle_client_message(lead.id, "89114035075")
    assert "Заявка принята" in final_reply
    assert len(trello.cards) == 1
    assert len(notifier.messages) == 1
