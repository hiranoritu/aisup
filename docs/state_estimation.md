# 状態推定の説明：サイクル状態と判定状態

仕様 v1.5（`docs/spec_v1.5.md` §3〜§7）の要点を、実装（`engine/`）に沿って説明する。項目の意味の一覧は `docs/data_dictionary.md`。

## 1. サイクル

- 新しい質問を送ると、新しいサイクルが始まる。確認の質問（直前の AI 回答についての追質問）は、今のサイクルに含める（§13-1 案A。LLM の `is_followup` と確信度で決める）。
- サイクルが閉じるのは、次の新しい質問の送信、課題の終了・切替、フェーズの終了のとき。
- 支援中の操作（支援の UI 内の実行・回答など）は、RU の計算に入れない。

## 2. サイクル状態（RQ1 の分析に使う。v1.5 でも変更なし）

サイクル状態は、**1サイクル内の HS × RU** である。

- **HS**：サイクルの最初の質問の原文から、LLM が抽出した h1〜h4 で決める（§3）。質問の明確化で書き換えた後の文面は使わない。
  - h3 か h4 があれば Constructive、h2 があれば Active、どれもなければ Passive。
  - 特徴抽出に失敗したら Unknown。
- **RU**：そのサイクルの操作（コードの変更・実行・確認の質問）から、規則 1〜4 で決める（§4。rule_version v1.4-dev.1 の規則）。
  - 規則1 → Constructive：E=1 かつ（T_test≥2 または I=1）。
  - 規則2 → Active：D_adapt≥0.10、S=1、Q=1 のどれか。
  - 規則3 → Passive：C≥0.80 かつ D_adapt<0.10、または無変更での採用。
    - C は AI 由来のトークンの割合。v1.5-dev.3 から、貼り付け（`C_paste`）に加えて、AI 回答のコードを見ながら手で写した並び（`C_transcribed`。由来 `ai_transcribed`）も数える（`engine/transcribe.py`）。
  - どれでもない、または上の規則が不明なら Unknown。Unknown を Passive や 0 に置き換えない。
- 状態は「A-P」などと書く。HS か RU が Unknown なら Pending。
- 記録：サイクル表（`cycles.csv`）。列は v1.4 から変えていない。

## 3. 判定状態（支援の選択にだけ使う。v1.5 で追加）

新しい質問 n の送信時点（PROMPT_FEATURES を受けた時点）で、次の判定状態を作る。

> **判定状態 = HS(n) × RU(n−1)**

- **HS(n)**：いま送った質問 n の HS。送信時点で分かる。
- **RU(n−1)**：直前の完了サイクルの RU。条件は同じフェーズ内であること（課題はまたいでよい）。
  - 質問 n の送信でサイクル n−1 が閉じるので、エンジンはまず n−1 を閉じて RU(n−1) を確定し、その後で判定する。
- 質問 n の RU はまだ分からない（回答を使う前なので）。そのため RU には n−1 のものを使う。一方、質問の内容（HS）は今回のものを使える。これが v1.4 までの規則との違いである。
- 前回のサイクル状態（HS(n−1) × RU(n−1)）が候補かどうかは判定に使わず、`prev_cycle_cell` として記録だけする。

### 3.1 判定の手順

| 順 | 確認すること | 当たったとき（reason） | 結果（outcome） |
|---|---|---|---|
| 1 | 確認の質問か | followup（サイクル n−1 は閉じない） | not_eligible |
| 1 | 支援しないフェーズか（練習・後続課題） | support_disabled_phase | not_eligible |
| 1 | 質問 n が学習目標外か（off_task=1 で根拠の箇所あり。v1.5-dev.2） | off_task | not_eligible |
| 1 | 同じフェーズに完了サイクルがあるか | first_in_phase | not_eligible |
| 1 | n−1 で支援を提示したか（SUPPORT_SHOWN。実施不能だけなら当たらない） | prev_intervened | not_eligible |
| 1 | 課題ごとの上限 `max_supports_per_task` に達したか（既定は無効） | cap_reached | not_eligible |
| 2 | HS(n) が Unknown か | pending_hs | no_intervention |
| 2 | RU(n−1) が Unknown か | pending_ru | no_intervention |
| 2 | n−1 が外部 AI 利用の疑いで保留の対象か（§13-9 案B のときだけ） | contamination | no_intervention |
| 3 | 判定状態が非候補（P-C, A-A, A-C, C-C）か | non_candidate | no_intervention |
| 3・4 | 候補（P-P, P-A, A-P, C-P, C-A）か。P-A・C-A は追加条件も満たすか | candidate | support（条件を満たさなければ infeasible） |

手順1（判定機会があるか）は、両群で同じである。理由が複数当たるときは、表の上から順に最初のものを記録する。

学習目標外（off_task）は、質問特徴の LLM が 0/1 で出す。1 にするときは原文の根拠の箇所が必須で、根拠がなければ off_task は不明（null。人手確認の印 `off_task_missing_span`）として記録し、判定では off_task ではないとして扱う。v1.5-dev.1 では off_task を手順2で扱い、適応群だけ介入しなかった（一律群は支援を出していた）。

### 3.2 判定状態と支援（§6 の表。行は HS(n)、列は RU(n−1)）

| HS(n)＼RU(n−1) | Passive | Active | Constructive |
|---|---|---|---|
| Passive | 問題の分解 | 質問の明確化（送信前・条件付き） | 非介入 |
| Active | 自己説明 | 非介入 | 非介入 |
| Constructive | 動作予測・検証 | 自力応用（条件付き） | 非介入 |

条件付きの支援には、次の追加条件がある。

- **P-A**：質問 n が h2=0（HS が Passive なら必ず成り立つ）であり、かつ n−1 で明確な変更（D_adapt か S による Active。確認の質問 Q だけ、または名前の付け替えだけのものは除く）があること。
- **C-A**：n−1 で D_adapt か S による Active であり、n−1 の E=0 が確定し、同じフェーズで自力適用（I=1）がまだ観察されていないこと。

追加条件を満たさない場合は「実施不能」とし、SUPPORT_INFEASIBLE（`condition_unmet`）を記録する。実施不能は介入したサイクルに数えないので、次の質問には判定機会がある。

### 3.3 一律支援群

判定機会があれば（学習目標外の質問は判定機会ではない）、判定状態に関係なく、毎回 Trace-and-Predict を回答の後に出す（pending・non_candidate の場合も出す。reason は `uniform`）。

判定状態と、適応群ならこの機会に選ばれた支援（`shadow_support_type`）は計算して記録するが、支援の選択には使わない。

### 3.4 提示の位置

- 質問の明確化（P-A）は、質問 n を AI に送る前に出す。
- それ以外の支援は、質問 n への回答の後に出す。
- 支援を出したサイクル n の RU は、支援が終わった後の操作だけから計算する。

## 4. 例

| 質問 | サイクル | 判定状態 | 判定 |
|---|---|---|---|
| 1（A） | c1（AI のコードをそのまま貼って実行 → RU=P。サイクル状態 A-P） | — | first_in_phase |
| 2（P） | c2 | HS(2)=P × RU(c1)=P → P-P（前回のサイクル状態 A-P は使わない） | 問題の分解（c2 は介入したサイクル） |
| 3（A） | c3 | — | prev_intervened |
| 4（A） | c4 | HS(4)=A × RU(c3) | RU(c3)=P なら自己説明、A なら非介入、Unknown なら pending_ru |

## 5. 旧規則（v1.4 まで。再生比較用）

設定 `policy.decision_rule="window2_cooldown"` で使える。rule_version に v1.4・v1.3 を指定した場合もこの規則になる。

- 介入していない直近の完了サイクル2つ（n−2, n−1）のサイクル状態が、どちらも候補なら介入する。支援は n−1 のサイクル状態で選ぶ。
- 支援を出した後の次の適格な1機会はクールダウン（非介入）とする。

本番では使わない。同じログを両方の規則で再生し、介入回数と支援の種類を比べるためだけに使う。

```
python -m server.compare_rules --zip export.zip --decision-rules [--csv per_participant.csv]
```

ログに残っている支援の提示は、実際に使った規則で出たものである。そのため別の規則で再生しても、「介入したサイクル」はログのとおりになる。比べられるのは、同じ行動列に対して各規則がどの機会に何を選ぶかまでである。

## 6. 記録と再生

- 判定は、送信のたびに DECISION として記録する（確認の質問も含む）。項目は data_dictionary.md の §5。
- `ru_finalize_ms` は、RU(n−1) の確定にかかった時間である。サーバが測った値なので、再生では null になり、保存済みの判定との一致の確認からは外す。
- エンジンは LLM・時計・乱数に依存しない。そのため同じログを再生すると、同じ判定の列になる（管理画面の時系列で一致を確かめられる）。
