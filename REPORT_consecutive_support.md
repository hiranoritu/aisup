# 報告：支援の直後の除外をやめる／演習問題ごとの上限を1回にする／練習の最後のサイクルを主演習の最初の判定に使う

- ブランチ：`feature/consecutive-support`（`feature/azure` の 5f56ae2 から分岐。main にはマージしていない）
- rule_version：`v1.5-dev.4` → **`v1.5-dev.5`**（config_hash `a33f106c847ba75b` → `7ff90d7ec86c6f86`）
- テスト：**467 件すべて通過**（変更前は 447 件。追加 20 件）

## 実装前に確かめたこと

| 項目 | 場所・動作 |
|---|---|
| prev_intervened・max_supports_per_task・first_in_phase の判定 | `engine/core.py` の `_decide_hs_ru`（手順1の if の連鎖）。上限の数え方は `_on_support_shown` の `_shown_by_task`（課題ごとの SUPPORT_SHOWN の数。SUPPORT_INFEASIBLE は数えない）。既定値は `engine/config.py` の `policy` |
| 段階の終了時のサイクルの確定 | サーバは段階の終了（完了・時間切れ・管理者）で `_end_phase` → TASK_END → PHASE_END を出す。期限切れでも同じ順。エンジンは TASK_END（または PHASE_END だけでも）で `_close` を呼び、`compute_ru` で RU を計算して確定する。CLIENT_GAP・snapshot_mismatch があれば `gap` で RU は Unknown。**処理はすでにあった**ので追加していない（テストで確認） |
| 前提にしていた既存テスト | `tests/test_decision_state.py`（6・10・12・サーバの流れ）、`tests/test_analysis_tables.py`（理由の並び・理由別の列）、`tests/test_engine_v12.py`（版の番号） |

## 変更したファイル

| ファイル | 変更 |
|---|---|
| `engine/config.py` | rule_version を v1.5-dev.5 に。`policy.max_supports_per_task` を 1 に。`policy.exclude_prev_intervened=False` と `policy.prev_cycle_carryover={"main": "intro"}` を追加。`config_for_rule_version("v1.5-dev.4")` 以前ではこれらを外し上限を None に戻す（dev.4 以前の config_hash は変わらない） |
| `engine/core.py` | `_decide_hs_ru`：同じフェーズに完了サイクルがなければ、引き継ぎ元のフェーズの最後のサイクルを n−1 に使う。`exclude_prev_intervened` が False なら prev_intervened の除外をしない。`prev_cycle_source`・`prev_supported` を記録 |
| `engine/models.py` | `Decision` に `prev_cycle_source`・`prev_supported` を追加 |
| `engine/export.py` | 判定の表の列に `prev_cycle_source`・`prev_supported` を追加。理由別の件数の列から `prev_intervened` を外す（過去の記録に残っていれば `reason_other`） |
| `server/session.py` | 練習から引き継いだ判定では、支援問題の組み立てに学習者のプログラムを使わない（`_rule_context` に n−1 の ID を渡さない） |
| `server/timeline.py` | 管理画面の時系列で、引き継いだ判定に「・練習から」と表示 |
| `docs/spec_v1.5.md` | §5.2 手順1・§5.5・§5.6・受け入れ条件・変更履歴 |
| `docs/state_estimation.md` | 判定の手順の表と例 |
| `docs/data_dictionary.md` | DECISION の `prev_cycle_id`・`prev_cycle_source`・`prev_supported`・`reason`、参加者の表の `reason_*` |
| `README.md` | 2026-12-17 の決定の節、サーバ・画面の約束、未決の設定 |
| `tests/…` | 下記 |

## 仕様の解釈で迷った点と判断

1. **「practice」の段階は、コード上は `intro`（導入の練習）**。設定は `prev_cycle_carryover={"main": "intro"}` とし、記録の値は指示どおり `practice_carryover` にした。
2. **n−1 がないとき（first_in_phase）の `prev_supported`** は 0 ではなく **null**。「直前のサイクルがない」のであって「支援を出さなかった」わけではないため。`prev_cycle_source` も null。
3. **引き継いだときの C-A の条件（過去に自分で組み込んだことがあるか）に使う履歴**は、練習の段階のサイクルにした。n−1 と同じ段階の履歴を見るという今の考え方に合わせた。
4. **引き継ぎは確認の質問（followup）には使わない**。followup は判定の機会ではないので、もとから n−1 を探さない。
5. **支援を出さない段階（練習・後続課題）の判定**は今までどおり `support_disabled_phase`。主課題から後続課題への引き継ぎは設定に入れていない。
6. **理由の優先順**：followup → support_disabled_phase → group_unset → off_task → first_in_phase → cap_reached。cap_reached でも判定状態（`decision_cell`）は記録する（今までの cap_reached と同じ）。
7. **ルールの切り替えは設定で行う**（CLAUDE.md の方針）。`exclude_prev_intervened` がない設定（dev.4 まで）は除外ありとして動くので、過去の記録は当時の規則でも再生できる。
8. **支援問題の組み立て**：主課題の課題の開始でエディタの文字の由来は作り直されるので、練習のサイクルの AI 由来の文字はもともと残らない。それでも意図をはっきりさせるため、引き継いだ判定では n−1 の ID を組み立てに渡さないようにした。その結果、AI の回答 → 予備問題の順に進む（テストでは予備問題 `source=bank` になった）。

## 直した既存テストと理由

| テスト | 直した内容 | 理由 |
|---|---|---|
| `test_decision_state.py::test_6_after_intervention_skip_one_then_use_fresh_evidence` | dev.4 の設定（`DEV4`）で再生する | prev_intervened は dev.4 までの規則。dev.5 の動きは新しいテストで確かめる |
| `test_decision_state.py::test_10_across_tasks_but_not_across_phases` | 練習 → 主課題は引き継いで P-P → 分解になることを確かめる。dev.4 では first_in_phase のままであることも確かめる | 練習の最後のサイクルを使うようにしたため |
| `test_decision_state.py::test_12_cap_per_task`（両群） | 既定の設定で、質問3・4 が cap_reached になる。既定の上限が 1 であること、dev.4 では None で質問3 が prev_intervened であることを確かめる | 既定の上限を 1 にし、prev_intervened をやめたため |
| `test_decision_state.py::test_server_second_question_pre_send_and_post_response` | 質問の明確化の後の質問は cap_reached で、`prev_supported=1` | 同じ課題で明確化を 1 回出しているため（dev.4 では prev_intervened） |
| `test_analysis_tables.py::test_tables_rows_and_units` | 3 番目の理由を prev_intervened から cap_reached に | 同じ課題（main_swap）で支援を出した後の質問のため |
| `test_analysis_tables.py::test_participant_table_values` | `reason_prev_intervened` を `reason_cap_reached` に。`reason_prev_intervened` の列がないことも確かめる | 理由別の列を変えたため |
| `test_engine_v12.py::test_version_bumped` | v1.5-dev.5 | 版を上げたため |

## 追加したテスト（`tests/test_consecutive_support.py`、20 件、すべて通過）

| 場合 | 結果 |
|---|---|
| 練習で AI を使わず、主課題の 4 課題で 1 回ずつ答えを求める質問（両群） | 1 問目 first_in_phase、2〜4 問目は介入（適応群 P-P → 分解、一律群 Trace-and-Predict）。dev.4 では 3 問目が prev_intervened になることも確認。判定の機会は両群で一致 |
| 練習の最後のサイクルが RU=P、主課題の 4 課題で 1 回ずつ（両群） | 1 問目から介入（practice_carryover、prev_cycle_id=c1）。2〜4 問目も介入。一律群の shadow は分解。判定の機会は両群で一致 |
| 練習の判定そのもの | support_disabled_phase のまま |
| 練習の最後のサイクルの RU が保留（コードのない回答） | 主課題の 1 問目は pending_ru で介入しない |
| 練習の最後のサイクルに CLIENT_GAP | 確定時に RU=Unknown → 1 問目は pending_ru |
| 練習が PHASE_END だけで終わる（時間切れ） | サイクルを phase_end で確定して RU=P、主課題の 1 問目に引き継ぐ |
| 主課題 → 後続課題 | 引き継がない（support_disabled_phase、prev_cycle_id=null） |
| 同じ課題で答えを求める質問を 2 回（両群） | 1 回目は介入、2 回目は cap_reached（prev_supported=1、判定状態 P-P は記録） |
| 同じ課題で 1 回目は A-A（非介入）、2 回目は P-P | 2 回目は介入（上限は表示した支援だけを数える） |
| 支援が実施不能だった課題でもう一度質問 | 上限に数えず判定（candidate → 分解、prev_supported=0） |
| 質問の明確化（P-A）を出した課題で別の質問 | cap_reached |
| 支援を出したサイクルの後の質問（次の課題） | 判定する。prev_supported=1 |
| 設定の値と dev.4 の設定 | 上限 1・除外なし・版 dev.5。dev.4 では新しいキーがなく上限 None |
| 同じ記録を再生 | 2 回の再生と逐次の処理で、判定・理由・支援が同じ |
| サーバ：練習から引き継いだときの支援問題の組み立て | 組み立ての材料に学習者のプログラムの行が渡らない（learner_ai_lines=None）。予備問題から組み立てる。保存した DECISION と再生が一致 |

## 本番・テストサーバへの影響

- 今動いているテストサーバ（feature/azure）には、まだ入れていない。入れると、それ以降の判定は dev.5 の規則になる。それより前の記録も、管理画面の分析用の表では今の規則（dev.5）で再生される。当時の規則で比べたいときは `config_for_rule_version("v1.5-dev.4")` で再生する。
