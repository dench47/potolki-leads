#!/usr/bin/env python3
"""Send a crash notification to the manager Telegram chat from systemd.

Used by potolki-leads-failure@.service (OnFailure unit of potolki-leads.service).
Sends a crash notification when the service fails (signal, exit code, watchdog, timeout).
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent

MSK = timezone(timedelta(hours=3))
RESULT_LABELS = {
    "failed": "аварийное завершение сервиса",
    "signal": "процесс убит сигналом",
    "exit-code": "ненулевой код выхода",
    "watchdog": "сработал watchdog",
    "timeout": "таймаут запуска или остановки",
    "core-dump": "аварийное завершение, core dump",
    "resources": "нехватка ресурсов",
    "protocol": "ошибка протокола",
}


def load_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        values[key.strip()] = val.strip().strip('"').strip("'")
    return values


def parse_chat_ids(raw: str) -> list[int]:
    chat_ids: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            chat_ids.append(int(part))
        except ValueError:
            continue
    return chat_ids


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--unit", default="potolki-leads.service")
    parser.add_argument("--result", default="failed")
    parser.add_argument("--always", action="store_true")
    parser.add_argument("--env-file", default=str(BASE_DIR / ".env"))
    parser.add_argument("--throttle-sec", type=int, default=30)
    args = parser.parse_args()

    # Normal stop (systemctl stop, graceful SIGTERM) is not a failure.
    # start-limit-hit is handled by the OnFailure unit, skip here to avoid duplicates.
    if not args.always and args.result in ("success", "start-limit-hit"):
        return 0

    env = {**load_env(Path(args.env_file)), **os.environ}
    token = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids = parse_chat_ids(env.get("MANAGER_CHAT_ID") or env.get("MANAGER_CHAT_IDS") or "")
    if not token or not chat_ids:
        print("notify_failure: TELEGRAM_BOT_TOKEN or MANAGER_CHAT_ID is not configured", file=sys.stderr)
        return 1

    state_dir = Path(args.env_file).resolve().parent / "data"
    state_file = state_dir / ".failure_notify_ts"
    if args.throttle_sec > 0 and not args.always:
        try:
            last = float(state_file.read_text(encoding="utf-8").strip())
            if time.time() - last < args.throttle_sec:
                return 0
        except (OSError, ValueError):
            pass
    try:
        state_dir.mkdir(parents=True, exist_ok=True)
        state_file.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass

    now = datetime.now(MSK).strftime("%d.%m.%Y %H:%M:%S МСК")
    label = RESULT_LABELS.get(args.result)
    reason = f"{label} ({args.result})" if label else args.result
    text = (
        f"Сервис {args.unit} упал или остановился аварийно.\n"
        f"Причина: {reason}\n"
        f"Хост: {socket.gethostname()}\n"
        f"Время: {now}\n"
        f"Проверьте логи: journalctl -u {args.unit} -n 50 --no-pager\n"
        "Systemd перезапустит сервис автоматически."
    )
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chat_id in chat_ids:
        try:
            with httpx.Client(timeout=10.0) as client:
                response = client.post(url, json={"chat_id": chat_id, "text": text[:4000]})
                response.raise_for_status()
        except httpx.HTTPError as exc:
            print(f"notify_failure: send failed: {type(exc).__name__}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
