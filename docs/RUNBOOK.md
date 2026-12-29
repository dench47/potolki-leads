# Как чинить и обслуживать

Все команды выполняются на сервере. Имя сервиса: `potolki-leads.service`. Каталог: `/opt/potolki-leads`.

## Быстрая диагностика

```bash
sudo systemctl status potolki-leads.service --no-pager
curl -s http://127.0.0.1:8090/healthz
sudo journalctl -u potolki-leads.service -n 100 --no-pager
sudo -u potolki /opt/potolki-leads/.venv/bin/python /opt/potolki-leads/scripts/show_status.py
bash /opt/potolki-leads/scripts/healthcheck.sh
```

Что смотреть:
- `Active: active (running)` - сервис работает;
- `/healthz` -> `{"status":"ok","db":true,...}`;
- `show_status.py` показывает, сколько заявок ждёт синхронизации с Trello или уведомлением;
- в логах ищите строки `ERROR` и `WARNING`.

Живые логи:

```bash
sudo journalctl -u potolki-leads.service -f
```

## Перезапуск и остановка

```bash
sudo systemctl restart potolki-leads.service
sudo systemctl stop potolki-leads.service
sudo systemctl start potolki-leads.service
sudo systemctl status potolki-leads.service --no-pager
```

Штатный перезапуск не отправляет сообщение о падении (systemd не вызывает OnFailure при успешной остановке).

После правки `.env`:

```bash
sudo systemctl restart potolki-leads.service
```

## Как устроены watchdog и уведомление о падении

- В unit: `Type=notify`, `WatchdogSec=60`. Приложение отправляет `READY=1` и каждые 20 секунд `WATCHDOG=1` через `sd_notify`.
- Если процесс завис и перестал слать watchdog, systemd убивает его и перезапускает (`Restart=always`).
- Отдельный unit `potolki-leads-failure@.service` подключен через `OnFailure=`. Он срабатывает при аварийном завершении сервиса (SIGKILL, ненулевой код выхода, watchdog, timeout) и запускает `scripts/notify_failure.py`, который пишет в Telegram чат менеджера причину, время и команду для просмотра логов.
- Штатная остановка (`systemctl stop` или `restart` с корректным завершением) сообщение не отправляет.
- Повторы уведомлений ограничены 30 секундами, чтобы при цикле падений не засыпать чат.

Проверка:

```bash
sudo systemctl kill --kill-whom=main -s SIGKILL potolki-leads.service
sleep 8
sudo systemctl status potolki-leads.service --no-pager
```

Через 5 секунд сервис должен быть снова active, а в Telegram прийти сообщение "Сервис potolki-leads.service упал или остановился аварийно".

## Частые проблемы

### Бот не отвечает

1. `sudo systemctl status potolki-leads.service` - сервис активен?
2. Логи: `sudo journalctl -u potolki-leads.service -n 100 --no-pager`.
   - `TELEGRAM_BOT_TOKEN is not set` - пустой токен в `.env`.
   - `TelegramUnauthorizedError` или `Unauthorized` - токен неверный или отозван. Возьмите новый у @BotFather (`/mybots` -> бот -> API Token, либо `/revoke`), обновите `.env`, перезапустите сервис.
   - `Conflict: terminated by other getUpdates request` - запущены два экземпляра бота (например, локально и на сервере). Остановите лишний: на сервере `systemctl stop potolki-leads.service` или закройте локальный процесс.
3. Проверьте, что бот не заблокирован пользователем и сообщение отправлено именно этому боту.

### Не приходят уведомления менеджеру

1. В `.env` должен быть заполнен `MANAGER_CHAT_ID`.
2. Менеджер должен хотя бы раз нажать Start в чате с ботом.
3. Найти chat id: написать боту, затем открыть `https://api.telegram.org/bot<ТОКЕН>/getUpdates` и посмотреть `message.chat.id`.
4. В логах:
   - `MANAGER_CHAT_ID is not set` - переменная пустая;
   - `Failed to notify manager chat ...` - неверный chat id, бот не может написать пользователю или бот заблокирован.
5. После исправления `.env`: `sudo systemctl restart potolki-leads.service`. Если уведомление по уже принятой заявке не ушло, оно отправится фоновым повтором в течение 20 секунд.

### Нет карточек в Trello

1. Проверьте `.env`: `TRELLO_API_KEY`, `TRELLO_TOKEN`, `TRELLO_BOARD_NAME`, `TRELLO_LIST_NAME`.
2. Запустите `sudo -u potolki /opt/potolki-leads/.venv/bin/python /opt/potolki-leads/scripts/setup_trello.py`. Скрипт проверит ключи, найдёт или создаст доску и список.
3. В логах:
   - `Trello HTTP 401` - неверный или отозванный ключ/токен;
   - `Доска '...' не найдена` - имя доски не совпадает, проверьте `TRELLO_BOARD_NAME` или задайте `TRELLO_BOARD_ID`;
   - `Trello card creation failed ...` - сеть или ошибка API.
4. Заявки не теряются: они лежат в SQLite и повторяются каждые 20 секунд. После исправления проверьте `show_status.py` - строка "Ждут синхронизации: 0".
5. Если нужно повторить синхронизацию сразу: `sudo systemctl restart potolki-leads.service` (первый проход фонового цикла через 3 секунды).

### DeepSeek не отвечает, бот пишет шаблонными вопросами

Это штатный fallback: бот продолжает собирать заявку по правилам, в логах будет `LLM extraction failed ... using rule fallback`.

1. Проверьте `DEEPSEEK_API_KEY` и баланс на platform.deepseek.com.
2. В логах `DeepSeek HTTP 401` - неверный ключ, `DeepSeek HTTP 402` - нет денег, `DeepSeek request failed ...` - сеть/таймаут.
3. После правки ключа перезапустите сервис.
4. Временно отключить LLM полностью: `DISABLE_LLM=true` в `.env`, перезапуск.

### Голосовые не распознаются

1. Первый запуск после установки: если не запускали `preload_whisper.py`, модель скачивается при первом голосовом. Проверьте логи и место на диске: `df -h /opt/potolki-leads`.
2. Убедитесь, что модель на месте: `ls -la /opt/potolki-leads/models`.
3. Ошибки в логах: `voice handler error: ...`. Частые причины:
   - нет доступа к huggingface.co при первом скачивании;
   - не хватает RAM (модель small требует порядка 1-1.5 ГБ);
   - повреждённый скачанный файл модели.
4. Повторите загрузку:
   ```bash
   sudo -u potolki /opt/potolki-leads/.venv/bin/python /opt/potolki-leads/scripts/preload_whisper.py
   sudo systemctl restart potolki-leads.service
   ```
5. Облегчить модель: `WHISPER_MODEL=base` в `.env`, перезапуск, предварительно удалить старую папку модели или оставить (скачается новая).
6. Голосовое, которое не удалось распознать, бот просит повторить текстом - заявка при этом не теряется.

### Сайт не открывается

1. Локально сервис жив? `curl -s http://127.0.0.1:8090/healthz`.
2. Прокси работает? `sudo systemctl status caddy --no-pager` (или `nginx`).
3. DNS: `dig +short leads.example.ru` должен вернуть IP сервера.
4. Порты: `sudo ufw status`, должны быть открыты 80 и 443.
5. Логи прокси: `sudo journalctl -u caddy -n 50 --no-pager`.
6. Форма отправляет запрос на `/api/leads`; если заявка не создаётся, смотрите логи сервиса: `sudo journalctl -u potolki-leads.service -n 100 --no-pager`.

### Сервис в состоянии failed или "Start request repeated too quickly"

```bash
sudo journalctl -u potolki-leads.service -n 100 --no-pager
# исправить причину (чаще всего .env или порт)
sudo systemctl reset-failed potolki-leads.service
sudo systemctl start potolki-leads.service
```

Если порт 8090 занят другим сервисом: `sudo ss -ltnp | grep 8090`. Не трогайте чужие сервисы, смените `API_PORT` в `.env` и настройте прокси на новый порт.

### Нужно проверить, что сервис поднимается после перезагрузки

```bash
sudo reboot
# после входа
systemctl is-active potolki-leads.service
curl -s http://127.0.0.1:8090/healthz
```

Если после перезагрузки не поднялся: `systemctl is-enabled potolki-leads.service` должен быть `enabled`. Если нет: `sudo systemctl enable potolki-leads.service`.

## Что происходит и когда

1. Клиент пишет боту или заполняет форму на сайте. Сначала бот спрашивает, для кого потолок (для себя или другого человека/организации), как обращаться и телефон; затем объект, метраж, срок. Если вместо заказчика назвали кличку или роль ("Чупакабра", "дядя Петя"), бот сохраняет это как контакт и один раз уточняет настоящее имя/ФИО/организацию; если клиент настаивает, принимает кличку. Прошедшие даты срока ("25.12.2020", "25 декабря" при сегодняшнем 26 декабря) отклоняются с уточнением. Пока заявка не собрана, она хранится в SQLite, карточки и уведомлений нет.
2. Когда все обязательные поля заполнены, одним шагом: создаётся карточка в Trello, в неё комментариями уходят переписка и расшифровки голосовых, менеджерам отправляется уведомление с краткой сводкой и кнопкой "Взять в работу".
3. Без ручных действий менеджера бот полностью завершает сценарий: отвечает клиенту, создаёт карточку, отправляет уведомление. Кнопка "Взять в работу", ручные ответы менеджера и `/done` - дополнительный режим human-in-the-loop, для проверки он не обязателен.

## Менеджеры и ручной режим (HITL)

- Список чатов менеджеров: `MANAGER_CHAT_ID` через запятую. Ответственный менеджер назначается по очереди; счётчик хранится в таблице `kv` (`rr_index`). Если менеджер один, все заявки идут ему.
- Уведомление о новой заявке приходит во все чаты менеджеров с кнопкой "Взять в работу" и ссылкой на карточку. Кто первый нажал кнопку (или ответил на уведомление), тот становится владельцем заявки; у остальных кнопка снимается, сообщение помечается "Взята в работу: Менеджер X". Если один менеджер тормозит, второй может забрать заявку, она не ждёт ответственного.
- Если менеджер не нажал кнопку, а ответил на уведомление, заявка автоматически переходит в ручной режим и ответ уходит клиенту. Если заявка уже в ручном режиме у другого менеджера, забрать её нельзя.
- В ручном режиме сообщения клиента приходят менеджеру с пометкой "Клиент Имя: ...", бот сам не отвечает. Менеджер пишет ответ в чат менеджера (или отвечает на пересланное сообщение клиента), бот отправляет клиенту "Менеджер: ...". Если у менеджера несколько заявок в работе, нужно отвечать именно на сообщение конкретного клиента.
- Завершить диалог можно кнопкой "Завершить диалог" в уведомлении (она есть только у владельца заявки) или командой `/done` (ответом на конкретное сообщение - для конкретной заявки). Клиент получает сообщение "Диалог с менеджером завершён. Спасибо за обращение!", заявка закрывается (`closed_at`), все уведомления помечаются "Диалог завершён, заявка закрыта". Следующее сообщение клиента начинает новую заявку.
- Если бот не видит обычные сообщения менеджера в группе: включён privacy mode. В @BotFather: `/setprivacy` -> бот -> `Disable`, либо сделайте бота администратором группы.
- Если уведомления приходят не туда: проверьте `MANAGER_CHAT_ID` (id группы отрицательный) и что чат менеджера не совпадает с личным чатом клиента. После правки `.env`: `sudo systemctl restart potolki-leads.service`.
- Все действия по заявке (создание, поля, инъекция, назначение менеджера, взятие в работу, сообщения менеджера, дедупликация) пишутся в таблицу `audit_log`: удобно смотреть через `scripts/show_status.py` или запросом к SQLite.
- Если Trello/уведомление не ушло при назначенном менеджере, фоновый цикл повторит отправку тому же менеджеру (назначение хранится в заявке).

## Обслуживание базы

SQLite лежит в `/opt/potolki-leads/data/leads.db`. Резервная копия на ходу:

```bash
sudo -u potolki cp /opt/potolki-leads/data/leads.db /opt/potolki-leads/data/leads-backup-$(date +%F).db
```

Файлы `-wal` и `-shm` рядом - это нормально для SQLite в режиме WAL.

Просмотр состояния без sqlite3 CLI:

```bash
sudo -u potolki /opt/potolki-leads/.venv/bin/python /opt/potolki-leads/scripts/show_status.py
```

Начать новую заявку в боте: команда `/new`. Завершённая заявка остаётся в истории, новые сообщения клиента после завершения добавляются комментариями в её карточку.

## Секреты и их замена

- Секреты хранятся только в `/opt/potolki-leads/.env`, права `600`, владелец `potolki`.
- В git `.env` не коммитится (`.gitignore`).
- Токен Telegram попал в переписку или лог - перевыпустите: @BotFather -> `/revoke`, новый токен в `.env`, `sudo systemctl restart potolki-leads.service`.
- Токен Trello скомпрометирован - отзовите в Trello (Settings -> API key / токен) и выпустите новый.
- Ключ DeepSeek - удалите старый в кабинете и создайте новый.
- После замены секретов проверьте `journalctl -u potolki-leads.service -n 50` на ошибки авторизации.

## Откат после неудачного обновления

```bash
sudo -u potolki git -C /opt/potolki-leads log --oneline -10
sudo -u potolki git -C /opt/potolki-leads checkout <хороший_коммит>
sudo systemctl restart potolki-leads.service
```

Перед обновлением полезно сделать резервную копию `.env` и базы.
