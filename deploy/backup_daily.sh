#!/usr/bin/env bash
# サーバ上の毎日のバックアップ（cron から実行。2026-12-15 に暗号化と外部への保存を加えた）。
#   1. SQLite のオンラインバックアップで一貫した複製を作り、割付表と一緒に tar.gz にまとめる
#   2. age で、受信者の公開鍵（AGE_RECIPIENTS_FILE）に向けて暗号化する。サーバには公開鍵だけを置く
#      （秘密鍵は研究者が手元で管理する。サーバが乗っ取られても、外に置いたバックアップは復号できない）
#   3. rclone で、主の保存先（RCLONE_PRIMARY：大学のクラウド）と補助の保存先（RCLONE_SECONDARY：Oracle Object Storage）へ送る
#   4. 失敗したら ALERT_WEBHOOK_URL に通知する
# 研究室の PC には deploy/pull_backup.sh で、暗号化したファイルを取り込む。
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/aisup}"
ENV_FILE="${ENV_FILE:-$APP_DIR/deploy/.env}"
# shellcheck disable=SC1090
[ -f "$ENV_FILE" ] && set -a && . "$ENV_FILE" && set +a

notify() {
  local msg="[aisup backup] $1"
  echo "$(date '+%Y-%m-%dT%H:%M:%S%z') $msg" >&2
  if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
    curl -fsS -m 15 -H 'Content-Type: application/json' \
      -d "{\"text\": \"$msg\", \"content\": \"$msg\"}" "$ALERT_WEBHOOK_URL" >/dev/null || true
  fi
}
fail() { notify "失敗: $1"; exit 1; }
trap 'fail "予期しないエラー（${BASH_SOURCE[0]} の ${LINENO} 行目）"' ERR

RECIPIENTS="${AGE_RECIPIENTS_FILE:-$APP_DIR/deploy/age_recipients.txt}"
[ -s "$RECIPIENTS" ] || fail "age の受信者の公開鍵（${RECIPIENTS}）がない"
command -v age >/dev/null || fail "age が入っていない"
command -v sqlite3 >/dev/null || fail "sqlite3 が入っていない"

cd "$APP_DIR/data"
mkdir -p backups
stamp=$(date +%Y%m%d_%H%M%S)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
sqlite3 events.sqlite3 ".backup '$work/events.sqlite3'" || fail "SQLite のバックアップに失敗"
n=$(sqlite3 "$work/events.sqlite3" "select count(*) from events;") || fail "複製を開けない"
[ -f allocation.csv ] && cp -p allocation.csv "$work/allocation.csv"
tar -czf "$work/daily_${stamp}.tar.gz" -C "$work" $(cd "$work" && ls events.sqlite3 allocation.csv 2>/dev/null)
out="backups/daily_${stamp}.tar.gz.age"
age -R "$RECIPIENTS" -o "$out" "$work/daily_${stamp}.tar.gz" || fail "age での暗号化に失敗"

# サーバの外へ送る（主は必須。補助は失敗しても通知だけ）
if command -v rclone >/dev/null && [ -n "${RCLONE_PRIMARY:-}" ]; then
  rclone copy --no-traverse "$out" "$RCLONE_PRIMARY" || fail "主の保存先（${RCLONE_PRIMARY}）への送信に失敗"
else
  fail "rclone または RCLONE_PRIMARY がない（サーバの外に保存できない）"
fi
if [ -n "${RCLONE_SECONDARY:-}" ]; then
  rclone copy --no-traverse "$out" "$RCLONE_SECONDARY" || notify "警告: 補助の保存先（${RCLONE_SECONDARY}）への送信に失敗（主には保存済み）"
fi

# サーバ上の暗号化したバックアップは 60 日分残す（外の保存先は消さない）
find backups -name 'daily_*.tar.gz.age' -mtime +60 -delete
# 以前の形式（暗号化していない日次の複製）が残っていれば 60 日で消す
find backups -name 'daily_*.sqlite3.gz' -mtime +60 -delete
echo "$(date '+%Y-%m-%dT%H:%M:%S%z') backup ok: $(basename "$out") events=$n"
