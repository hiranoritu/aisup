# REPORT：サーバを Oracle Cloud から Azure for Students に変更（2026-12-15）

ブランチ：`feature/azure`（main の `v1.5.0-rc.1` から分岐。main には統合しない）
判定規則・支援問題・事前テストは変えていない（rule_version v1.5-dev.4、support_spec_version sp-3、pretest_version pre-3）。

---

## 1. 変更したファイル

| ファイル | 内容 |
|---|---|
| `deploy/setup_server.sh` | Azure（Ubuntu 24.04・x86_64）向けに書き直し。ufw（22・80・443 だけ。22 を許可してから有効化）、DuckDNS は `DUCKDNS_ENABLED=true` のときだけ（false なら更新の cron を消す）、Oracle 用の iptables の処理を削除、最後にサーバの CPU で問題の正答を確かめる。何度実行しても同じ結果になる |
| `deploy/env.example` | `DOMAIN` に Azure の DNS 名、`DUCKDNS_ENABLED=false`（既定）を追加、`RCLONE_SECONDARY`（Oracle Object Storage）を削除 |
| `deploy/backup_daily.sh` | 送り先を大学のクラウドだけに（補助の送信を削除）。暗号化・毎日の実行・失敗の通知は変えていない。shellcheck の指摘（ファイル名の分割）を直した |
| `deploy/duckdns_update.sh`・`deploy/pull_backup.sh` | shellcheck の指摘を直した（動きは同じ） |
| `server/verify_content.py`（新規） | 問題の正答をサンドボックスで確かめるコマンド（`python -m server.verify_content`）。支援問題バンク・事前テスト・課題の参照解。pytest のないサーバでも実行できる |
| `server/settings.py`・`server/loadtest.py`・`server/app.py` | Oracle・DuckDNS を前提にしたコメントを直した（サンドボックスの同時実行数 2 は B2s の 2 vCPU に合わせたまま） |
| `README.md` | 「本番の構築」を Azure の手順に書き直し（仮想マシンの作成・NSG で 80/443・DNS 名・自動シャットダウンの無効化・予算のアラート、推奨 B2s）。Oracle のアイドル回収の説明を削除。バックアップの保存先を 2 か所に |
| `docs/spec_v1.5.md` | §13-8 に変更を記録、§15.7（Oracle）を「使わない・記録として残す」に、§15.8（Azure）を新設、変更記録に 1 行 |
| `docs/倫理審査_データの扱い.md` | 事業者を Microsoft（Japan East）に、Oracle Object Storage と DuckDNS を削除 |
| `tests/test_deploy_scripts.py` | 補助の保存先のテストを削除し、送り先が大学のクラウドだけであること、setup_server.sh の ufw・DuckDNS・iptables なしを確かめるテストを追加 |

---

## 2. x86_64 での確認

手元は Apple Silicon（arm64）なので、Docker のエミュレーションで x86_64 のイメージを作って確かめた。

| 確認 | 結果 |
|---|---|
| アプリのイメージ（`Dockerfile`）を linux/amd64 で作る | **成功**。コンテナの中で `x86_64` と表示され、Tree-sitter（構文解析）・支援問題バンクの読み込み・版の記録が動いた |
| サンドボックスのイメージ（`sandbox/Dockerfile`。gcc・ASan/UBSan）を linux/amd64 で作る | **成功** |
| 割付表（種 20041207）を x86_64 のコンテナで作る | **README の SHA-256 と一致**（`0ab7b1ea…cfd88`） |
| 問題の正答の検証（`verify_content`）を x86_64 のサンドボックスで、**サニタイザなし**で実行 | **すべて一致**（支援問題バンク・事前テスト・7 課題の参照解）。x86_64 の gcc でも出力と正答が変わらないことを確認した |
| 同じ検証を、**ASan/UBSan あり**で実行 | **エミュレーションでは確かめられない**。どのプログラム（`printf` だけのものも）でも ASan が `CHECK failed: sanitizer_allocator_primary32.h` で止まった。これは x86_64 を Arm 上で真似して動かすときの ASan の制約で、問題の中身や本物の x86_64 のサーバとは関係ない |

そのため、ASan/UBSan ありの正答の検証は **Azure のサーバ上で行う**ようにした：`setup_server.sh` の最後に
`docker compose exec app python -m server.verify_content` を実行し、「正答の確認: OK」と出ることを確かめる（README の手順 8）。
手元（arm64）では、ASan/UBSan ありで同じ検証がすべて通っている（テスト 414 件にも含まれる）。

Arm 前提の記述：README・仕様の Oracle（Ampere・aarch64）の記述を Azure（x86_64）に直した。Dockerfile・docker-compose.yml・
サンドボックスには Arm に固定した指定はもともとなかった（公式の Python・Debian のイメージは x86_64 にも対応）。

---

## 3. 確認

- **shellcheck**（v0.10.0）：`setup_server.sh`・`backup_daily.sh`・`duckdns_update.sh`・`pull_backup.sh`・`restore_backup.sh` の
  すべてで指摘なし。直した指摘は、`/etc/os-release` の読み込みの注記（SC1091）、tar に渡すファイル名の分割（SC2046）、
  `A && B || C` の書き方（SC2015）、`ls` の結果の利用（SC2012）。
- **テスト**：`python -m pytest` で **414 passed**（既存のテストはすべて通過）。
- **ufw の冪等性**：`ufw allow` は同じ規則が既にあれば追加しないので、何度実行しても規則は 22・80・443 の 3 つのまま。
  `ufw default` と `ufw --force enable` も繰り返して同じ状態になる。実際の ufw での確認は、Azure のサーバで `sudo ufw status verbose` で行う
  （スクリプトの中でも表示する）。

---

## 4. 迷った点と判断

1. **Oracle 用の iptables の処理**：「Azure では実行しない」とのことだったので、切り替えにはせず削除した（Oracle は使わないため）。
   Azure の Ubuntu イメージは iptables で 80/443 を閉じていないので、ufw だけでよい。
2. **Docker と ufw**：Docker が公開するポートは ufw の規則より先に処理される。公開しているのは Caddy の 80・443 だけで、
   どちらも許可するポートなので問題はない。アプリ（8000）は公開していない。README に注意として書いた。
3. **パブリック IP**：DNS 名を付けたうえで、割り当てを静的にするよう README に書いた（仮想マシンを止めても IP と名前が変わらない）。
4. **予算のアラート**：Azure for Students でも「コストの管理と請求」の予算を作れる前提で手順を書いた。作れない場合に備えて、
   クレジットの残りを「Education」のページで確かめることも書いた。予算の金額は研究者が決める（README は ＿＿）。
5. **料金**：B2s は無料のサービスの対象ではなく、学生向けのクレジットから引かれる。金額は Azure の料金計算ツールで確かめるよう書いた
   （このリポジトリには金額を書いていない）。費用 0 円の構成ではなくなった点に注意。
6. **DuckDNS**：スクリプトとテストは残し、`DUCKDNS_ENABLED=true` のときだけ使う。

---

## 5. サーバで確かめてほしいこと

- `sudo bash deploy/setup_server.sh` の最後に「正答の確認: OK」と出ること（x86_64 での ASan/UBSan ありの検証）。
- `sudo ufw status verbose` で、22・80・443 だけが許可されていること。2 回目の実行でも変わらないこと。
- `https://<DNS 名>/healthz` が開けること（Let's Encrypt の証明書が取れていること）。
- `sudo bash deploy/backup_daily.sh` で大学のクラウドにファイルができ、研究室の PC に `pull_backup.sh` で取り込め、手元で復号できること。
- 負荷試験で、CPU・メモリの使用率と、Azure のメトリックの CPU クレジットの残りを見て、B2s のままでよいか決める。
