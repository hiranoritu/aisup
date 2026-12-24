# 生成AI利用 C プログラミング学習支援システム（仕様 v1.5 準拠・開発版）

ログから HS×RU の状態を判定して介入を決める**判定エンジン**（`engine/`）と、遠隔・完全非同期で実験を行う**学習環境**（`server/`, `web/`）。
仕様の正は `docs/spec_v1.5.md`（v1.1・v1.2・v1.4 は履歴。v1.3 は v1.4 に含まれる）。Python 3.10 以上。サーバは標準ライブラリのみで、依存は `tree-sitter` / `tree-sitter-c`（S 特徴）と pytest（版は `requirements.txt` で固定）。

```
docs/spec_v1.5.md        仕様書（正）。spec_v1.1.md・spec_v1.2.md・spec_v1.4.md は履歴
docs/state_estimation.md 状態推定の説明：サイクル状態と判定状態
docs/data_dictionary.md  データ辞書（記録している全項目と分析用の表の列）
engine/                  判定エンジン（LLM・ネットワーク・時計・乱数に依存しない）
  config.py              規則・閾値（rule_version と config_hash を全判定に記録）。config_for_rule_version で v1.3 の規則も使える
  core.py                Engine：サイクル分割・判定状態 HS(n)×RU(n−1) による介入判断（旧規則の判定窓・クールダウンも再生比較用に保持）・v1.2 の補助特徴
  ru.py / hs.py / policy.py / structure.py / document.py / clex.py / codeblocks.py / export.py / events.py
server/                  サーバ（標準ライブラリのみ）
  app.py                 HTTP・管理・エクスポート・バックアップ・定期処理（python -m server）
  session.py             参加者ごと：連番つき受信→イベント保存→エンジン投入、実験の進行、課題の提出、支援
  store.py               追記専用イベントストア（SQLite WAL。UPDATE/DELETE はトリガで拒否）
  sandbox.py             Docker サンドボックス（同時実行数の待ち行列）と §6-2 の検証
  support.py             支援問題の生成・検証・採点（§6, §7, §13-3）
  llm.py / fake_llm.py   OpenAI Chat Completions／開発用の偽 LLM
  features.py / prompts.py / render.py / tasks.py / settings.py
  allocation.py          ブロック無作為化の割付表（python -m server.allocation）
  check_llm.py           OpenAI 実接続の確認（python -m server.check_llm）
  loadtest.py            負荷試験（python -m server.loadtest）
  support_load.py        支援生成の同時実行試験（python -m server.support_load --n 10）
  labeling.py            RQ1 の人手ラベル付け用の資料と集計（python -m server.labeling make / score）
  compare_rules.py       同じログを2つの規則の版で再生し、判定が変わったサイクルを一覧にする（python -m server.compare_rules）。--decision-rules で介入判定の新旧規則の介入回数を比べる
web/                     学習者画面（index.html, net.js, phases.js, app.js, highlight.js, materials.js）・管理画面
sandbox/                 実行用 Docker イメージ（gcc＋ASan/UBSan）
tasks/                   課題（練習1・主課題4・後続課題2。題材は「関数・配列とポインタ」）。採点用の公開・非公開入力、想定所要時間つき
materials/               教材（Markdown。画面上部の教材バー）
instruments/             同意書・事前テスト（A 版）・事後テスト（B 版）・質問紙
prompts/                 学習者用AI・特徴抽出・支援生成・記述採点のプロンプト（版＝内容のハッシュを記録）
Dockerfile, docker-compose.yml, deploy/   本番構成（HTTPS・構築スクリプト・バックアップ）
tests/                   受け入れ条件（§10）、エンジン、サーバ、実サンドボックスのテスト
```

## 開発

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
docker build -t aisup-sandbox:1 sandbox/            # 実行サンドボックス（初回・runner.py 変更時）
.venv/bin/python -m pytest                          # Docker がなければ実サンドボックスのテストは skip
python -m engine examples/sample_events.jsonl --out out/   # ログ再生 → CSV/JSON
```

手元での動作確認（API キー不要。偽 LLM は課題の参照解を返し、記録上 model="fake"）：

```bash
python -m server.allocation --blocks 3 --seed 1 --out /tmp/aisup/allocation.csv
echo '{"llm_provider":"fake","allocation_file":"/tmp/aisup/allocation.csv"}' > /tmp/aisup/dev.json
ADMIN_TOKEN=devadmin123 python -m server --config /tmp/aisup/dev.json --data /tmp/aisup/data --port 8765
# 管理画面 http://127.0.0.1:8765/admin の「参加 URL の発行」で URL（/s/<トークン>）を発行し、それを開く
```

OpenAI の確認（モデル変更時も実行）：`OPENAI_API_KEY=... python -m server.check_llm`

## 実験の流れ（§15.1）と設定

`server_config.json`（コミット対象。研究で固定する設定。秘密情報は入れない）の `phases` の順に自動で進む：
同意 → 環境確認 → 履修状況（background）→ 練習（intro）→ 事前テスト → 主課題（支援あり）→ 後続課題（支援停止）→ 事後テスト → アンケート → 終了。

- フェーズの時間上限は実時間（中断中も減る）。上限で自動的に次へ（`PHASE_END reason=timeout`）。
  事前テスト7分・練習8分・主課題50分・後続課題25分・事後テスト10分・アンケート10分（2026-11-24 決定。2026-12-15 に事前テストを7分、2026-12-16 に練習を8分・主課題を50分に変更。予備実験の後に固定する。§15.3）。
- 課題フェーズの課題は順番に進み、**「提出して採点」で合格するまで次の課題へ進めない**。課題ごとの時間上限はない。フェーズの時間上限が来たら未完了でも次のフェーズへ（全員が後続課題と事後テストに到達する）。
- 採点は課題の公開入力（入出力例）と非公開入力で行い、期待出力は参照解をサンドボックスで実行した結果。非公開入力の内容は画面に出さない。
- 最初に開いてから24時間で無効。30分を超える中断は記録したうえで再開を認める（§13-10）。
- 学習者用AI：`gpt-6.2-sol`、特徴抽出：`gpt-6-luna`、支援生成・記述採点：`gpt-6.1-terra`（§13-6）。日付付きの版がないため応答の `model` を毎回記録。
  予備実験では特徴抽出を `gpt-6.1-terra` でも裏で行い `PROMPT_FEATURES_SHADOW` に記録する（`llm.features_shadow`。判定には使わず、費用は学習者の利用上限に数えない）。
  書き出しの `summary/support_by_group.csv`（群×支援の種類ごとに選ばれた・提示できた・実施不能の件数）と `summary/support_infeasible_by_group.csv`（群×実施不能の理由×種類の件数）。負荷試験の参加者は除く。
  書き出しの `summary/features_compare.csv` に質問ごとの両モデルの特徴を並べる。予備実験後に人手ラベルと両モデルを比べて本実験のモデルを確定し、本実験では `features_shadow` を外す（2026-11-24 決定）。
- 参加者ごとの LLM 上限（`llm_limits`）：質問80回か約$2で実験者に通知、質問240回か約$6で学習者用 AI への質問を止める
  （画面に `block_message` を表示し、`LIMIT_REACHED action=block` を記録して実験者にも通知。課題・実行・提出は続けられる）。
  費用は応答の `usage` と `llm_prices`（**料金は OpenAI の公式の価格表で確認してから使う**）から見積もる。表にないモデルが応答したら、表で最も高い料金で見積もって実験者に一度通知する。
- 外部AI利用の疑い（§15.2）は記録のみで介入判断に使わない（`engine/config.py` の `policy.contamination_policy`。§13-9 案A）。

## 本番の構築（Azure for Students・Ubuntu 24.04・x86_64・Japan East＋Caddy。§15.8）

2026-12-15 に Oracle Cloud から Azure for Students に変えた。仮想マシンの料金は Azure for Students のクレジットから引かれる
（金額は Azure の料金計算ツールで確かめる）。学習者用 AI の利用料（OpenAI API）は別にかかる。

1. **仮想マシンの作成**（Azure ポータル →「仮想マシン」→「作成」）
   - サブスクリプション：Azure for Students。リソース グループ：新規（例 `aisup`）。
   - 地域：**(Asia Pacific) Japan East**。イメージ：**Ubuntu Server 24.04 LTS - x64 Gen2**。
   - サイズ：**B2s（2 vCPU・メモリ 4GB）を推奨。負荷試験の結果で見直す**。B シリーズは CPU を常に使い続けると
     「CPU クレジット」が減って遅くなる種類なので、負荷試験では CPU の使用率とあわせて、Azure の「メトリック」で
     CPU クレジットの残りも見る。
   - 認証：**SSH 公開キー**（パスワードは使わない）。ユーザー名は例 `azureuser`。
   - 受信ポート：最初は SSH（22）だけ。ディスク：Standard SSD（容量は 64GB 程度）。
2. **ネットワーク セキュリティ グループで 80・443 を開ける**：仮想マシン →「ネットワーク」→「受信ポートの規則を追加する」で、
   宛先ポート `80,443`・プロトコル TCP・アクション「許可」の規則を作る。SSH（22）は、できればソースを自分の IP に絞る。
   サーバの中でも ufw で 22・80・443 だけを許可する（構築スクリプトが設定する）。
3. **DNS 名を付ける**：仮想マシンの「概要」→「DNS 名」の「構成」→ パブリック IP の構成で、割り当てを**静的**にし、
   DNS 名ラベル（例 `aisup-lab`）を入れて保存する。`aisup-lab.japaneast.cloudapp.azure.com` のような名前になる。
   これを `deploy/.env` の `DOMAIN` にそのまま入れる（Caddy が Let's Encrypt の証明書を自動で取る）。DuckDNS は使わない
   （`DUCKDNS_ENABLED=false`。true にしたときだけ 5 分ごとの IP の更新を入れる）。
4. **自動シャットダウンを無効にする**：仮想マシン →「操作」→「自動シャットダウン」→「オフ」→ 保存
   （非同期の実験なので、夜間に止まると参加者が続けられない）。
5. **予算のアラートを設定する**：「コストの管理と請求」→「予算」で、サブスクリプションの予算（例：月 ＿＿ ドル）を作り、
   50%・80%・100% でメールが届くようにする。Azure for Students はクレジットを使い切るとリソースが止まるので、
   「Education」のページでクレジットの残りも定期的に確かめる。
6. **バックアップの鍵**（研究者の手元で 1 回だけ）：`age-keygen -pq=false -o ~/aisup_age_key.txt` で鍵を作る
   （**`-pq=false` を付ける**。age 1.3 以降は既定で耐量子の鍵（公開鍵が `age1pq1…` で始まる長いもの）を作るが、サーバの
   Ubuntu 24.04 の age（1.1）はその鍵で暗号化できない。公開鍵は `age1` ＋ 58 文字）。**秘密鍵（このファイル）は
   手元だけで保管し、サーバに置かない**（別の安全な場所にも控える。なくすとバックアップを復号できない）。表示された公開鍵（`age1…`）を
   サーバの `/opt/aisup/deploy/age_recipients.txt` に書く（1 行 1 鍵。共同研究者の公開鍵を足してもよい）。
7. **rclone の保存先**（サーバで `sudo rclone config`。root の設定になる）：大学のクラウド（大学の Google Workspace なら `drive`、
   Microsoft 365 なら `onedrive`）。リモート名を `univ` にし、専用のフォルダ（例 `aisup-backups`）を作る。ブラウザでの認可は、
   手元の PC で `rclone authorize "drive"` を実行して貼り付ける。`deploy/.env` の `RCLONE_PRIMARY=univ:aisup-backups`。
   サーバに置くのは書き込み用の認可だけで、送るファイルは暗号化済み（サーバが乗っ取られても中身は読めない）。
8. **サーバ**：SSH でログインし、リポジトリを `/opt/aisup` に置く（`git clone`。本番はタグを付けたコミットを `git checkout`）。
   `deploy/env.example` を `deploy/.env` にコピーして値を入れ、`sudo bash deploy/setup_server.sh`。Docker・ufw（22・80・443）・
   HTTPS・毎日のバックアップ（cron 3:30）まで設定され、最後にこのサーバ（x86_64）のサンドボックスで問題の正答を確かめる
   （`python -m server.verify_content`。「正答の確認: OK」と出ること）。何度実行しても同じ結果になる。コードを更新したときも同じスクリプトを実行する。
   イメージには git のコミット・タグを入れ、サーバの起動ごとに記録する（`server_runs` 表・SESSION_START の `app_version`・
   書き出しの manifest・管理画面の上部。論文に載せる版と一致させるため）。
   - 注意：Docker が公開するポート（Caddy の 80・443）は ufw の規則より先に処理される。アプリ（8000）は公開していないので外から届かない。
   - 注意：Ubuntu 24.04 の既定（`vm.mmap_rnd_bits=32`）ではサンドボックスの ASan が動かず、アプリが起動時の参照解の確認で止まる
     （`reference solution of intro_sum failed: sanitizer_error`）。構築スクリプトが `vm.mmap_rnd_bits=28` にして保つ
     （`/etc/sysctl.d/90-aisup-asan.conf`。アドレスの無作為化を多くの Linux の既定の強さに戻すもの）。
9. **割付表**：`docker compose --env-file deploy/.env exec app python -m server.allocation --blocks 10 --seed 20041207 --out data/allocation.csv`。
   種は **20041207**（2026-11-24 決定）、10 ブロック・40 枠（適応20・一律20）。できた表の SHA-256 は
   `0ab7b1eaa0d5df033d3b0c9542f7a453713f797a8527acf423690635a21cfd88`（記録上の `allocation_file_hash` は先頭12桁 `0ab7b1eaa0d5`）。
   macOS（arm64）と Linux（arm64・x86_64、Python 3.12）で同じ表になることを確認済み。表示されたハッシュがこれと違えば使わない。以後変えない。
10. **参加の入口**（2026-12-16）：参加者に公開するのは `https://<ドメイン>/` の 1 つだけ。参加者は**学籍番号**とパスワードで
    アカウントを作り、「開始する」で始める（群はそのときに割付表から決まる）。管理画面（`https://<ドメイン>/admin`、`ADMIN_TOKEN`）の
    「アカウントの一覧（CSV）」で学籍番号と仮の参加者 ID の対応を取り出せる（研究用の書き出しには学籍番号は入らない）。
    個別の URL で参加してもらう場合は「参加 URL の発行」（1 人 1 つの `/s/<トークン>`）も使える。
    研究者の連絡先は `deploy/.env` の `CONTACT_EMAIL` に書く（入口の画面と同意書に出る。公開のリポジトリには書かない）。
    動作確認で作った参加者は、管理画面の参加者の行の「削除」で消せる（参加者 ID を入力して確かめる。記録・アカウントが消え、
    割付表の枠は次の参加者が使う。消したことは `deleted_participants` に残る。消す前にバックアップを取る）。**本番の参加者には使わない**。
11. **死活監視**：外部の監視サービス（UptimeRobot など）に `https://<ドメイン>/healthz` を登録する。`ALERT_WEBHOOK_URL`（Slack/Discord）を
    設定すると、利用上限・内部エラー・期限切れ・完了・バックアップの失敗を通知する。
12. **負荷試験**（本番データと分けて行う）：`python -m server.loadtest --url https://<ドメイン> --admin-token ... --n 10 --minutes 5`。
    応答時間に加えて、試験中のサーバの **CPU とメモリの使用率の最大値と平均値**を出す（管理 API `/api/admin/system`。2 秒ごと）。
    結果でサイズ（B2s）とサンドボックスの同時実行数（`sandbox.max_concurrent`、既定 2）を見直す。

### バックアップ（毎日 3:30。`deploy/backup_daily.sh`）

1. SQLite のオンラインバックアップで一貫した複製を作り、割付表と一緒に tar.gz にまとめる。
2. **age で、`age_recipients.txt` の公開鍵に向けて暗号化**する（`daily_YYYYmmdd_HHMMSS.tar.gz.age`）。暗号化していない日次の複製はサーバに残さない。
3. rclone で**大学のクラウド**へ送る。送れなければ `ALERT_WEBHOOK_URL` に通知する。サーバ上の暗号化したファイルは 60 日分残す
   （外の保存先は消さない）。ログは `data/backups/backup.log`。（2026-12-15 に Oracle Object Storage への送信はやめた）
4. **研究室の PC**（2 つ目の保存先）：`deploy/pull_backup.sh ubuntu@<ドメイン> ~/aisup_backups` を毎日実行する（cron / launchd）。
   暗号化したファイルだけを取り込む。`AGE_IDENTITY=~/aisup_age_key.txt` を付けると、最新のものを復号してイベント数を確かめる（復号したものは残さない）。

手動で確かめる：サーバで `sudo bash deploy/backup_daily.sh` を実行し、大学のクラウドにファイルができること、研究室の PC に取り込めること、手元で復号できることを確かめる。

### 復号と復元（研究者の手元で）

```
rclone copy univ:aisup-backups/daily_20270110_033000.tar.gz.age .      # または研究室の PC の取り込み先から
deploy/restore_backup.sh daily_20270110_033000.tar.gz.age ~/aisup_age_key.txt ./restored
#  → ./restored/events.sqlite3 と allocation.csv（イベント数・参加者数・整合性の確認を表示）
```

新しいサーバへ戻すとき：手順 1〜8 で構築し、`docker compose --env-file deploy/.env down` → `restored/events.sqlite3` と
`allocation.csv` を `/opt/aisup/data/` に置く → `docker compose --env-file deploy/.env up -d`。サーバ起動時にイベントを再生して
全参加者の状態が戻る。参加 URL もデータベースにあるので、新しいサーバに同じ DNS 名を付ければ、同じ URL で再開できる（名前が変わる場合は、発行済みの URL の
ドメインの部分を新しい名前に読み替えて参加者に知らせる）。
予備実験の前に一度試す。

**別のサーバへの移行**（クレジットの不足・性能不足などのとき）：上の「新しいサーバへ戻すとき」と同じ。

**セキュリティの注意**：アプリのコンテナはサンドボックスを起動するため Docker ソケットを使う（ホストの管理者権限に近い）。このサーバにはアプリ以外を置かない。学習者のコードは別の使い捨てコンテナ（ネットワークなし・読み取り専用・nobody・資源制限）で動く。参加トークン（`/s/<トークン>`・`?t=`）はアクセスログから除き（Caddy とアプリの両方）、Referrer も送らない。サーバに置く個人を特定できる情報は、ログイン ID の学籍番号だけ（2026-12-16。アカウントの表。記録・書き出しには含めない）。氏名・メールアドレスは置かない。

## サーバ・画面の約束

```
学習者が送信
 → PROMPT_DRAFT_SUBMIT → LLM で質問特徴 → PROMPT_FEATURES（失敗時も ok:false で保存）
 → engine.ingest(PROMPT_FEATURES)：n−1 を閉じて RU(n−1) を確定 → 判定状態 HS(n)×RU(n−1) で Decision（確認質問も followup として返す）
 → DECISION を保存（ru_finalize_ms を付ける）。条件付き支援の条件を満たさなければ SUPPORT_INFEASIBLE(condition_unmet)
     pre_send      : AI に送る前に質問の具体化（P-A）→ PROMPT_SENT
     post_response : AI 回答を読み取り専用で表示 → 支援問題を生成・検証 → SUPPORT_SHOWN…END／SUPPORT_INFEASIBLE
     None          : そのまま送信・表示して編集可能
```

- **連番（v1.2 §2）**：画面のイベントは `client_seq`・`client_t`（ページ読込からの ms）・`page_id` を持ち、約1秒ごとにまとめて送る。サーバは連番の順にだけ適用し（`event_id = c<連番>`）、重複は捨て、欠落が30秒埋まらなければ `CLIENT_GAP` を記録して先へ進む。画面は適用済み（`acked`）になるまで localStorage に保持して再送する。
- **操作の同期**：実行・質問・提出・支援の操作は `after_seq`（その時点の最後の連番）と `page_id` を付け、未適用のイベントがあればサーバが 409 `not_synced` を返す（画面は送り切ってから再試行）。別のタブで開き直すと古いタブからの送信は 409 `other_page`。
- `SUPPORT_SHOWN` でそのサイクルが「介入あり」になり、同じ課題では次から `cap_reached`（判定機会なし。v1.5-dev.5。dev.4 までは次の質問が `prev_intervened`）。`SUPPORT_INFEASIBLE` では起きない。支援中の RUN・AI_RESPONSE・編集は RU に入らない。
- `CODE_EDIT` の由来はサーバが決める：直前の `COPY_FROM_AI` と一致→`ai`、エディタ内のコピー（`COPY_IN_EDITOR`）と一致→`editor`（元の文字の由来を引き継ぐ）、それ以外→`external`（画面で遮断されるはずのものが届いた印 `unblocked_external`）。

## 実装時に置いた解釈（仕様に明記がなく、予備実験で見直す点）

判定エンジン：

1. **規則の三値評価**：上位規則が「不明」のときは下位に進まず Unknown。例：E が不明なら D≥0.10 でも Active にしない。
2. **T**：（実行時のコード, 標準入力）の組の種類数。生の実行回数は `T_runs`。課題の「提出」は T に数えない（システムの採点で、学習者自身のテストではないため）。
3. **E の「修正」**（v1.2-dev.2）：コードの中身が変わった編集だけ（置き換え前後の文字列が同じ編集は数えない。`config.py` の `E_edit_rule`。`"any"` で v1.2-dev.1 の規則）。①は h3=1 の質問の後にそうした編集があり、その後に実行があれば1。「仮説に対応する変更か」は見ていない。
4. **I の「新規作成」**：関数単位で対応付いたらサイクル開始時にその関数がなかったこと。断片なら対象範囲の80%以上がそのサイクル中の入力。
5. **C-A の追加条件**（v1.5）：n−1 が D か S で Active、n−1 の E=0 確定、同じフェーズで I=1 が未観察。課題の「重要概念」はまだ使っていない。満たさなければ実施不能（condition_unmet）。
6. **P-A の追加条件**（v1.5。v1.5-dev.6 で整理）：n−1 が D か S で Active（Q だけ・改名だけは除く）。「質問 n の h2=0」は HS(n)=Passive なら必ず成り立つので、dev.6 で条件から外した（判定は変わらない）。
7. **直前の完了サイクルの範囲**（v1.5）：同じフェーズ内。課題をまたいでも続く。旧規則の判定窓は `policy.window_scope` に従う。
8. **記録の欠落**（v1.2）：CLIENT_GAP・編集の適用失敗・スナップショット不一致・再開時の不一致のあるサイクルは C・I・E を Unknown（I も含める）。
9. **外部AI利用の疑い**（v1.2 §15.2。基準値は `config.py`）：サイクル内の PASTE_BLOCKED（エディタ・チャット欄・小エディタ・テストのコード欄のどれでも）が1回以上、または「10秒以上の離脱から戻って60秒以内に150文字以上の打鍵」。離脱は「タブ非表示またはウィンドウのフォーカス喪失」、長さは端末の単調時刻で測る（離脱中にページを読み直した離脱は長さ不明として数える）。

サーバ・画面：

10. **支援生成の時間上限**（§6-4）：15秒は1回の生成ごと（再生成すると待ち時間は最大で約2倍）。
11. **記述式の採点**（§13-3 案A、2026-11-24 決定）：学習者には正誤を表示せず、「満たせた観点」と「まだ触れていない観点」を示す（まだ触れていない観点があれば1回書き足せる）。正誤（全観点を満たしたか）・満たした観点の数 `met_count`・観点の数 `rubric_n` は SUPPORT_ANSWER に記録し、各問題の観点（ルーブリック）と模範解答は SUPPORT_SHOWN の `key` に記録する（学習者には送らない）。模範解答は見せない。
12. **P-A**：困っている点の選択と一文は記録するが、AI に追記するのは一文だけ。採点しない。時間切れは原文のまま送る。
13. **終了時のフィードバック**：動作予測は実行結果と正解、問題の分解は正解と解説、自力応用は入力ごとの期待出力との比較。
14. **AI 応答を待つ間**はエディタ・実行をロックする。
15. **学習者用AIの文脈**：システムプロンプトに課題文、会話履歴は課題ごと（最大20件）。エディタのコードは自動では渡さない。
16. **貼り付けの許可**（§15.2、2026-11-24 決定）：このページ内でコピーした文字列（AI 回答・エディタ・出力欄など）だけ貼り付けられる。外部からの貼り付け・ドロップは遮断して PASTE_BLOCKED（文字数と `via`：editor / chat / support / form）。エディタ（`editor`）・チャット欄（`chat`）・支援のコード欄（`support_code`）・支援の記述式回答欄（`support_text`）・P-A の一文（`clarify_sentence`）・事前/事後テストの全回答欄（`test_text`／`test_code`）・質問紙のコード欄（`questionnaire_code`）に同じ制限をかける（記録の `via` は「欄の種類:paste|drop」）。標準入力欄と質問紙の自由記述は制限しない。このページ内の別の場所（AI 回答など）からのドラッグ＆ドロップは、外部ではないので PASTE_BLOCKED にしないが、由来を追えないので受け付けず「コピーして貼り付けてください」と表示する。
17. **サンドボックス**：LeakSanitizer は無効（ptrace 不可）。CPU 2秒・壁時計3秒・メモリ256MB・プロセス64・出力64KB・同時実行2（待ち行列）。
18. **選択肢の並び**は opportunity_id と選択肢のハッシュで決める（乱数を使わない）。
19. **編集の差分**：打鍵と貼り付けは選択範囲とデータから正確に作る。取り消し・IME などは前後一致の差分（同じ文字が並ぶ箇所で位置が1文字ずれうる。内容は常に一致）。
20. **再開**：ページを開くたびに（2回目以降）SESSION_RESUME を記録する（中断時間はサーバが最後のイベントからの経過で測る）。
21. **環境確認**：スマートフォン・タブレット（iPadOS を含む）とサンドボックス接続失敗は先へ進めない。画面幅1000px未満・通信が遅い・非対応ブラウザは警告のみ。
22. **テスト・質問紙**：回答は自動保存（変化した項目だけ記録）。「提出」で次へ。必須項目は質問紙で指定（見本では負担・必要性・外部AI利用の自己申告）。
23. **教材**：支援の表示中も開ける（2026-11-24 決定）。開閉は MATERIAL_VIEW（支援中なら `during_support` と `opportunity_id`）。ページを閉じる・読み直すときに開いていたら閉じたと記録する。
24. **Tree-sitter 版 S**（v1.2-dev.2）：文字列・文字リテラルは中身を見ず `STR`/`CHR` の1記号。ポインタ型へのキャストと `sizeof(int *)`（`abstract_pointer_declarator`）は `PTR_DECL`（構造要素）。Tree-sitter 本体と C 文法の版を `config.py` の `structure_analyzer_versions` に書き、違う版が入っていればサーバ・エンジンが起動しない。判定結果の `S_analyzer` と SESSION_START に版を記録する。
26. **質問特徴の定義**（`prompts/prompt_features.md`、features-v5）：h4 は完成コード・答えそのもの以外の支援の形の指定だけ（完成コードの要求は h1=1・h4=0）。h2 は自分の状況の具体的な一点（コードの箇所・エラーメッセージ・出力と期待の違い・特定の構文や概念）で、目標の言い直し、「どこから」「どうすれば」だけ、概念の名前を挙げて「〜とは」「〜について教えて」と尋ねるだけは h2=0（例：「ポインタってなに？」h2=0、「ポインタの * と & は何が違うの？」h2=1）。asks_about_answer は直前の回答の内容・正しさ・理由・適用範囲を問う質問で、「続けて」「全部書いて」「別の答えを出して」は 0（「じゃあ配列を関数に渡すときも同じですか」は 1）。ラベル付けの手引きにも同じ定義と境界例を載せる（2026-11-24・25 決定）。
27. **D_adapt**（v1.4 §4、v1.4-dev.1）：D と同じトークン列の差分（difflib の opcodes）で数える。除く挿入＝学習者側のトークンの由来（文字の多数決）がこのサイクル以外（`starter`、前のサイクル、サイクル外の編集）のもの。置換で増えた分（学習者側が長い置換）は、その置換の学習者側にある「前の由来」のトークン数を上限に除く。除く置換＝AI 側1トークン・学習者側1トークンの置換で、どちらも識別子、置き換え後の名前がサイクル開始時のコードの識別子にあるもの。由来不明（スナップショットとの再同期で `unknown` になった文字）は「前」とみなさず D と同じく数える。`D_integration_tokens`＝除いた置換＋挿入（内訳 `D_integration_replaced`・`D_integration_inserted`）。人手確認の印（機械的な改名のみ `rename_only_suspected`）は従来どおり D と D_norm で付ける。
28. **T_test・T_fix**（v1.4 §4）：T_test＝実際に動いた RUN の（そのときのコード, 標準入力）の種類数。このサーバはコンパイルに成功したときだけ RUN を記録するので、通常は T と同じ値になり、違いは T_fix（COMPILE の ok=false の回数）に出る。念のため、RUN に `compile_ok: false` が付いているもの、または直前の同じコードの COMPILE が失敗していたものは T_test と E に数えない。実行時エラー（異常終了・時間切れ・サニタイザ）は数える。T（全 RUN）は記録用に残す。
29. **E の実行**（v1.4 §4）：②の2種類の入力のテスト・再実行と、①の実行・確認は、T_test に数える実行だけで見る（`config.py` の `E_run_rule`）。修正は従来どおり中身の変わった編集だけ。
30. **response_latency**（v1.4 §4。判定規則には使わない）：サイクル最初の AI_RESPONSE から測り始め、回答後型の支援が出たら SUPPORT_END から測り直す（送信前型の P-A は回答の表示から）。止めるのは最初の COPY_FROM_AI・CODE_EDIT（貼り付けを含む）・RUN、または **COMPILE**（実行ボタンを押したがコンパイルに失敗すると RUN が記録されないため）。差し引くのは測定中のタブ離脱（FOCUS_CHANGE の離脱→復帰）と中断（SESSION_RESUME の `gap_s`）。離脱中にページが読み直されて長さが分からなければ None（`response_latency_reason=away_length_unknown`）、操作がないまま終われば None（`no_action`）。`response_latency_per_100chars`＝秒 ÷（回答の文字数／100）。
31. **規則の版の切り替え**（v1.4 §10）：v1.3 は判定規則を変えていないので、v1.3 の規則＝`rule_version` v1.2-dev.2（config_hash `3f029787d1bc84d3`。v1.4 にする前と同じ）。`config_for_rule_version("v1.3")` は v1.4 で足したキー（`D_rule`・`T_rule`・`E_run_rule`）を持たない設定を返し、それらがない設定は v1.3 の規則で動く。再生は `python -m engine events.jsonl --rule-version v1.3`、比較は `python -m server.compare_rules --zip export.zip`（判定が変わったサイクルの一覧）、RQ1(c) は `labeling make --compare-rule-version v1.3` で key に v1.3 の判定も並べ、`labeling score --system-rule-version v1.3` で同じ正解と比べる。D_adapt・T_test・T_fix・response_latency は v1.3 で再生しても記録用に計算する（判定には使わない）。
25. **RQ1 の人手ラベル付け**（`server/labeling.py`、§9）：単位は判定エンジンのサイクル（既定は主課題）。評価者には分類に使えるイベントだけ（質問の原文・追加の質問・AI 回答・編集〔打鍵はまとめ、貼り付けは由来つき〕・実行・コンパイル・提出の合否）を見せ、参加者・群・システムの判定・支援の内容・タブ離脱などは見せない。支援が提示されたサイクルは提示の時点で打ち切る（`key.csv` の `truncated_at_support`。集計では全体と打ち切りなしを別に出す）。項目の並びは種つきで混ぜる。集計（`score`）は評価者間の一致（一致率・Cohen/Fleiss の κ）、正解（合議ファイル、なければ全員一致の項目）とシステムの HS/RU の Macro-F1・正解率・混同行列・Unknown 率、9状態の一致率と Pending 率、判定遅延（質問の送信→介入判断）と状態が決まるまでの時間（サイクルの長さ）。評価者が「判定不能」（`Undeterminable`）とした項目は F1 から除き件数を出す。RU は打ち切った項目を除いた結果（`RU_not_truncated`）も出す。
   **正解は合議で決める**（2026-11-24 決定）：2名が独立に記入 → `disagree` で κ（合議前）と不一致だけの一覧 `consensus/disagreements.html`・一致した値を記入済みの `gold_draft.csv` を作る → 合議で空欄を埋めて `score --gold` に渡す。

## 2026-11-24 の決定（仕様 v1.2 実装時）

- エディタ内のコピー→貼り付けは許可（外部からの貼り付けだけ遮断）。
- 課題は「提出して自動採点に合格するまで次に進めない」。課題ごとの時間上限は設けない。主課題・後続課題のフェーズごとに時間上限を設け、上限が来たら未完了でも次のフェーズへ。
- 外部AI利用の疑いフラグは上記 9 の既定値で実装し、`config.py` で調整する。記録のみ（介入判断に使わない）。
- 判定規則（rule_version を v1.2-dev.2 に）：E の「修正」は中身の変わった編集だけ。Tree-sitter 版 S の3点を修正（上記 24）。
- 教材は支援中も開ける（開閉を記録）。フェーズの時間上限（上記）。LLM の停止上限 240回・$6 を追加。
- 学習者用 AI はエディタのコードを自動では見ない。会話履歴は課題ごとに20件。チャット欄も外部からの貼り付けを遮断する。
- 割付表は 10 ブロック（40 コード）。乱数の種は研究者が決める。§13-1 は案A のまま（スレッド返信 UI は作らない）。
- 本実験前の凍結は予備実験の後。main への統合はブラウザでの通し確認の後。

## 課題の構成（2026-12-01 決定。仕様 §0・§9）

題材は「関数・配列とポインタ」。対象は C の基礎は既習・ポインタは未習のまま。値はすべて標準入力から受け取る。出力にアドレスを含めず、参照解は未定義動作なしで決定的。

| フェーズ | 課題 ID | 内容 | 想定 |
|---|---|---|---|
| 練習（10分） | intro_sum | 配列の合計と最大値を求める関数（ポインタなし。操作と AI チャットに慣れる） | 8分 |
| 主課題（50分） | main_swap | 値渡しと参照渡し：値渡しの swap が動かないことを実行で確かめ、`swap_ptr` を書く（課題文に「まず実行して結果を見る」） | 10分 |
| | main_minmax | ポインタ引数で最小値と最大値を返す | 10分 |
| | main_sumavg | 配列をポインタでたどって合計、main で平均（ポインタでの走査は課題文で指示し、採点には含めない） | 10分 |
| | main_scale | 関数で配列の全要素を k 倍に書き換える | 8分 |
| 後続課題（25分） | post_reverse | 配列をその場で逆順にする | 12分 |
| | post_sign | 正・負・0 の個数をポインタで返す | 10分 |

- 主課題の想定の合計は 38 分（上限 50 分）、後続課題は 22 分（上限 25 分）。
- 非公開テストに境界の入力（要素 1 個、すべて負、同じ値の並び、最大値が末尾など）を入れ、よくある誤解（最大値の初期値を 0、ループの範囲の誤り、整数の割り算、コピーだけを書き換える、ポインタだけを入れ替える）は例の入力でたまたま合格しても非公開テストで不合格になる（`tests/test_tasks_topic.py`）。
- 後続課題の課題文には、実行や検証を促す表現を入れない（RQ2 の自発的な検証を測るため。テストで確かめる）。教材（使い方）にも入力を変えて試すよう促す文は足していない。
- 提出コードと課題終了時のコードについて、ポインタ演算（`p++`・`p += k`・`p + i`・`*(p + i)`）の有無を構文木から数えて `TASK_SUBMIT.pointer_ops`・`TASK_END.final_pointer_ops` に記録する（`engine/pointer_ops.py`。判定には使わない）。
- 事前テストは A 版、事後テストは B 版で固定（同じ構成：指す値の追跡 2・値渡しと参照渡し 2・配列とポインタ 2・記述 1）。選択肢の正解は実行結果と一致することをテストで確かめる。
- 教材：「配列と関数の復習」（新規）、「ポインタの基本」（課題の順に再構成）、「エラーメッセージの読み方」、「使い方」。「文字列とポインタ」は範囲外のため削除。
- 「合格するまで次に進めない」はそのまま。主課題1で止まる人が多いと P-P に偏るおそれがある。課題ごとの時間制限で先へ進める仕組みは予備実験の後で判断する。

## 記録の追加（2026-12-01 決定。仕様 §3・§9。項目の意味は `docs/data_dictionary.md`）

- **設問ごとの回答時間**：テスト・質問紙の回答に `timing`（最初・最後の回答時刻、変更回数、フォーカス時間）。確定時に `FORM_SUBMIT`。画面の見た目は変えていない。
- **履修状況**：同意・環境確認の直後に 3 問（`instruments/background.json`、必須・時間上限なし）。対象条件（配列と関数を学んだ＝はい、かつ ポインタ＝ない）の判定を `ELIGIBILITY` に記録。条件に合わなくても参加は続く。
- **質問紙**：途中に注意確認（`q_attention`、「3」を選ぶ）、最後に前置き（謝礼・成績に影響しない）＋真剣さ（`q_effort`、5段階）＋分析への使用（`q_data_use`）。いずれも必須。前置きは新しい設問の型 `note`（回答欄なし）。
- **支援ごとの必要性の評価**：完了した支援のフィードバックの後に「次へ」→ 1 問（4段階・必須・両群同じ文面。`support.necessity_rating`）→「閉じてコードに戻る」。`SUPPORT_RATING`（評価の回答時間 `rating_ms` つき）を `SUPPORT_END` の直前に記録。スキップ・時間切れ・P-A では尋ねない。
- **費用**：`LLM_CALL` に `cost_usd`（記録時の料金表）・`price_usd_per_mtok`・`price_source`・`tokens`（入力・出力・キャッシュ・推論・合計）。利用上限の集計も記録時の値を使う。
- **サンドボックスの時間**：`COMPILE`・`RUN`・`TASK_SUBMIT`・`SUPPORT_RUN` に `wait_ms`・`run_ms`。
- **版**：`TASK_START.task_version`、`PHASE_START` に `instrument_version`・`doc_version`・`task_versions`。
- **書き換えた文面の質問特徴**：P-A で書き換えたときだけ裏で抽出し `PROMPT_FEATURES_REVISED`（LLM の purpose は `features_revised`。研究用なので学習者の利用上限には数えない）。判定には使わない。

## 分析用の表（管理画面）

管理画面の「分析用の表をダウンロード（zip）」（`GET /api/admin/analysis`）で、次の 5 つの CSV を出す（「ログと判定結果をダウンロード」の zip にも `analysis/` として入る）。1 行の単位と列の意味は `docs/data_dictionary.md` §10。

| 表 | 1 行 |
|---|---|
| participants.csv | 参加者（群・対象条件・フェーズと課題ごとの所要時間と合否・質問と介入の数・テストの得点・質問紙・離脱と中断・費用） |
| cycles.csv | サイクル（状態・HS・RU・特徴量） |
| opportunities.csv | 介入の機会（介入判断と、提示できたか） |
| supports.csv | 提示した支援（所要時間〔評価の回答時間を除く〕・回答・再挑戦・ヒント・スキップ・必要性の評価・生成時間） |
| tests.csv | 参加者 × 事前・事後テストの設問（正誤・設問ごとの回答時間。記述は `manual_score` に人手で採点） |

判定はログの再生で作る（LLM は呼ばない）。参加者 ID は匿名 ID のまま、参加コードは出さない。負荷試験の参加者は除く。

## 時系列の閲覧（管理画面・読み取り専用）

参加者の行の「時系列」で開く（`GET /api/admin/timeline?id=<参加者ID>`、`server/timeline.py`）。

- 質問・質問の特徴・AI 回答・編集（連続する打鍵はまとめる。貼り付けは由来つき）・コピー・コンパイルエラー・実行・提出・介入判断・支援（提示・回答・ヒント・評価・終了）・タブ離脱・中断などを時刻順に並べ、サイクルが閉じた時点に判定（状態・HS・RU）を差し込む。
- サイクルを選ぶと、そのサイクルの項目を強調し、右に HS の規則と h1〜h4、RU の規則 1〜4 をこのサイクルの値で評価した表（✓・✗・？＝Unknown で決まらない。実際に使われた規則に色）、保留（Pending）の理由、Unknown の特徴量、人手確認の印、全特徴量を出す。
- 判定は保存済みのログを今の規則の版で再生して作り、保存済みの介入判断（DECISION）と一致するかを画面上部に出す（一致しなければ件数と項目）。記録は増やさない。学習者の文字列は textContent で表示する。

## 2026-12-24 の決定（使い方の説明・質問の特徴 features-v8・質問紙の題。判定規則と閾値は変えない）

- **materials/howto.md**「ときどき出る問題について」を v3 の出る時点に合わせた（次の質問を送るとき・提出するときなど。解いている間はコードと AI チャットを隠す）。教材の版のハッシュが変わる。
- **質問の特徴のプロンプト features-v8**：is_followup の定義だけを直した（続いているやり取りの AI の回答や、それを使ったコードについての質問を 1。回答の考えに沿ったコードを求める質問も 1。同じ演習問題でも別の処理・別の疑問は 0）。例 5 つを check_llm の例文に足した。v7 と v8 で check_llm の全 31 例文を 3 回ずつ実行（gpt-6-luna、186 回、失敗 0）：ほかの特徴（h1〜h4・asks_about_answer・off_task）の多数決は全例文で同じ。1 回ごとの揺れは v7・v8 とも同程度（下の報告）。is_followup が変わったのは「じゃあ配列を関数に渡すときも同じですか」（1→0）、「次は main での呼び出し方を教えて」（1→0）、「続けて」（3 回中 1 回 0）。
- 質問紙の題の「（見本）」を消した。

## 2026-12-24 の決定（評定用の資料・質問紙・事後テスト B2・支援問題の確認・実行イメージ。判定規則と閾値は変えない）

- **評定用の資料**：第1段階 `python -m server.labeling make-stage1`（参加者×演習問題の単位、質問ごとに 1 ページ。その質問を送った時点までの記録で、質問の種類 new・followup・off_task を判定。システムの区切り・参加者 ID・群・判定・支援は見せない）と `score-stage1`（一致率・κ・混同行列・判定可能率）。第2段階 `make` は第1段階の記入済みの表（`--stage1-dir`・`--stage1-labels`）を確かめてから作る（`--without-stage1` で省略）。比べるシステムの HS はサイクルの HS（`hs_cycle`）。`score` に判定可能率（評価者・正解・システムの HS・RU・両軸）と正解とシステムの κ を追加。
- **質問紙**：q_support_burden・q_support_need に「表示されなかった」（値 `not_shown`）を足し、「出なかった場合は 1（4）」の指示を消した。分析用の表に `q_support_burden_imputed`（提示 0 回の人は 1）と `*_mismatch`（回答と実際の提示の食い違い）。
- **事後テスト B2**：post1・post3・post4 を差し替え（ポインタの追跡・値渡しとポインタ渡しのまま。正答はサンドボックスで確認）。全問に「わからない」。
- **支援問題**：研究者が docs/支援問題一覧.md の全問を確認し、全問・誤解の一覧・自己説明の観点を reviewed にした（中身は変えていない。下書き 0 問）。server_config.json を `support_bank_status: "main"` にした。版 `sb-1`・内容のハッシュを supports/bank_lock.json に記録し、server_runs・SESSION_START に残す。中身が変わると起動時と preflight で警告（確かめ直したら `python -m server.support_review lock --version <版>`）。
- **実行イメージ**：deploy/setup_server.sh は aisup-sandbox:1 があれば作り直さない（作り直すときは `REBUILD_SANDBOX=1`）。イメージ ID と gcc の版を server_runs と SESSION_START（`sandbox_toolchain`）に記録。
- prompts/prompt_features.md の「運用」の節（LLM に送らない節）の temperature の注記を実装に合わせた。送るメッセージは同じ（版のハッシュは変わる）。
- 論文に書く値の一覧：docs/thesis_facts.md。

## 2026-12-24 の決定（D_adapt・S と E の再テスト型。rule_version v3.2-same-cycle）

- **D_adapt・S**（`D_S_rule="hand_changes_only"`）：(1) 貼り付け・写しで入った AI 由来のトークンによる置換・挿入は変更に数えない（サイクルより前の由来を除く処理と同じ考え方）、(2) 貼り付け・写しで入れたが、サイクルの終わりのコードに残っていない AI のブロックは D_adapt と S の対象から外す（`blocks_not_in_final_code`）、(3) 手入力の変更（削除だけの打鍵を含む。貼り付け・写し・bulk は除く）がなければ S=0、(4) AI のコードを取り込んだサイクルで手入力の変更が一つもなければ D_adapt=0・S=0（貼り付けで上書きされて消えた分を「削除」に数えない）。
- **E の再テスト型**（`E_retest_rule="hand_edit"`）：異なる入力 2 種類以上で実行 → 手入力の編集 → 前に使った入力で再実行。入力の条件は変えない。課題ごとの E も同じ。
- **写しの扱い**（仮説型・再テスト型・D_adapt・S で共通）：このサイクルで手で打って残っているトークンのうち写しの割合が 0.80 以上なら写しとみなす。v3.2 では、手で打った文字が後の貼り付けで消えて何も残っていないときは、写しの証拠がないので手入力に数える（「仮説と検証の後に AI のコードを貼っても C」を保つため。v3.1 では手入力に数えていなかった）。
- 閾値と規則の順番は変えない。v3.1-same-cycle は `config_for_rule_version("v3.1-same-cycle")` で再生でき、config_hash も同じ（`906ad083e2ce6c3d`）。保存済みの記録（51 判定）の再生では、判定が変わったものは 0 件。

## 2026-12-24 の決定（記録の版 rec-2：まとめた入力・貼り付けの由来。判定規則と閾値は変えない）

- **まとめた入力（bulk）**：画面で、1 回の insertText で空白を除いて 20 文字以上入ったら `CODE_EDIT kind="bulk"`・`bulk_len`（実際に入った文字数）として記録する。日本語入力の変換中・確定、自動の字下げ、取り消し・やり直しは除く。遮断はしない。由来は外部扱い（手入力にも AI 由来にも数えない。E の仮説型の手入力の編集・写しの検出・I の手入力にも入らない）。判定には直接使わず、参加者ごとの回数と文字数を管理画面（「まとめ入力」の列）と分析用の表（`bulk_inserts`・`bulk_chars`）に出す。きっかけ：自動操作のテストで、貼り付けの遮断の直後に 1 回の insertText で全体が差し替わり、手入力として数えられていた。
- **貼り付けの由来**：選択の始まりの位置によらず、貼り付けた文字列のうち、この課題で表示済みの AI の回答のコードブロックと一致した部分（空白を除いて 20 文字以上）を AI 由来にする（`source.type="ai_partial"`・`spans`）。質問文・表示名などの残りは外部扱い。コピーの記録と完全に一致する貼り付けは今までどおり `source.type="ai"`。外部からの貼り付けの遮断は今までどおり（画面は、このページでコピーした文字列だけを貼れる）。
- 記録の版：`server/version.py` の `RECORD_VERSION="rec-2"` を SESSION_START と分析用の表（`record_version`）に残す。rule_version（v3.1-same-cycle）と config_hash は変わらない。設定 `provenance.paste_ai_match_min_chars`・`provenance.bulk_min_chars`（どちらも 20）。

## 2026-12-24 の決定（E の定義などの変更。rule_version v3.1-same-cycle）

- **E の仮説型**（`E_hyp_rule="typed_edit_then_2_inputs"`）：h3=1 の質問 → 手入力の編集（貼り付け・写しは除く）→ その後、異なる入力 2 種類以上で実行。再テスト型は変えない。課題ごとの E（後続課題）も同じ定義。「写しは除く」は、このサイクルで手で打って残っているトークンのうち写しと判定された割合が `thresholds.E_transcribed_ratio_max`（0.80）以上なら、その打鍵を写しとみなす（削除だけの打鍵は手入力に数える）。
- **規則1**（`ru_rule1="E_only"`）：E=1 → C。E が不明なら保留。
- **条件付き支援**（`policy.conditional_rule="DS_and_I0"`）：(D_adapt≥0.10 または S=1) かつ I=0。I が不明なら condition_unknown。
- **関数単位の対応付け**にも重なり 0.30 を当てる（貼り付け・写しの記録で特定したブロックは除く。`map_overlap_function`）。構文解析に失敗した断片は、仮の関数で囲んで再解析する（`structure_wrap_fragments`）。I の新規作成の 0.80 を `thresholds.I_new_creation_min` に移した。c_min_ai_tokens は 20 のまま。
- v3-same-cycle は `config_for_rule_version("v3-same-cycle")` で再生でき、config_hash も同じ（`b4029d0adb63bfda`）。設定ファイルを読むとき（`load_config`）は、ファイルの rule_version の設定に重ねるようにした（古い版のファイルに後の版のキーが紛れ込まない）。
- **本検証の前の確認**：`python -m server.preflight --config server_config.json --main`（テスト用の設定が残っていれば終了コード 1。各段階の制限時間の一覧も出す）。管理画面の上部にも同じ内容を出す。

## 2026-12-24 の決定（判定を同じサイクルの HS × RU にする。rule_version v3-same-cycle）

- 理由：研究の説明の一貫性（先行研究にならい「どう尋ねたか」と「その回答をどう使ったか」を同じやり取りで組み合わせる）。HS(n)×RU(n−1) では観察・推定・判定・支援の対象が別のやり取りを指していた。あわせて、課題の最初に完成コードを求めて貼って提出すると支援が出ない、主課題の最初の質問を判定しない、も解消する。
- 判定の手順・HS と RU の計算・支援の選択・上限・一律群・後続課題の E は `docs/state_estimation.md` の「0. v3-same-cycle」。設定 `policy.decision_rule="same_cycle"`。実装は `engine/core.py`（`_judge`・`_prompt_same_cycle`・`_close_and_judge`）・`engine/ru_cycle.py`・`engine/policy.py`（`choose_same_cycle`）・`server/session.py`（`_build_cycle_support`・`_emit_cycle_support`）。
- 新しいイベント：`TASK_SUBMIT_REQUEST`（提出の要求。採点の前）・`TASK_NEXT_REQUEST`（次の課題へ。移る前）・`PROMPT_HELD`（前のサイクルの支援を先に出すため、新しい質問を AI に送らなかった）。DECISION はサーバがサイクルの判定のたびに記録する（`trigger`・`trigger_event_id`・`hs_cycle`・`ru_cycle`・`legacy_shadow`＝旧方式ならどうしたか）。支援の後の編集・実行に `after_support`。
- 支援の画面：質問の具体化は「質問の具体化（振り返り）」（最初の質問を書き直してもらう。AI には送らない。正誤・ヒント・再挑戦なし）。問題の分解は、共通の導入文（`support.decompose_intro`「今使ったコードを振り返って考えましょう。」）の後に、問題バンクの問題ごとの元の問いを続けて出す。
- 列の意味（研究者の決定）：v1.5 系の列（サイクルの `hs`・`state`＝最初の質問の HS とそれ × RU、判定の `hs_now`・`ru_prev`、回答ごとの表の `hs_now`）は意味を変えない。v3 ではサイクルの HS を `hs_cycle`（質問のうち最も深い段階。判定状態 `decision_cell` はこれ × RU）、質問ごとの HS を `hs_question`（回答ごとの表）・`prompts_detail[].hs`（サイクルの表）に出す。v3 の判定では `hs_now`・`ru_prev` は空。
- `legacy_shadow`：新しい質問がきっかけの判定は旧方式ならどうしたか。提出・次の課題へ・時間切れがきっかけの判定は `reason="no_opportunity"`（旧方式には判定の機会がなかった）。
- 予備実験の記録の再生：`python -m server.compare_same_cycle --zip <書き出した zip> --csv data/v3_decisions.csv`（提出の前に提出の要求を補い、記録の支援を除いて v3 の判定どおりに支援を出したことにして数える。質問文は出さない）。提出・新しい質問・次の課題へのそれぞれで、確認の問題が出た理由と戻り方を表示する。
- v1.5 系の記録は `config_for_rule_version("v1.5-dev.8")`（など）で当時の規則で再生でき、config_hash も変わらない。既存のテストは v1.5 の動きを確かめるものとして `LEGACY`（v1.5-dev.8）で動かす（`tests/server_helpers.make_app` の既定も v1.5-dev.8）。v3 のテストは `tests/test_same_cycle.py`・`tests/test_same_cycle_server.py`。詳細は `REPORT_same_cycle_judgment.md`。

## 2026-12-23 の修正（コピーボタン・確認の質問の特徴）

- **コピーボタンで写したコードが貼れない不具合**：ボタンのコピー（`navigator.clipboard.writeText`）は copy イベントを通らず、このページでコピーした文字列として覚えていなかったため、エディタへの貼り付けが外部からの貼り付けとして遮断されていた（人の参加者でも、ボタンのコピーの直後に遮断が続いていた）。ボタンでコピーしたときも覚えるようにした。外部からの貼り付けの扱いは変えていない。
- **質問特徴のプロンプトを features-v7 に**：`asks_about_answer`（確認の質問 Q の材料）を、AI の回答そのものを検討する質問に限る。自分の出力・エラーが直らないことを伝えて直し方を求めるだけの質問（「これは何が違うのですか」、エラーメッセージを貼っただけ）は 0。きっかけ：AI に頼りきる学習者の「何が違うの？」が Q=1 になり、RU が Active → P-A の条件を満たさず実施不能、が繰り返されて主課題で支援が一度も出なかった。判定規則（rule_version）は変えない。保存済みの記録は保存した特徴で再生するので、過去の判定は変わらない。予備実験の前に人手ラベルとの一致を確かめ直す。

## 2026-12-22 の修正（予備実験の記録から。rule_version v1.5-dev.8）

- **編集のないサイクルの D・S**（判定規則の変更。`D_requires_edit`）：サイクル中に編集が 1 つもなければ、D・D_adapt・S を Unknown にする（理由 `D:no_edit_in_cycle`）。きっかけ：説明だけを求めた質問のサイクル（コードを一度も編集していない）が、AI の説明の例のコードと自分のコードの違いで RU=Active（D_adapt）になり、次の質問で質問の具体化（P-A）が出ていた。確認の質問による Active（Q）は変わらない。dev.7 の記録は `config_for_rule_version("v1.5-dev.7")` で再生でき、config_hash も同じ（`628b618e3b01a58a`）。12-22 昼に書き出した予備実験の記録（49 サイクル）では、dev.7 と dev.8 で判定が変わるサイクルはなかった。
- **主課題3（main_sumavg）**：出力が合っていても、`sum_ptr` の中でポインタの演算（`p++`・`p + i`・`*(p + i)` など。`engine/pointer_ops.py`）を使っていなければ不合格にし、「課題のとおり、ポインタでたどってください」と出す（課題ファイルの `requirements.pointer_arith_in`。TASK_SUBMIT に `outputs_passed`・`requirement`）。構文木を作れず確かめられないときは不合格にしない。きっかけ：`p[i]` のまま合格し、事後テストのポインタの演算の問題を間違えた参加者がいた。

## 2026-12-22 の決定（練習からの引き継ぎをやめる。rule_version v1.5-dev.7）

- 主課題の最初の新しい質問は、練習にサイクルがあってもなくても `first_in_phase`（判定しない）。n−1 として参照するのは同じフェーズのサイクルだけ（`policy.prev_cycle_carryover={}`。DECISION の `prev_cycle_source` は常に `same_phase`、n−1 がなければ null）。
- 理由：練習は既習の内容で操作に慣れる段階で、理解していても AI のコードをそのまま使うことがある。その RU が、未習のポインタを扱う主課題での支援の必要性を表すとは限らない。練習の記録を判定に使うなら、「慣れるための練習」という説明そのものが判定をゆがめる。
- 練習の終了時にサイクルを確定して RU を記録する処理は、分析用に残す（判定には使わない）。
- 支援の直後も判定する・演習問題ごとに支援は 1 回まで（`cap_reached`）は v1.5-dev.5 のまま。
- dev.5・dev.6 の記録（`practice_carryover` を含む）は `config_for_rule_version("v1.5-dev.6")` で当時の規則で再生でき、config_hash も同じ（`cd2173e8f2776bb4`）。詳細は `REPORT_no_practice_carryover.md`。

## 2026-12-22 の決定（HS の規則 v2。rule_version v1.5-dev.6）

- 論文の査読で、HS の規則が操作的定義（ICAP）と合わないと指摘された。新しい規則（上から順。設定 `hs_rule="v2"`、`engine/hs.py`）：
  1. 特徴が読めない、または 1 とした特徴の根拠の箇所がない → 保留
  2. h3=1 かつ h1=0 → C
  3. h2・h3・h4 のいずれかが 1 → A（h4 だけ、h3 と h1 が同時も A）
  4. それ以外 → P
- 人手確認の印（`hs_conflict_h1_with_h3h4`）は v2 では付けない。特徴の読み取りのプロンプトは変えない。
- P-A の追加条件は「n−1 で D_adapt≧0.10 または S=1 の Active」だけ（h2=0 を外した。判定は変わらない）。
- DECISION に `hs_reason`・`hs_rule_no`・`hs_features` を記録。dev.5 は `config_for_rule_version("v1.5-dev.5")` で再生でき、config_hash も前と同じ（`7ff90d7ec86c6f86`）。
- 予備実験のログを両方の規則で比べる：`python -m server.compare_hs --zip <書き出した zip> --csv data/hs_changed.csv`（質問文は先頭 50 字。CSV は data/ に置き、コミットしない）。詳細は `REPORT_hs_rule_v2.md`。

## 2026-12-17 の決定（何をするのかを分かりやすくする・教材・支援問題の解説）

- 研究室のメンバーから「結局何をやらなければならないのか分かりにくい」という指摘を受けた。
- 同意の画面（最初の画面）の上に「この学習でやること」を出す（はじめのテスト AI なし → 練習・課題 AI あり → **最後のテスト AI なし** → アンケート）。環境の確認の画面（約 120 分の時間が取れるかを確かめるところ）にも一行で示す（同日、課題の画面から移した）。ログイン後の開始画面にも一文。
- 参加者への説明（`instruments/consent.md`）に「演習の途中で表示される問題も、学習の一部です。できるだけ取り組んでください。」と、最後のテストは AI なしで自分だけで解くことを加えた（同意の文書の版のハッシュが変わる）。AI の使い方そのもの（写す・写さない）は指示しない（研究で測る行動なので）。
- 教材「ポインタの基本」を教材バーで色を変えて目立たせる（設定 `materials[].highlight`）。同日さらに、先頭に置き、大きいオレンジのボタン「📘 ポインタの基本（課題で使う内容）」にして、一度開くまで点滅と「← わからないときは、まずここを開いてください」の吹き出しを出す（開いたかどうかはその端末のブラウザにだけ保存。記録には使わない）。支援の画面にも教材を開くボタンを置く（教材は前から支援中も開けた）。
- 支援問題の解説（`server/support_explain.py`）：最後まで正解できなかったとき・スキップ・時間切れのときに、正しい答え・考え方・選んだ答えの誤解の説明・教材の対応する箇所（ボタンでその見出しまで開く）を出す。1 回目に誤ったときは、教材の箇所だけを示す（正答は見せない）。教材の箇所は `supports/misconceptions.json`（誤解ごと）・`supports/rubrics.json`（自己説明の概念ごと）・`supports/<課題>.json` の `materials` に置き、起動時に教材と見出しが実在するか確かめる。
- 判定規則は変えない。解説は SUPPORT_ANSWER の `result.review`・SUPPORT_END の `review` に記録する。

## 2026-12-17 の決定（連続して介入できるようにする。rule_version v1.5-dev.5）

- 判定の手順1から「直前のサイクルで支援を出した場合は判定しない（`prev_intervened`）」を**削除**。支援を出したサイクルも通常どおり確定して RU を計算し、次の判定に使う。DECISION に `prev_supported`（0/1。分析用）を記録。
- 「**演習問題ごとに支援は 1 回まで**（`cap_reached`）」を追加（`policy.max_supports_per_task=1`）。数えるのは SUPPORT_SHOWN（質問の明確化・スキップ・時間切れも 1 回、実施不能は数えない）。次の課題に進めばまた出せる。両群同じ。
- ~~主課題の最初の質問は、練習の最後のサイクルの RU を RU(n−1) に使って判定する~~（2026-12-22、v1.5-dev.7 でやめた。下の節）
- 理由：研究室のメンバーの試行で、答えを求める質問を課題ごとにしたのに介入が 2 回だけだった（dev.4 では 1 問目が first_in_phase、3 問目が prev_intervened）。
- 理由の優先順は followup → support_disabled_phase → group_unset → off_task → first_in_phase → cap_reached。分析用の表の `reason_prev_intervened` 列はなくした（過去の記録に残っていれば `reason_other`）。
- dev.4 の動きは `config_for_rule_version("v1.5-dev.4")` で再生でき、config_hash は前と同じ（`a33f106c847ba75b`）。詳細は `REPORT_consecutive_support.md`。

## 2026-12-17 の決定（管理画面で結果を見る）

- 参加者の一覧に「事後テスト」の列（選択問題の正解数 / 6。分析用の表の posttest_score と同じ数え方）と「結果」ボタンを足した。
- 「結果」では、事前・事後テストの問ごとの回答と採点（コードを書く問題は自動採点なしで回答だけ）と、支援問題ごとの
  問題・選択肢と正答・各回の回答と採点・ヒント・終わり方・必要性の評価を見られる（`GET /api/admin/results?id=`。読み取り専用で、記録は増やさない）。

## 2026-12-17 の決定（参加者が増えるので、割付表と登録の上限を広げる）

- 割付表を同じ種（20041207）で **25 ブロック・100 枠**（適応 50・一律 50）に作り直す。`make_table` は種から順に乱数を使うので、
  最初の 40 枠（10 ブロック）は前の表とまったく同じ（テストで確認）。すでに割り付けた参加者の群は変わらない。
  ファイルのハッシュは変わる（各参加者の SESSION_START の allocation_file_hash に、そのとき使った表のハッシュが残る）。
- 同じ接続元からのアカウント登録の上限を 1 時間 5 件から 60 件にする（大学の Wi-Fi では参加者が同じ IP に見えるため）。

## 2026-12-17 の決定（長い離席。研究室メンバーの動作テストの間だけ）

- 設定 `session.long_break.enabled`（既定 false。`server_config.json` で今は **true**）。オンのとき：
  - 学習画面の右上に「中断してログアウト」を出す（2 回押しで確定）。押すと一時停止し、ログイン画面に戻る。
    次にログインして開き直すと自動で再開する（`PAUSE_START.by=logout` → `PAUSE_END.by=reopen`）。
  - 画面からの通信が `idle_pause_s`（300 秒）途切れたら自動で一時停止する（`by=idle`。タブを閉じた・PC がスリープした）。
    開き直すと自動で再開し、開いたままのタブなら「再開する」で戻る。
  - 一時停止の合計の上限（30 分）をなくし、期限を 24 時間から `long_break.expiry_s`（14 日）にする。
  - 支援の表示中に止まったら、支援は打ち切り（`SUPPORT_END` の `by=break_logout`・`break_idle`）。時間上限のないフェーズ（同意・環境の確認・履修状況）は止めない。
  - 管理画面の上に「テスト用：長い離席を許可中」と出し、参加者の状態に「（離席中）」と出す。
- 同じく動作テストの間だけ、主課題（支援あり）の時間上限を 30 分延ばす（`server_config.json` の `phase_time_extra_s: {"main": 1800}`。50 分→80 分）。
- **本番の前に `server_config.json` の `session.long_break.enabled` を false に、`phase_time_extra_s` を `{}` に戻す**（`server_config_hash` が変わるので、どちらで動いたかは記録に残る）。
  本番でも使う場合は、記録の時間の意味が変わるので、同意書・倫理審査の書類・仕様を直してから。

## 2026-12-16 の決定（ログイン ID を学籍番号にする）

- 下の「自分で決める ID」をやめ、**ログイン ID を学籍番号**にする。理由：参加者は募集のフォームにスマホで答え、実験はパソコンで行うので、
  登録後にフォームへ ID を書いてもらう手間が大きかった。登録後のフォームの案内は既定で出さない（`account.mapping_message`・`mapping_form_url` は空）。
  学籍番号らしい形の ID を断る設定（`account.reject_id_pattern`）は空にした。
- これにより、12-15 の「サーバに学籍番号を置かない」方針を変える。学籍番号はアカウントの表（`accounts`・`account_participants`）と
  管理画面の CSV にだけあり、学習の記録・研究用の書き出しは仮の参加者 ID（P001 など）だけのまま。バックアップには含まれるが age で暗号化してから外に出す。
  同意書の見本と倫理審査の下書き（`docs/倫理審査_データの扱い.md`）をこれに合わせた。

## 2026-12-16 の決定（参加の入口を「1 つの URL＋自分で決める ID とパスワード」にする。同日、ID は学籍番号に変更）

- 参加者には入口の URL（`https://<ドメイン>/`）を 1 つだけ公開する。参加者は**自分で決める ID**（学籍番号や名前は使わない）と
  パスワードでアカウントを作り、ログインして開始画面の「開始する」で始める。参加登録コードは求めない。中断したら同じ ID とパスワードで再開する。
- 学籍番号らしい形の ID（英字 0〜2 字＋数字 5 字以上＋英字 0〜2 字）は登録で断る（`account.reject_id_pattern`）。
  同じ接続元からの登録は 1 時間に 5 件まで、同じ ID でログインに 10 回続けて失敗したら 5 分止める。
- 登録の後に ID を表示し、募集の Google フォームに書いてもらう（`account.mapping_form_url`・`mapping_message`）。研究者は
  管理画面の「アカウントの一覧（CSV）」（login_id・participant_id）とフォームを突き合わせ、学籍番号との対応を**サーバの外**で作る。
- 「開始する」を押したときに仮の参加者 ID（P001 など）を割り当て、割付表から群を決める。記録・書き出しはこの仮の ID だけで、
  ログイン ID は `accounts`・`account_participants` 表（追記のみ）と管理画面の CSV にだけある。サーバに学籍番号は置かない（12-15 の方針は変えない）。
- 1 人 1 つの参加 URL（12-15）は、個別の URL で参加してもらう場合のために残す。
- 未対応：パスワードの再設定（忘れた参加者は、研究者が管理画面で参加 URL を発行して続きを頼む形になる。ただし記録は別の参加者になる）。

## 2026-12-15 の決定（Azure への変更）

- サーバを Oracle Cloud から **Azure for Students（Ubuntu 24.04・x86_64・Japan East）** に変えた（Oracle が使えなかったため）。詳細は `REPORT_azure.md`。
- ドメインは Azure の DNS 名（`xxx.japaneast.cloudapp.azure.com`）をそのまま使う。DuckDNS は `DUCKDNS_ENABLED`（既定 false）で切り替え。
- ファイアウォールは ufw（22・80・443 だけ）。Oracle 用の iptables の処理はなくした。
- バックアップの保存先は大学のクラウド（rclone）と研究室の PC（pull_backup.sh）の 2 か所。Oracle Object Storage はやめた。
- 推奨サイズは B2s（2 vCPU・4GB）。負荷試験の結果で見直す。Oracle のアイドル回収の説明は削除した。
- 問題の正答をサーバの CPU で確かめる `python -m server.verify_content` を足し、構築スクリプトの最後に実行する。

## 2026-12-15 の作業（公開の準備：統合とタグ v1.5.0-rc.1）

- feature ブランチを main に統合し、タグ `v1.5.0-rc.1` を付けた（予備実験用の候補版）。支援問題バンクの確認（reviewed）と同意書の確定で
  内容が変わるので、本実験用の `v1.5.0` は、それらを反映したコミットに付ける。
- 支援問題の確認状態は `python -m server.support_review list`（一覧と、main の設定で足りないもの）・
  `python -m server.support_review mark reviewed <ID…>`（変更。`docs/支援問題一覧.md` も作り直す）で扱う。
- 倫理審査の書類のための「データの扱い」の下書き：`docs/倫理審査_データの扱い.md`（＿＿ は研究者が埋める）。
- 参加トークン付き URL から全フェーズを最後まで通す確認（偽 LLM・本物のサンドボックス、2 名）を行い、書き出しに参加トークンが含まれないことを確かめた。

## 2026-12-15 の決定（学籍番号をサーバに保存しない・参加トークン付き URL・費用 0 円の本番構成）

- 参加の入口は、1 人 1 つの**参加トークン付き URL**（`https://<ドメイン>/s/<トークン>`。トークンは 192 ビットのランダムな文字列）。
  管理画面でまとめて発行し、CSV（participant_id・url）で書き出す（`invites` 表。追記のみ）。仮の参加者 ID（P001 など）は発行時に決め、
  群はその URL を初めて開いたときに割付表から決める（開いた順）。同じ URL で何度開いても同じ参加者（中断からの再開）。
  割付表がない・使い切ったときは開始できず（503）、管理画面に通知する。
- サーバ・ログ・バックアップに学籍番号・氏名・メールアドレスを置かない。対応表は研究者がサーバの外（募集の Google フォームの
  スプレッドシート）で管理する。登録・ログインの画面（学籍番号の入力欄）と `accounts` 表を取り除いた。同意書の見本も直した。
  参加トークンは Caddy とアプリのアクセスログから伏せる。管理画面の手動発行は、予備確認・負荷試験用として ID 欄なし（自動の P###）で残す。
- 本番の構成：DuckDNS（5 分ごとの IP 更新）＋ Oracle Cloud Always Free ＋ Caddy。バックアップは age（公開鍵だけをサーバに置く）で
  暗号化し、rclone で大学のクラウド（主）と Oracle Object Storage（補助）へ。研究室の PC への取り込みも残す。
  → 同じ日に **Azure for Students（Ubuntu 24.04・x86_64・Japan East）** に変更（下の「Azure への変更」と `REPORT_azure.md`）。
- 動いているコードの版（コミット・タグ）を、サーバの起動ごとに `server_runs` 表に、参加者ごとに SESSION_START の `app_version` に残す。
  main に統合するときにタグ（例 `v1.5.0`）を付け、本番はタグのコミットから作る。
- 負荷試験で CPU とメモリの使用率の最大値と平均値を記録する。インスタンスは 2 OCPU・6GB から始める。

## 2026-12-15 の決定（スキップのボタンは 30 秒たつまで出さない・支援の画面を課題と見分けやすくする）

- 支援の画面のスキップのボタンは、表示から 30 秒たつまで出さない（残り秒数の表示もしない）。サーバの判定は変えない。
- 支援の画面は、いきなり切り替わると何が起きたか分かりにくいので、背景を暖色にし、見出しの帯に「課題とは別の確認の問題」の印を付け、「課題の途中で確認の問題が 1 問出た・終わると課題の画面に戻る（コードはそのまま）」と書いた（質問の具体化では「AI に送る前に質問を確かめる」）。表示は 0.25 秒でふわっと出す（動きを減らす設定の環境では出さない）。両群同じ。

## 2026-12-15 の決定（授業で習っていない書き方を使わない）

- 授業では `+=` などの複合代入を使わず `sum = sum + x` の形で書き、`const` も習っていないため、学習者が見るコード（課題の初期コード・模範解答・変形の種、事前テスト、支援問題バンク、教材）から `+=` と `const` をなくした（意味は同じ。正答・出力は変わらない）。事前テストの版は pre-3 のまま（設問ファイルの内容のハッシュ instrument_version は変わる）。

## 2026-12-15 の決定（支援の画面に自分のコードを出す sp-3、かっこの強調をやめる）

- 支援の画面に「あなたの今のコード（エディタの内容）」を出す（問題の分解では開いた状態）。`support_spec_version="sp-3"`、SUPPORT_SHOWN の `public.context_code`。
- コード欄で、カーソル位置のかっこの対を枠で強調する表示をやめた（入れ子の深さの色分けは残す）。

## 2026-12-15 の決定（事前テストを練習の前に移し、pre-3 にする）

- 実験の順番：同意・環境確認・履修状況 → **事前テスト** → 練習 → 主演習 → 後続演習 → 事後テスト → 質問紙（`server/settings.py` の phases）。
- P4・Q1・Q2 を差し替えた（pre-3）。tests.csv に問ごとの時間 `item_s`（直前の回答からの秒数）を足した。詳細は `REPORT_pretest.md` §6。

## 2026-12-15 の決定（事前テストを前提知識テスト pre-2 にする）

- 詳細は `REPORT_pretest.md`。仕様は `docs/spec_v1.5.md` §9。
- `instruments/pretest.json` を 8 問（P1〜P6：配列・関数・値渡し、Q1〜Q2：ポインタ未習の確認）に差し替えた。選択肢は参加者ごとに並べ替え、「分からない」は最後（`server/instruments.py`）。制限時間は 7 分（`server/settings.py` の phases）。
- 記録：TEST_ANSWER に choice・result（correct／wrong／dont_know）、FORM_SUBMIT に得点。分析用の表：participants.csv に prereq_score（共変量）・pointer_check_score・pointer_prior_flag、tests.csv に解答時間、`pretest_summary.csv`（群ごとの平均と分布、既習の疑いを除いた集計も）。
- 事後テストはポインタの問題（B 版）のまま。

## 2026-12-15 の決定（支援問題の作り方 sp-2 とスキップの扱い。rule_version は変えない）

- 詳細と判断の記録は `REPORT_support_bank.md`。仕様は `docs/spec_v1.5.md` §6 の【sp-2】。
- 支援問題は LLM が自由に作らず、問題バンク（`supports/`）とルールで組み立てる（`server/support_build.py`・`server/support_rules.py`・`server/support_bank.py`）。設定 `support.support_generation`（"rule" が既定、"llm" で従来の生成）。SUPPORT_SHOWN に `support_spec_version="sp-2"`、`source`（learner_program／ai_response／fallback／bank）などを記録。
- 問題バンクは main の4課題の**下書き**（status=draft）。研究者が確認して reviewed にする。評価実験では `support.support_bank_status="main"`（reviewed だけを使う。足りなければ起動時に警告）。一覧は `python -m server.support_catalog` で `docs/支援問題一覧.md` に書き出す。
- スキップは表示から30秒たってから・理由を必ず選ぶ。形だけの解答に `low_engagement` の印（記録のみ）。分析用の表に `supports_summary.csv`（スキップ・形だけの解答・出どころの割合）と `self_explain_grading.csv`（自己説明の観点ごとの判定と根拠。人手の確認用）を足した。
- テスト：sp-1 からあるテストは `tests/server_helpers.py` の make_app で従来の生成（llm）とスキップの待ち 0 秒を既定にしている。sp-2 のテストは設定を明示する。

## 2026-12-14 の決定（C の分母と最小量。rule_version v1.5-dev.4）

- 詳細と、dev.3 から判定が変わるテストの一覧は `REPORT_v1.5-dev.4.md`。
- C の分母を「対象範囲のうち、このサイクルで入力・変更され、終了時点で残っているトークン」（`c_den`）に、分子をそのうち AI 由来（貼り付け・写し）のトークン（`c_num`）にした（設定 `C_rule`）。初期コードの空欄を AI の回答で埋めた場合も C≈1.0 になる。旧定義は `C_range` に記録だけ残す。
- `c_num` が `c_min_ai_tokens`（20）未満のサイクルには C による規則3を当てはめず Unknown（`ai_tokens_below_min`）。
- `config_for_rule_version("v1.5-dev.3")` で前の動き（config_hash `f31ecc76927f0008`）を再生できる。

## 2026-12-14 の決定（学習者用 AI の回答方針と写し入力の検出。rule_version v1.5-dev.3）

- 詳細と判断の記録は `REPORT_v1.5-dev.3.md`。
- 学習者用 AI のプロンプトを learner-v2 に：確認・説明の質問には課題の完成コードを出さず（直し方の例は `chat.snippet_max_lines`＝5 行以内の断片）、完成コードは明示的に求められたときだけ。両群同じ。HS の推定結果は使わない。AI_RESPONSE にプロンプトの版と `full_program_in_response`（監視のみ）を記録し、分析用の表に `responses.csv`・`responses_summary.csv` を足した。
- 写し入力の検出（`engine/transcribe.py`、設定 `transcribe`）：手入力でも AI 回答のコードを写した並びを由来 `ai_transcribed` として C に含める（`C_paste`・`C_transcribed`）。判定規則は変えない。`config_for_rule_version("v1.5-dev.2")` で前の動き（config_hash `4079956cf7fc9950`）を再生できる。
- エディタ：状態の取得と入力が行き違うと、エディタが古い内容に戻り記録とずれる不具合を直した（`web/app.js` の renderTasks）。
- 未解決（REPORT §5。v1.5-dev.4 で対応）：C の分母に初期コードのトークンが入るため、初期コードの空欄を埋める課題では、貼り付けでも写しでも C が 0.8 に届かず RU=P にならない。

## 2026-12-13 の修正（課題の切替直後に届く前の課題の記録）

- 不具合：フェーズの時間切れで次の課題に移った直後に、画面から前の課題のコード全文（10 秒ごとの定期スナップショット）が届くと、サーバが新しい課題の記録として受け取り、エディタの内容（判定エンジンの再構成）を前の課題のコードで上書きしていた。画面も前の課題のコードを表示したままになり、その課題の記録が崩れた（開発用の参加者 0004 の post_reverse で発生。`snapshot_mismatch`）。
- 修正：画面はエディタ・AI 回答に結びつく記録（CODE_EDIT・CODE_SNAPSHOT・COPY_IN_EDITOR・COPY_FROM_AI）に、表示している課題の `task_id` を付けて送る。サーバは今の課題と違う記録をエディタに反映せず、CLIENT_INFO（`reason=stale_task`。届いた中身は `payload` に残す）として記録する。`task_id` のない記録（古い画面）はこれまでどおり受け付ける。
- 前の課題の最後の数秒の編集が切替の後に届いた場合、その編集は前の課題の記録（cycles）には入らず、CLIENT_INFO にだけ残る（TASK_END の final_code にも入らない）。

## 2026-12-13 の決定（コード欄の字下げとかっこの表示）

- 対象：課題のエディタ、支援のコード欄、テスト・質問紙のコード欄（`web/codekeys.js`、`web/highlight.js`）。
- 改行すると前の行の行頭の空白を引き継ぐ。行が `{` `(` `[` で終わっていれば1段（空白4つ）深くし、すぐ後ろが対の閉じかっこなら、閉じかっこを元の字下げで次の行に送る。空白だけの行で `}` を打つと、対応する `{` の行の字下げにそろえる。日本語入力の確定の Enter には反応しない。字下げのない普通の改行はブラウザのまま。
- かっこ `( ) [ ] { }` を入れ子の深さで3色に色分けする（カーソルの前後のかっことその対を枠で強調する表示は、見にくいとの指摘で 2026-12-15 にやめた）。対のない閉じかっこは赤い波線。文字列・コメントの中のかっこは数えない。AI の回答・教材・支援のコード表示も同じ色分け。
- かっこの自動補完（`(` を打つと `)` も入る）は入れていない（学習者が打っていない文字が入り、編集の記録と見え方が変わるため）。
- 記録：自動の字下げは、これまでの Tab と同じく insertText の1回の編集（`kind=typed`）として送り、`auto`（indent／dedent／tab）を付ける。判定エンジンは `auto` を見ない。そのため、外部 AI 利用の疑いの補助特徴（タブ復帰後 60 秒の打鍵文字数 `burst_typed_max`）には自動の字下げの空白も入る（1回の改行で数文字）。予備実験の記録で影響の大きさを確かめる。

## 2026-12-13 の決定（参加者の一時停止。仕様 §13-10・§15.3 を変更）

- ヘッダの「一時停止」ボタンで止められる。出すのは時間上限のあるフェーズ（導入・テスト・課題・質問紙）だけ。支援の表示中・AI の回答待ちなどの処理中は押せない。
- 停止中は課題・テストの画面を隠して「一時停止中」「再開する」だけを出し、フェーズの残り時間を減らさない（ヘッダは「残り m:ss（停止中）」）。質問・実行・提出・回答の保存はサーバが断る。テスト・質問紙は止める前に入力途中の回答を保存する。
- 停止の合計は1人30分まで（`session.pause.max_total_s`。`enabled` で無効にもできる）。使い切ると自動で再開し、管理画面に通知する。開始から24時間の期限は停止中も進む。ブラウザを閉じただけの中断では、これまでどおり時間は減る。
- 記録：PAUSE_START・PAUSE_END。判定エンジンでは中断として数え（cycles.csv の interruptions・interruption_s に一時停止も入る）、response_latency から停止時間を除く。判定規則・サイクル状態の規則・rule_version は変えない（一時停止のない記録の再生結果は同じ）。
- 分析用の表：`pauses`・`pause_s`・`pauses_auto_resumed`、フェーズ・課題ごとの `*_pause_s`（`*_time_s` は実時間のままで、停止時間を含む）。管理画面の一覧に「（一時停止中）」を出す。
- 予備実験で、停止の使われ方（回数・長さ・テスト中の利用）と、停止中に課題を考える・外部で調べることの影響を確かめる。

## 2026-12-08 の決定（参加者のアカウント登録とログイン）→ 2026-12-15 に廃止

- 参加登録コード・学籍番号の ID・パスワードによる登録とログインは、2026-12-15 に**廃止**した（学籍番号をサーバに保存しないため）。
  代わりに 1 人 1 つの参加トークン付き URL を使う（下の 2026-12-15 の決定）。`accounts` 表・`REGISTRATION_CODE`・
  `/login.html`・`/api/account/*` はなくなった。

## 2026-12-08 の決定（学習目標外の質問。rule_version v1.5-dev.2）

- 学習目標外（off_task）の質問は、両群で判定機会なし（手順1、`outcome=not_eligible`、`reason=off_task`）。一律群でも支援を出さない。判定状態（`decision_cell`）は記録する。理由の優先順は followup → support_disabled_phase → group_unset → off_task → first_in_phase → prev_intervened → cap_reached。
- off_task=1 には原文の根拠の箇所（`spans.off_task`）を必須にする。根拠がなければ off_task は不明（None。0 にしない）として記録し、人手確認の印 `off_task_missing_span` を付け、判定では off_task ではないとして扱う。HS は影響を受けない。
- 質問特徴のプロンプトを features-v6 に（off_task の例：雑談・エディタの操作方法。境目の例：エラーメッセージの意味・課題文の条件を問う質問は 0）。予備実験の前に人手ラベルとの一致を確かめ直す。
- 設定：`policy.off_task_rule`（`"not_eligible"`／dev.1 の `"hold_adaptive"`）、`off_task_span_required`。`config_for_rule_version("v1.5-dev.1")` で dev.1 の動きと config_hash `953a14554fdaf793` を再現する。旧規則（v1.4・v1.3）の扱いは変えない。

## 2026-12-03 の決定（仕様 v1.5。介入判定）

- 介入判定を「**判定状態＝HS(質問 n)×RU(直前の完了サイクル n−1)**」に変更（`policy.decision_rule="hs_now_ru_prev"`、rule_version `v1.5-dev.1`）。説明は `docs/state_estimation.md`。サイクル状態の計算・規則は v1.4-dev.1 と同じ。
- 判定機会なし（両群同じ）：`followup`・`first_in_phase`・`prev_intervened`・`cap_reached`（と `support_disabled_phase`・`group_unset`）。判定機会あり：`pending_hs`・`pending_ru`・`off_task`・`contamination`・`non_candidate`・`candidate`（適応群）・`uniform`（一律群。毎回 Trace-and-Predict、`shadow_support_type` を記録）。
- 置いた解釈（2026-12-03 了承）：
  - P-A・C-A の条件を満たさないときは `outcome=infeasible`・SUPPORT_INFEASIBLE(`condition_unmet`)。
  - 学習目標外の質問は `off_task`、外部 AI 利用の疑いの保留（§13-9 案B のとき）は `contamination`、`enable_PA/CA=false` は `non_candidate`。
  - 上限は同じ課題の SUPPORT_SHOWN の数（質問の明確化を含み、実施不能は含まない）。
  - DECISION は判定時の内容のまま。生成の失敗など後から分かる実施不能は、判定の表の `final_outcome` に反映する。
- RU(n−1) の確定：Q の材料は追加の質問の送信時に保存済みなので、送信時に LLM を待たない。`ru_finalize_ms` はサーバが測って DECISION に記録する（再生では null）。`ru_finalize_timeout_ms`（仮 3000）は設定として置いたが、待つ処理は今の構造では通らないので入れていない。
- 同じサイクルが開いている間に特徴抽出が失敗した質問は、これまでどおり確認の質問として扱う（サイクルの区切りは変えない）。そのため `pending_hs` が起きるのは、主に課題が変わった直後の質問である。
- 旧規則（2サイクル窓＋クールダウン）は `decision_rule="window2_cooldown"` として残す（`config_for_rule_version("v1.4")` も同じ。v1.4 の config_hash `1e4830b6240290fe` を再現する）。比較は `python -m server.compare_rules --decision-rules`。旧規則に依存するテストは `OLD_RULE` を明示。

## 2026-11-30 の決定（仕様 v1.4）

- RU の規則を v1.4 に（rule_version `v1.4-dev.1`）：規則 2・3 は D_adapt、規則 1 は T_test、E の実行は実際に動いたものだけ。response_latency を補助特徴として記録（上記 27〜31）。
- 既存のテストのログ（テストが判定エンジンに渡した 97 本・261 サイクル、`examples/sample_events.jsonl`、開発サーバの記録）を v1.3 と v1.4 で再生した結果、状態・RU が変わったサイクルは 0。D と D_adapt が違ったサイクルは 13 あったが、S=1 か D_adapt≥0.10 で Active のまま。T と T_test が違うサイクル、T_fix>0 のサイクルはなかった（既存のログにはコンパイル失敗の繰り返しがない）。

## 未実装・未検証

- [ ] **実ブラウザでの確認**（v1.2 の画面）：同意〜終了の流れ、貼り付けの遮断、タブ離脱、再開、日本語入力、支援の各型。
- [ ] **OpenAI 実接続**：API キーを設定して `python -m server.check_llm`。特徴抽出・支援生成・採点のプロンプトの試行と、15秒に収まるか。
- [ ] **本番サーバでの負荷試験**（Azure B2s・2 vCPU・実際の LLM。CPU クレジットも見る）。手元（Mac・偽LLM・同時実行2）では10名×2分で実行の95%点 220ms・エラー0。
  支援生成の同時10件（2026-11-24、Mac・実際の LLM・サンドボックス同時実行2）：自己説明 20/20 成功・中央値 7.7秒・最大 9.7秒、動作予測 20/20・最大 5.5秒、5種類混在 20/20・最大 10.2秒（自力応用）。15秒超えなし。本番サーバでも `docker compose ... exec app python -m server.support_load --n 10` で確かめる。
- [ ] **研究者が用意するもの**：同意書（倫理審査で承認された文面）、質問紙（`instruments/`）、課題・教材・事前事後テストの最終確認、終了画面の文言（`completion_message`）。
- [ ] **質問特徴抽出の人手ラベルとの一致確認**（`prompts/prompt_features.md`）。
- [x] **人手ラベル付け用の出力**（RQ1。上記 25）。記入の手引き（`for_raters/guide.md`）の HS・RU の定義の部分は下書きなので研究者が確定させる。
- [ ] **割付表の作成**：本番サーバで種 20041207・`--blocks 10` で作り、ハッシュが上の値と一致することを確かめる（予備実験は別の表・別のデータディレクトリで）。
- [ ] **予備実験の後に研究者が決める設定**（v1.5）：`max_supports_per_task`（v1.5-dev.5 で 1 に決定）、`ru_finalize_timeout_ms`（仮 3000。予備実験の `ru_finalize_ms` を見て決める）。
- [ ] **本実験前の凍結**（予備実験の後）：`rule_version`（現在 `v1.5-dev.2`）、`server_config` のハッシュ、プロンプト・教材・同意書・テストの版、割付表のハッシュ、サンドボックスイメージを記録して固定する。
