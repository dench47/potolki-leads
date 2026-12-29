from __future__ import annotations

from tests.helpers import make_settings


def test_manager_chat_ids_parsing(tmp_path) -> None:
    settings = make_settings(tmp_path, manager_chat_id="123, -456;abc, 789")
    assert settings.manager_chat_ids == [123, -456, 789]


def test_llm_and_trello_flags(tmp_path) -> None:
    settings = make_settings(tmp_path, deepseek_api_key="sk-x", disable_llm=False)
    assert settings.llm_enabled is True
    settings_off = make_settings(tmp_path, deepseek_api_key="sk-x", disable_llm=True)
    assert settings_off.llm_enabled is False
    assert settings.trello_enabled is True
    no_trello = make_settings(tmp_path, trello_api_key="", trello_token="")
    assert no_trello.trello_enabled is False
