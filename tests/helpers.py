from __future__ import annotations

from pathlib import Path
from typing import Any

from app.config import Settings
from app.domain.models import Lead, Message
from app.formatting import format_card_description, format_card_title
from app.llm.base import Extraction, Extractor
from app.services.engine import DialogueEngine
from app.store import LeadStore


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    base: dict[str, Any] = dict(
        telegram_bot_token="test-token",
        manager_chat_id="123456",
        deepseek_api_key="",
        trello_api_key="trello-key",
        trello_token="trello-token",
        database_path=str(tmp_path / "test.db"),
        voices_dir=str(tmp_path / "voices"),
        whisper_models_dir=str(tmp_path / "models"),
        disable_llm=True,
    )
    base.update(overrides)
    return Settings(_env_file=None, **base)


class FakeTrello:
    def __init__(self) -> None:
        self.cards: list[dict[str, Any]] = []
        self.comments: list[tuple[str, str]] = []
        self.fail_create = False
        self.fail_comments = False
        self._seq = 0

    async def create_card(self, lead: Lead) -> dict[str, str]:
        if self.fail_create:
            raise RuntimeError("trello create failed")
        self._seq += 1
        card = {
            "id": f"card{self._seq}",
            "url": f"https://trello.com/c/card{self._seq}",
            "lead_id": lead.id,
            "name": format_card_title(lead),
            "desc": format_card_description(lead),
        }
        self.cards.append(card)
        return {"id": card["id"], "url": card["url"]}

    async def update_card(self, card_id: str, lead: Lead) -> None:
        for card in self.cards:
            if card["id"] == card_id:
                card["name"] = format_card_title(lead)
                card["desc"] = format_card_description(lead)
                return

    async def add_comment(self, card_id: str, text: str) -> None:
        if self.fail_comments:
            raise RuntimeError("trello comment failed")
        self.comments.append((card_id, text))


class FakeNotifier:
    def __init__(self, chat_ids: list[int] | None = None) -> None:
        self.chat_ids = chat_ids or [123456]
        self.messages: list[dict[str, Any]] = []
        self.manager_messages: list[dict[str, Any]] = []
        self.client_messages: list[tuple[int, str]] = []
        self.edits: list[dict[str, Any]] = []
        self.fail = False
        self._next_id = 1000

    async def send_manager_notification(
        self, chat_id: int, text: str, card_url: str | None, lead_id: str
    ) -> int | None:
        if self.fail:
            raise RuntimeError("notify failed")
        self._next_id += 1
        self.messages.append(
            {
                "chat_id": chat_id,
                "text": text,
                "card_url": card_url,
                "lead_id": lead_id,
                "message_id": self._next_id,
            }
        )
        return self._next_id

    async def send_manager_message(self, chat_id: int, text: str) -> int | None:
        if self.fail:
            raise RuntimeError("manager message failed")
        self._next_id += 1
        self.manager_messages.append(
            {"chat_id": chat_id, "text": text, "message_id": self._next_id}
        )
        return self._next_id

    async def edit_manager_notification(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        lead_id: str | None = None,
        show_finish_button: bool = False,
    ) -> bool:
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "text": text,
                "lead_id": lead_id,
                "show_finish_button": show_finish_button,
            }
        )
        for message in self.messages:
            if message["chat_id"] == chat_id and message["message_id"] == message_id:
                message["text"] = text
        return True

    async def send_client_message(self, client_chat_id: int, text: str) -> bool:
        self.client_messages.append((client_chat_id, text))
        return True


class ScriptedExtractor(Extractor):
    def __init__(self, results: list[Any] | None = None, handler=None) -> None:
        self.results = list(results or [])
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def extract(
        self,
        lead: Lead,
        history: list[Message],
        text: str,
        hint: str | None = None,
        alt_text: str | None = None,
    ) -> Extraction:
        self.calls.append(
            {"lead": lead, "history": list(history), "text": text, "hint": hint, "alt_text": alt_text}
        )
        if self.handler is not None:
            result = self.handler(lead, text)
        elif self.results:
            result = self.results.pop(0)
        else:
            result = Extraction()
        if isinstance(result, Exception):
            raise result
        return result


class FakeTranscriber:
    def __init__(self, text: str = "", error: Exception | None = None) -> None:
        self.text = text
        self.error = error
        self.calls: list[Path] = []

    async def transcribe(self, audio_path: Path) -> str:
        self.calls.append(audio_path)
        if self.error:
            raise self.error
        return self.text


async def complete_lead(
    engine: DialogueEngine,
    store: LeadStore,
    telegram_user_id: int = 101,
    name: str = "Иван",
    username: str = "client_user",
) -> Lead:
    lead, _ = await engine.start_new(telegram_user_id, username)
    await engine.handle_client_message(lead.id, f"{name}, 8 911 403-50-75")
    await engine.handle_client_message(lead.id, "Квартира")
    await engine.handle_client_message(lead.id, "45")
    await engine.handle_client_message(lead.id, "в течение месяца")
    result = store.get_lead(lead.id)
    assert result is not None
    return result
