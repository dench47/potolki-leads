from __future__ import annotations

import sys
from pathlib import Path

import pytest

from scripts import notify_failure as nf


class _FakeResponse:
    def raise_for_status(self) -> None:
        return None


class _FakeClient:
    sent: list[tuple[str, dict]] = []

    def __init__(self, timeout: float):
        self.timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url: str, json: dict):
        _FakeClient.sent.append((url, json))
        return _FakeResponse()


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / ".env"
    path.write_text("TELEGRAM_BOT_TOKEN=123:test\nMANAGER_CHAT_ID=123456, -789\n", encoding="utf-8")
    return path


def test_parse_chat_ids() -> None:
    assert nf.parse_chat_ids("123, -456; 789") == [123, -456, 789]
    assert nf.parse_chat_ids("") == []


def test_skip_success_and_start_limit(monkeypatch, env_file: Path) -> None:
    _FakeClient.sent = []
    monkeypatch.setattr(nf.httpx, "Client", _FakeClient)
    for result in ("success", "start-limit-hit"):
        monkeypatch.setattr(
            sys,
            "argv",
            ["notify_failure.py", "--env-file", str(env_file), "--unit", "potolki-leads.service", "--result", result],
        )
        assert nf.main() == 0
    assert _FakeClient.sent == []


def test_sends_crash_notification(monkeypatch, env_file: Path) -> None:
    _FakeClient.sent = []
    monkeypatch.setattr(nf.httpx, "Client", _FakeClient)
    monkeypatch.setattr(
        sys,
        "argv",
        ["notify_failure.py", "--env-file", str(env_file), "--unit", "potolki-leads.service", "--result", "signal"],
    )
    assert nf.main() == 0
    assert len(_FakeClient.sent) == 2
    for url, body in _FakeClient.sent:
        assert "/bot123:test/sendMessage" in url
        assert body["chat_id"] in (123456, -789)
        assert "potolki-leads.service" in body["text"]
        assert "signal" in body["text"]
        assert "journalctl -u potolki-leads.service" in body["text"]


def test_always_flag_sends_for_failure_unit(monkeypatch, env_file: Path) -> None:
    _FakeClient.sent = []
    monkeypatch.setattr(nf.httpx, "Client", _FakeClient)
    monkeypatch.setattr(
        sys,
        "argv",
        ["notify_failure.py", "--env-file", str(env_file), "--unit", "potolki-leads.service", "--always", "--result", "failed"],
    )
    assert nf.main() == 0
    assert len(_FakeClient.sent) == 2
    text = _FakeClient.sent[0][1]["text"]
    assert "Причина: аварийное завершение сервиса (failed)" in text
    assert "МСК" in text


def test_missing_config_returns_error(monkeypatch, tmp_path: Path) -> None:
    _FakeClient.sent = []
    monkeypatch.setattr(nf.httpx, "Client", _FakeClient)
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("MANAGER_CHAT_ID=123\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["notify_failure.py", "--env-file", str(empty_env), "--result", "signal"])
    assert nf.main() == 1
    assert _FakeClient.sent == []
