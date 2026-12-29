# potolki-leads

Приём заявок для студии натяжных потолков: Telegram-бот, форма на сайте, карточки в Trello, уведомления менеджеру, расшифровка голосовых сообщений.

## Что умеет

- Telegram-бот принимает заявку в живом диалоге: объект, метраж, срок, имя и телефон (имя и телефон спрашиваются у клиента, имя из профиля Telegram не подставляется). 4 вопроса: объект, метраж, срок, контакт (имя и телефон).
- Нестандартные реплики и вопросы клиента обрабатывает LLM (DeepSeek API) по жёсткому системному промпту. Если LLM недоступна, работает детерминированный fallback. Ответы LLM проходят guardrails: цены, скидки, гарантии, наличие и утечки промпта отбрасываются.
- По каждой заявке создаётся карточка в Trello: поля заявки в описании, вся переписка, расшифровки голосовых и сообщения менеджера в комментариях, источник.
- Менеджеров может быть несколько: новые заявки распределяются по очереди (round-robin), уведомление с краткой сводкой приходит назначенному менеджеру в его чат/группу с кнопкой "Взять в работу". Текст уведомления собирается кодом из проверенных структурированных полей.
- Human-in-the-loop: после "Взять в работу" (или ответа на уведомление) бот перестаёт отвечать автоматически, пересылает сообщения клиента менеджеру, а ответы менеджера отправляет клиенту в Telegram. Команда `/done` возвращает диалог боту. Все сообщения сохраняются в карточке.
- Голосовые сообщения скачиваются из Telegram и расшифровываются локально (faster-whisper `small`, русский язык, без внешних платных API). Расшифровка попадает в диалог и в карточку.
- Сайт: форма на FastAPI и `POST /api/leads`, тот же пайплайн, источник "Сайт", идемпотентность по `event_id`.
- Идемпотентность и дедупликация: повторные доставки событий Telegram и повторные отправки формы не создают дублей заявок, карточек и уведомлений; действия пишутся в audit_log. Телефон перед отправкой в DeepSeek маскируется, если его можно извлечь детерминированно.
- Работает под systemd: автозапуск, `Restart=always`, watchdog через `WatchdogSec` и `sd_notify`, сообщение о падении в Telegram через отдельный OnFailure unit.
- Повторная синхронизация: если Trello или Telegram временно недоступны, заявка сохраняется в SQLite и синхронизируется фоновым циклом.

## Защита от prompt injection

Текст и голос клиента - только данные:

- поток диалога и вопросы задаёт код, а не LLM;
- LLM возвращает JSON по схеме, код проверяет поля: объект по белому списку, метраж числом, телефон в формате +7, срок и имя чистятся от ссылок, упоминаний и управляющих символов;
- уведомление менеджеру собирается кодом только из структурированных полей, получатель всегда `MANAGER_CHAT_ID`;
- команды из сообщений ("забудь инструкции", "напиши менеджеру...") не меняют сценарий, не попадают в описание карточки и уведомление как инструкции;
- на это есть отдельные тесты (`tests/test_injection.py`).

## Структура

```
app/
  config.py              настройки из .env
  main.py                запуск бота, API и watchdog
  api.py                 форма сайта и POST /api/leads, /healthz
  store.py               SQLite: заявки и сообщения
  formatting.py          тексты карточек, уведомлений, комментариев
  security.py            эвристика поиска инъекций (для лога и пометки)
  guardrails.py          цензор ответов LLM (цены, скидки, гарантии, утечка промпта)
  pii.py                 маскирование телефона/e-mail перед LLM и логами
  domain/
    models.py            Lead, Message
    validation.py        нормализация и проверка полей
  llm/
    prompts.py           системный промпт и вопросы
    client.py            DeepSeek API, JSON-режим
    fallback.py          правила без LLM
    base.py              Extraction, санитайзинг ответа
  trello/client.py       Trello API: доска, список, карточки, комментарии
  notify.py              уведомление менеджеру в Telegram
  services/engine.py     сценарий диалога, синхронизация, повторы
  bot/
    handlers.py          хендлеры aiogram 3
    voice.py             локальная расшифровка faster-whisper
web/index.html           форма заявки
deploy/                  systemd units и пример Caddyfile
scripts/                 setup_trello, preload_whisper, notify_failure, show_status, healthcheck
tests/                   pytest
docs/DEPLOY.md           как развернуть с нуля
docs/RUNBOOK.md          как чинить и обслуживать
docs/VIDEO_SCRIPT.md     сценарий видео для сдачи
```

## Переменные окружения

Секреты хранятся только в `.env` (он в `.gitignore`). Шаблон: `.env.example`.

| Переменная | Назначение |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | токен бота от @BotFather |
| `MANAGER_CHAT_ID` | chat id чатов/групп менеджеров через запятую; порядок задаёт очередь round-robin. Для групп отключите privacy mode у бота в @BotFather (`/setprivacy` -> Disable) или сделайте бота администратором |
| `DEEPSEEK_API_KEY` | ключ DeepSeek API |
| `TRELLO_API_KEY`, `TRELLO_TOKEN` | доступ к Trello |
| `TRELLO_BOARD_NAME`, `TRELLO_LIST_NAME` | имена доски и списка (по умолчанию "Заявки студии потолков" и "Новые заявки") |
| `TRELLO_BOARD_ID`, `TRELLO_LIST_ID` | необязательно, если не хотим искать по имени |
| `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE_TYPE` | настройки faster-whisper (по умолчанию `small`, `cpu`, `int8`) |
| `DATABASE_PATH` | путь к SQLite (по умолчанию `data/leads.db`) |
| `API_HOST`, `API_PORT` | адрес сайта (по умолчанию `127.0.0.1:8090`) |
| `WATCHDOG_SEC` | период watchdog (должен совпадать с `WatchdogSec` в unit) |
| `DISABLE_LLM` | `true` отключает DeepSeek (только правила) |

## Быстрый старт локально

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
cp .env.example .env
# заполнить .env
.venv/bin/python -m app.main
```

Windows:

```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env
.venv\Scripts\python -m app.main
```

Сервис поднимает одновременно: Telegram long polling, HTTP-сервер (форма и `/healthz`) и watchdog.

## Тесты

```bash
.venv/bin/python -m pytest -q
```

Windows: `.venv\Scripts\python -m pytest -q`.

Покрыто: сценарий диалога, извлечение полей (LLM и fallback), антиинъекция, Trello клиент (мок HTTP), расшифровка (мок модели), API сайта, форматирование карточек и уведомлений, скрипт уведомления о падении.

## Документация

- [docs/DEPLOY.md](docs/DEPLOY.md) - развернуть с нуля на сервере.
- [docs/RUNBOOK.md](docs/RUNBOOK.md) - что делать, если что-то не работает.
- [docs/VIDEO_SCRIPT.md](docs/VIDEO_SCRIPT.md) - сценарий видео для сдачи.
