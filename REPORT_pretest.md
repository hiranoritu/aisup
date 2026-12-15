# REPORT：事前テストを前提知識テスト（pre-2）に変更（2026-12-15）

ブランチ：`feature/pretest-prereq`（`feature/v1.5-support-bank` から分岐。main には統合しない）
事前テストの版：`pretest_version = "pre-2"`（PHASE_START・TEST_ANSWER・FORM_SUBMIT と分析用の表に記録）。
判定規則と支援問題の仕様は変えていない（rule_version v1.5-dev.4、support_spec_version sp-2 のまま）。

---

## 1. 変更したファイル

| ファイル | 内容 |
|---|---|
| `instruments/pretest.json` | 8 問（P1〜P6：prereq、Q1〜Q2：pointer_check）に差し替え。問題文・コード・選択肢は案のとおり。正答（answer）、誤りの選択肢ごとの理由（distractor_reasons）、区分（category）、「分からない」（dont_know）、並べ替え（shuffle）を付けた |
| `server/instruments.py`（新規） | 選択肢の並べ替え（参加者と設問ごとのハッシュ。「分からない」は常に最後）、表示の番号から元の並びへの変換、correct／wrong／dont_know の判定、得点（prereq_score・pointer_check_score・pointer_prior_flag） |
| `server/session.py` | 画面に送る設問（並べ替えた選択肢。正答・理由・区分は送らない）、回答の検証（表示の選択肢の数で）、TEST_ANSWER に choice・choice_text・result・category・pretest_version、FORM_SUBMIT に得点、PHASE_START に pretest_version |
| `server/analysis.py` | 参加者表に prereq_score（共変量）・pointer_check_score・pointer_prior_flag・dont_know_count・pretest_version（pre-2 では pretest_score を空欄にする）、テスト表に選んだ選択肢・正誤・解答時間、`summarize_pretest`（群ごとの平均・分布、既習の疑いを除いた集計） |
| `server/app.py` | 分析用の zip に `analysis/pretest_summary.csv` |
| `server/settings.py` | 事前テストの制限時間 600 秒 → 420 秒。主演習（2700 秒）は変えていない |
| `docs/spec_v1.5.md`・`docs/data_dictionary.md`・`README.md` | 仕様（§9）、記録の項目、決定の記録 |
| `tests/test_pretest_prereq.py`（新規） | 追加したテスト（19 件） |
| `tests/test_analysis_tables.py`・`tests/test_records_v2.py`・`tests/test_tasks_topic.py`・`tests/test_labeling.py` | 新しい事前テストに合わせた修正（設問 ID、得点の列、事前と事後が同じ構成であることの確認を外す、制限時間） |

テスト：`python -m pytest` で **395 passed**（既存 376 件＋新しいテスト 19 件。うち 8 件は Docker のサンドボックスで実行）。

### 1.1 追加したテスト

- （Docker）8 問それぞれ：サンドボックスの検査（警告オプション付きのコンパイル、ASan/UBSan、3 回の実行で出力が一致）を通り、コンパイルの警告がなく、出力が登録した正答と一致し、誤りの選択肢のどれとも一致しない
- 問題文・区分・選択肢の数・メタデータ
- 並べ替え：「分からない」が常に最後、同じ参加者なら同じ並び、参加者によって並びが変わる
- 画面に正答・誤りの理由・区分を送らない
- 回答の記録（correct／wrong／dont_know、選んだ選択肢の文字列、版）、範囲外の番号を受け付けない
- 提出時の得点（prereq_score・pointer_check_score・pointer_prior_flag・「分からない」の数）
- 解答時間（サーバの受信時刻。タブが非表示だった 20 秒を差し引く）
- 群ごとの集計と、既習の疑いの参加者を除いた集計、分析用の zip
- 事前テスト中は AI・実行・教材を使えない
- 制限時間が 7 分で主演習は 45 分のまま、主演習の時間は設定ファイルで変えられる

---

## 2. 事後テストとの重なり（修正はしていない）

事後テスト（`instruments/posttest.json`、B 版）の 6 問の選択式と比べた。

| 事前テスト | 事後テスト | 重なり |
|---|---|---|
| **P4**（add10：値渡しで呼び出し元は変わらない） | **post3**（f：x = x + 10 の値渡し） | **同じ**。関数名・値（a=5／a=2）が違うだけで、コードの形も問われる内容も同じ |
| **P5**（inc：値渡しと戻り値） | **post4**（h(int *x, int y)：ポインタ引数と値引数） | **一部同じ**。post4 の値引数 y の部分（呼び出し元の b は変わらない）は P5 と同じ内容 |
| **Q1**（*p = 8 で a が変わる） | **post1**（*p = 2 の後に p を付け替える）、**post2**（別のポインタ q を通して代入） | **ほぼ同じ内容**。post1 の前半は Q1 と同じ（ポインタを通した代入で元の変数が変わる） |
| **Q2**（swap：ポインタ引数で交換） | **post4**（ポインタ引数で呼び出し元を 2 倍にする） | 問われる内容が近い（ポインタ引数で呼び出し元の変数を書き換える） |
| P1・P2・P3・P6 | — | 同じ・ほぼ同じものはない。post5・post6（配列とポインタ）とは題材の配列が共通するだけ |

P3 と post3 は字句の並びの類似度が 0.82 と高いが、短いプログラムの共通部分（main・printf など）によるもので、問われる内容（戻り値の連鎖と値渡し）は違う。

---

## 3. 主演習・導入の課題との類似

| 事前テスト | 課題 | 類似 |
|---|---|---|
| **Q2** | **main_swap** | **Q2 の swap の本体（int t = *x; *x = *y; *y = t;）と呼び出し（swap(&a, &b)）は、main_swap の模範解答の swap_ptr とほぼ同じ**。事前テストで正答は見せないが、main_swap の答えの形を一度見ることになる |
| Q1 | main_swap | 概念（*p への代入）は swap_ptr の中で使うが、コードの形は似ていない |
| P4・P5 | main_swap | main_swap の初期コードの swap_value（値渡しでは入れ替わらないことを実行して確かめる）と同じ概念 |
| **P6** | **intro_sum（導入の練習課題）** | **P6 の total(int b[], int n) は、練習課題の模範解答 sum_array(int a[], int n) とほぼ同じコード**（配列と要素数を受け取り、ループで合計を返す） |
| P2 | intro_sum | 練習課題の max_array（最大値）と題材が近い（P2 は最大値の位置） |

**注意**：実験の流れは「導入（intro_sum）→ 事前テスト」の順なので、P6（と P2）は直前に解いた練習課題とほぼ同じ内容になる。前提知識得点が練習の直後の効果で高めに出る可能性がある。事前テストを導入の前に置く、P6 を練習課題と違う形（例：配列の要素を数える関数）にする、のどちらかを検討してください。

---

## 4. 迷った点と、その判断

1. **選択肢の並べ替えの種**：支援問題と同じ `stable_order` を使い、種は「参加者 ID と設問 ID」にした（参加者ごとに並びが変わり、位置の偏りが打ち消される。同じ参加者なら再読み込みしても同じ並び）。
2. **回答の記録の形**：画面の仕組みを変えないよう、TEST_ANSWER の `answer` は画面に表示した並びでの番号のままにし、元の並びの番号を `choice`（「分からない」は `dont_know`）、正誤を `result` として別に記録した。分析では answer から choice を計算し直して採点する（記録の値と同じになる）。
3. **解答時間**：テストは 1 画面に全問を出し、約 0.8 秒ごとに自動保存する仕組みなので、1 問ごとの「表示から解答まで」は測れない。代わりに「フェーズの開始から、その設問の最初の回答・最後の回答をサーバが受けるまでの秒数（タブが非表示だった時間を引く）」を `answer_first_s`・`answer_last_s` とした。画面が測る設問ごとの時間（first_input_client_t など）もこれまでどおり残る。
4. **pretest_score の扱い**：pre-2 では、これまでの pretest_score（事前テストの正答数）を空欄にし、共変量は prereq_score に置き換えた（Q1・Q2 を含む正答数を共変量に使わないため）。
5. **得点の記録**：FORM_SUBMIT に得点を残すが、時間切れで提出されなかった場合は FORM_SUBMIT がないので、分析用の表では回答から計算し直す。
6. **pointer_prior_flag**：指示どおり pointer_check_score = 2 のとき 1。Q1・Q2 の誤りの選択肢には理由がないので、distractor_reasons は空（null）にした。
7. **「分からない」の表記**：案のとおり「分からない」にし、事前テストの説明文も合わせた。事後テストの選択肢は「わからない」のまま（変えていない）で、表記が揃っていない。
8. **以前の事前テスト（A 版）**：ファイルを差し替えたので、A 版はリポジトリの履歴にだけ残る。A 版で受けた開発用のデータは、新しい設問 ID と合わないため、分析用の表では事前テストの行が出ない（本番のデータはまだない）。
9. **事前テスト中の制限**：AI・実行・教材は、これまでどおり課題のフェーズでしか使えない（変更なし。テストで確認した）。

---

## 5. 確認していただきたい点

- 上の 3 の「注意」（P6・P2 と導入の練習課題の重なり）。
- 2 の重なり（P4 と post3 は同じ形）。事後テストから外すか形を変えるかは、ご指示どおり修正していない。
- Q2 と main_swap の近さ（案の「気になる点」のとおり）。差し替える場合は「ポインタで 1 つの値を 2 倍にする関数」などにできる（ただし post4 と近くなる）。
- 浮いた 3 分を主演習に回すかどうか（`phases` の main の `time_limit_s` を変えるだけで変えられることを確認済み）。
