#!/usr/bin/env bash
# DuckDNS のサブドメインを、このサーバの今の公開 IP に向け続ける（cron から 5 分ごと。2026-12-15）。
# トークンは deploy/.env にだけ置き、ログに出さない。失敗が続いたら ALERT_WEBHOOK_URL に通知する。
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/aisup}"
ENV_FILE="${ENV_FILE:-$APP_DIR/deploy/.env}"
# shellcheck disable=SC1090
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a
if [ -z "${DUCKDNS_SUBDOMAIN:-}" ] || [ -z "${DUCKDNS_TOKEN:-}" ]; then
  echo "DUCKDNS_SUBDOMAIN / DUCKDNS_TOKEN がない" >&2
  exit 1
fi

STATE="${STATE_FILE:-$APP_DIR/data/duckdns_failures}"
# ip= を空にすると、DuckDNS が要求元の IP を使う
res=$(curl -fsS -m 20 "https://www.duckdns.org/update?domains=${DUCKDNS_SUBDOMAIN}&token=${DUCKDNS_TOKEN}&ip=" || echo "ERR")
if [ "$res" = "OK" ]; then
  rm -f "$STATE"
  exit 0
fi
k=$(( $(cat "$STATE" 2>/dev/null || echo 0) + 1 ))
echo "$k" > "$STATE"
echo "$(date '+%Y-%m-%dT%H:%M:%S%z') duckdns update failed ($k)" >&2
# 3 回続けて（約 15 分）失敗したら通知する（一度きりの失敗では通知しない）
if [ "$k" -eq 3 ] && [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
  msg="[aisup] DuckDNS の更新が 3 回続けて失敗しました（${DUCKDNS_SUBDOMAIN}.duckdns.org）"
  curl -fsS -m 15 -H 'Content-Type: application/json' -d "{\"text\": \"$msg\", \"content\": \"$msg\"}" \
    "$ALERT_WEBHOOK_URL" >/dev/null || true
fi
exit 1
