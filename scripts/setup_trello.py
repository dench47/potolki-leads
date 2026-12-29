#!/usr/bin/env python3
"""Create the Trello board and list for leads if they do not exist.

Run once after filling TRELLO_API_KEY and TRELLO_TOKEN in .env:
    python scripts/setup_trello.py
The script also opens the board by link (public) so the reviewer can access it.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import get_settings  # noqa: E402

API = "https://api.trello.com/1"


def main() -> int:
    settings = get_settings()
    if not settings.trello_enabled:
        print("Задайте TRELLO_API_KEY и TRELLO_TOKEN в .env", file=sys.stderr)
        return 2
    auth = {"key": settings.trello_api_key, "token": settings.trello_token}

    def redact(value: str) -> str:
        value = value.replace(settings.trello_api_key, "***")
        value = value.replace(settings.trello_token, "***")
        return value

    with httpx.Client(timeout=20.0) as client:
        response = client.get(f"{API}/members/me/boards", params={**auth, "fields": "name,closed,url"})
        if response.status_code >= 400:
            print(f"Ошибка Trello HTTP {response.status_code}: {redact(response.text[:300])}", file=sys.stderr)
            print("Проверьте TRELLO_API_KEY и TRELLO_TOKEN.", file=sys.stderr)
            return 1
        boards: list[dict[str, Any]] = response.json()
        board = next(
            (
                b
                for b in boards
                if not b.get("closed")
                and str(b.get("name", "")).strip().lower() == settings.trello_board_name.strip().lower()
            ),
            None,
        )
        if board is None:
            response = client.post(
                f"{API}/boards",
                params={**auth, "name": settings.trello_board_name, "defaultLists": "false"},
            )
            if response.status_code >= 400:
                print(f"Не удалось создать доску: HTTP {response.status_code}", file=sys.stderr)
                return 1
            board = response.json()
            print(f"Создана доска: {board['name']} ({board['id']})")
        else:
            print(f"Доска найдена: {board['name']} ({board['id']})")

        response = client.get(
            f"{API}/boards/{board['id']}/lists", params={**auth, "fields": "name,closed"}
        )
        lists: list[dict[str, Any]] = response.json() if response.status_code < 400 else []
        target = next(
            (
                lst
                for lst in lists
                if not lst.get("closed")
                and str(lst.get("name", "")).strip().lower() == settings.trello_list_name.strip().lower()
            ),
            None,
        )
        if target is None:
            response = client.post(
                f"{API}/lists",
                params={**auth, "name": settings.trello_list_name, "idBoard": board["id"], "pos": "top"},
            )
            if response.status_code >= 400:
                print(f"Не удалось создать список: HTTP {response.status_code}", file=sys.stderr)
                return 1
            target = response.json()
            print(f"Создан список: {target['name']} ({target['id']})")
        else:
            print(f"Список найден: {target['name']} ({target['id']})")

        response = client.put(
            f"{API}/boards/{board['id']}", params={**auth, "prefs/permissionLevel": "public"}
        )
        if response.status_code < 400:
            print("Доска открыта по ссылке (public).")
        else:
            print(
                f"Не удалось сделать доску публичной (HTTP {response.status_code}). "
                "Откройте доступ в настройках доски вручную."
            )
        url = board.get("url") or f"https://trello.com/b/{board['id']}"
        print(f"Ссылка на доску: {url}")
    print("Готово. ID доски и списка можно вписать в .env (TRELLO_BOARD_ID, TRELLO_LIST_ID) или оставить пустыми.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
