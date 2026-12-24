#!/usr/bin/env bash
# 本番サーバの構築（Azure for Students・Ubuntu 24.04・x86_64・Japan East を想定。2026-12-15 に Oracle Cloud から変更）
# 使い方（サーバ上で、リポジトリを /opt/aisup に置いてから）：
#   sudo bash deploy/setup_server.sh
# 事前に用意するもの（README「本番の構築」）：
#   - deploy/.env（deploy/env.example をコピー）。DOMAIN には Azure の DNS 名（xxx.japaneast.cloudapp.azure.com）を入れる
#   - deploy/age_recipients.txt（バックアップの暗号化の公開鍵）と rclone の設定（sudo rclone config）
#   - Azure のネットワーク セキュリティ グループで 80・443 の受信を許可しておく
# 何度実行しても同じ結果になる。コードを更新したときも同じスクリプトを実行する（git のコミット・タグを入れてイメージを作り直す）。
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/aisup}"
cd "$APP_DIR"
[ -f deploy/.env ] || { echo "deploy/.env がありません（deploy/env.example をコピーして作成）"; exit 1; }
chmod 600 deploy/.env

env_value() {   # deploy/.env の値（シェルとして読み込まずに取り出す）
  grep -E "^$1=" deploy/.env | tail -1 | cut -d= -f2- || true
}
DOMAIN=$(env_value DOMAIN)
DUCKDNS_ENABLED=$(env_value DUCKDNS_ENABLED)
[ -n "$DOMAIN" ] || { echo "deploy/.env の DOMAIN が空です（Azure の DNS 名を入れる）"; exit 1; }

echo "== Docker"
if ! command -v docker >/dev/null; then
  apt-get update
  apt-get install -y ca-certificates curl gnupg
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
  # shellcheck source=/dev/null
  codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $codename stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker

echo "== バックアップ・ファイアウォールに使う道具（age・rclone・sqlite3・rsync・curl・ufw）"
apt-get update -qq
apt-get install -y age rclone sqlite3 rsync curl ufw

echo "== ファイアウォール（ufw。受信は 22・80・443 だけ）"
# SSH が切れないよう、22 を許可してから有効にする。何度実行しても同じ規則になる（既にある規則は追加されない）
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw default deny incoming
ufw default allow outgoing
ufw --force enable
ufw status verbose

echo "== DuckDNS（DUCKDNS_ENABLED=true のときだけ。既定は使わない）"
if [ "$DUCKDNS_ENABLED" = "true" ]; then
  if bash deploy/duckdns_update.sh; then
    echo "DuckDNS: OK"
  else
    echo "DuckDNS の更新に失敗（deploy/.env の DUCKDNS_SUBDOMAIN と DUCKDNS_TOKEN を確認）"
  fi
  echo "*/5 * * * * root $APP_DIR/deploy/duckdns_update.sh >> $APP_DIR/data/duckdns.log 2>&1" > /etc/cron.d/aisup-duckdns
  chmod 644 /etc/cron.d/aisup-duckdns
else
  rm -f /etc/cron.d/aisup-duckdns
  echo "DuckDNS は使わない（DOMAIN=$DOMAIN）"
fi

echo "== ASan（メモリの誤りの検査）が動くようにする"
# Ubuntu 23.10 以降の既定（vm.mmap_rnd_bits=32）では、サンドボックスの gcc 12 の ASan がどのプログラムでも止まる
# （sanitizer_error）。値を 28（多くの Linux の既定）に戻し、再起動後も保つ。2026-12-16 に Azure の Ubuntu 24.04 で確認
echo "vm.mmap_rnd_bits=28" > /etc/sysctl.d/90-aisup-asan.conf
sysctl -p /etc/sysctl.d/90-aisup-asan.conf

echo "== データとバックアップのディレクトリ"
mkdir -p data/backups
chmod 700 data

echo "== イメージの作成と起動（動いているコードの版を記録するため、git のコミット・タグを渡す）"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true
APP_COMMIT=$(git rev-parse HEAD 2>/dev/null || echo unknown)
APP_TAG=$(git describe --tags --exact-match HEAD 2>/dev/null || true)
if [ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ]; then
  APP_DIRTY=1
  echo "注意: 未コミットの変更がある状態でイメージを作ります（本番ではタグを付けたコミットを使う）"
else
  APP_DIRTY=0
fi
export APP_COMMIT APP_TAG APP_DIRTY
echo "commit=$APP_COMMIT tag=${APP_TAG:-（なし）} dirty=$APP_DIRTY arch=$(uname -m)"
# 2026-12-24：実行イメージ（gcc）は、すでにあれば作り直さない（apt の gcc の版が実験中に変わらないように）。
# 作り直すときは REBUILD_SANDBOX=1 を付けて実行する（版はサーバの起動の記録と SESSION_START に残る）
if [ "${REBUILD_SANDBOX:-0}" = "1" ] || ! docker image inspect aisup-sandbox:1 >/dev/null 2>&1; then
  docker compose --env-file deploy/.env --profile build build sandbox-image
else
  echo "実行イメージ aisup-sandbox:1 はそのまま使います（作り直すときは REBUILD_SANDBOX=1）"
fi
docker run --rm --network none --entrypoint gcc aisup-sandbox:1 --version | head -1
docker compose --env-file deploy/.env up -d --build app caddy

echo "== 毎日のバックアップ（3:30。age で暗号化して大学のクラウドへ。研究室の PC は pull_backup.sh で取り込む）"
[ -s deploy/age_recipients.txt ] || echo "注意: deploy/age_recipients.txt（age の公開鍵）がありません。バックアップは失敗して通知されます"
if grep -q '^age1pq1' deploy/age_recipients.txt 2>/dev/null; then
  echo "注意: age_recipients.txt に耐量子の鍵（age1pq1…）があります。このサーバの age（$(age --version 2>/dev/null)）では暗号化できません。"
  echo "      手元で age-keygen -pq=false -o ~/aisup_age_key.txt で作り直した公開鍵（age1＋58 文字）に置き換えてください"
fi
echo "30 3 * * * root $APP_DIR/deploy/backup_daily.sh >> $APP_DIR/data/backups/backup.log 2>&1" > /etc/cron.d/aisup-backup
chmod 644 /etc/cron.d/aisup-backup

echo "== 確認"
sleep 5
docker compose --env-file deploy/.env ps
echo "-- 問題の正答をこのサーバ（$(uname -m)）のサンドボックスで確かめる"
if docker compose --env-file deploy/.env exec -T app python -m server.verify_content; then
  echo "正答の確認: OK"
else
  echo "注意: 正答の確認で問題が見つかりました（上の NG の行を確認する）"
fi
echo "死活監視の URL: https://$DOMAIN/healthz （外部の監視サービスに登録する）"
echo "割付表がなければ作る: docker compose --env-file deploy/.env exec app python -m server.allocation --blocks 10 --seed <種> --out data/allocation.csv"
