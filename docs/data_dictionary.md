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
| participant_id | str | 匿名参加者 ID（例：P001）。氏名などとの対応表はシステムの外で管理します | 全部 |
| token | str | 参加コード。**書き出しには含めません** | — |
| grp | str | 群：`adaptive`（適応支援群）または `uniform`（一律支援群） | 全部 |
| created_t | float | 参加コードを発行した時刻 | 質 |
| note | str | 実験者のメモ。`loadtest` は負荷試験用で、分析と集計から除きます | 質 |
| slot | int? | ブロック無作為化の割付表の行番号 | 再 |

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
| | ignored_type / reason | str? | 受け付けなかった端末イベントの種類と理由（not_in_task・bad_payload） | 質 |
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
| | features.off_task | int | 課題と無関係な質問か | RQ1, 質 |
| | features.spans | object | h2〜h4 の根拠となる原文の抜き出し | RQ1 |
| | model / prompt_version / llm_call_id / raw | str | 使ったモデル、プロンプトの版、LLM_CALL への参照、モデルの出力 | 再 |
| PROMPT_FEATURES_SHADOW | （PROMPT_FEATURES と同じ） | | 比較用のモデル（features_shadow）による抽出。判定には使いません | RQ1 |
| PROMPT_FEATURES_REVISED | （PROMPT_FEATURES と同じ） | | P-A 支援で書き換えた文面（原文＋一文）の質問特徴。判定と同じモデルで、書き換えが起きたときだけ裏で抽出します。仕様 §3 の参考値で、判定には使いません | RQ1 |
| PROMPT_SENT | text | str | 実際に AI へ送った文面 | RQ1 |
| | revised / original_text / appended_text | bool / str / str | P-A 支援で書き足したかどうかと、原文・書き足した文 | RQ1, RQ3 |
| AI_RESPONSE | response_id / prompt_event_id | str | 回答 ID と、対応する質問 | RQ1 |
| | text | str | 回答の全文（コードブロックを含む） | RQ1 |
| | model / llm_call_id | str | モデル名と LLM_CALL への参照 | 費, 再 |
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
| DECISION | opportunity_id / prompt_event_id / cycle_id | str | 介入の機会の ID、送信された質問、その時点のサイクル | RQ1, RQ3 |
| | group / phase_name | str | 群と実験フェーズ（main でだけ支援します） | RQ3 |
| | eligible / cooldown | bool | 両群共通の適格性（判定窓がそろったか）と、間隔をあける規則に当たったか | RQ3 |
| | window_cycle_ids / window_states / candidate_cells | list | 判定窓のサイクルとその状態、候補のセル | RQ1, RQ3 |
| | support_type / timing | str? | 選んだ支援（null は非介入）と時機（pre_send・post_response） | RQ3 |
| | reason | str | 判断の理由（例：`not_two_candidates:pending`） | RQ3 |
| | rule_version / config_hash / t | str / str / float | 判定の版と時刻 | 再 |

## 6. エディタと実行

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| CODE_EDIT | offset / delete_len / insert_text | int / int / str | 変更した位置、削除した文字数、挿入した文字列 | RQ1, RQ2 |
| | kind | str | typed ／ paste ／ undo ／ redo ／ other | RQ1, RQ2 |
| | source | object? | 貼り付けの由来：{type: ai, response_id, block_id} ／ {type: editor} ／ {type: external} | RQ1 |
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
| SUPPORT_INFEASIBLE | opportunity_id / support_type | str | 支援を出せなかった機会と種類 | RQ3, 費 |
| | reason | str | 出せなかった理由（生成の失敗・検証の不合格・時間切れなど） | RQ3, 費 |
| | attempts[] | list | 生成の試行ごとの所要ミリ秒と理由 | 費 |
| SUPPORT_ANSWER | opportunity_id / attempt | str / int | 機会と、何回目の回答か（2 以上は再挑戦） | RQ3 |
| | answer | any | 学習者の回答（選択肢の番号、記述、P-A では {choice, sentence, mode}） | RQ3 |
| | result | object? | 採点結果（correct、記述式の観点の met・unmet、コードのテスト結果など） | RQ3 |
| | self_assessment | list? | 自己評価式の支援での 0/1 の自己評価 | RQ3 |
| | done | bool | この回答で支援が終わるか | RQ3 |
| | llm_call_id | str? | 記述式の採点に使った LLM_CALL | 費 |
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

支援 1 回の所要時間は SUPPORT_SHOWN から SUPPORT_END までの時間から、必要性の評価に答えた時間（SUPPORT_RATING.rating_ms）を除いたものです。

**必要性の評価**：学習者が支援を完了したとき（reason=completed）だけ、フィードバックの後に 1 問尋ねます（両群同じ文面・必須）。スキップ・時間切れ・中断と、P-A（送信前の質問の具体化。フィードバックがない）では尋ねません。SUPPORT_RATING は SUPPORT_END の直前に記録され、in_support=true です。

## 8. テストと質問紙

| イベント | 項目 | 型 | 意味 | 用途 |
|---|---|---|---|---|
| TEST_ANSWER | phase / item_id | str | pretest（A 版）／ posttest（B 版）と設問 ID。設問の区分（topic：指す値の追跡・値渡しと参照渡し・配列とポインタ・記述）は `instruments/*.json` にあります | RQ2 |
| | answer | int / str / list | 回答（選択肢の番号、記述、コード）。設問が変わるたびに記録します（約 0.8 秒ごとの自動保存） | RQ2 |
| | timing | object? | その時点の設問ごとの回答時間（下の表） | RQ2, 質 |
| QUESTIONNAIRE_ANSWER | phase / item_id / answer / timing | — | 質問紙（background：履修状況、questionnaire：終了時の質問紙）の回答。記録の仕方は TEST_ANSWER と同じ | RQ3, 質 |
| FORM_SUBMIT | phase | str | テスト・質問紙を確定して提出した（時間切れのときは記録されません） | 質 |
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
| judgments/<ID>_cycles.csv | サイクル | cycle_id, task_id, phase, start_t, end_t, close_reason, state, hs, hs_reason, hs_conflict, ru, ru_reason, ru_basis, D, D_norm, D_adapt, D_integration_tokens, S, S_dist, C, T, T_runs, T_test, T_fix, E, I, Q, text_similarity, mapped_block, mapping_kind, intervened, support_types, off_task, idle_gaps, blocked_pastes, away_count, away_s, away_unknown, burst_typed_max, interruptions, interruption_s, gap_reasons, contamination_suspected, response_latency, response_latency_per_100chars, response_latency_reason, unknown_reasons, review, prompt_event_ids, rule_version, config_hash |
| judgments/<ID>_decisions.csv | 介入の機会（新規質問の送信） | DECISION と同じ列 |
| judgments/<ID>_judgments.json | 参加者 | 上の 2 つと、規則の設定・異常の記録 |
| summary/features_compare.csv | 質問 | 判定用と比較用のモデルの h1〜h4 などと応答時間 |
| summary/support_by_group.csv | 群 × 支援の種類 | 選んだ回数・提示した回数・出せなかった回数と率 |
| summary/support_infeasible_by_group.csv | 群 × 理由 × 種類 | 出せなかった件数 |
| manifest.json | 書き出し全体 | 規則の版、サーバ設定、プロンプト・教材・質問紙の版、参加者表（参加コードを除く） |

サイクルの特徴量の意味は仕様 §4 のとおりです（D・D_adapt・S・C・T・T_test・T_fix・E・I・Q・response_latency）。分析用の表（参加者表・サイクル表・介入の機会の表・支援表・テスト表）は、これから追加して、この文書に列を書き足します。
