#!/usr/bin/env bash
# Проверка здоровья сервиса: systemd unit + HTTP /healthz.
set -euo pipefail

API_URL="${API_URL:-http://127.0.0.1:8090/healthz}"
UNIT="${UNIT:-potolki-leads.service}"

if command -v systemctl >/dev/null 2>&1; then
  if systemctl is-active --quiet "$UNIT"; then
    echo "systemd: $UNIT active"
  else
    echo "systemd: $UNIT is NOT active"
    exit 1
  fi
fi

curl -fsS --max-time 5 "$API_URL"
echo
echo "healthcheck: OK"
