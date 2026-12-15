#!/usr/bin/env bash
# 研究室の PC で毎日実行し、サーバの暗号化したバックアップ（daily_*.tar.gz.age）を取り込む（サーバ外への保管の 3 つ目）。
#   使い方： deploy/pull_backup.sh ubuntu@xxx.duckdns.org ~/aisup_backups
#   AGE_IDENTITY（秘密鍵のファイル）を指定すると、取り込んだ最新のバックアップを復号してイベント数を確かめる（復号したものは残さない）。
#   macOS なら launchd、Linux なら cron に登録する（README 参照）。SSH 鍵でログインできること。
set -euo pipefail
REMOTE="${1:?ssh先（例 ubuntu@host）}"
DEST="${2:-$HOME/aisup_backups}"
APP_DIR="${APP_DIR:-/opt/aisup}"
mkdir -p "$DEST"
rsync -az --ignore-existing --include 'daily_*.tar.gz.age' --exclude '*' "$REMOTE:$APP_DIR/data/backups/" "$DEST/"
# ファイル名の日時の順に並べた最後のもの（daily_YYYYmmdd_HHMMSS）
latest=$(find "$DEST" -maxdepth 1 -type f -name 'daily_*.tar.gz.age' | sort | tail -1)
if [ -z "$latest" ]; then
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') pulled; no encrypted backup yet"
  exit 0
fi
if [ -n "${AGE_IDENTITY:-}" ]; then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  age -d -i "$AGE_IDENTITY" "$latest" | tar -xzf - -C "$tmp"
  n=$(sqlite3 "$tmp/events.sqlite3" "select count(*) from events;")
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') pulled; latest=$(basename "$latest") events=${n}（復号して確認）"
else
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') pulled; latest=$(basename "$latest")（AGE_IDENTITY がないので中身は確かめていない）"
fi
