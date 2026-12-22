# 報告：練習の最後のサイクルを主演習の判定に使うのをやめる

- ブランチ：`feature/no-practice-carryover`（`feature/hs-rule-v2` の e83ec10 から分岐。main と feature/azure にはマージしていない）
- rule_version：`v1.5-dev.6` → **`v1.5-dev.7`**（config_hash `cd2173e8f2776bb4` → `628b618e3b01a58a`）
- テスト：**510 件すべて通過**（変更前は 500 件。追加 10 件、削除 0 件）

## 実装前に確かめたこと（練習からの引き継ぎの場所）

| 場所 | 内容 |
|---|---|
| `engine/config.py` | `policy.prev_cycle_carryover = {"main": "intro"}`（v1.5-dev.5 で追加） |
| `engine/core.py` の `_decide_hs_ru` | 同じフェーズに完了サイクルがなく、設定に引き継ぎ元のフェーズがあれば、そのフェーズの最後のサイクルを n−1 にし、`prev_cycle_source="practice_carryover"` |
| `server/session.py` | 引き継いだ判定では、支援問題の組み立てに学習者のプログラムを使わない |
| `server/timeline.py` | 管理画面の時系列で「・練習から」と表示 |

## 変更したファイル

| ファイル | 変更 |
|---|---|
| `engine/config.py` | rule_version を v1.5-dev.7 に、`v1.5` の別名も dev.7 に。`policy.prev_cycle_carryover` を `{}`（引き継がない）に。`config_for_rule_version("v1.5-dev.5" / "v1.5-dev.6")` では `{"main": "intro"}` に戻す（dev.5・dev.6 の config_hash は変わらない） |
| `engine/core.py`・`engine/models.py` | 説明の書き直しだけ。引き継ぎの分岐は、dev.5・dev.6 の記録を当時の規則で再生するために残した（dev.7 の設定では通らない） |
| `docs/spec_v1.5.md` | §5.2 手順1の first_in_phase、§5.5 の経緯、§5.6 の記録の項目、受け入れ条件、変更履歴 |
| `docs/state_estimation.md`・`docs/data_dictionary.md`・`README.md` | 判定の手順・例・項目の説明から引き継ぎを外し、2026-12-22 の決定の節を追加 |
| `tests/…` | 下記 |

- DECISION の `prev_cycle_source` は**残した**。dev.7 では `same_phase`（n−1 がなければ null）だけになる。分析用の表は今の規則で再生した判定から作るので、過去の記録に `practice_carryover` があっても列の値が増えるだけで、集計は壊れない（テストで確認）。
- 練習の終了時にサイクルを確定して RU を計算・記録する処理は変えていない（分析用。判定には使わない）。

## 直した・削除したテストとその理由

削除したテストはない。引き継ぎを確かめるテストは「dev.6 の記録の再生」として残し、引き継ぎを手段に使っていたテストは作り方を変えた。

| テスト | どうしたか | 理由 |
|---|---|---|
| `test_consecutive_support.py::test_practice_carryover_supports_from_first_question`（両群）・`…_uniform_matches_adaptive_opportunities`・`…_unknown_ru_is_pending`・`test_practice_client_gap_at_close_makes_carryover_pending`・`test_practice_cycle_closed_by_phase_end_only` | dev.6 の設定（`DEV6`）で再生するように変更。期待値は同じ | 引き継ぎそのもののテスト。dev.5・dev.6 の記録を当時の規則で再生できることを確かめるために残す |
| `test_consecutive_support.py::test_carryover_is_only_from_practice_to_main` | dev.6 の設定で確かめ、dev.7 の設定が `{}` であることを追加 | 同上 |
| `test_consecutive_support.py::test_server_carryover_does_not_use_learner_program` | サーバのエンジンの設定を dev.6 にして実行 | 引き継いだ判定で支援問題に学習者のプログラムを使わない分岐（`server/session.py`）は残っているので、その版の条件で確かめる |
| `test_consecutive_support.py` の上限・支援の直後のテスト 7 件（`test_same_task_second_answer_seeking_is_cap_reached`（両群）・`test_cap_counts_only_shown_supports_no_intervention_first`・`test_infeasible_does_not_count_toward_cap`・`test_clarify_question_counts_toward_cap`・`test_after_supported_cycle_is_judged_with_prev_supported`・`test_replay_reproduces_same_decisions`） | 判定できる 1 問目を、練習からの引き継ぎではなく、主課題の別の課題（m0）で 1 問目（first_in_phase）を済ませて作るように変更。`test_replay_reproduces_same_decisions` の理由の並びの先頭は support_disabled_phase → first_in_phase | 上限・支援の直後の規則（残す変更）を確かめるテストで、引き継ぎは場面を作る手段にすぎなかったため |
| `test_decision_state.py::test_10_across_tasks_but_not_across_phases` | dev.7 では練習 → 主課題をまたがず first_in_phase。dev.6 では引き継ぐことも確かめる | 規則を変えたため（v1.5-dev.4 までの期待値に戻った） |
| `test_engine_v12.py::test_version_bumped` | v1.5-dev.7 | 版を上げたため |
| `test_hs_rule_v2.py::test_config_and_versions` | 版の確認を「dev.6 以降」にし、dev.6 の設定も HS の規則 v2 であることを確かめる | 版を上げたため |

## 追加したテスト（`tests/test_no_practice_carryover.py`、10 件、すべて通過）

| 場合 | 結果 |
|---|---|
| 練習で AI を使い最後のサイクルが RU=P、主課題の 1 問目で答えを求める（両群） | first_in_phase（prev_cycle_id・prev_cycle_source・ru_prev は null）。練習のサイクルは確定して RU=P が記録されている。dev.6 の再生では引き継ぐ |
| 主課題の 2 問目（1 問目のサイクルが RU=P）で答えを求める（両群） | 判定する。n−1 は主課題 1 問目のサイクル（same_phase）、P-P → 適応群は問題の分解、一律群は Trace-and-Predict（適応群なら分解） |
| 練習で AI を使わない場合の主課題の 1 問目 | first_in_phase |
| すべての判定で n−1 は同じフェーズ | 練習・主課題・後続課題をまたぐ記録で、n−1 のサイクルのフェーズが判定のフェーズと一致し、prev_cycle_source は same_phase か null |
| 同じ記録を再生する | 2 回の再生と逐次の処理で同じ判定・同じ理由 |
| 連続介入・上限の設定は残る | exclude_prev_intervened=false、max_supports_per_task=1 |
| サーバ：練習の後の主課題の 1 問目 | 支援なし、DECISION は first_in_phase・rule_version v1.5-dev.7、保存した判定と再生が一致 |
| 過去の記録（practice_carryover を含む） | dev.6 で再生すると practice_carryover が判定の表の列に入り、同じログを dev.7 で再生しても壊れない |

## 練習の段階の画面・説明の文言（変更していない。研究者の確認用）

| 場所 | 文言 |
|---|---|
| 練習の課題の題（`tasks/intro_sum.json` の title。課題の画面の上部） | 【練習】配列の合計と最大値を求める関数 |
| 練習の課題の説明（同 description。課題の画面の「課題」欄） | 関数 `sum_array` と `max_array` を完成させてください。どちらも配列 a（要素数 n）を受け取り、`sum_array` は要素の合計を、`max_array` は要素の最大値を返します。**この課題は学習環境と AI チャットに慣れるための練習です。わからないことは AI に質問してかまいません。**（以下、入力の範囲・入力例・出力例） |
| 参加者への説明（`instruments/consent.md`。同意の画面） | 短いテスト → 練習 → 課題 → 課題 → 短いテスト → アンケート の順に進みます。 |
| 同上 | **練習と課題は、AI を使えるプログラミング環境で進めます。** AI に質問しながら、プログラムを書いて実行できます。 |
| 同上 | **最後に、AI を使わずに自分だけで解くテストがあります**（プログラムを書く問題もあります。最初のテストも AI は使えません）。練習と課題は、そのテストを自分で解けるようになるための学習の時間です。 |
| 同意の画面の「この学習でやること」（`web/index.html`） | 2. 練習・課題（**AI あり**）：この画面の AI に質問しながら、C 言語のプログラムを書いて学びます。 |
| 同上 | 練習・課題は、**最後のテストを AI なしで自分で解けるようになるための学習の時間**です。 |
| ログイン後の開始画面（`web/login.js`） | 練習と課題では AI を使えますが、最後に AI を使わずに自分だけで解くテストがあります。 |
| 管理画面の使い方（研究者向け。`web/admin.html`） | 参加者は、同意 → 環境確認 → 履修状況 → 事前テスト → 練習 → 課題 → 課題（後半）→ 事後テスト → アンケートと自動で進みます。 |

- 練習の段階だけに出る専用の画面はなく、課題の画面（エディタ・AI チャット）の題と説明で練習と分かる形になっている。
- 確認していただきたい点：課題の説明では「慣れるための練習」と書いている一方、同意の画面では「練習・課題は、最後のテストを AI なしで解けるようになるための学習の時間」と、練習も学習の時間に含めている。判定には練習を使わなくなったので、どちらの言い方にそろえるかを研究者が決める。
