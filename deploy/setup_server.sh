#!/usr/bin/env bash
# 本番サーバの構築（Ubuntu 22.04/24.04、arm64/amd64。Oracle Cloud Always Free の Ampere A1 を想定。仕様 v1.2 §15.7）
# 使い方（サーバ上で、リポジトリを /opt/aisup に置いてから）：
#   sudo bash deploy/setup_server.sh
# 事前に deploy/.env を作る（deploy/env.example を参照）。DuckDNS のサブドメインとトークンを入れておく
# （このスクリプトが DuckDNS をこのサーバの IP に向け、5 分ごとの更新を設定する）。
# バックアップの暗号化の公開鍵（deploy/age_recipients.txt）と rclone の設定（sudo rclone config）も事前に用意する（README）。
# 2 回目以降（コードの更新）も同じスクリプトを実行すればよい（git のコミット・タグを入れてイメージを作り直す）。
# Oracle Cloud ではコンソールで VCN のセキュリティ・リストに 80/443 の受信を許可しておくこと（README 参照）。
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/aisup}"
cd "$APP_DIR"
[ -f deploy/.env ] || { echo "deploy/.env がありません（deploy/env.example をコピーして作成）"; exit 1; }

echo "== Docker"
if ! command -v docker >/dev/null; then
  apt-get update
  apt-get install -y ca-certificates curl gnupg sqlite3 rsync
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release; echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker

echo "== バックアップと DNS 更新に使う道具（age・rclone・sqlite3・curl）"
apt-get update -qq
apt-get install -y age rclone sqlite3 rsync curl

echo "== DuckDNS（今の IP に向ける。以後 5 分ごとに更新）"
chmod 600 deploy/.env
bash deploy/duckdns_update.sh && echo "DuckDNS: OK" || echo "DuckDNS の更新に失敗（deploy/.env の DUCKDNS_SUBDOMAIN と DUCKDNS_TOKEN を確認）"
echo "*/5 * * * * root $APP_DIR/deploy/duckdns_update.sh >> $APP_DIR/data/duckdns.log 2>&1" > /etc/cron.d/aisup-duckdns
chmod 644 /etc/cron.d/aisup-duckdns

echo "== ファイアウォール（OCI の Ubuntu イメージは iptables で 80/443 を閉じている）"
for port in 80 443; do
  iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null || iptables -I INPUT 5 -p tcp --dport "$port" -j ACCEPT
done
if command -v netfilter-persistent >/dev/null; then netfilter-persistent save; fi

echo "== データとバックアップのディレクトリ"
mkdir -p data/backups
chmod 700 data

echo "== イメージの作成と起動（動いているコードの版を記録するため、git のコミット・タグを渡す）"
git config --global --add safe.directory "$APP_DIR" 2>/dev/null || true
APP_COMMIT=$(git rev-parse HEAD 2>/dev/null || echo unknown)
APP_TAG=$(git describe --tags --exact-match HEAD 2>/dev/null || true)
APP_DIRTY=$([ -n "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] && echo 1 || echo 0)
export APP_COMMIT APP_TAG APP_DIRTY
echo "commit=$APP_COMMIT tag=${APP_TAG:-（なし）} dirty=$APP_DIRTY"
[ "$APP_DIRTY" = "1" ] && echo "注意: 未コミットの変更がある状態でイメージを作ります（本番ではタグを付けたコミットを使う）"
docker compose --env-file deploy/.env --profile build build sandbox-image
docker compose --env-file deploy/.env up -d --build app caddy

echo "== 毎日のバックアップ（3:30。暗号化して大学のクラウドと Oracle Object Storage へ）"
[ -s deploy/age_recipients.txt ] || echo "注意: deploy/age_recipients.txt（age の公開鍵）がありません。バックアップは失敗して通知されます"
CRON_LINE="30 3 * * * root $APP_DIR/deploy/backup_daily.sh >> $APP_DIR/data/backups/backup.log 2>&1"
echo "$CRON_LINE" > /etc/cron.d/aisup-backup
chmod 644 /etc/cron.d/aisup-backup

echo "== 確認"
sleep 5
docker compose --env-file deploy/.env ps
DOMAIN=$(grep '^DOMAIN=' deploy/.env | cut -d= -f2)
echo "死活監視の URL: https://$DOMAIN/healthz （外部の監視サービスに登録する）"
echo "割付表がなければ作る: docker compose --env-file deploy/.env exec app python -m server.allocation --blocks 10 --seed <種> --out data/allocation.csv"
