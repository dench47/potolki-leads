from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Settings
from app.services.engine import DialogueEngine
from app.store import LeadStore
from tests.helpers import FakeNotifier, FakeTrello, make_settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def store(settings: Settings):
    lead_store = LeadStore(settings.database_path)
    yield lead_store
    lead_store.close()


@pytest.fixture
def trello() -> FakeTrello:
    return FakeTrello()


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
def engine(store: LeadStore, trello: FakeTrello, notifier: FakeNotifier) -> DialogueEngine:
    return DialogueEngine(store, trello, notifier, extractor=None, sync_interval_sec=3600)
