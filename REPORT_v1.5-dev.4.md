# REPORT v1.5-dev.4：C の分母と AI 由来トークンの最小量（2026-12-14）

ブランチ：`feature/v1.5-transcribe`（main には統合しない）
規則の版：**v1.5-dev.4**（config_hash `a33f106c847ba75b`）。
`config_for_rule_version("v1.5-dev.3")` で前の設定（config_hash `f31ecc76927f0008`）を再現でき、同じログを両方で再生できる。
dev.2（`4079956cf7fc9950`）・dev.1（`953a14554fdaf793`）もこれまでどおり再現できる。

`REPORT_v1.5-dev.3.md` §5 の未解決の問題（初期コードのある課題では、貼り付けでも写しでも C が 0.8 に届かない）への対応。

---

## 1. 変更したファイル

| ファイル | 内容 |
|---|---|
| `engine/ru.py` | C の分母を `c_den`、分子を `c_num` に。旧定義を `C_range` に記録。AI 由来トークンの最小量（`ai_tokens_below_min`） |
| `engine/config.py` | rule_version v1.5-dev.4。設定 `C_rule`="changed_this_cycle"、`c_min_ai_tokens`=20。dev.3 の再現（この2項目を外す） |
| `engine/export.py` | サイクル表の列に `C_range`・`c_den`・`c_num` |
| `docs/spec_v1.5.md`（§4 の C、変更記録）・`docs/data_dictionary.md`・`docs/state_estimation.md`・`README.md` | 定義・列・決定の記録 |
| `tests/test_c_cycle_changed.py`（新規） | 指示の 5 のテスト（9 件） |
| `tests/test_acceptance_v14.py`・`tests/test_engine_v12.py` | 版の変更に合わせた修正（dev.3 の config_hash の確認を追加） |

---

## 2. 新しい C の定義

- **分母 `c_den`**：対象範囲（AI のコードと対応付けた学習者のコードの範囲。D_adapt・S と同じ範囲）のトークン（`engine/clex.py`）のうち、
  このサイクルで入力・変更され、サイクルの終了時点で残っているもの。
  - 「入力・変更された」＝トークンの文字のどれかの由来がこのサイクル（例：前からある `x` を `xy` に変えたら `xy` は入る）。
  - サイクル中に入力して消したトークンは、終了時点のコードにないので数えない。
  - 初期コードや前のサイクルから変わらずに残っている部分は含めない。
- **分子 `c_num`**：分母のうち、由来が AI のもの（貼り付け `ai`・写し `ai_transcribed`）。由来はこれまでどおりトークンの文字の多数決。
- **考え方**：D_adapt で「組み込みのための変更」（前からある `#include`・`main`・自分の関数などで AI のコードを囲んだだけの部分）を
  除くのと同じく、このサイクルの操作として見るべき部分だけを分母にする。`engine/ru.py` のコメントにも書いた。
- `C_paste`・`C_transcribed` も分母を `c_den` にした内訳（C ＝ C_paste ＋ C_transcribed）。
- **比較用**：旧定義（対象範囲全体を分母とする値）を `C_range` として記録する。判定には使わない。

### 2.1 最小量の条件

- `c_num` が `c_min_ai_tokens`（20）未満のサイクルには、C による規則3（Passive）を当てはめない。
  規則1・2に当たらず、C による規則3の条件（C≥0.80 かつ D_adapt<0.10）だけを満たす場合は
  RU=Unknown、`ru_reason=ai_tokens_below_min`、`unknown_reasons` に `C:ai_tokens_below_min`。
- 20 は写しの判定の合計基準（`transcribe.min_total`）と同じ値で、設定では別の項目 `c_min_ai_tokens` として置いた。

### 2.2 実装時に置いた解釈（確認をお願いします）

1. **最小量の条件で Unknown にするのは、C による規則3が当たるはずだった場合だけ**にした。C が低いなど、もともと規則3に当たらない
   サイクルは、これまでどおり `rule4_insufficient_evidence`。こうすると `ai_tokens_below_min` が「量が足りないために P にしなかった」
   ことだけを表す。AI 由来が 20 未満のサイクルをすべて `ai_tokens_below_min` にしたい場合は言ってください。
2. **無変更での採用（`adopt_unchanged`）による規則3は、最小量の条件の対象外**にした。これは C ではなく「AI のコードをそのまま採用した」
   という別の記録による規則のため。対象に含めたい場合は言ってください。
3. **`c_den`=0**（このサイクルで対象範囲に入力・変更が残っていない。例：削除だけ）のときは C を Unknown（`C:no_tokens_changed_in_cycle`）
   にした。0 にはしない（CLAUDE.md の「Unknown を 0 に置き換えない」）。dev.3 では、前のサイクルで貼ったコードを残したまま
   削除だけしたサイクルが C≥0.8 で Passive になり得たが、dev.4 では規則3に当たらず Unknown（rule4）になる。

---

## 3. 指示の 5 のテスト（`tests/test_c_cycle_changed.py`）と値

課題 main_swap（初期コードあり）で、質問 → AI が参考解答の全体を回答 → 編集 → 実行1回 → 次の質問（Q=0）。

| ケース | dev.3 の C と RU | dev.4 の C（c_num/c_den、C_range） | D_adapt・S | dev.4 の RU |
|---|---|---|---|---|
| 空欄を手で写した | 0.29、Unknown（rule4） | **1.0**（33/33、0.29） | 0.058・0 | **Passive（rule3）** |
| 同じ部分を貼り付けた | 0.29、Unknown（rule4） | **1.0**（33/33、0.29） | 0.058・0 | **Passive（rule3）** |
| 全体を貼り付けて置き換えた | 1.0、Passive | 1.0（121/121、1.0） | 0・0 | Passive（従来どおり） |
| 空欄を自分で書いた（写しにならない） | 0、Active | 0（0/51） | 0.245・1 | Active（P にならない） |
| 空欄の半分を貼り付け、残りを自分で書いた | 0.19、Active | **0.52**（24/46、0.19） | 0.149・0 | Active（P にならない） |
| 前のサイクルの自分のコードに、2行（11 トークン）の修正例を貼った | 1.0、Passive | 1.0（11/11） | 0・0 | **Unknown（ai_tokens_below_min）** |
| 全体を貼った後に for・if を書き足した | 0.75、Active（D_adapt・S） | 0.75（C_range も 0.75） | 0.248・1 | Active（D_adapt・S。従来どおり） |
| 初期コードなしで全体を作る（貼り付け／手で写す／貼って書き足す） | — | C_range と同じ値 | — | dev.3 と同じ（3通りとも） |

ほかに「サイクル中に入力して消したトークンは分母に入らない」ことを確かめるテストを1件入れた。

---

## 4. v1.5-dev.3 から判定が変わるテストケースの一覧

すべてのテスト（341 件）の実行中に、サイクルを閉じるたびに同じ入力を dev.3 の設定でも判定し、RU（ラベルと理由）が違うものを集めた
（調べるための一時的な仕組みで、リポジトリには入れていない）。

| テスト | サイクル | dev.3 | dev.4 | 理由 |
|---|---|---|---|---|
| `test_transcribe.py::test_real_task_filling_blanks_by_typing_matches_pasting_the_same_parts` | c1 | Unknown（rule4、C=0.29） | Passive（rule3、C=1.0） | 分母から初期コードの部分が外れた（このテストの検査内容「手で写しても貼り付けても同じ C」は dev.4 でも成り立つ） |
| `test_c_cycle_changed.py` の空欄を手で写した／貼り付けた／入力して消した（3件） | c1 | Unknown（rule4、C=0.29） | Passive（rule3、C=1.0） | 同上（新しいテスト） |
| `test_c_cycle_changed.py::test_small_fix_paste_is_unknown_below_min` | c2 | Passive（rule3） | Unknown（ai_tokens_below_min） | AI 由来が 11 トークンで 20 未満（新しいテスト） |

- **これまでからあるテストで判定が変わったのは1件だけ**（上の表の1行目）。ほかの既存テストは、ラベル・理由とも dev.3 と同じ。
  既存テストのサイクルの多くは、初期コードなしで全体を貼る・作る形で、分母が対象範囲全体と同じになるため。
- 開発用データ（研究者のブラウザでの試行。10 サイクル）も両方の版で再生した。判定が変わったサイクルはなかった。

---

## 5. テストの結果

`python -m pytest`：**341 passed**（dev.3 の 332 件＋新しいテスト 9 件）。

---

## 6. 残る点

- `c_min_ai_tokens`=20 は暫定。予備実験で、確認の質問への回答（learner-v2 では 5 行以内の断片）の大きさと合わせて見直す。
- 対象範囲は、これまでどおり AI のコードと対応付けた範囲（関数単位、または一致する並び）。対応付けの外で入力・変更したトークンは
  分母に入らない（D_adapt・S と同じ）。
