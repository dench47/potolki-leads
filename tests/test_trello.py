from __future__ import annotations

from urllib.parse import parse_qs

import httpx
import pytest

from app.domain.models import Lead, utc_now_iso
from app.trello.client import TrelloClient, TrelloError
from tests.helpers import make_settings


def _lead() -> Lead:
    return Lead(
        id="lead1",
        source="telegram",
        telegram_user_id=42,
        telegram_username="ivan",
        name="Иван",
        object_type="квартира",
        area_m2=45.0,
        deadline="срочно",
        phone="+7 911 403-50-75",
        created_at=utc_now_iso(),
    )


async def test_trello_create_card_and_comment(tmp_path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/cards"):
            return httpx.Response(200, json={"id": "c1", "shortUrl": "https://trello.com/c/c1"})
        if request.url.path.endswith("/actions/comments"):
            return httpx.Response(200, json={"id": "act1"})
        return httpx.Response(404, json={"message": "not found"})

    settings = make_settings(tmp_path, trello_board_id="board1", trello_list_id="list1")
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=())

    card = await client.create_card(_lead())
    assert card == {"id": "c1", "url": "https://trello.com/c/c1"}
    await client.add_comment("c1", "Клиент: привет")

    assert len(requests) == 2
    for request in requests:
        assert request.url.params["key"] == "trello-key"
        assert request.url.params["token"] == "trello-token"

    card_form = parse_qs(requests[0].content.decode("utf-8"))
    assert card_form["idList"] == ["list1"]
    assert card_form["name"] == ["Заявка: Иван, квартира, 45 м²"]
    assert "Источник: Telegram" in card_form["desc"][0]
    assert "Имя клиента: Иван" in card_form["desc"][0]
    assert "Telegram: @ivan" in card_form["desc"][0]
    assert "Телефон: +7 911 403-50-75" in card_form["desc"][0]

    comment_form = parse_qs(requests[1].content.decode("utf-8"))
    assert comment_form["text"] == ["Клиент: привет"]
    assert requests[1].url.path.endswith("/cards/c1/actions/comments")


async def test_trello_retries_on_5xx(tmp_path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, text="temporary error")
        return httpx.Response(200, json={"id": "c1", "shortUrl": "https://trello.com/c/c1"})

    settings = make_settings(tmp_path, trello_list_id="list1")
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=(0.0,))
    card = await client.create_card(_lead())
    assert card["id"] == "c1"
    assert calls["n"] == 2


async def test_trello_does_not_retry_401_and_redacts_token(tmp_path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, text="invalid token trello-token for key trello-key")

    settings = make_settings(tmp_path, trello_list_id="list1")
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=(0.0, 0.0))
    with pytest.raises(TrelloError) as exc_info:
        await client.create_card(_lead())
    assert calls["n"] == 1
    message = str(exc_info.value)
    assert "trello-token" not in message
    assert "trello-key" not in message
    assert "HTTP 401" in message


async def test_trello_finds_board_and_list_by_name(tmp_path) -> None:
    paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("/members/me/boards"):
            return httpx.Response(
                200,
                json=[
                    {"id": "b0", "name": "Другая доска", "closed": False},
                    {"id": "b1", "name": "Заявки студии потолков", "closed": False},
                ],
            )
        if request.url.path.endswith("/boards/b1/lists"):
            return httpx.Response(
                200,
                json=[
                    {"id": "l0", "name": "Сделано", "closed": False},
                    {"id": "l1", "name": "Новые заявки", "closed": False},
                ],
            )
        return httpx.Response(404)

    settings = make_settings(tmp_path)
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=())
    assert await client.ensure_list_id() == "l1"
    assert await client.ensure_list_id() == "l1"  # cached
    assert len(paths) == 2
    assert paths[0].endswith("/members/me/boards")


async def test_trello_auto_creates_missing_list(tmp_path) -> None:
    created: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/members/me/boards"):
            return httpx.Response(
                200, json=[{"id": "b1", "name": "Заявки студии потолков", "closed": False}]
            )
        if path.endswith("/boards/b1/lists"):
            return httpx.Response(200, json=[])
        if path.endswith("/lists") and request.method == "POST":
            created.update(parse_qs(request.content.decode("utf-8")))
            return httpx.Response(200, json={"id": "new_list"})
        return httpx.Response(404)

    settings = make_settings(tmp_path)
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=())
    assert await client.ensure_list_id() == "new_list"
    assert created["name"] == ["Новые заявки"]
    assert created["idBoard"] == ["b1"]


async def test_trello_missing_board_raises(tmp_path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/members/me/boards"):
            return httpx.Response(200, json=[{"id": "b0", "name": "Other", "closed": False}])
        return httpx.Response(404)

    settings = make_settings(tmp_path)
    client = TrelloClient(settings, transport=httpx.MockTransport(handler), backoff=())
    with pytest.raises(TrelloError) as exc_info:
        await client.create_card(_lead())
    assert "не найдена" in str(exc_info.value)


async def test_trello_without_credentials_raises(tmp_path) -> None:
    settings = make_settings(tmp_path, trello_api_key="", trello_token="")
    client = TrelloClient(settings, backoff=())
    with pytest.raises(TrelloError):
        await client.create_card(_lead())
