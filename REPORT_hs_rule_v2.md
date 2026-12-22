# 報告：HS（援助要請）の判定規則の変更と、P-A の追加条件の整理

- ブランチ：`feature/hs-rule-v2`（`feature/consecutive-support` の e478934 から分岐。main と feature/azure にはマージしていない）
- rule_version：`v1.5-dev.5` → **`v1.5-dev.6`**（config_hash `7ff90d7ec86c6f86` → `cd2173e8f2776bb4`）
- テスト：**500 件すべて通過**（変更前は 477 件。追加 23 件）

## 実装前に確かめたこと

| 項目 | 場所 |
|---|---|
| HS の判定規則 | `engine/hs.py` の `classify_hs`（h3 か h4 → C、h2 → A、それ以外 → P。h1 と h3・h4 の併存に `conflict` の印）。`engine/core.py` のサイクルを閉じるとき（`_close`）と判定のとき（`_decide_hs_ru`）の 2 か所で呼ぶ。管理画面の時系列の規則の表は `server/timeline.py` の `HS_RULES` |
| P-A の追加条件 | `engine/policy.py` の `choose_by_decision_state`（`h2 == 0` かつ n−1 の D/D_adapt/S による Active。改名だけは除く）。同じファイルの `choose`（旧規則 window2_cooldown、再生比較用）にも `h2 == 0` があるが、旧規則なので触っていない |
| 前提にしていた既存テスト | `tests/test_features.py::test_hs_rules`（h4 だけで C、印）、`tests/test_server.py::test_apply_variation_support_run_and_grading`（h4 だけで C-A の場面を作る）、`tests/test_acceptance_v14.py`・`tests/test_engine_v12.py`・`tests/test_consecutive_support.py`（版と設定のキー） |

## 変更したファイル

| ファイル | 変更 |
|---|---|
| `engine/hs.py` | `classify_hs(f, parse_error, rule)`。`rule="v2"` で新しい規則（規則番号 `rule_no` を返す。印は付けない）。`"v1"` は従来どおり（再生用）。規則の表 `HS_RULE_V2` |
| `engine/config.py` | `hs_rule: "v2"` を追加、rule_version を v1.5-dev.6 に、`v1.5` の別名も dev.6 に。dev.5 以前ではキーを外す（config_hash は変わらない） |
| `engine/core.py` | 設定の `hs_rule` で HS を決める。DECISION に `hs_reason`・`hs_rule_no`・`hs_features` |
| `engine/models.py` | `Decision` に上の 3 項目 |
| `engine/export.py` | 判定の表の列に上の 3 項目 |
| `engine/policy.py` | P-A の追加条件から h2=0 を外す |
| `server/timeline.py` | 管理画面の時系列で、規則の版に合わせて HS の規則の表を出す |
| `server/compare_hs.py` | 新規。同じログを v1・v2 で再生し、HS が変わった質問の CSV と、判定状態・支援の種類・サイクル状態の変化の件数を出す |
| `docs/spec_v1.5.md` | §3（HS の規則）、§6（P-A の条件）、変更履歴 |
| `docs/state_estimation.md`・`docs/data_dictionary.md`・`README.md` | 規則・条件・DECISION の項目 |

## 直した既存テストと理由

| テスト | 直した内容 | 理由 |
|---|---|---|
| `test_features.py::test_hs_rules` | `classify_hs(..., "v1")` と明示 | 規則 v1 のテスト（再生用に残す規則）。v2 は新しいテストで確かめる |
| `test_server.py::test_apply_variation_support_run_and_grading` | エンジンの設定に `hs_rule="v1"` を指定 | h4 だけの質問で C-A の場面を作っていたが、v2 では A になり C-A にならない。このテストが確かめるのは自力応用の支援の実行と採点なので、場面の作り方だけ v1 にした |
| `test_acceptance_v14.py::test_v13_rule_version_reproduces_previous_config` | 比べるときに除くキーに `hs_rule` を追加 | 「サイクル状態の RU の規則は v1.4 と同じ」を確かめるテスト。HS の規則は意図して変えた |
| `test_engine_v12.py::test_version_bumped` | v1.5-dev.6 | 版を上げたため |
| `test_consecutive_support.py::test_config_keys_and_old_versions` | 版の確認を「dev.5 以降」にし、dev.5 の設定に連続介入のキーがあることを確かめる | 版を上げたため |

## 追加したテスト（`tests/test_hs_rule_v2.py`、23 件、すべて通過）

| 内容 | 結果 |
|---|---|
| 指示の表の 8 つの質問の例（h1〜h4 の組） | すべて期待どおり（C・A・A・A・A・P・P・C）。規則番号も一致。印は付かない |
| 根拠の箇所が欠けている（h1〜h4 それぞれ）・出力が読めない | 保留（規則 1） |
| 規則 v1 も再生用に残っている | h4 だけ → C、h1+h3 → C と印。未知の規則名はエラー |
| 設定と版 | dev.6 は `hs_rule="v2"`、dev.5 にはキーがない |
| エンジン：DECISION とサイクルの記録 | h1+h3 の質問は A（rule3）、`hs_features` に h1〜h4、判定状態 A-P → 自己説明。サイクルにも印なし。dev.5 なら C-P → 動作予測・印あり |
| h4 だけ | C-P（動作予測）→ A-P（自己説明） |
| 仮説＋支援の形の指定（h3+h4、h1=0） | C のまま（rule2） |
| P-A：n−1 が D_adapt≧0.10 の Active | 質問の具体化（送信前） |
| P-A：n−1 が Q だけの Active | condition_unmet |
| P-A は h2 を見ない | h2 の特徴がなくても、0 でも 1 でも、n−1 の条件だけで決まる |
| 集計スクリプト | HS が変わった質問の件数・遷移（C → A、C-P → A-P、predict_verify → self_explain）、質問文は先頭 50 字 |

## 予備実験の記録での確認（3）

2026-12-22 11:53 に管理画面で書き出した zip（研究者の PC の ダウンロード フォルダ。リポジトリには入れていない）を、手元で両方の規則で再生した：

```bash
python -m server.compare_hs --zip ~/Downloads/aisup_export_<数字>.zip --csv data/hs_changed.csv
```

| 項目 | 結果 |
|---|---|
| 参加者（負荷試験を除く） | 10 人 |
| 新しい質問（確認の質問を除く） | 49 件 |
| HS が変わった質問 | **1 件**（2%） |
| HS の遷移 | C → A：1 件（h2=1・h4=1・h1=0・h3=0。支援の形の指定と具体的な箇所があり、仮説はない質問） |
| 判定状態の遷移 | C-C → A-C：1 件 |
| 支援の種類の遷移 | 変化なし（一律群の参加者だったため両方とも Trace-and-Predict。適応群でも C-C・A-C とも非介入） |
| サイクル状態が変わったサイクル | 0 件（そのサイクルは RU が保留で、どちらも Pending） |
| 仮説＋完成コード（h1=1 かつ h3=1）の質問 | 0 件 |

- 予備実験の記録では、規則の変更で実際に出る支援が変わった機会はなかった。h4 だけ・h1 と h3 の併存はどちらも少ない。
- HS が変わった質問の一覧は `data/hs_changed.csv`（質問文は先頭 50 字。研究者の PC だけ。コミットしない）。質問文は参加者のデータなので、この REPORT には載せない。
- 集計スクリプトの「支援の種類」は、一律群では「出した支援（適応群ならの支援）」と表示する（最初の実行で一律群が outcome の名前だけになっていたので直した）。

## 迷った点と判断

1. **規則番号の振り方**：指示の表どおり 1 保留・2 C・3 A・4 P。v1 の記録にも同じ並び（保留 1・C 2・A 3・P 4）で振った（`HSResult.rule_no`）。記録には v1.5-dev.6 から残る。
2. **「h1〜h4 の値を記録に残す」**：サイクルの記録には前から `hs_features` があったが、DECISION には `hs_now` だけだった。DECISION にも `hs_features`・`hs_reason`・`hs_rule_no` を加えた。
3. **人手確認の印**：v2 では付けない（`hs_conflict` は False）。サイクルの表の列 `hs_conflict` は、過去の版の再生のために残した。
4. **P-A の h2=0**：外しても判定は変わらない（v1・v2 とも、HS=P なら h2=0）。そのため設定のキーにはせず、コードから外した。旧規則（window2_cooldown）の同じ条件は再生比較用なので残した。
5. **予備実験のログの扱い**：サーバでスクリプトを動かすには新しい規則のコードをサーバに入れる必要があり、そうすると本番の判定も v2 に変わる。サーバに入れる前に確かめられるよう、書き出した zip を手元で読む方法にした。
6. **特徴の読み取りのプロンプト**：指示どおり変えていない（features-v6 のまま）。
