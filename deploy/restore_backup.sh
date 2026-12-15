#!/usr/bin/env bash
# 研究者の手元で、暗号化したバックアップを復号して取り出す（2026-12-15）。秘密鍵は手元にだけある。
#   使い方： deploy/restore_backup.sh <daily_YYYYmmdd_HHMMSS.tar.gz.age> <秘密鍵のファイル> [取り出し先]
#   取り出し先に events.sqlite3（と allocation.csv）ができる。新しいサーバへ戻すときは、それを /opt/aisup/data/ に置いて
#   docker compose up -d（README「復元」）。
set -euo pipefail
SRC="${1:?暗号化したバックアップ（.tar.gz.age）}"
KEY="${2:?age の秘密鍵のファイル}"
OUT="${3:-./restored_$(date +%Y%m%d_%H%M%S)}"
mkdir -p "$OUT"
chmod 700 "$OUT"
age -d -i "$KEY" "$SRC" | tar -xzf - -C "$OUT"
n=$(sqlite3 "$OUT/events.sqlite3" "select count(*) from events;")
p=$(sqlite3 "$OUT/events.sqlite3" "select count(*) from participants;")
echo "取り出し先: ${OUT}（イベント $n 件・参加者 $p 名）"
sqlite3 "$OUT/events.sqlite3" "pragma integrity_check;" | head -1
