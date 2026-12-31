from __future__ import annotations

import asyncio
from typing import Any

import httpx

from app.config import Settings
from app.domain.models import Lead
from app.formatting import format_card_description, format_card_title

TRELLO_API_BASE = "https://api.trello.com/1"


class TrelloError(Exception):
    pass


class TrelloClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        backoff: tuple[float, ...] = (0.5, 1.5, 3.0),
    ):
        self.api_key = settings.trello_api_key
        self.token = settings.trello_token
        self.board_name = settings.trello_board_name
        self.list_name = settings.trello_list_name
        self.board_id = settings.trello_board_id or ""
        self.list_id = settings.trello_list_id or ""
        self._transport = transport
        self._backoff = backoff
        self._list_id_cache: str | None = None
        self._danger_label_id_cache: str | None = None

    def _redact(self, value: str) -> str:
        if self.api_key:
            value = value.replace(self.api_key, "***")
        if self.token:
            value = value.replace(self.token, "***")
        return value

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
    ) -> Any:
        if not (self.api_key and self.token):
            raise TrelloError("Trello credentials are not configured")
        all_params = {"key": self.api_key, "token": self.token}
        if params:
            all_params.update(params)
        url = f"{TRELLO_API_BASE}{path}"
        last_error = "unknown error"
        attempts = len(self._backoff) + 1
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0, connect=5.0), transport=self._transport
        ) as client:
            for attempt in range(attempts):
                try:
                    response = await client.request(method, url, params=all_params, data=data)
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}: {self._redact(str(exc))}"
                else:
                    if response.status_code < 400:
                        if not response.content:
                            return None
                        try:
                            return response.json()
                        except ValueError:
                            return None
                    body = self._redact(response.text[:300])
                    last_error = f"HTTP {response.status_code}: {body}"
                    if response.status_code not in (429, 500, 502, 503, 504):
                        raise TrelloError(f"Trello {method} {path} failed: {last_error}")
                if attempt < attempts - 1:
                    await asyncio.sleep(self._backoff[attempt])
        raise TrelloError(f"Trello {method} {path} failed after retries: {last_error}")

    async def ensure_list_id(self) -> str:
        if self.list_id:
            return self.list_id
        if self._list_id_cache:
            return self._list_id_cache
        board_id = self.board_id
        if not board_id:
            boards = await self._request(
                "GET", "/members/me/boards", params={"fields": "name,closed"}
            )
            for board in boards or []:
                if (
                    not board.get("closed")
                    and str(board.get("name", "")).strip().lower()
                    == self.board_name.strip().lower()
                ):
                    board_id = str(board["id"])
                    break
            if not board_id:
                raise TrelloError(
                    f"Доска '{self.board_name}' не найдена. Запустите scripts/setup_trello.py "
                    "или задайте TRELLO_BOARD_ID"
                )
        lists = await self._request(
            "GET", f"/boards/{board_id}/lists", params={"fields": "name,closed"}
        )
        target = self.list_name.strip().lower()
        for board_list in lists or []:
            if (
                not board_list.get("closed")
                and str(board_list.get("name", "")).strip().lower() == target
            ):
                self._list_id_cache = str(board_list["id"])
                return self._list_id_cache
        created = await self._request(
            "POST",
            "/lists",
            data={"name": self.list_name, "idBoard": board_id, "pos": "top"},
        )
        if not isinstance(created, dict) or "id" not in created:
            raise TrelloError("Не удалось создать список в Trello")
        self._list_id_cache = str(created["id"])
        return self._list_id_cache

    async def _ensure_danger_label_id(self) -> str | None:
        if self._danger_label_id_cache:
            return self._danger_label_id_cache
        list_id = await self.ensure_list_id()
        board_id = self.board_id
        if not board_id:
            board_list = await self._request(
                "GET", f"/lists/{list_id}", params={"fields": "idBoard"}
            )
            if isinstance(board_list, dict):
                board_id = str(board_list.get("idBoard") or "")
        if not board_id:
            return None
        labels = await self._request(
            "GET",
            f"/boards/{board_id}/labels",
            params={"fields": "name,color", "limit": 1000},
        )
        for label in labels or []:
            if str(label.get("name", "")).strip().lower() == "опасный контакт":
                self._danger_label_id_cache = str(label["id"])
                return self._danger_label_id_cache
        created = await self._request(
            "POST",
            f"/boards/{board_id}/labels",
            data={"name": "ОПАСНЫЙ КОНТАКТ", "color": "red"},
        )
        if isinstance(created, dict) and created.get("id"):
            self._danger_label_id_cache = str(created["id"])
            return self._danger_label_id_cache
        return None

    async def create_card(self, lead: Lead) -> dict[str, str]:
        list_id = await self.ensure_list_id()
        data = {
            "idList": list_id,
            "name": format_card_title(lead),
            "desc": format_card_description(lead),
        }
        if lead.blocked_flag:
            try:
                label_id = await self._ensure_danger_label_id()
                if label_id:
                    data["idLabels"] = label_id
            except Exception:  # noqa: BLE001
                pass
        card = await self._request("POST", "/cards", data=data)
        if not isinstance(card, dict) or "id" not in card:
            raise TrelloError("Trello returned no card id")
        return {
            "id": str(card["id"]),
            "url": str(card.get("shortUrl") or card.get("url") or ""),
        }

    async def update_card(self, card_id: str, lead: Lead) -> None:
        await self._request(
            "PUT",
            f"/cards/{card_id}",
            data={
                "name": format_card_title(lead),
                "desc": format_card_description(lead),
            },
        )
        if lead.blocked_flag:
            try:
                label_id = await self._ensure_danger_label_id()
                if label_id:
                    await self._request(
                        "POST", f"/cards/{card_id}/idLabels", data={"value": label_id}
                    )
            except Exception:  # noqa: BLE001
                pass

    async def add_comment(self, card_id: str, text: str) -> None:
        await self._request(
            "POST",
            f"/cards/{card_id}/actions/comments",
            data={"text": text[:16000]},
        )
