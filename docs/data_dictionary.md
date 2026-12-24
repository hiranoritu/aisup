# データ辞書

記録しているイベントと項目の一覧。版：2026-12-01（rule_version v1.4-dev.1 時点のコード）。

- 「用途」は、その項目を主に使う分析です。
  - **RQ1**：HS/RU の推定精度
  - **RQ2**：支援停止後の自発的な問題解決行動
  - **RQ3**：支援負担
  - **質**：データの質（離脱・不正・手抜きの確認）
  - **費**：費用と性能
  - **再**：再生・監査（判定の再現、版の確認）
- 型は JSON の型です。`str?` は null または欠ける場合があることを示します。時刻は Unix 秒（サーバ時刻、小数）です。
- ログは追記のみです（SQLite のトリガで更新と削除を禁止しています）。欠損は 0 で埋めず、null のまま残します。
- 管理画面の書き出し（zip）の `events/<参加者ID>_events.jsonl` に、ここに挙げた全イベントが入ります。

## 1. 参加者表（participants テーブル）

| 項目 | 型 | 意味 | 用途 |
|---|---|---|---|
| participant_id | str | 仮の参加者 ID（例：P001）。記録・書き出しはこの ID だけ。学籍番号（ログイン ID）との対応はサーバのアカウントの表にだけあり、管理画面の CSV で取り出す（2026-12-16）。氏名・メールアドレスは保存しません | 全部 |
| token | str | 参加コード（参加トークン付き URL のトークンと同じ値）。**書き出しには含めません** | — |
| grp | str | 群：`adaptive`（適応支援群）または `uniform`（一律支援群） | 全部 |
| created_t | float | 参加者ができた時刻（参加トークン付き URL では、初めて開いた時刻） | 質 |
| note | str | `invite`（参加トークン付き URL）、実験者のメモ。`loadtest` は負荷試験用で、分析と集計から除きます | 質 |
| slot | int? | ブロック無作為化の割付表の行番号 | 再 |

**invites テーブル**（2026-12-15。追記のみ）：参加トークン付き URL（`/s/<invite_token>`）。`invite_token`（192 ビット。書き出しには含めない）、
`participant_id`（発行時に決める仮の ID）、`created_t`（発行時刻）、`note`（発行時のメモ）。初めて開いたときに participants に行ができる。

**accounts テーブル・account_participants テーブル**（2026-12-16。追記のみ）：入口の URL から登録した参加者。`accounts` は
`login_id`（**学籍番号**。2026-12-16）・`password_hash`（PBKDF2-SHA256）・`created_t`。
`account_participants` は「開始する」を押したときの `login_id_lower` → `participant_id`（仮の ID）。学籍番号は**書き出し・分析用の表には
含めず**、管理画面の「アカウントの一覧（CSV）」にだけ出す。
participants の `note` は `account`。

**deleted_participants テーブル**（2026-12-16。追記のみ）：管理画面で削除したテスト用の参加者。`participant_id`・`t`（削除した時刻）・
`info`（`reason`="test"・`events`＝消した記録の件数・`had_account`）。書き出しの `manifest.json` の `deleted_participants` にも載る。
消した参加者の記録・参加者表の行・参加トークン・アカウントは残らない（消す前のバックアップ `events_*_before_delete_<ID>.sqlite3` を除く）。

**server_runs テーブル**（2026-12-15。追記のみ）：サーバの起動ごとに 1 行。`app_version`（commit・tag・dirty・source）、`rule_version`・
`config_hash`・`server_config_hash`・`llm_provider`・`support_generation`・`support_bank_status`。書き出しの manifest.json にも入ります。

## 2. 全イベント共通の項目

| 項目 | 型 | 意味 | 用途 |
|---|---|---|---|
| event_id | str | 参加者の中で一意な ID。端末から届いたイベントは `c<client_seq>` です | 再 |
| type | str | イベントの種類（§3 以降） | 全部 |
| t | float | サーバ時刻。端末から届いたイベントは、判定には client_seq の順を使います | 全部 |
| participant_id | str | 匿名参加者 ID | 全部 |
| task_id | str | そのときの課題 ID。課題の外では空文字です | 全部 |
| payload | object | 種類ごとの内容（§3 以降） | — |
| in_support | bool | 支援の UI が出ている間に起きたイベント。RU 特徴量の計算と、RQ2 の自発行動から除きます | RQ1, RQ2 |
| （DB）seq | int | 保存された順の通し番号 | 再 |

端末から届くイベントの payload には、次の項目も付きます。

| 項目 | 型 | 意味 | 用途 |
|---|---|---|---|
| client_seq | int | 参加者ごとの連番。欠落は CLIENT_GAP になります | 質, 再 |
| client_t | int? | ページを読み込んでからの経過ミリ秒（端末の単調時計） | RQ1, RQ2 |
| page_id | str? | ページを読み込むたびに変わる ID（再読込の検出に使います） | 質 |
| server_recv_t | float | サーバが受け取った時刻 | 質, 費 |

## 3. 実験の流れ

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| SESSION_START | group | str | 群 | 全部 |
| | assignment | str | 割付の方法（割付表・手動など） | 再 |
| | allocation_slot / allocation_file_hash | int? / str? | 割付表の行と、割付表のハッシュ | 再 |
| | rule_version / config_hash | str | 判定規則の版と、規則の設定のハッシュ | 再 |
| | server_config_hash | str | サーバ設定（モデル・時間上限など）のハッシュ | 再 |
| | app_version | object | 動いているコードの版 {commit, tag, dirty, source}（2026-12-15。論文に載せる版と一致させるため） | 再 |
| | phases | list | フェーズの並び（id・種類・時間上限・課題） | 再 |
| | sandbox_image / structure_analyzer | str | 実行環境のイメージと構造解析器の版 | 再 |
| PHASE_START | phase / kind | str | フェーズ ID と種類（consent・envcheck・tasks・test・questionnaire） | RQ3, 質 |
| | time_limit_s | int? | 時間上限（秒）。null は上限なし | RQ3 |
| | tasks | list | そのフェーズの課題 ID | 再 |
| | instrument / instrument_version | str? | テスト・質問紙のファイルと、その内容のハッシュ（途中で差し替えた場合に、誰がどの版に答えたかが分かる） | 再 |
| | doc / doc_version | str? | 同意書のファイルと、その内容のハッシュ | 再 |
| | task_versions | object? | 課題 ID → 課題ファイルの内容のハッシュ | 再 |
| PHASE_END | phase | str | フェーズ ID | RQ3, 質 |
| | reason | str | completed（完了）／ timeout（時間切れ）／ admin（実験者が進めた）／ expired（期限切れ）／ declined（同意しなかった） | RQ3, 質 |
| SESSION_END | reason | str | completed ／ declined | RQ3, 質 |
| | phases_reached | list | 到達したフェーズ。謝礼の条件の確認に使います | 質 |
| SESSION_EXPIRED | opened_t | float | 最初に開いた時刻（24 時間で無効） | 質 |
| PAUSE_START | phase | str | 一時停止したフェーズ（2026-12-13） | RQ3, 質 |
| | remaining_s | float | 停止した時点のフェーズの残り秒数 | 質 |
| | pause_used_s, pause_left_s | float | それまでに使った停止の合計秒数と、残りの停止可能秒数（合計の上限は session.pause.max_total_s。長い離席を許す設定では上限なしで null） | 質 |
| | by | str | 停止のきっかけ（2026-12-17）：なし（＝参加者が押した）／ logout（中断してログアウト）／ idle（画面からの通信が途絶えた）。logout・idle は session.long_break が有効なときだけ | 質 |
| | idle_s | float | logout・idle のとき、最後の通信からの秒数 | 質 |
| PAUSE_END | phase | str | フェーズ ID | RQ3, 質 |
| | paused_s | float | 停止していた秒数（この分だけフェーズの時間上限を後ろへずらす） | RQ3, 質 |
| | by | str | participant（参加者が再開）／ limit（停止の合計が上限に達して自動で再開）／ reopen（離席の後に開き直して自動で再開。2026-12-17）／ phase_end ／ stopped ／ expired | 質 |
| | started_by | str | 停止のきっかけ（PAUSE_START の by。参加者が押したときは participant） | 質 |
| SESSION_RESUME | gap_s | float | 中断していた秒数 | RQ3, 質 |
| | over_limit | bool | 30 分を超える中断だったか | 質 |
| | text | str | 再開したときのエディタの全文 | 再 |
| | phase, page_id, user_agent, viewport_w, mobile, supported_browser, net_ms | — | 再開時のフェーズと端末の情報 | 質 |
| PARTICIPANT_STOPPED | reason | str | 実験者が参加を止めた理由 | 質 |
| CONSENT | agree / doc_version | bool / str | 同意したかと、同意文書の版 | 質, 再 |
| ENV_CHECK | ok, blocking, warnings | bool, list, list | 環境確認の結果。blocking があると先へ進めません | 質 |
| | sandbox_ok / sandbox_ms | bool / int | 実行環境の動作確認と、その所要ミリ秒 | 費 |
| | user_agent, viewport_w, mobile, supported_browser, net_ms | — | 端末とブラウザ、通信の往復時間 | 質 |
| ELIGIBILITY | eligible | bool? | 対象条件（「配列と関数を学んだ」が「はい」かつ「ポインタを学んだ」が「ない」）に合うか。未回答があれば null。条件に合わなくても参加は続けます | 質 |
| | rule / answers | object | 判定に使った条件と回答（選択肢の番号） | 再 |
| CLIENT_INFO | event | str? | `page_open`（ページを開いた） | 質 |
| | ignored_type / reason | str? | 受け付けなかった端末イベントの種類と理由（not_in_task・bad_payload・stale_task） | 質 |
| | client_task_id / current_task_id / payload | str / str / object | stale_task のとき（2026-12-13）：画面が表示していた課題、サーバの今の課題、届いた記録の中身。課題の切替（時間切れなど）の直後に届いた前の課題の記録で、エディタの内容には反映しない | 質 |
| | user_agent など | — | ENV_CHECK と同じ端末の情報 | 質 |
| CLIENT_GAP | from_seq / to_seq / waited_s | int / int / float | 連番が欠けた範囲と、待った秒数。そのサイクルの C・I・E は Unknown になります | RQ1, 質 |
| LIMIT_REACHED | limit / action | str | 上限の種類（questions・cost）と処置（notify・block） | 費, 質 |
| | questions / cost_usd / threshold | int / float / num | 到達時の質問数、費用の見積もり、上限値 | 費 |

## 4. 課題

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| TASK_START | phase | str | intro ／ main ／ post | 全部 |
| | title / starter_code | str | 課題名と初期コード | 再 |
| | task_version | str | 課題ファイルの内容のハッシュ | 再 |
| TASK_SUBMIT | code / code_hash | str | 提出したコードとそのハッシュ | RQ2 |
| | outputs_passed / requirement | bool / object? | 2026-12-22：出力がすべて合ったか、と課題が求める書き方の確認（`{ok, kind: pointer_arith_in, functions, unmet, message}`。ok=None は確かめられなかった）。passed は両方を満たしたとき（requirement の ok=None は不合格にしない） | RQ2, 質 |
| | compile | object | {ok, exit_code, diagnostics}。コンパイルの成否とメッセージ | RQ2 |
| | results[] | list | 採点の入力ごとの {stdin, expected, actual, pass, public, timed_out, sanitizer}。public=false は非公開テスト | RQ2 |
| | full[] | list | 参照解の実行結果（stdin, stdout, exit_code） | 再 |
| | wait_ms / run_ms | int | 採点の実行の待ち時間（同時実行の順番待ち）と実行時間（コンパイル込み）のミリ秒 | 費 |
| | passed | bool | すべての入力に合格したか | RQ2, RQ3 |
| | pointer_ops | object | 提出コードのポインタ演算の数（下の表）。主課題3でポインタで走査したかの確認に使います（判定・採点には使いません） | RQ2 |
| TASK_END | reason | str | completed（合格して次へ）／ timeout ・ admin（フェーズの終了。PHASE_END の reason と同じ）／ stopped ／ expired | RQ2, RQ3 |
| | passed | bool | 課題に合格していたか | RQ2, RQ3 |
| | final_code / final_code_hash | str | 課題終了時のエディタの全文（判定エンジンが編集から再構成したもの）とハッシュ | RQ2 |
| | final_pointer_ops | object | 課題終了時のコードのポインタ演算の数（下の表） | RQ2 |

`pointer_ops` / `final_pointer_ops` の中身（`engine/pointer_ops.py`。Tree-sitter C の構文木から数えます。型は解析せず、ポインタ・配列として宣言された名前で判断します）：

| 項目 | 型 | 意味 |
|---|---|---|
| ok / error | bool / str | 数えられたか。構文エラーなら ok=false（0 とはしません） |
| uses_pointer_arith | bool | 下の 4 つのどれかが 1 以上 |
| ptr_increment | int | ポインタ名の `++` / `--` |
| ptr_compound | int | ポインタ名の `+=` / `-=` |
| ptr_plus | int | ポインタ名・配列名と整数の `+` / `-`（`p + i` など） |
| deref_of_sum | int | 和の間接参照 `*(p + i)` |
| deref / subscript | int | 間接参照 `*x` と添字 `a[i]` の総数 |
| by_function | object | 関数名ごとの同じ項目 |

## 5. 質問と AI の回答

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| PROMPT_DRAFT_SUBMIT | text | str | 学習者が送信を押した時点の原文。HS の判定に使います | RQ1 |
| PROMPT_FEATURES | prompt_event_id | str | 対象の質問（PROMPT_DRAFT_SUBMIT の event_id） | RQ1 |
| | ok / error | bool / str | 抽出に成功したか。失敗した場合 HS は Unknown です | RQ1 |
| | features.h1〜h4 | int | 完成コード要求・具体的指示・仮説の提示・支援形式の指定（0/1） | RQ1 |
| | features.is_followup / followup_confidence | int / float | 確認質問か（直前の回答に続く質問か）と、その確からしさ | RQ1 |
| | features.asks_about_answer | int | 直前の回答の内容・正しさ・理由・適用範囲を問うか（RU の Q） | RQ1 |
| | features.off_task | int | 課題と無関係な質問か（LLM の生出力。1 には spans.off_task が必須。v1.5-dev.2 で根拠がなければ、エンジンは off_task を不明として扱う） | RQ1, 質 |
| | features.spans | object | h2〜h4 の根拠となる原文の抜き出し | RQ1 |
| | model / prompt_version / llm_call_id / raw | str | 使ったモデル、プロンプトの版、LLM_CALL への参照、モデルの出力 | 再 |
| PROMPT_FEATURES_SHADOW | （PROMPT_FEATURES と同じ） | | 比較用のモデル（features_shadow）による抽出。判定には使いません | RQ1 |
| PROMPT_FEATURES_REVISED | （PROMPT_FEATURES と同じ） | | P-A 支援で書き換えた文面（原文＋一文）の質問特徴。判定と同じモデルで、書き換えが起きたときだけ裏で抽出します。仕様 §3 の参考値で、判定には使いません | RQ1 |
| PROMPT_SENT | text | str | 実際に AI へ送った文面 | RQ1 |
| | revised / original_text / appended_text | bool / str / str | P-A 支援で書き足したかどうかと、原文・書き足した文 | RQ1, RQ3 |
| AI_RESPONSE | response_id / prompt_event_id | str | 回答 ID と、対応する質問 | RQ1 |
| | text | str | 回答の全文（コードブロックを含む） | RQ1 |
| | model / llm_call_id | str | モデル名と LLM_CALL への参照 | 費, 再 |
| | learner_ai_prompt_version | str | 学習者用 AI のシステムプロンプトの版（2026-12-14 から。learner-v2:<ハッシュ>） | 再 |
| | full_program_in_response | 0/1 | 回答のコードブロックに、本体のある main、または課題の target_functions の本体のある定義が含まれたか（learner-v2 の方針の監視。回答は差し替えない） | 質 |
| | full_program_detail | object | {main, target_functions（含まれた関数名）, n_code_blocks, method（tree_sitter_c ／ lexer）} | 質 |
| AI_ERROR | prompt_event_id / llm_call_id / error | str | 学習者用 AI の応答に失敗した | 費, 質 |
| LLM_CALL | purpose | str | chat（学習者用 AI）／ features ／ features_shadow ／ features_revised ／ support ／ grade。features_shadow と features_revised は研究用で、学習者の利用上限には数えません | 費 |
| | model / params / prompt_version | str / object / str | モデル名、パラメータ、プロンプトの版 | 費, 再 |
| | messages / text / raw | list / str / any | 送った内容とモデルの出力 | 再 |
| | ok / error | bool / str | 成否とエラー | 費 |
| | latency_ms | int | 応答にかかったミリ秒 | 費 |
| | usage | object | トークン数（プロバイダの返したまま） | 費 |
| | tokens | object | そろえたトークン数 {input, output, cached_input, reasoning, total}。ないものは null | 費 |
| | cost_usd | float | 費用の見積もり（USD）。記録した時点の料金表で計算します（キャッシュ・推論の割引や内訳は反映せず、入力・出力の通常料金） | 費 |
| | price_usd_per_mtok / price_source | list? / str | 使った料金 [入力, 出力]（100万トークンあたり USD）と出どころ（table：料金表 ／ max_fallback：表にないモデルを表で最も高い料金で見積もった ／ none：開発用の偽の LLM） | 費 |
| DECISION | opportunity_id / prompt_event_id / cycle_id | str | 判定の ID、送信された質問、質問 n のサイクル（確認の質問ではその時点で開いているサイクル）。v1.5 では確認の質問も 1 件記録します | RQ1, RQ3 |
| | decision_rule | str | 判定の規則：`hs_now_ru_prev`（v1.5。本番）／`window2_cooldown`（v1.4 まで。再生比較用） | 再 |
| | group / phase_name / task_id | str | 群、実験フェーズ（main でだけ支援します）、課題 | RQ3 |
| | prev_cycle_id | str? | 直前の完了サイクル n−1（同じフェーズ内。課題はまたぐ。v1.5-dev.5・dev.6 だけ：主課題の最初の質問では練習の最後のサイクル）。なければ null | RQ1, RQ3 |
| | prev_cycle_source | str? | v1.5-dev.5：n−1 の出どころ。`same_phase`（同じフェーズ）／`practice_carryover`（練習から引き継いだ。dev.5・dev.6 の記録だけ）。v1.5-dev.7 では常に same_phase。n−1 がなければ null（dev.4 までの記録にはない） | RQ1, RQ3 |
| | prev_supported | int? | v1.5-dev.5：n−1 で支援を提示したか（0/1。SUPPORT_SHOWN。実施不能だけなら 0）。判定には使わず、支援の直後の判定を区別するため。n−1 がなければ null | RQ3 |
| | hs_now / ru_prev | str? | HS(n) と RU(n−1)：P／A／C／Unknown | RQ1, RQ3 |
| | trigger / trigger_event_id | str? | v3-same-cycle：判定のきっかけ（new_question／submission／task_end／timeout／aborted）とそのイベント | RQ1, RQ3 |
| | hs_cycle / ru_cycle（サイクルの表では hs_cycle・hs_cycle_reason） | str? | v3-same-cycle：判定したサイクルの HS（質問のうち最も深い段階）と RU：P／A／C／Unknown | RQ1, RQ3 |
| | legacy_shadow | object? | v3-same-cycle：旧方式（HS(新しい質問)×RU(このサイクル)）ならどうしたか {decision_cell, support_type, reason, infeasible_support_type}。提出・次の課題へ・時間切れがきっかけの判定は reason=`no_opportunity`（旧方式には判定の機会がなかった）。比較用で判定には使わない | 再 |
| | （回答ごとの表）hs_question / hs_cycle | str? | v3-same-cycle：その質問の HS と、その質問が入ったサイクルの HS。hs_now は v1.5 の意味（判定時の質問 n の HS）のままで、v3 の記録では空 | RQ1 |
| | hs_reason / hs_rule_no | str / int? | v1.5-dev.6：HS(n) で当てはまった規則とその番号（v2：1 保留 `features_unavailable:…`・2 `rule2_h3_without_h1`（C）・3 `rule3_h2_or_h3_or_h4`（A）・4 `rule4_none`（P））。dev.5 までの記録にはない | RQ1, 質 |
| | hs_features | object? | v1.5-dev.6：質問 n の h1〜h4（特徴が読めなければ null） | RQ1, 質 |
| | decision_cell | str? | 判定状態（例 `P-A`）。どちらかが Unknown なら `Pending`。判定機会のない followup・first_in_phase では null | RQ1, RQ3 |
| | prev_cycle_cell | str? | n−1 のサイクル状態（分析用。判定には使いません） | RQ1 |
| | outcome | str | support ／ no_intervention ／ not_eligible（判定機会なし）／ infeasible（条件付き支援の条件を満たさない）。生成の失敗など後から分かる実施不能は SUPPORT_INFEASIBLE で記録し、分析用の表の `final_outcome` に反映します | RQ3 |
| | reason | str | 判定機会なし：followup ／ off_task（v1.5-dev.2。dev.1 では判定機会ありの側） ／ first_in_phase ／ prev_intervened（dev.4 まで。dev.5 では出ない） ／ cap_reached ／ support_disabled_phase ／ group_unset。判定機会あり：pending_hs ／ pending_ru ／ contamination ／ non_candidate ／ candidate（適応群）／ uniform（一律群） | RQ3 |
| | support_type / timing | str? | 出す支援（null は非介入）と時機（pre_send・post_response） | RQ3 |
| | shadow_support_type | str? | 一律群：適応群ならこの機会に選ばれた支援（選択には使いません） | RQ3 |
| | infeasible_support_type / infeasible_reason | str? | 条件を満たさず実施不能にした支援と理由（`condition_unmet`） | RQ3 |
| | ru_finalize_ms | float? | RU(n−1) の確定（n−1 を閉じて判定するまで）にかかったミリ秒。サーバの計測値で、再生では null | 費, 質 |
| | eligible | bool | 判定機会があるか（両群で同じ） | RQ3 |
| | cooldown / window_cycle_ids / window_states / candidate_cells | bool / list | 旧規則（window2_cooldown）で再生したときだけ埋まる：クールダウン、判定窓のサイクルと状態、候補のセル | 再 |
| | rule_version / config_hash / t | str / str / float | 判定の版と時刻 | 再 |

## 6. エディタと実行

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| CODE_EDIT | offset / delete_len / insert_text | int / int / str | 変更した位置、削除した文字数、挿入した文字列 | RQ1, RQ2 |
| | kind | str | typed ／ paste ／ undo ／ redo ／ other | RQ1, RQ2 |
| | task_id | str? | 画面が表示していた課題（2026-12-13。CODE_EDIT・CODE_SNAPSHOT・COPY_IN_EDITOR・COPY_FROM_AI に付く）。今の課題と違えば CLIENT_INFO（stale_task）になる | 質 |
| | auto | str? | 画面が自動で入れた字下げ（2026-12-13）：indent（改行で前の行の字下げを引き継ぐ。{ の後は1段深く）／ dedent（空白だけの行で } を打ち、対応する { の字下げにそろえた）／ tab（Tab キーで空白4つ）。kind は typed のまま。付いていなければ学習者が打った文字だけ | RQ1, 質 |
| | source | object? | 貼り付けの由来：{type: ai, response_id, block_id} ／ {type: editor} ／ {type: external} | RQ1 |
| | kind=bulk / bulk_len | str / int | 記録の版 rec-2（2026-12-24）：1 回の insertText で空白を除いて 20 文字以上入った「まとめた入力」と、実際に入った文字数（記録の insert_text は差分のことがある）。日本語入力の変換中・確定、自動の字下げ、取り消し・やり直しは除く。遮断はしない。由来は外部扱い（手入力にも AI 由来にも数えない）。判定には直接使わない | 質 |
| | source.type=ai_partial / spans / ai_chars | str / list / int | rec-2：コピーの記録と一致しない貼り付けのうち、この課題で表示済みの AI の回答のコードブロックと一致した部分（空白を除いて 20 文字以上。`provenance.paste_ai_match_min_chars`）。spans は [開始, 終了, 回答, ブロック]。その部分だけ AI 由来、残り（質問文・表示名など）は外部扱い | RQ1, 質 |
| | unblocked_external / claimed_source | bool / str | 画面で遮断されるはずの外部貼り付けが届いた印（質の確認用） | 質 |
| CODE_SNAPSHOT | text / reason | str | エディタの全文と取得の契機（定期・実行・提出など）。CODE_EDIT が欠けたときの予備 | RQ2, 再 |
| COPY_FROM_AI | response_id / block_id / text | str | AI 回答からコピーした回答・ブロックと文字列 | RQ1 |
| | blocked | bool | 支援中のコピーで、遮断したもの | 質 |
| COPY_IN_EDITOR | offset / length / cut | int / int / bool | エディタ内のコピー（貼り付け時に由来を引き継ぐため） | RQ1 |
| PASTE_BLOCKED | length / via | int / str | 外部からの貼り付けを遮断した文字数と欄（内容は保存しません） | 質 |
| COMPILE | ok / exit_code / diagnostics | bool / int / str | コンパイルの成否とメッセージ。失敗の回数が T_fix です | RQ1, RQ2 |
| | wait_ms / run_ms | int | サンドボックスの待ち時間と、コンパイル＋実行の時間（ミリ秒。同じ実行の RUN にも同じ値） | 費 |
| | code_hash | str | コンパイルしたコードのハッシュ | RQ1 |
| RUN | stdin / stdout / stderr | str | 入力・出力・エラー出力。（コード, stdin）の組の種類数が T_test です | RQ1, RQ2 |
| | exit_code / signal / timed_out / sanitizer / truncated / limit | — | 終了コード、異常終了の種類、時間切れ、メモリ誤りの検出、出力の打ち切り、超えた制限 | RQ2 |
| | code_hash / image | str | 実行したコードのハッシュと実行環境のイメージ | 再 |
| | wait_ms / run_ms | int | COMPILE と同じ | 費 |
| SANDBOX_ERROR | error / image / during | str | 実行環境の障害（学習者のコードの誤りではない）。during=submit は提出時 | 費, 質 |
| ADOPT_UNCHANGED | — | — | 明確な無変更採用（採用ボタン）。いまの画面には採用ボタンがないため記録されません | RQ1 |
| FOCUS_CHANGE | away / reason | bool / str | タブを離れた（true）・戻った（false）と、その契機（hidden・visible・blur・focus） | RQ1, 質 |
| MATERIAL_VIEW | material_id / action / material_version | str | 教材を開いた・閉じたと、教材の版 | RQ2, 質 |
| | during_support | bool | 支援の UI が出ている間の閲覧か | RQ2 |

## 7. 支援

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| SUPPORT_SHOWN | opportunity_id / prompt_event_id / response_id | str | 介入の機会、もとの質問と回答 | RQ3 |
| | support_type / timing / phase | str | 支援の種類、時機、フェーズ | RQ3 |
| | public | object | 学習者に見せた問題（問い、選択肢、コード、入力など） | RQ3, 再 |
| | key | object | 正解・模範解答・ヒント・採点の観点（学習者には見せません） | 再 |
| | generation_attempts[] | list | 生成の試行ごとの {elapsed_ms, llm_call_id, reason, verification}。生成の所要時間と、作り直した理由 | 費 |
| | source_block | str | 問題の題材にした回答のコード | 再 |
| | support_spec_version | str | 支援問題の仕様の版（sp-2：2026-12-15 から。sp-3：支援の画面に学習者の今のコードを一緒に出す） | 再 |
| | public.context_code | str? | sp-3：支援を出した時点のエディタの内容（学習者の今のコード）。問題のコードが学習者のプログラムそのものなら入れない | RQ3, 再 |
| | generation | str | 問題の作り方：rule（問題バンクとルール）／llm（LLM が作る。従来）／fixed（質問の具体化） | 再 |
| | source | str? | 問題の出どころ：learner_program（学習者のプログラム）／ai_response（今回の AI の回答）／fallback（予備問題）／bank（問題の分解・自力応用）／llm | RQ3, 再 |
| | bank_kind / bank_item_id / bank_status | str? | 問題バンクから出した問題の種類・ID・status（draft／reviewed）。組み立てた問題では空 | 再 |
| | repeat_shown | int? | 予備問題・バンクの問題を一巡して同じ問題をもう一度出したら 1 | RQ3 |
| | input | str? | 動作予測に使った入力 | 再 |
| | distractor_misconceptions[] | list? | 誤りの選択肢ごとの {choice_index, misconception（誤解の ID）, transform（変換規則。予備問題では空）} | RQ3, 再 |
| | verification / construction_tried[] | object / list | 組み立ての検査の結果（変換規則ごとの結果）と、組み立てを試して使えなかった出どころと理由 | 再 |
| | lines / line_reason / rubric_ids | list / str / list | 自己説明で説明させた行、選んだ理由（deref_assign・ptr_param_def・ptr_call・loop_index）、採点の観点の ID | RQ3, 再 |
| SUPPORT_INFEASIBLE | opportunity_id / support_type | str | 支援を出せなかった機会と種類 | RQ3, 費 |
| | reason | str | 出せなかった理由（生成の失敗・検証の不合格・時間切れなど） | RQ3, 費 |
| | attempts[] | list | 生成の試行ごとの所要ミリ秒と理由 | 費 |
| | support_spec_version / generation / source / construction_tried | — | SUPPORT_SHOWN と同じ（sp-2）。no_bank_item・no_fallback_item はバンクに使える問題がない | 再 |
| SUPPORT_ANSWER | opportunity_id / attempt | str / int | 機会と、何回目の回答か（2 以上は再挑戦） | RQ3 |
| | answer | any | 学習者の回答（選択肢の番号、記述、P-A では {choice, sentence, mode}） | RQ3 |
| | result | object? | 採点結果（correct、記述式の観点の met・unmet、コードのテスト結果など） | RQ3 |
| | self_assessment | list? | 自己評価式の支援での 0/1 の自己評価 | RQ3 |
| | done | bool | この回答で支援が終わるか | RQ3 |
| | llm_call_id | str? | 記述式の採点に使った LLM_CALL | 費 |
| | result.criteria[] | list? | 記述式の観点ごとの {index, id, text, met, evidence（根拠として回答から抜き出した語句）}（sp-2） | RQ3, 質 |
| | result.misconception / result.misconception_feedback | str? | 選んだ誤りの選択肢の誤解の ID と、見せた説明文（sp-2） | RQ3 |
| | response_s / hidden_s | float | 問題（再挑戦ではヒント、ヒントを見ていなければ前の結果）を表示してから解答を受けるまでの秒数（サーバの受信時刻。タブの非表示の秒数 hidden_s を引いた値） | RQ3, 質 |
| | low_engagement / low_engagement_conditions | int / list | 形だけの解答の印（1／0）と当たった条件：choice_fast（選択式 8 秒未満）、text_short（記述 10 文字未満）、text_fast（記述 15 秒未満）、code_few_changes（初期コードからの変更 5 トークン未満）。判定や支援の選択には使いません（sp-2） | RQ3, 質 |
| | answer_chars / changed_tokens | int? | 記述の文字数、コードの初期コードからの変更トークン数 | RQ3 |
| | result.review | object? | 2026-12-17：支援が終わる回答（done）で見せた解説。ended（answered）、correct_index・correct_choice（選択式の正答）、actual_output（動作予測の実際の出力）、your_mistake（選んだ誤りの誤解の説明）、explanation（考え方。問題の解説、なければヒント）、reference_solution（コードの解答例）、rubric・model_answer（記述式）、materials（教材の対応する箇所 [{id, title, section}]、最大 3） | RQ3 |
| | result.materials | list? | 2026-12-17：選択式で 1 回目に誤ったとき、再挑戦の前に示した教材の箇所（選んだ誤りの誤解 → 課題の順） | RQ3 |
| SUPPORT_HINT | opportunity_id / hint | str | ヒントを見た | RQ3 |
| SUPPORT_RUN | code / stdin / compile / run / ok / error | — | 支援の UI の中での実行。RU と自発行動から除きます | RQ3 |
| | wait_ms / run_ms | int | COMPILE と同じ | 費 |
| SUPPORT_RATING | opportunity_id / support_type | str | 評価した支援 | RQ3 |
| | rating / rating_label / scale_max | int / str / int | 必要性の評価（1：全く必要なかった 〜 4：とても必要だった） | RQ3 |
| | rating_ms | int? | 評価の設問を表示してから答えるまでのミリ秒（画面で測った値） | RQ3 |
| | question_version | str | 設問の文面・選択肢のハッシュ | 再 |
| SUPPORT_END | opportunity_id | str | 機会 | RQ3 |
| | reason | str | completed ／ skipped ／ aborted ／ timeout | RQ3 |
| | by | str? | 中断の契機（phase_timeout・expired・admin_stop など） | RQ3, 質 |
| | send_mode | str? | P-A の送信方法（appended・original） | RQ3 |
| | skip_reason / skip_reason_index | str? / int? | スキップの理由（もう分かっている・時間を使いたくない・問題の意味が分からない。必須。sp-2） | RQ3 |
| | review | object? | 2026-12-17：スキップ・時間切れ（まだ解き終えていないとき）で画面に返した解説（SUPPORT_ANSWER の result.review と同じ形。ended は skipped／timeout）。解説の画面は支援の終了後に出るので、支援の所要時間には入りません | RQ3 |
| SUPPORT_SKIP_REJECTED | opportunity_id / support_type / reason / elapsed_s / required_s | — | 表示から 30 秒（skip_min_seconds）たつ前に届いたスキップを受け付けなかった（reason=skip_rejected_early。sp-2） | RQ3, 質 |
| SUPPORT_SKIP_DIALOG | opportunity_id / action / elapsed_s | — | スキップの理由を選ぶ画面を開いた（open）、支援に戻った（back）（sp-2） | RQ3 |

**スキップ（sp-2、2026-12-15）**：質問の具体化以外の支援は、表示から 30 秒たつまでスキップできません（画面は 30 秒たつまでスキップのボタンを出しません（2026-12-15。それまでは残り秒数を付けて押せない状態で出していました）。サーバも SUPPORT_SHOWN の時刻から判定します）。スキップするには理由を 1 つ選びます。質問の具体化は「原文のまま送る」を選べる形式なので、これまでどおりです。

支援 1 回の所要時間は SUPPORT_SHOWN から SUPPORT_END までの時間から、必要性の評価に答えた時間（SUPPORT_RATING.rating_ms）を除いたものです。

**必要性の評価**：学習者が支援を完了したとき（reason=completed）だけ、フィードバックの後に 1 問尋ねます（両群同じ文面・必須）。スキップ・時間切れ・中断と、P-A（送信前の質問の具体化。フィードバックがない）では尋ねません。SUPPORT_RATING は SUPPORT_END の直前に記録され、in_support=true です。

## 8. テストと質問紙

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| TEST_ANSWER | phase / item_id | str | pretest（2026-12-15 から前提知識テスト pre-2。それまでは A 版）／ posttest（B 版）と設問 ID。設問の区分（topic・category）は `instruments/*.json` にあります | RQ2 |
| | answer | int / str / list | 回答（選択肢の番号、記述、コード）。設問が変わるたびに記録します（約 0.8 秒ごとの自動保存）。pre-2 では**画面に表示した並びでの番号**（選択肢は参加者ごとに並べ替えるため） | RQ2 |
| | choice / choice_text | int / str | pre-2：instrument に書いた並びの選択肢の番号（「分からない」は `dont_know`）とその文字列 | RQ2 |
| | result | str | pre-2：correct ／ wrong ／ dont_know | RQ2 |
| | category / pretest_version | str | pre-2：prereq（P1〜P6）／ pointer_check（Q1〜Q2）と、事前テストの版 | RQ2, 再 |
| | timing | object? | その時点の設問ごとの回答時間（下の表） | RQ2, 質 |
| QUESTIONNAIRE_ANSWER | phase / item_id / answer / timing | — | 質問紙（background：履修状況、questionnaire：終了時の質問紙）の回答。記録の仕方は TEST_ANSWER と同じ | RQ3, 質 |
| FORM_SUBMIT | phase | str | テスト・質問紙を確定して提出した（時間切れのときは記録されません） | 質 |
| | prereq_score / pointer_check_score / pointer_prior_flag / dont_know_count / pretest_version | int / str | pre-2 以降の事前テストだけ：前提知識得点（0〜6）、ポインタ確認得点（0〜2）、ポインタ既習の疑い（確認の 2 問とも正解で 1）、「分からない」の数。分析では提出しなかった参加者も含めて回答から計算し直します | RQ2 |
| | timing | object | 設問 ID → 設問ごとの回答時間（下の表）。提出の時点の値 | RQ2, 質 |
| | shown_client_t / page_id | int? / str? | 回答の画面を表示した時刻（client_t）とページ | 質 |

設問ごとの回答時間（`timing`。画面で測ります。時刻は client_t と同じ時計で、ページを読み込んでからのミリ秒）：

| 項目 | 型 | 意味 |
|---|---|---|
| first_input_client_t / last_input_client_t | int? | その設問に最初・最後に回答した時刻 |
| changes | int? | 回答を変えた回数 |
| focus_ms | int? | 設問の欄にフォーカスがあった時間の合計（選択式はクリックしたあと別の設問へ移るまで） |

再読込すると画面側の値は 0 から測り直します（page_id で分かります）。回答の画面を表示してから最初に答えるまでの時間は `first_input_client_t − shown_client_t` です。

質問紙の設問（`instruments/questionnaire.json`）のうち、データの質の確認に使うもの：

| 設問 | 内容 | 値 |
|---|---|---|
| q_attention | 注意確認「この質問では「3」を選んでください。」（質問紙の途中） | 1〜5。3 なら合格 |
| q_external_ai | このシステム以外の AI を使ったか | 0：使わなかった ／ 1：少し使った ／ 2：よく使った |
| q_effort | どのくらい真剣に取り組んだか（前置き「この回答は謝礼や成績には一切影響しません。正直にお答えください。」の後） | 1：全く真剣でなかった 〜 5：とても真剣だった |
| q_data_use | データを研究の分析に使ってよいか | 0：はい ／ 1：いいえ、途中で真剣に取り組めなかった |

履修状況（`instruments/background.json`。同意・環境確認の直後、時間上限なし・必須）：bg1「配列と関数を学んだか」（0 はい ／ 1 いいえ ／ 2 わからない）、bg2「ポインタを学んだことがあるか」（0 ない ／ 1 少しある ／ 2 ある）、bg3「プログラムを書いた経験」（0 授業の課題のみ ／ 1 授業以外でも少し ／ 2 授業以外でもよく書く）。

設問の中身と正解は `instruments/*.json` にあり、版は書き出しの manifest.json に記録しています。

## 9. 既存の書き出し（管理画面の zip）

| ファイル | 1 行の単位 | 主な列 |
|---|---|---|
| judgments/<ID>_cycles.csv | サイクル | cycle_id, task_id, phase, start_t, end_t, close_reason, state, hs, hs_reason, hs_conflict, ru, ru_reason, ru_basis, D, D_norm, D_adapt, D_integration_tokens, S, S_dist, C, C_paste, C_transcribed, C_range, c_den, c_num, transcribed_tokens, transcribe_matches, T, T_runs, T_test, T_fix, E, I, Q, text_similarity, mapped_block, mapping_kind, intervened, support_types, off_task, idle_gaps, blocked_pastes, away_count, away_s, away_unknown, burst_typed_max, interruptions, interruption_s, gap_reasons, contamination_suspected, response_latency, response_latency_per_100chars, response_latency_reason, unknown_reasons, review, prompt_event_ids, rule_version, config_hash |
| judgments/<ID>_decisions.csv | 介入の機会（新規質問の送信） | DECISION と同じ列 |
| judgments/<ID>_judgments.json | 参加者 | 上の 2 つと、規則の設定・異常の記録 |
| summary/features_compare.csv | 質問 | 判定用と比較用のモデルの h1〜h4 などと応答時間 |
| summary/support_by_group.csv | 群 × 支援の種類 | 選んだ回数・提示した回数・出せなかった回数と率 |
| summary/support_infeasible_by_group.csv | 群 × 理由 × 種類 | 出せなかった件数 |
| manifest.json | 書き出し全体 | 規則の版、サーバ設定、プロンプト・教材・質問紙の版、参加者表（参加コードを除く） |

サイクルの特徴量の意味は仕様 §4 のとおりです（D・D_adapt・S・C・T・T_test・T_fix・E・I・Q・response_latency）。
書き出しの zip には、次の「分析用の表」（`analysis/`）も入ります。

## 10. 分析用の表（管理画面「分析用の表をダウンロード」。`server/analysis.py`）

- 保存済みのイベントから作ります。判定（サイクル表・介入の機会の表）はログを今の rule_version で再生した結果で、LLM は呼びません。
- 参加者 ID は匿名 ID のまま出し、参加コードは出しません。負荷試験の参加者（note=loadtest）は除きます。
- 文字コードは UTF-8（BOM つき。Excel でそのまま開けます）。真偽値は True/False、欠損は空欄です。リストと辞書は JSON 文字列で出します。
- 時刻はサーバ時刻（Unix 秒）、`_s` は秒、`_ms` はミリ秒です。

### 10.1 参加者表 `participants.csv`（1 行 = 参加者）

| 列 | 意味 | 用途 |
|---|---|---|
| participant_id, group, allocation_slot, note, loadtest, created_t | 匿名 ID、群、割付表の行、実験者のメモ、負荷試験か、発行時刻 | 全部 |
| session_start_t, rule_version, config_hash, server_config_hash | 開始時刻と、その時点の規則・設定の版 | 再 |
| status | completed ／ declined（同意しなかった）／ stopped ／ expired ／ in_progress ／ not_started | RQ3, 質 |
| phases_reached, last_phase | 到達したフェーズ（JSON）と最後のフェーズ | RQ3, 質 |
| consent, env_ok, mobile | 同意、環境確認の結果、スマートフォンか | 質 |
| eligible | 対象条件に合うか（ELIGIBILITY。未回答は空欄）。分析から除外するときに使います | 質 |
| bg1, bg2, bg3 | 履修状況の回答（選択肢の番号。§8） | 質 |
| {phase}_time_s, {phase}_end_reason | intro・pretest・main・post・posttest・questionnaire の所要秒数と終わり方（completed・timeout・admin など）。所要秒数は実時間で、一時停止した時間を含む | RQ3 |
| {phase}_pause_s | そのフェーズで一時停止していた秒数（2026-12-13）。停止を除いた所要時間は {phase}_time_s − {phase}_pause_s | RQ3 |
| {phase}_tasks_total, {phase}_tasks_passed | intro・main・post の課題数と合格した課題数 | RQ2, RQ3 |
| {task_id}_reached, _passed, _time_s, _submits | 課題ごと：着手したか、合格したか（未着手は空欄）、TASK_START から TASK_END までの秒数、提出回数 | RQ2, RQ3 |
| {task_id}_pause_s | その課題の途中で一時停止していた秒数（_time_s に含まれる） | RQ3 |
| {task_id}_final_pointer_arith | 課題終了時のコードにポインタ演算があるか（構文エラーは空欄）。主課題3の確認に使います | RQ2 |
| questions, questions_intro, questions_main, questions_post | 質問の数（PROMPT_DRAFT_SUBMIT） | RQ1, RQ3 |
| ai_errors | 学習者用 AI の応答に失敗した回数 | 費, 質 |
| decision_rule | 判定の規則（hs_now_ru_prev など） | 再 |
| new_questions | 新しい質問の数（判定の数から確認の質問を除いたもの） | RQ1, RQ3 |
| opportunities_eligible | 判定機会の数（両群で定義は同じ） | RQ3 |
| interventions | 介入数（提示した支援。SUPPORT_SHOWN の数） | RQ3 |
| reason_{理由} | 理由別の判定の件数（followup・first_in_phase・cap_reached・support_disabled_phase・group_unset・pending_hs・pending_ru・off_task・contamination・non_candidate・candidate・uniform）。それ以外は reason_other（v1.5-dev.5 で prev_intervened の列を外した。表は今の規則で再生した判定から作るので通常は出ない） | RQ3 |
| supports_decided, supports_shown, supports_infeasible | 支援を選んだ回数・提示した回数・出せなかった回数 | RQ3 |
| support_time_excl_rating_s | 提示した支援の所要時間の合計（必要性の評価の回答時間を除く） | RQ3 |
| necessity_rating_mean, necessity_ratings_n | 支援ごとの必要性の評価（1〜4）の平均と件数 | RQ3 |
| pretest_score, posttest_score | 選択式の正解数（記述の設問は含みません。フェーズに到達していなければ空欄）。事前テストが pre-2 のときは pretest_score は空欄で、代わりに下の prereq_score を使います | RQ2 |
| pretest_version | 事前テストの版（pre-2。それより前のポインタの事前テストでは空欄） | 再 |
| prereq_score | 前提知識得点（P1〜P6 の正答数、0〜6）。**事前の力の調整（共変量）と群の偏りの確認に使います**（2026-12-15 から。それまでの pretest_score の代わり） | RQ2 |
| pointer_check_score, pointer_prior_flag | ポインタ確認得点（Q1〜Q2 の正答数、0〜2）と、ポインタ既習の疑い（2 問とも正解で 1）。疑いのある参加者を除いた分析と除かない分析を両方行います | RQ2 |
| dont_know_count | 事前テストで「分からない」を選んだ設問の数 | 質 |
| pretest_choice_items, posttest_choice_items | 選択式の設問数 | RQ2 |
| pretest_answered, posttest_answered | 回答した設問数（記述を含む） | RQ2, 質 |
| q_mental, q_frustration, q_support_burden, q_support_need, q_attention, q_external_ai, q_external_other, q_effort, q_data_use, q_comment | 質問紙の回答（§8） | RQ3, 質 |
| attention_pass | 注意確認に正しく答えたか（未回答は空欄） | 質 |
| away_count, away_s, away_unknown | タブ離脱の回数、合計秒数、長さが分からない離脱の数（再読込をまたいだものなど） | 質 |
| pastes_blocked, unblocked_external_pastes | 外部からの貼り付けを遮断した回数と、遮断をすり抜けた貼り付けの回数 | 質 |
| resumes, resume_gap_s, resumes_over_limit | 中断後の再開の回数・中断の合計秒数・30 分を超えた中断の数 | RQ3, 質 |
| pauses, pause_s, pauses_auto_resumed | 一時停止の回数・停止の合計秒数・合計の上限で自動再開した数（2026-12-13） | RQ3, 質 |
| client_gaps, page_opens, sandbox_errors | 連番の欠落、ページを開いた回数、実行環境の障害 | 質 |
| llm_calls, llm_cost_usd, llm_cost_research_usd | LLM の呼び出し回数と費用（学習者の利用分・研究用の比較分） | 費 |
| llm_tokens_input, llm_tokens_output | 入力・出力のトークン数の合計 | 費 |

### 10.2 サイクル表 `cycles.csv`（1 行 = サイクル）

`participant_id`、`group` と、§9 の `<ID>_cycles.csv` と同じ列（状態・HS・RU・特徴量・Unknown の理由など）です。

v1.5-dev.3（2026-12-14）で足した列：

| 列 | 意味 |
|---|---|
| C_paste | 対象範囲のトークンのうち、AI 回答から貼り付けた文字の割合 |
| C_transcribed | 対象範囲のトークンのうち、AI 回答のコードを見ながら手で写した文字の割合（由来 ai_transcribed）。C ＝ C_paste ＋ C_transcribed |
| transcribed_tokens | そのサイクルで写しと判定したトークン数（対象範囲の外も含む） |
| transcribe_matches | 写しの内訳：[{response_id, block_id, tokens, exact（値そのもので一致）, normalized（識別子をそろえて一致）}] |

v1.5-dev.4（2026-12-14）で C の分母を変え、列を足した（dev.3 までの設定で再生した行は空）：

| 列 | 意味 |
|---|---|
| C | c_num ÷ c_den（dev.3 までは対象範囲全体が分母。その値は C_range） |
| C_paste・C_transcribed | 分母を c_den にした内訳（C ＝ C_paste ＋ C_transcribed） |
| C_range | 旧定義の C（対象範囲全体を分母とする値）。記録のみ、判定に使わない |
| c_den | 対象範囲のうち、このサイクルで入力・変更され、終了時点で残っているトークン数 |
| c_num | c_den のうち由来が AI（貼り付け・写し）のトークン数。c_min_ai_tokens（20）未満なら C による規則3を当てはめない（ru_reason=ai_tokens_below_min） |

### 10.3 判定の表 `opportunities.csv`（1 行 = 判定＝質問の送信ごと。v1.5 では確認の質問も reason=followup として 1 行）

`participant_id`、`group`、DECISION と同じ列（§5。判定は再生で作り、`ru_finalize_ms` だけは保存済みの DECISION から取ります）に、次を加えます。

| 列 | 意味 |
|---|---|
| final_outcome | outcome に、後から分かった実施不能（支援の生成・検証の失敗など）を反映したもの |
| shown | 支援を実際に提示したか |
| infeasible_event_reason | SUPPORT_INFEASIBLE の理由（condition_unmet・生成の失敗など。なければ空欄） |
| support_end_reason | 提示した支援の終わり方 |

### 10.4 支援表 `supports.csv`（1 行 = 提示した支援）

| 列 | 意味 |
|---|---|
| participant_id, group, opportunity_id, task_id, prompt_event_id | 参加者と機会、課題、もとの質問 |
| support_type, timing | 支援の種類と時機（pre_send・post_response） |
| decision_t, shown_t, end_t | 介入判断・提示・終了の時刻 |
| end_reason, end_by | 終わり方（completed・skipped・aborted・timeout）と中断の契機 |
| decision_to_shown_s | 介入判断から提示までの秒数（生成と検証の待ち時間） |
| duration_s | 提示から終了までの秒数 |
| rating_s | 必要性の評価に答えた秒数 |
| duration_excl_rating_s | 支援の所要時間（duration_s − rating_s）。RQ3 の集計に使います |
| answers, retried | 回答の回数（自己評価は除く）と、再挑戦したか（2 回以上） |
| hint_used, skipped | ヒントを見たか、スキップしたか |
| support_runs | 支援の中での実行回数 |
| correct, met_count, rubric_n | 最後の回答の採点（正誤、記述式の満たした観点の数と観点の数） |
| send_mode | P-A の送信方法（appended・original） |
| rating, rating_label | 必要性の評価（1〜4） |
| generation_attempts, generation_ms | 生成の試行回数と、生成にかかった時間の合計 |
| support_spec_version, generation, source | 支援問題の仕様の版・作り方・出どころ（§7。sp-2） |
| bank_item_id, bank_status, repeat_shown | 問題バンクの問題の ID・status・一巡後の再提示か |
| input, lines, line_reason, distractor_misconceptions | 動作予測の入力、自己説明の行と選んだ理由、誤りの選択肢の誤解の ID |
| skip_reason, skip_rejected_early, skip_dialog_opened, skip_dialog_back | スキップの理由、30 秒前のスキップを拒否した回数、理由の画面を開いた・戻った回数 |
| low_engagement_answers, low_engagement, low_engagement_conditions, first_response_s | 形だけの解答の数、1 つでもあれば 1、当たった条件、初回の解答までの秒数 |

`supports_summary.csv`（sp-2）：参加者ごと（participant_id）と群ごと（participant_id=ALL）・支援の種類ごとの、提示数、スキップ数と割合、スキップの理由の内訳、30 秒前のスキップの拒否の件数、解答数と形だけの解答の割合、一巡後の再提示の数、問題の出どころ（source）ごとの数と割合。質問の具体化は除きます。

### 10.4b 自己説明の採点の確認表 `self_explain_grading.csv`（1 行 = 自己説明の解答 × 採点の観点。sp-2）

| 列 | 意味 |
|---|---|
| participant_id, group, opportunity_id, task_id, attempt | 参加者・機会・課題・何回目の解答か |
| source, line_reason, lines, highlighted_code | 問題の出どころ、行を選んだ理由、説明させた行とそのコード |
| answer | 学習者の解答 |
| rubric_id, criterion, met, evidence, feedback | 観点の ID と内容、LLM の判定（1／0）、根拠の箇所、学習者に返したフィードバック |
| llm_call_id | 採点に使った LLM_CALL |
| human_met, human_note | 人手の確認を書き込む空欄 |

### 10.5 テスト表 `tests.csv`（1 行 = 参加者 × 事前・事後テストの設問）

フェーズに到達した参加者だけ、全設問の行を出します（未回答の設問も行があります）。

| 列 | 意味 |
|---|---|
| participant_id, group | 参加者 |
| phase, form, instrument_version | pretest（A 版）／ posttest（B 版）と、設問ファイルの版 |
| item_id, item_no, topic, type | 設問、番号、区分（pointer_trace・pass_by・array_pointer・code）、型（choice・code） |
| answered, answer | 回答したかと、最後の回答（選択肢の番号、記述） |
| correct | 選択式の正誤（未回答は False）。記述の設問は空欄 |
| manual_score | 記述の設問の人手採点を書き込む空欄 |
| first_input_client_t, last_input_client_t, changes, focus_ms | 設問ごとの回答時間（§8）。提出時の値、なければ最後の回答時の値 |
| time_to_first_input_ms | 回答の画面を表示してから、その設問に最初に答えるまでのミリ秒 |
| submitted | 提出して確定したか（False は時間切れ） |
| category, pretest_version | pre-2 の区分（prereq・pointer_check）と版 |
| choice, choice_text, result | pre-2 の選んだ選択肢（instrument の並びの番号か dont_know）、その文字列、correct・wrong・dont_know（correct 列は result=correct のとき True） |
| answer_first_s, answer_last_s | pre-2 からの解答時間：フェーズの開始から、その設問の最初・最後の回答を受けるまでの秒数（サーバの受信時刻。タブが非表示だった時間を引く） |
| item_s | pre-3 からの問ごとの時間：その設問に最初に答えるまでの、直前の回答（どの設問でも。最初の回答ならフェーズの開始）からの秒数（サーバの受信時刻。タブが非表示だった時間を引く）。迷った問や読まずに答えた問を見分けるのに使います。回答は約 0.8 秒ごとにまとめて保存されるので、0.8 秒以内に続けて答えた問は 0 に近い値になります |

`pretest_summary.csv`（pre-2）：群ごと（group=ALL は全体）の、前提知識得点の人数・平均・標準偏差・分布（0〜6 点の人数）、ポインタ確認得点の平均、ポインタ既習の疑いの人数。subset=all（全員）と subset=excl_pointer_prior（疑いのある参加者を除く）の両方を出します。

### 10.6 回答の表 `responses.csv`（1 行 = 学習者用 AI の回答。2026-12-14）

| 列 | 意味 |
|---|---|
| participant_id, group, phase, task_id | 参加者・群・フェーズ・課題 |
| response_id, prompt_event_id, opportunity_id | 回答、対応する質問、その質問の判定 |
| followup, hs_now | 確認の質問か（判定の reason=followup）、質問の HS（判定時の hs_now） |
| revised | 質問の明確化で書き換えた文面を送ったか |
| learner_ai_prompt_version | 学習者用 AI のプロンプトの版 |
| n_code_blocks, full_program_in_response, full_program_main, full_program_targets, full_program_method | AI_RESPONSE の監視の項目（§5） |

`responses_summary.csv`：質問の HS と確認の質問かどうかごとの、回答数・完成コードを含んだ回答数・その割合（learner-v2 より前の回答は数えない）。

## 11. 時系列の閲覧（管理画面）

管理画面の「時系列」は、上のイベントを時刻順に並べて表示するだけで、記録は増やしません。時系列に出さないイベントは CODE_SNAPSHOT・LLM_CALL・CLIENT_INFO・COPY_IN_EDITOR・TEST_ANSWER・QUESTIONNAIRE_ANSWER・PROMPT_FEATURES_SHADOW・PROMPT_FEATURES_REVISED です（分析用の表か zip のイベントログで見ます）。判定はログの再生で作り、保存済みの DECISION と一致するかを表示します。
