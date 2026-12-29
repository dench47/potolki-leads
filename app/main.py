from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

import uvicorn
from aiogram import Bot, Dispatcher

from app.api import create_api_app
from app.bot.handlers import create_group_log_router, create_manager_router, create_router
from app.bot.voice import FasterWhisperTranscriber
from app.config import Settings, get_settings
from app.llm.client import DeepSeekExtractor
from app.notify import TelegramNotifier
from app.services.engine import DialogueEngine
from app.store import LeadStore
from app.trello.client import TrelloClient

logger = logging.getLogger(__name__)


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


def _sd_notify(message: str) -> None:
    try:
        from sdnotify import SystemdNotifier

        SystemdNotifier().notify(message)
    except Exception:  # noqa: BLE001
        pass


async def run(settings: Settings) -> int:
    if not settings.telegram_bot_token:
        logger.error("TELEGRAM_BOT_TOKEN is not set")
        return 2
    if not settings.manager_chat_ids:
        logger.warning("MANAGER_CHAT_ID is not set: manager notifications will not be delivered")

    Path(settings.database_path).parent.mkdir(parents=True, exist_ok=True)
    Path(settings.voices_dir).mkdir(parents=True, exist_ok=True)

    store = LeadStore(settings.database_path)
    bot = Bot(token=settings.telegram_bot_token)
    trello = TrelloClient(settings)
    notifier = TelegramNotifier(bot, settings.manager_chat_ids)
    extractor = DeepSeekExtractor(settings) if settings.llm_enabled else None
    if extractor is None:
        logger.warning("DEEPSEEK_API_KEY is not set or DISABLE_LLM=true: using rule-based fallback")
    engine = DialogueEngine(
        store, trello, notifier, extractor, manager_chat_ids=settings.manager_chat_ids
    )
    transcriber = FasterWhisperTranscriber(settings)

    dispatcher = Dispatcher()
    dispatcher.include_router(create_manager_router(engine, settings))
    dispatcher.include_router(create_router(engine, transcriber, settings))
    dispatcher.include_router(create_group_log_router())

    api_app = create_api_app(engine, store, settings)
    uvicorn_config = uvicorn.Config(
        api_app,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(uvicorn_config)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.platform != "win32":
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass
    else:
        def _win_signal(*_args: object) -> None:
            loop.call_soon_threadsafe(stop_event.set)

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _win_signal)
            except (ValueError, OSError):
                pass

    async def watchdog_loop() -> None:
        interval = max(5.0, settings.watchdog_sec / 3.0)
        _sd_notify("READY=1")
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass
            _sd_notify("WATCHDOG=1")

    polling_task = asyncio.create_task(
        dispatcher.start_polling(bot, handle_signals=False), name="telegram-polling"
    )
    server_task = asyncio.create_task(server.serve(), name="http-server")
    watchdog_task = asyncio.create_task(watchdog_loop(), name="watchdog")
    sync_task = asyncio.create_task(engine.sync_loop(stop_event), name="sync-loop")
    stop_wait = asyncio.create_task(stop_event.wait(), name="stop-wait")

    done, _pending = await asyncio.wait(
        {polling_task, server_task, stop_wait},
        return_when=asyncio.FIRST_COMPLETED,
    )
    failure: BaseException | None = None
    for task in (polling_task, server_task):
        if task in done and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                failure = exc
                logger.error("Task %s failed: %s", task.get_name(), type(exc).__name__)

    stop_event.set()
    server.should_exit = True
    if polling_task in done and failure is None:
        # Polling ended unexpectedly without a signal.
        failure = RuntimeError("Telegram polling stopped unexpectedly")
        logger.error("Telegram polling stopped unexpectedly")

    try:
        await dispatcher.stop_polling()
    except Exception:  # noqa: BLE001
        pass

    for task in (polling_task, server_task, watchdog_task, sync_task, stop_wait):
        if not task.done():
            task.cancel()
    await asyncio.gather(
        polling_task, server_task, watchdog_task, sync_task, stop_wait, return_exceptions=True
    )
    try:
        await bot.session.close()
    except Exception:  # noqa: BLE001
        pass
    store.close()
    return 1 if failure is not None else 0


def main() -> None:
    if (
        sys.platform == "win32"
        and sys.version_info < (3, 14)
        and hasattr(asyncio, "WindowsSelectorEventLoopPolicy")
    ):
        try:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        except Exception:  # noqa: BLE001
            pass
    settings = get_settings()
    setup_logging(settings.log_level)
    try:
        code = asyncio.run(run(settings))
    except KeyboardInterrupt:
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    main()
