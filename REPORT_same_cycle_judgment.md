# 報告：判定を「同じサイクルの HS × RU」に変える

- ブランチ：`feature/same-cycle-judgment`（指示では feature/no-practice-carryover からだが、その後の修正（v1.5-dev.8・コピーボタン・features-v7）を含む `feature/pilot-fixes`＝今の `feature/azure` の 3fea46c から分岐した。no-practice-carryover の変更はすべて含まれている）
- rule_version：**`v3-same-cycle`**（config_hash `b4029d0adb63bfda`。v1.5-dev.8 以前の版の config_hash は変わらない）
- テスト：**570 件すべて通過**（変更前は 519 件。追加 51 件、削除 0 件）。rule_version は 2026-12-24 の追記で v3.1-same-cycle

## 0. 現状の調査

### 0-1. 判定を起動している箇所
- 画面の送信 → `server/session.py` の `submit_prompt` → `_submit_prompt`：PROMPT_DRAFT_SUBMIT を保存 → 質問の特徴を LLM で読み取り（`server/features.py`）→ PROMPT_FEATURES を保存してエンジンに渡す。
- エンジン：`engine/core.py` の `_on_prompt_features`。新しい質問なら開いているサイクル（n−1）を閉じ（`_close`、理由 `next_question`）、新しいサイクル n を開いてから `_decide_hs_ru` で HS(n)×RU(n−1) を判定する。追加の質問でも DECISION（reason=followup）を 1 件残す。
- 判定の結果に従い、`_submit_prompt` が送信前の支援（P-A の質問の明確化。AI に送る前）か、回答後の支援（AI の回答を表示してから、その回答で支援問題を組み立てる）を出す。**判定は新しい質問の送信時だけで、提出・課題の終了・時間切れでは判定しない。**

### 0-2. サイクルの区切り
- `engine/core.py` の `_on_prompt_features`：開いているサイクルがない・課題が違う → 新しい質問。特徴の読み取りに失敗 → 追加の質問（印 `followup_undetermined`）。`is_followup=1` → 追加。`followup_confidence < 0.70`（`thresholds.followup_confidence_min`）→ 追加（印 `followup_low_confidence`）。それ以外 → 新しい質問。
- プロンプト：`prompts/prompt_features.md`（features-v7）の `is_followup`「直前のAI回答の内容、または直前と同じ問題についての追加・確認の質問である」と `followup_confidence`。同じ呼び出しで h1〜h4・asks_about_answer・off_task も読む。根拠（生出力）は LLM_CALL と PROMPT_FEATURES に保存している。
- サイクルを閉じる時点：次の新しい質問（`next_question`）、課題の開始（`task_start`）、課題の終了（`task_end`）、フェーズの終了（`phase_end`）、ログの末尾（`log_end`。再生時）。**提出（TASK_SUBMIT）ではサイクルを閉じない。** サイクルは課題をまたがない（TASK_START・TASK_END で閉じる）。
- off_task：v1.5-dev.2 から、判定では判定機会なし（reason=off_task）だが、**サイクルは普通の新しい質問と同じく始まる**（「始めも終えもしない」扱いにはなっていない）。

### 0-3. RU の特徴量の計算
- `engine/ru.py` の `compute_ru(oc, end_doc, cfg, analyzer)`。サイクルを閉じるときに、そのサイクルの記録（`OpenCycle`：質問・AI の回答・編集・実行・コンパイル失敗など。支援中のものは除く）と、閉じた時点のエディタの内容から計算する。
- **AI のコードブロックとの対応**：サイクル中の AI の回答から C のコードブロックを全部取り出し（`extract_c_blocks`）、閉じた時点のコードとトークンの重なりで対応付け（`map_block`、重なり ≧ `map_min_overlap` 0.30）、**重なりが最大の 1 ブロックだけ**を使う。D・D_adapt・D_norm・S・C・I はこの 1 ブロックとの対応で計算する（コピー・貼り付けの記録で「使ったブロック」を決めてはいない）。
- C：対象範囲のうちこのサイクルで入力・変更され、終了時点で残るトークン（分母）中の AI 由来（貼り付け ai・写し ai_transcribed）。AI 由来が 20 トークン未満なら規則3を当てはめない（`c_min_ai_tokens`）。
- D_adapt：上の 1 ブロックとの変更率（組み込みのための変更を除く）。dev.8 から、サイクル中に編集が 1 つもなければ D・D_adapt・S は Unknown。
- S：同じ 1 ブロックとの構造差分（Tree-sitter）。
- Q：追加の質問のどれかで asks_about_answer=1。
- T・T_test：サイクル内の実行の（コードのハッシュ, 入力）の種類数（T_test は実際に動いた実行だけ）。
- E（`_compute_E`）：② 異なる入力 2 種類以上で実行 → 編集 → 前の入力で再実行、または ① h3=1 の質問 → その後の編集 → 実行。サイクル内の操作だけを見る。
- I：対応付けたブロックについて、新規作成・手入力 80% 以上・構造類似度 0.70 未満・実行 1 回以上。
- 規則（上から）：C＝E=1 かつ（T_test≥2 または I=1）／A＝D_adapt≥0.10・S=1・Q=1 のどれか／P＝C≥0.80 かつ D_adapt<0.10（かつ AI 由来≥20）、または「そのまま採用」の記録（adopt_unchanged。画面にボタンはない）／それ以外は保留。

### 0-4. 「提出・採点」と「次の問題へ」
- **別の操作・別のイベント**。「提出して採点」ボタン → `POST /api/task/submit` → `_task_submit`：サンドボックスで採点し、TASK_SUBMIT（結果・正誤・ポインタの書き方の確認）を記録して、その場で正誤を返し画面に表示する。合格するまで何度でも提出できる。
- 合格すると「次の課題へ」ボタンが出る → `POST /api/task/next` → TASK_END（reason=completed）→ 次の TASK_START（最後なら PHASE_END）。合格前は進めない。
- そのため「次の問題へ」の時点では、必ずその前に合格した提出がある。

### 0-5. 支援の対象コードを選ぶ処理
- `server/support_build.py` の `RuleSupportBuilder._sources`（自己説明・動作予測・Trace-and-Predict）：(1) learner_program＝**直前のサイクル（RU(n−1) を判定したサイクル）で AI 由来と判定された文字が今もエディタにあれば**、学習者の今のプログラム全体（自己説明はその行に限る）→ (2) ai_response＝**今回の質問への AI 回答**のコード（関数だけなら課題の枠に組み込む）→ (3) 問題バンクの予備問題（fallback）。
- 問題の分解・自力応用：問題バンクから（`_from_bank_decompose`・`_from_bank_apply`）。

### 0-6. 条件付き支援の追加条件
- `engine/policy.py` の `choose_by_decision_state`。P-A：n−1 で D/D_adapt/S による Active（改名だけは除く）。C-A：n−1 で D/S があり、n−1 の E=0、**同じフェーズで I=1 が一度もない**（history 全体）。満たさなければ outcome=infeasible・SUPPORT_INFEASIBLE（condition_unmet）。

### 0-7. 一律支援群
- 判定機会は適応群と同じ（手順1）。機会があれば判定状態によらず（保留でも）Trace-and-Predict（回答後）を出し、適応群なら選んだ支援を `shadow_support_type` に記録。
- 対象コードは 0-5 と同じ優先順位。組み立てられなければ予備問題（predict_fallback）を使い、予備問題もなければ実施不能（SUPPORT_INFEASIBLE）。**既定はすでに「予備問題を使う」。**

### 0-8. 後続演習の E
- E はサイクルの特徴量としてだけ計算している（0-3）。**AI に質問しない参加者にはサイクルがないので、E は計算されない。** 分析用の表にも、課題ごとの E はない。→ 8 の変更が必要。

## 実装の前に確認したこと（研究者の回答）

| 質問 | 回答 |
|---|---|
| D_adapt・S・I に使う「このサイクルで使った AI のコードブロック」 | 由来の記録（貼り付けの source・写しの検出）で特定したブロック＋トークンの重なりが 0.30 以上のブロック。その中で D_adapt は最大値 |
| 新しい質問で前のサイクルの支援を出したときの下書き | 入力欄に残し、支援の後に本人が送る（送り直しでは判定しない） |
| 規則3の「そのまま採用」（adopt_unchanged）による P | 外す |

## 変更したファイル

| ファイル | 変更 |
|---|---|
| `engine/config.py` | rule_version を v3-same-cycle に、`policy.decision_rule="same_cycle"`。別名 `v3`。v1.x の版では `hs_now_ru_prev` に戻す |
| `engine/core.py` | `_prompt_same_cycle`（新しい質問で前のサイクルを閉じて判定・追加の質問・off_task はサイクルを始めも終えもしない）、`_judge`（同じサイクルの HS×RU。理由・上限・一律群・legacy_shadow）、`_close_and_judge`（TASK_SUBMIT_REQUEST・TASK_NEXT_REQUEST）、TASK_END・PHASE_END（時間切れは timeout）、`_on_prompt_held`、サイクルの HS＝質問のうち最も深い段階（`prompts_detail` に質問ごとの内訳）、貼り付けの記録から使ったブロックを集める、課題ごとの E（`task_E`） |
| `engine/ru_cycle.py` | 新規。v3 の RU（使ったブロックごとの D_adapt の最大・S と I は一度でも 1・C_copy はコード全体のこのサイクルの変更・規則3から adopt_unchanged を外す） |
| `engine/policy.py` | `choose_same_cycle`（条件付き支援の条件を同じサイクルの (D_adapt≥0.10 または S=1) かつ E=0 かつ I=0 に。condition_unknown） |
| `engine/models.py` | Decision に trigger・trigger_event_id・hs_cycle・ru_cycle・legacy_shadow。CycleResult に prompts_detail・response_ids・hs_first |
| `engine/events.py` | TASK_SUBMIT_REQUEST・TASK_NEXT_REQUEST・PROMPT_HELD |
| `engine/export.py` | 判定・サイクルの表の列、理由別の件数の列、課題ごとの E |
| `server/session.py` | 判定のたびに DECISION を記録（再起動時の再生では記録し直さない）、新しい質問・提出・次の課題へで判定して支援を先に出す（`_build_cycle_support`・`_emit_cycle_support`）、質問の具体化（振り返り）の回答、支援の後の編集・実行に `after_support` |
| `server/settings.py` | `support.reflect_question`・`support.decompose_question` |
| `server/analysis.py` | 参加者の表に `<課題>_E` |
| `server/timeline.py` | 管理画面の時系列に v3 の判定を表示 |
| `web/app.js` | 質問を保留したときは入力欄を消さない、きっかけごとの説明、振り返りの画面 |
| `docs/state_estimation.md`・`docs/spec_v1.5.md`・`docs/data_dictionary.md`・`README.md` | 判定の手順など |
| `tests/…` | 下記 |

## 直した・削除したテストとその理由

削除したテストはない。既存のテストは v1.5（HS(n)×RU(n−1)）の動きを確かめるものなので、**v1.5-dev.8 の設定（`LEGACY`）で動かすように変えた**（期待値は同じ）。v1.5 系の記録を当時の規則で再生できることの確認として残す。

| テスト | 直した内容 | 理由 |
|---|---|---|
| `tests/server_helpers.py` の `make_app` | エンジンの設定の既定を v1.5-dev.8 に | 既存のサーバのテストは v1.5 の流れ（送信前・回答後の支援）を確かめるもの |
| `tests/builder.py` | `LEGACY`（v1.5-dev.8）を追加 | 同上 |
| `test_acceptance`・`test_c_cycle_changed`・`test_consecutive_support`・`test_decision_state`・`test_engine_v12`・`test_features`・`test_hs_rule_v2`・`test_labeling`・`test_no_practice_carryover`・`test_pilot_fixes`・`test_structure_ts`・`test_transcribe` | `replay(log.events)`・`make_config()`・`Engine()` を `LEGACY` に | 既定の設定が v3 になったため。これらは v1.5 の RU・判定の規則を確かめるテスト |
| `test_labeling.py::test_cli_refuses_to_overwrite` | 実験時の設定（LEGACY）を `--engine-config` で渡す | 記録の版と今の版が違うと、作業用ツールが（正しく）止まるため |
| `test_server_v12.py::test_reopen_and_restart_resume_same_phase_code_and_judgment` | 再起動後の App にも同じエンジンの設定を渡す | 同上 |
| `test_acceptance_v14.py::test_v13_rule_version_reproduces_previous_config` | `v1.5` の別名は v1.5-dev.8、既定は same_cycle | 既定の版を上げたため |
| `test_engine_v12.py::test_version_bumped` | v3-same-cycle | 同上 |

## 追加したテスト（33 件、すべて通過）

`tests/test_same_cycle.py`（エンジン、25 件）：指示の「9. テスト」の表のうちエンジンで確かめるもの（提出で P-P → 問題の分解／支援の後の再提出は判定しない／確認＋複数の入力で検証 → RU=C → none_by_state／仮説と検証の後に貼っても C／Q だけの A → P-A は condition_unmet／D_adapt≥0.10・E=0・I=0 → 振り返り／仮説＋編集・E=0・I=0 → 自力応用／E=1・T<2 → condition_unmet／condition_unknown／新しい質問で前のサイクルを判定（legacy_shadow）／PROMPT_HELD と送り直し／cap_reached／保留は上限に数えない／読むだけ → hold_ru／一律群は保留でも Trace-and-Predict・機会は両群同じ／時間切れ → timeout／練習は支援なし／主課題の最初のサイクルも判定／サイクルの HS は最も深い質問／off_task はサイクルを始めも終えもしない／後続課題の E（AI に質問しない参加者）／再生の再現性／D_adapt は使ったブロックの最大）。

`tests/test_same_cycle_server.py`（サーバ、8 件）：提出で採点の前に問題の分解 → 再提出で採点（DECISION は 1 件、再生と一致）／新しい質問を保留して支援 → 送り直しで AI に送る（判定は 1 件、再生と一致）／振り返りの回答は AI に送らない／condition_unmet は SUPPORT_INFEASIBLE を記録して採点に進む／次の課題へで判定 → もう一度押すと進む／一律群は提出で Trace-and-Predict（shadow は分解）／支援の後の編集・実行に after_support／再起動で DECISION を記録し直さない。

## 画面の文言

- **質問の具体化（振り返り）**：題「質問の具体化（振り返り）」。「このやり取りで最初に送った質問:」（元の質問）／問い「何が分からなかったのかが伝わるように書き直すとしたら、どのような質問になりますか？」／入力欄の案内「書き直した質問（AI には送られません）」／ボタン「送信する」／送った後「書き直した質問を記録しました。次から質問するときの参考にしてください。」
- **問題の分解の問いかけ**（案）：「今使ったコードは、どのような手順でできていますか。正しい手順の並びを選んでください。」（選択肢は問題バンクのまま。バンクの元の問いは記録 `bank_question` に残す）
- **提出時に支援が出るとき**：「採点の前に、いまのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。解き終えると課題の画面に戻ります。もう一度「提出して採点」を押すと採点します（コードを直さずにそのまま提出してもかまいません）。」
- **新しい質問のとき**：「質問を送る前に、さっきのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。解き終えると課題の画面に戻ります。書いた質問は入力欄に残っているので、そのまま送れます。」
- **次の課題へのとき**：「次の課題に進む前に、いまのやり取りについての確認の問題が 1 問出ました。この問題も学習の一部です。解き終えたら、もう一度「次の課題へ」を押してください。」

## この指示どおりにできなかった点・判断に迷った点

1. **ブランチ**：指示の feature/no-practice-carryover ではなく、その後の修正を含む feature/pilot-fixes（＝今の feature/azure）から分岐した。
2. **off_task**：指示では「今の扱いを維持」だが、0-2 のとおり今はサイクルを始めていた。指示の意図（始めも終えもしない）に合わせて変えた。その質問への回答もサイクルに入れない。
3. **「次の問題へ」**：今は合格した提出の後にしか押せないので、そのときサイクルは提出で閉じている。合格の後に質問してから押した場合だけ、移る前に判定する（支援を出したら移らず、もう一度押すと移る）。
4. **問題の分解の問いかけ**：問題バンクの問題は課題ごとの文面（例：「swap_value では入れ替わらない理由を確かめ…」）で、選択肢もそれに合わせてある。問いだけを共通の文言に差し替えたので、問題によっては問いと選択肢が少し合わない（swap-dec-2 など）。バンクの問題ごとに見直すか、元の問いを続けて出すかを決めてほしい。
5. **legacy_shadow**：旧方式は新しい質問の送信時にしか判定しなかったので、新しい質問がきっかけの判定にだけ記録する（提出・時間切れでは null）。
6. **判定の時刻**：DECISION の t はサイクルの終わりの時刻。
7. **旧方式の画面の流れ**（送信前の質問の明確化・回答後の支援）は、v1.5 の記録の再生とテストのためにコードに残した。本番（v3）では通らない。
8. **分析用の表**：判定の表・サイクルの表の列は足したが、回答ごとの表（`response_rows`）の hs_now は、v3 ではサイクルの HS になる（質問ごとの HS は `prompts_detail`）。分析の前に列の意味を見直す必要がある。
9. **画面はブラウザで確かめていない**（JS の文法の確認だけ）。
10. **予備実験の記録への影響**はまだ数えていない（v1.5-dev.8 の記録を v3 で再生して比べることはできる）。

## 2026-12-24 追記（研究者の回答と追加の確認）

| 項目 | 対応 |
|---|---|
| 問題の分解の問いかけ | 共通の導入文「今使ったコードを振り返って考えましょう。」の後に、問題バンクの問題ごとの元の問いを続けて出す（`support.decompose_intro`。元の問いは記録 `bank_question` にも残す） |
| off_task | 「サイクルを始めも終えもしない」で確定 |
| 分析用の表 | サイクルの HS を `hs_cycle`（サイクルの表・判定の表）、質問ごとの HS を `hs_question`（回答ごとの表）と `prompts_detail[].hs`（サイクルの表）に出す。v1.5 系の列（サイクルの `hs`・`state`、判定の `hs_now`・`ru_prev`、回答ごとの `hs_now`）は意味を変えない：サイクルの `hs`・`state` は v3 でも最初の質問の HS とそれ × RU、v3 の判定では `hs_now`・`ru_prev` は空。判定状態（`decision_cell`）は hs_cycle × RU |
| C_copy の分母 | **確認の結果、指示どおりだった（直していない）。** 分母は判定の時点のコードのトークンのうち、どれかの文字の由来がこのサイクルのもので、貼り付けた後に削除したトークンは判定の時点のコードにないので数えない。テスト `test_C_copy_denominator_counts_only_tokens_remaining_at_judgment` で確かめた |
| legacy_shadow | 提出・次の課題へがきっかけの判定に `reason="no_opportunity"` を記録する。時間切れ・中断がきっかけの判定も旧方式には機会がなかったので同じにした |

追加したテスト（3 件）：C_copy の分母、legacy_shadow の no_opportunity、回答ごとの表の hs_question・hs_cycle（v1.5 の記録では hs_now のまま）。

## 予備実験の記録の再生（v3）

集計スクリプト：`python -m server.compare_same_cycle --zip <zip> --csv data/v3_decisions.csv`。v1.5 の記録には v3 のきっかけの記録がないので、提出の直前に提出の要求を補い、記録に残る v1.5 の支援を除いて、v3 の判定で支援を出すところで支援を出したことにして数える（上限を v3 どおりに数えるため）。新しい質問での保留・送り直しは再現できない。CSV は data/ に置き、コミットしない。質問文は出さない。

**中間の結果（12-22 11:53 に書き出した zip。参加者 10 人、主課題の判定に入った 7 人）**：渡していただく新しい zip で集計し直してこの節を差し替える。

| 項目 | 主課題 |
|---|---|
| 判定（すべて判定の機会あり） | 29（提出 28・次の課題へ 1。新しい質問がきっかけの判定は 0） |
| 判定状態 | C-C 11・Pending 9・P-P 3・A-A 3・A-C 2・C-A 1 |
| 理由 | trace_predict 16（一律群）・hold_ru 7・none_by_state 6 |
| 支援 | 適応群 0、一律群 Trace-and-Predict 16（適応群なら問題の分解 3） |
| 旧方式と判定が変わった場面 | 29（すべて、旧方式には判定の機会がなかった提出・次の課題へ。新しい質問がきっかけで判定が変わった場面は 0） |

- 適応群（13 判定）は保留 7・C-C 5・A-A 1 で、支援は 0。保留の多くは、記録がまとめて入力されたもの（遮断のすり抜け）で RU が決まらないサイクル。
- 例（質問文なし）：P013（一律群）main_swap の提出：P-P → Trace-and-Predict（適応群なら問題の分解）、旧方式は機会なし。

## 2026-12-24 追記：E の定義などの変更（rule_version v3.1-same-cycle）

config_hash `906ad083e2ce6c3d`（v3-same-cycle は `b4029d0adb63bfda` のまま再生できる）。

| 指示 | 対応 |
|---|---|
| 1. E の仮説型 | 「h3=1 の質問 → 手入力の編集（貼り付け・写しは除く）→ その後、異なる入力 2 種類以上で実行」（`E_hyp_rule`）。再テスト型は変えない。課題ごとの E（後続課題）も同じ定義 |
| 2. 規則1 | E=1 → C。E が不明なら保留（`ru_rule1="E_only"`） |
| 3. 条件付き支援 | (D_adapt≥0.10 または S=1) かつ I=0。I（または D・S）が不明なら condition_unknown（`policy.conditional_rule`） |
| 4. c_min_ai_tokens | 20 のまま |
| 5-1. 関数単位の対応付けの重なり | 関数単位にも 0.30 を当てる。貼り付け・写しの記録で特定したブロックは除く（`map_overlap_function`） |
| 5-2. 断片の再解析 | 構文解析に失敗したら、両方を `void __fragment__(void) { … }` で囲んで再解析（`structure_wrap_fragments`）。**ただし Tree-sitter の C 文法は文だけの断片の多くをそのまま解析できる**（`int t = *a; *a = *b;` や `if`・`for`・`return` の文）。失敗するのは `}` が余るなどかっこの対応が崩れた断片で、それは囲んでも解析できない。そのため、この変更で S が決まるようになる場面は少ないと見込まれる |
| 5-3. I の新規作成 | `thresholds.I_new_creation_min`（0.80） |
| 6. テスト | a・b → C-P（動作予測・検証）、c → C-A（自力応用）、d-1 → 保留（AI 由来 17 トークン < 20）、d-2 → P-P（問題の分解）。すべて通過 |
| 8. 開始前の確認 | `python -m server.preflight --config server_config.json --main`（警告があれば終了コード 1）と、管理画面の上部の表示 |

**判断に迷った点：「写しは除く」の決め方。** 写しの検出は、閉じた時点のコードの文字の由来を書き換える（打鍵の記録そのものには印が付かない）。また、AI のコードを手で写しても、検出されない短い並び（例では 13%）が手入力のまま残る。そこで、このサイクルで手で打って残っているトークンのうち、写しと判定された割合が 0.80 以上なら、その打鍵は写しとみなす（`thresholds.E_transcribed_ratio_max`）。削除だけの打鍵は手入力に数える。値は暫定なので、予備的な確認で見直すことを勧める。

**設定ファイルの読み込みの修正**：`load_config` が既定の設定（今の版）に重ねていたため、古い版の設定ファイルを読むと、後の版で足したキーが紛れ込んで config_hash が変わっていた（作業用ツールの `--engine-config` で発覚）。ファイルの rule_version の設定に重ねるようにした。

### 直したテスト

| テスト | 直した内容 | 理由 |
|---|---|---|
| `test_same_cycle.py::test_CA_with_E1_but_T_below_2_is_condition_unmet` → `test_CA_hypothesis_edit_one_run` | v3.1 では E=0 → C-A → 自力応用。v3-same-cycle では condition_unmet であることも確かめる | E の定義と条件を変えたため |
| `test_same_cycle.py::test_condition_unknown_is_distinguished` | I が不明 → condition_unknown。v3.1 は E を見ない、v3 は E も見ていた | 条件を変えたため |
| `test_same_cycle.py` の版の確認・`test_same_cycle_server.py` の版・`test_engine_v12.py::test_version_bumped` | v3.1-same-cycle | 版を上げたため |
| `test_engine_v12.py::test_E_ignores_repaste_of_same_code` | v1.5-dev.8 の設定で再生 | v1.5 の E の定義を確かめるテスト |

追加したテスト：a〜d（5 件）、仮説型の E（手入力・入力 2 種類・貼り付けだけ・写しだけ）、規則1（E だけ・E が不明なら保留）、課題ごとの E、関数単位の対応付けの重なり、断片の再解析、I の新規作成の設定、開始前の確認（4 件）。

### 保存済みの記録（主課題の 29 判定）の再生

| | v3-same-cycle | v3.1-same-cycle |
|---|---|---|
| 判定状態 | C-C 11・保留 9・P-P 3・A-A 3・A-C 2・C-A 1 | **同じ** |
| 理由 | trace_predict 16・hold_ru 7・none_by_state 6 | **同じ** |
| 支援 | 一律群 Trace-and-Predict 16、適応群 0 | **同じ** |

保留 9 件の内訳（どちらの版も同じ）：
- 規則にどれも当てはまらない（`rule4_insufficient_evidence`）5 件：AI のコードと同じコード（D_adapt=0）なのに、そのサイクルで入力されたトークンに AI 由来がない（C_copy=0）。コードが「貼り付けの遮断 → 1 回の入力でまとめて差し替え」で入り、手入力として記録された参加者（P015・P017）。
- 規則2が決まらない（`rule2_undetermined`）3 件：回答にコードがなく（`code:no_code_in_response`）、そのサイクルで編集もない（D・S・C が不明）。
- 規則1が決まらない（`rule1_undetermined`）1 件：追加の質問の特徴の読み取りに失敗（E・Q が不明）。

この 29 件では、仮説の質問の後に AI のコードを貼る場面がなく、関数単位の重なりの下限・断片の再解析・条件の変更が効く場面もなかったため、判定は変わらなかった。

### 各段階の制限時間（今の server_config.json）

| 段階 | 制限時間 |
|---|---|
| consent・envcheck・background | 上限なし |
| pretest | 420 秒（7 分） |
| intro（練習） | 480 秒（8 分） |
| main（主課題） | 4800 秒（80 分）＝3000 秒（50 分）＋テスト用の延長 1800 秒 |
| post（後続課題） | 1500 秒（25 分） |
| posttest | 600 秒（10 分） |
| questionnaire | 600 秒（10 分） |

支援 1 回は最大 300 秒で、段階の制限時間に含まれる。今の設定ではテスト用の延長・長い離席・下書きの問題の使用が残っており、開始前の確認（`--main`）は終了コード 1 になる。

## 2026-12-24 追記：記録の版 rec-2（まとめた入力・貼り付けの由来）

判定規則と閾値は変えない（rule_version v3.1-same-cycle、config_hash `906ad083e2ce6c3d` のまま）。記録の版を `rec-2` にした（`server/version.py`。SESSION_START・分析用の表 `record_version` に残る。それより前の記録は rec-1 とみなす）。

| 項目 | 対応 |
|---|---|
| まとめた入力（bulk） | 画面（`web/app.js`）：`inputType="insertText"`・変換中でない（`isComposing=false`）・自動の字下げでない、で、入った文字列（`e.data`）が空白を除いて 20 文字以上なら `kind="bulk"`・`bulk_len=e.data.length`。日本語入力の変換・確定は別の inputType（`insertCompositionText` など）、取り消し・やり直しは `historyUndo`・`historyRedo` なので当たらない。改行は条件にしない。遮断しない。エンジン（`engine/document.py` の `edit_origin`）：由来は `external`。手入力（typed）でも AI 由来でもないので、E の仮説型の手入力・写しの検出・I の手入力割合・C_copy の分子に入らない（分母には入る）。参加者ごとの回数・文字数を管理画面と分析用の表に出す。判定には直接使わない |
| 貼り付けの由来 | サーバ（`_ai_code_spans`）：コピーの記録と完全に一致しない貼り付けは、この課題で表示済みの AI の回答のコードブロックと文字単位で照合し、空白を除いて 20 文字以上一致した部分を AI 由来にする（`source.type="ai_partial"`・`spans`）。質問文・表示名・「コピー」の文字などの残りは外部扱い。コピーの記録と完全に一致すれば今までどおり `ai`、エディタ内のコピーは `editor`、どれにも当たらなければ外部（遮断をすり抜けた印）。外部からの貼り付けの遮断（画面）は変えていない |

判断した点：
- 「コード部分が一致すれば」を、ブロック全体の一致に限らず、ブロックの一部（空白を除いて 20 文字以上の連続した一致）でもよいとした。回答の一部の行だけを選んで貼った場合も AI 由来になる。20 文字は `provenance.paste_ai_match_min_chars`。
- bulk の文字数の基準も設定（`provenance.bulk_min_chars`、20）にし、画面には状態の設定として渡す。

追加したテスト（`tests/test_provenance_rec2.py`、9 件）：質問の側から選んだ貼り付けはコード部分だけ AI 由来・コードの一部の貼り付け・短い一致や自分の文は外部・コピーの記録の一致が優先・ai_partial が C_copy に入る・bulk の由来は外部・bulk は E の手入力にも AI 由来にも入らない・管理画面と分析用の表の回数と記録の版・画面の bulk の条件。全体で 579 件通過。

**ブラウザでの確認はまだ**（この環境にはブラウザがない）。回答欄からの Ctrl+V・右クリック貼り付け・ドラッグ・コピーボタン・手での写しの記録は、反映後に確かめる必要がある。

## 2026-12-24 追記：D_adapt・S と E の再テスト型（rule_version v3.2-same-cycle）

config_hash `510fa43a3a8770cf`。v3.1-same-cycle（`906ad083e2ce6c3d`）・v3-same-cycle（`b4029d0adb63bfda`）は再生できる。**訂正**：v3.1 の config_hash を前に `20607ae6a10de54b` と書いたが、これは同じコミットで写しの割合 0.80 の設定を足す前の値で、正しくは `906ad083e2ce6c3d`（記録・サーバの値はこちら）。README と REPORT を直した。

| 依頼 | 対応 |
|---|---|
| A. D_adapt と S | (1) 学習者側のトークンが貼り付け・写しで入った AI 由来のものによる置換・挿入は変更に数えない（`compute_D_adapt_v32`）。(2) 貼り付け・写しで入れたが最後のコードに残っていないブロックは対象外。(3) 手入力の変更がなければ S=0。(4) AI のコードを取り込んだサイクルで手入力の変更が一つもなければ D_adapt=0・S=0 |
| B. E の再テスト型 | 間の編集を手入力に限る（貼り付け・写し・bulk は除き、削除だけの打鍵は含む）。入力の条件は同じ。課題ごとの E も同じ |
| C. まとめた入力（bulk） | **rec-2 で入れ済み**（1 回の insertText で空白を除いて 20 文字以上、変換中・確定・自動の字下げ・取り消しは除く、外部扱い、遮断しない、bulk_len、管理画面と出力の回数） |
| D. 貼り付けの由来 | **rec-2 で入れ済み**（AI のコードブロックと一致した部分だけ AI 由来、質問文は含めない、外部からの貼り付けは遮断） |

**判断した点：手入力の打鍵と写しの見分け。** v3.1 では「手で打って残っているトークンが写しでない」ことを手入力の条件にしていたため、手で打った文字が後の AI のコードの貼り付けで上書きされると、前の手入力の編集も数えられなくなっていた（「仮説を立てて検証 → 後で AI のコードを貼る → C を維持」が崩れる）。v3.2 では、写しの割合が 0.80 以上と分かったときだけ写しとみなし、何も残っていないときは手入力に数える。

テストに加えた場面（`tests/test_v32.py`、12 件）：

| 場面 | 結果 |
|---|---|
| 場面1：全体を貼る → 直ったコード全体を貼り直す | RU=P（D_adapt=0、S=0、AI 由来 122） |
| 場面2：2 回目は修正の断片だけ | RU=P |
| 場面3：その後に手入力で書き換え | RU=A（D_adapt=0.17） |
| 違いの大きい場面 | RU=P（v3.1 では A。1 回目のブロックは最後のコードに残っていないので対象外） |
| 全部書いて → 貼る → 2 種類の入力で実行 → 直して → 貼る → 前の入力で再実行 | E=0、RU=P（v3.1 では E=1） |
| 同じ流れで間の編集が手入力 | E=1、RU=C |
| 手入力の後に AI のコードで上書き | 手入力に数える（RU=C を保つ） |
| 後続課題：2 種類の入力 → bulk → 前の入力 | 課題ごとの E=0（v3.1 では 1） |
| 自分の質問の途中から選択して貼る | 質問文・表示名は外部、コード部分は AI 由来 |

全体で 591 件通過。

**保存済みの記録の再生（12-22 の zip、全段階の 51 判定）**：v3.1 と v3.2 で**判定が変わったものは 0 件**、課題ごとの E も変化なし。この記録の自動操作のまとめた入力は、rec-2 より前なので bulk ではなく打鍵（typed）として残っており、手入力の編集として数えられるため。2 回目の回答を貼り直して最初の回答と大きく違う、という場面もなかった。
