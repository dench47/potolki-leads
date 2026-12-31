from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    telegram_bot_token: str = ""
    manager_chat_id: str = ""

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-flash"
    deepseek_timeout_sec: float = 25.0
    disable_llm: bool = False

    trello_api_key: str = ""
    trello_token: str = ""
    trello_board_name: str = "Заявки студии потолков"
    trello_list_name: str = "Новые заявки"
    trello_board_id: str = ""
    trello_list_id: str = ""

    database_path: str = str(BASE_DIR / "data" / "leads.db")
    voices_dir: str = str(BASE_DIR / "data" / "voices")

    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_models_dir: str = str(BASE_DIR / "models")
    use_vosk: bool = True
    vosk_model_dir: str = str(BASE_DIR / "models" / "vosk-model-small-ru-0.22")
    max_voice_bytes: int = 20 * 1024 * 1024

    api_host: str = "127.0.0.1"
    api_port: int = 8090
    watchdog_sec: int = 60
    log_level: str = "INFO"

    @property
    def manager_chat_ids(self) -> list[int]:
        result: list[int] = []
        for part in self.manager_chat_id.replace(";", ",").split(","):
            part = part.strip()
            if not part:
                continue
            try:
                result.append(int(part))
            except ValueError:
                continue
        return result

    @property
    def llm_enabled(self) -> bool:
        return bool(self.deepseek_api_key) and not self.disable_llm

    @property
    def trello_enabled(self) -> bool:
        return bool(self.trello_api_key and self.trello_token)


@lru_cache
def get_settings() -> Settings:
    return Settings()
