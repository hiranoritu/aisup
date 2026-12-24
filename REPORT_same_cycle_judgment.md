# 報告：判定を「同じサイクルの HS × RU」に変える

- ブランチ：`feature/same-cycle-judgment`（指示では feature/no-practice-carryover からだが、その後の修正（v1.5-dev.8・コピーボタン・features-v7）を含む `feature/pilot-fixes`＝今の `feature/azure` の 3fea46c から分岐した。no-practice-carryover の変更はすべて含まれている）
- 状態：**0 の調査まで。実装の前に確認したい点がある（末尾）**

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

## 実装の前に確認したいこと

（下の質問への回答を受けて、この節を更新してから実装する）
