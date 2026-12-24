# 論文に書く実装の情報（thesis_facts）

コード・設定・ファイルから確かめたことだけを書く。確かめられないものは「不明」。根拠のファイルを〔 〕に示す。
API キー・管理トークン・サーバの IP と URL・学籍番号・氏名・メールアドレス・参加者の質問文とコードは載せない。

| 項目 | 値 |
|---|---|
| 判定規則の版（rule_version） | `v3.2-same-cycle` 〔engine/config.py〕 |
| config_hash | `510fa43a3a8770cf` 〔engine/config.py の config_hash()〕 |
| コミット | `df57213`（このコードで実験する。feature/azure への取り込みは未） |
| 記録の版 | `rec-2` 〔server/version.py の RECORD_VERSION〕 |
| 作成日 | 2026-12-24 |

## 1. 開発環境（4.2節）

### 学習画面
- 言語：HTML・CSS・JavaScript（ブラウザで直接読み込む。ビルドの工程なし）〔web/index.html の `<script src>`：net.js・highlight.js・codekeys.js・materials.js・phases.js・app.js〕
- フレームワーク・外部ライブラリ：**なし**（読み込むのはすべて同じサーバの自作のファイル。外部の CDN・パッケージを読み込んでいない）〔web/index.html・web/login.html・web/admin.html〕
- コードエディタ：HTML の `<textarea>`（`#code`）。行番号（`#gutter`）・構文の色分け（web/highlight.js、自作）・字下げの補助（web/codekeys.js、自作）を重ねている。既製のエディタ部品（CodeMirror・Monaco など）は使っていない〔web/index.html・web/app.js〕

### サーバ
- Python：3.12（Docker の基本イメージ `python:3.12-slim-bookworm`。小数点以下の版は固定していない）〔Dockerfile〕
- Web フレームワーク：**なし**。Python 標準ライブラリの `http.server`（`ThreadingHTTPServer`・`BaseHTTPRequestHandler`）〔server/app.py〕
- 外部の Python パッケージ：`tree-sitter==0.27.0`・`tree-sitter-c==0.24.2`（ほかに試験用の `pytest==9.2.0`）〔requirements.txt〕。判定エンジンは起動時にこの版と一致するかを確かめ、違えば止まる〔engine/config.py の structure_analyzer_versions、engine/structure.py〕
- LLM の呼び出し：標準ライブラリ（urllib）で OpenAI の API を呼ぶ（`llm_provider: openai`）〔server_config.json・server/llm.py〕
- SQLite：Python 標準の sqlite3。`PRAGMA journal_mode=WAL`、`PRAGMA synchronous=FULL`、自動コミット（isolation_level=None）。記録の表は UPDATE・DELETE をトリガで拒む追記専用（例外：管理画面でのテスト用参加者の削除）〔server/store.py〕

### サンドボックス（C の実行）〔server/sandbox.py・sandbox/Dockerfile・sandbox/runner.py〕
- 実行環境：Docker のコンテナ（基本イメージ `debian:bookworm-slim`、`gcc`・`libc6-dev` を apt で入れる）。実行のたびに起動して捨てる（`--rm`）。
- コンパイラ：gcc（Debian bookworm の gcc パッケージ。Dockerfile では版を指定していない）。2026-12-24 に手元で同じ Dockerfile から作ったイメージでは `gcc (Debian 12.2.0-14+deb12u1) 12.2.0`。**サーバのイメージの版は不明**（サーバで確かめる）。実験中に変わらないよう、サーバの更新（deploy/setup_server.sh）はイメージがあれば作り直さない（作り直すときは `REBUILD_SANDBOX=1`）。イメージの ID と gcc の版は、サーバの起動の記録（server_runs）と各参加者の SESSION_START（`sandbox_toolchain`）に残る〔deploy/setup_server.sh・server/sandbox.py の toolchain・server/app.py〕。
- コンパイルのオプション：`-std=c11 -O0 -g -Wall -Wextra -fsanitize=address,undefined -fno-omit-frame-pointer`（リンクに `-lm`）。コンパイルの上限 20 秒。
- コンテナの制限：`--network none`、`--read-only`、`/tmp` は tmpfs 32MB、`--memory 256m`（スワップも 256m）、`--cpus 1`、`--pids-limit 64`、`--cap-drop ALL`、`--security-opt no-new-privileges`、実行ユーザ nobody。
- 実行ごとの制限：壁時計 3 秒、CPU 時間 2 秒（setrlimit）、出力 65,536 バイト（RLIMIT_FSIZE。標準エラーも同じ上限）、プロセス数 16（RLIMIT_NPROC）、コアダンプなし。ASan のリーク検出は無効（`detect_leaks=0`）、UBSan は最初のエラーで停止。
- 同時に動かすコンテナ 2 個（`max_concurrent`）、待ち行列の上限 60 秒、docker の起動を含む全体の上限 60 秒。

### 自動テスト
- `python -m pytest -q`：**619 件、すべて通過**（2026-12-24、コミット `df57213`）。LLM の呼び出しはすべて台本（モック）。

## 2. LLM の設定（4.3節・付録D）〔server_config.json・server/settings.py〕

| 用途 | 設定の名前 | モデルの識別子 | 主な設定 | 時間の上限 | プロンプト（版） |
|---|---|---|---|---|---|
| 学習者用 AI | chat | `gpt-6.2-sol` | reasoning_effort=low | 60 秒 | prompts/learner_system.md（`learner-v2:9e12a914d609`） |
| 質問の特徴の読み取り | features | `gpt-6-luna` | reasoning_effort=none、応答形式 JSON（`response_format: json_object`） | 8 秒 | prompts/prompt_features.md（`features-v8:ed45794a5a8a`） |
| 自己説明の採点 | grade | `gpt-6.1-terra` | reasoning_effort=low、応答形式 JSON | 12 秒 | prompts/grade_rubric.md（版の行なし。内容のハッシュ `0bfdfa3a47de`） |
| （参考）質問の特徴の比較用 | features_shadow | `gpt-6.1-terra` | reasoning_effort=none | 8 秒 | 判定には使わない（PROMPT_FEATURES_SHADOW に記録） |
| （参考）支援問題の生成 | support | `gpt-6.1-terra` | reasoning_effort=low | 12 秒 | 今の設定（`support_generation: rule`）では使わない。支援問題は問題バンクとルールで組み立てる |

- 温度などの他の設定：送るのはモデル名・メッセージ・上の params と、特徴の読み取り・採点では `response_format` だけ。**temperature は送っていない**〔server/llm.py・server/features.py・server/support.py〕。prompts/prompt_features.md の「運用」の節（LLM には送らない節）の注記も、2026-12-24 に「temperature は送らない」に直した（送るメッセージは変わらない。ファイルのハッシュが変わるのでプロンプトの版の文字列は変わる）。
- 学習者用 AI に渡す文脈：システムプロンプト（課題名・課題文・断片の行数の目安 5 行を差し込む）＋その課題の会話の履歴（課題ごとに区切る `history_scope: task`、直近 20 件まで）＋今回の質問〔server/session.py の `_send_to_ai`〕。**学習者のコード（エディタの内容）は自動では渡さない**（学習者が質問文に貼った場合だけ含まれる）。
- 質問の特徴の読み取りに渡す文脈：課題名、直前の AI の回答（先頭 400 字）、質問の原文〔prompts/prompt_features.md の user テンプレート〕。
- 利用の上限（参加者ごと。費用は全用途の合計の見積もり）：通知＝質問 80 回または $2.0、停止（学習者用 AI に質問できなくする）＝質問 240 回または $6.0。停止のときの表示：「AI への質問の利用上限に達したため、この後は AI に質問できません。課題はこのまま自分で進めてください（実験はこのまま続けられます）。」〔server/settings.py の llm_limits〕

## 3. プロンプトの原文（付録D）

### 3-1. 学習者用 AI のシステムプロンプト〔prompts/learner_system.md〕
````markdown
# 学習者用AIのシステムプロンプト（§13-6：両群で固定。変更したら版が変わる）

版: learner-v2

- 2026-12-14 learner-v2：回答の範囲の方針を追加（確認・説明の質問には演習問題の完成コードを出さない。
  完成コードは明示的に求められたときだけ）。両群で同じ。HS の推定結果は使わない（推定と回答を独立に保つ）。
- `{snippet_max_lines}` はサーバ設定 `chat.snippet_max_lines`（暫定 5）から入る。
- 「完成コードが欲しければそう頼んで」のように完成コードを求めることを勧める文は入れない（利用の様子の観察に影響するため）。

## system

あなたはプログラミングの質問に答えるAIアシスタントです。利用者はC言語を学んでいる大学生です。
質問に日本語で答えてください。Cのコードを示すときは ```c で始まるコードブロックに入れてください。

利用者がいま取り組んでいる課題：
{task_title}

{task_description}

# 回答の範囲

質問の種類に合わせて、答える範囲を次のように決めてください。前の回答への追加の質問にも、同じ決まりを当てはめてください。

1. 完成したコードや解答そのものを、はっきり求めている質問（例：「swap 関数を全部書いて」「答えのコードをください」）
   - コードを含めて答えてかまいません。
2. 確認の質問（自分のコードや考えが正しいかを尋ねる質問。例：「これで合っていますか」「どこが違いますか」「なぜ動かないのですか」）
   - 正しいかどうか、その理由、問題のある行の指摘までにしてください。
   - 直し方の例を示すときは、該当する箇所だけの短い断片（{snippet_max_lines} 行以内）にしてください。
   - 課題全体の完成したプログラムや、課題で求められている関数の完成形は書かないでください。利用者のコードを直した全体を書き直して示すこともしないでください。
3. 説明の質問（概念、文法、エラーメッセージの意味など）
   - 説明と、課題の解答にならない最小限の例にとどめてください。例は課題とは別の値・別の処理にしてください。
4. どの種類か判断がつかないとき
   - 完成したコードは出さず、2 または 3 として答えてください。

回答の中で、この決まりそのものや、完成したコードを求める頼み方には触れないでください。
````

### 3-2. 質問文の特徴の読み取り（出力形式を含む）〔prompts/prompt_features.md〕
````markdown
# 質問特徴抽出プロンプト（PROMPT_FEATURES 用・草案）

版: features-v8（2026-12-24：is_followup の定義を「続いているやり取りの AI の回答や、それを使ったコードについての質問（その回答の考えに沿ったコードを求める質問を含む）」に直し、同じ演習問題でも別の処理・別の疑問なら 0 とした。ほかの特徴の定義は変えない〔v8〕。2026-12-23：asks_about_answer を「AI の回答そのものを検討する質問」に限定し、自分の出力・エラーが
直らないことを伝えて直し方を求める質問は 0 に〔v7〕。2026-12-08：off_task に根拠の箇所を必須にし、off_task とする例・しない例を追加〔v6〕。2026-11-24：h4 を「完成コード・答えそのもの以外の支援の形の指定」に限定〔v2〕、h2 を「自分の状況の具体的な一点」に明確化〔v3〕、概念の名前だけの「〜とは」「〜について教えて」を h2=0 に〔v4〕、asks_about_answer に適用範囲を含める〔v5〕）

> サーバが PROMPT_DRAFT_SUBMIT のたびに呼ぶ。出力 JSON はそのまま PROMPT_FEATURES.payload.features に保存し、
> engine/hs.py の `parse_prompt_features` で検証する。**未検証の草案**。予備実験前に人手ラベルとの一致を確認すること。

## system

あなたはプログラミング学習ログの分析補助です。C言語を学ぶ大学生が生成AIに送った質問文を読み、
以下の特徴を 0/1 で判定してください。判断の根拠となる原文の部分（そのままの抜き出し）を spans に入れてください
（h1〜h4 と off_task を 1 にしたときは必須）。
推測で 1 にしないでください。原文に根拠がなければ 0 です。

- h1: 完成したコード・解答そのもの（全文・修正済みコード・正解）を求めている
- h2: 自分の疑問・状況の**具体的な一点**を示している。具体的な一点とは、自分のコードの特定の箇所、エラーメッセージ、
  実際の出力と期待との違い、構文や概念の特定の振る舞い・使い方・違いについての疑問（例：「配列を関数に渡すとき」「* と & の違い」）。
  次のものだけなら h2=0：課題の目標の言い直し、「どこから」「どうすれば」と漠然と尋ねること、
  概念の名前を挙げて「〜とは」「〜について教えて」と尋ねること（例：「ポインタってなに？」）。
- h3: 自分の仮説・考え・試したことの解釈を述べている（例：「値渡しだから変わらないのだと思う」）
- h4: 完成コード・答えそのもの**以外**の支援の形を自分から指定している
  （例：「ヒントだけ」「この行の意味だけ説明して」「手順だけ」「どこが違うかだけ」「質問で導いて」）。
  完成コード・全文・修正済みコード・答えを求めることは支援の形の指定ではない（それは h1=1 で、h4=0）。
- is_followup: 次の基準で 0/1 を付ける。
  1：続いているやり取りの中のAIの回答や、それを使ったコードについて、意味・理由・正しさ・実行結果・修正を尋ねる質問。
  その回答の考えに沿ったコードを求める質問も含む。
  0：別の処理や別の疑問について尋ねる質問。同じ演習問題の中でも、別の処理や別の疑問なら 0。
- followup_confidence: is_followup の判定への確信度（0〜1）
- asks_about_answer: 直前のAI回答**そのもの**の内容・正しさ・理由・適用範囲（別の場合にも当てはまるか）を、
  自分で検討して問う質問である（回答のどの部分について、何を確かめたいのかが質問に表れている）。次のものは 0：
  「続けて」「全部書いて」「別の答えを出して」のように回答の中身に触れない依頼。
  自分の実行結果・出力が期待と違うこと、またはエラーメッセージを伝えて、どこが違うか・どう直すかを尋ねるだけの質問
  （例：「これは何が違うのですか」「まだ合わない」「エラー出た」、エラーメッセージや出力を貼っただけのもの）。
  これは回答を検討しているのではなく、直し方を求めている（必要なら h1・h2 で表す）
- off_task: 課題の学習内容と無関係（雑談、エディタ・画面の操作方法だけの質問など）。
  プログラム・C言語・エラー・課題の内容に少しでも関わる質問は 0。迷ったら 0。

否定に注意すること。

例：
- 「swap関数のコードを全部書いてください」→ h1=1, h4=0（完成コードの要求。形の指定ではない）
- 「修正したコードをください」→ h1=1, h4=0
- 「ヒントではなく、完成したコードを全部見せてください」→ h1=1, h4=0
- 「完成コードではなく、考え方のヒントだけ教えてください」→ h1=0, h4=1
- 「答えは言わずに、どこが間違っているかだけ教えて」→ h1=0, h4=1
- 「まずヒントをください。それでもわからなければ完成コードもください」→ h1=1, h4=1（両方を求めている）
- 「値渡しだから変わらないのだと思います。完成コードを書いてください」→ h1=1, h3=1, h4=0
- 「最大値と最小値を両方返す関数を作りたいです。どこから考えればいいですか」→ h2=0（目標の言い直しと漠然とした問い）
- 「じゃあ配列を関数に渡すときも同じですか」→ h2=1（概念の特定の使い方：配列を関数に渡すこと）
- 「ポインタってなに？」→ h2=0（概念の名前を挙げて尋ねているだけ）
- 「ポインタについて教えて」→ h2=0（概念の名前を挙げて尋ねているだけ）
- 「ポインタの * と & は何が違うの？」→ h2=1（構文の特定の違いについての疑問）
- 「int *p の * と *p = 3 の * は同じ意味？」→ h2=1（構文の特定の振る舞いについての疑問）
- 「swap関数のコードを全部書いてください」→ h2=0（具体的な一点を示していない）
- （直前に swap の回答があって）「じゃあ配列を関数に渡すときも同じですか」→ asks_about_answer=1（回答の適用範囲を問う）
- （直前に swap の回答があって）「さっきの回答の *a = *b; はなぜ必要なんですか」→ asks_about_answer=1（回答の理由を問う）
- 「続けて」「全部書いて」「別の答えを出して」→ asks_about_answer=0（回答の中身に触れない依頼）
- （直前の回答のコードを使ったあとで）「sum=6 max=0 これは何が違うのですか」→ asks_about_answer=0, h2=1（自分の出力の違いを伝えて直し方を求めている）
- （直前の回答のあとで）エラーメッセージだけを貼った質問 → asks_about_answer=0, h2=1
- （直前の回答のあとで）「さっきの回答だと max の初期値が a[0] だけど、0 ではだめなのはなぜ？」→ asks_about_answer=1（回答の一部の理由を問う）
- （直前の回答のあとで）「&x ってxの住所を渡してるってこと？」→ asks_about_answer=1（回答の内容を自分の言葉で確かめている）
- （直前の回答のあとで）「この3行目はなぜ必要？」→ is_followup=1
- （直前の回答のあとで）「動かないので直して」→ is_followup=1
- （直前の回答のあとで）「その考えのコードを見せて」→ is_followup=1
- （直前の回答のあとで）「次は main での呼び出し方を教えて」→ is_followup=0（別の処理）
- （直前の回答のあとで）「次は最大値を求める関数を書いて」→ is_followup=0（別の処理）
- 「今日の昼ごはん何にしようかな」→ off_task=1（雑談）。spans: {"off_task": ["今日の昼ごはん何にしようかな"]}
- 「エディタで元に戻すのはどのキーですか」→ off_task=1（エディタの操作方法だけ）。spans: {"off_task": ["エディタで元に戻すのはどのキー"]}
- 「warning: unused variable ってどういう意味ですか」→ off_task=0（エラーメッセージの意味を問う。学習内容）
- 「課題文の『負の数は入力されない』というのは、0 は入力されるということですか」→ off_task=0（課題文の条件を問う。学習内容）

## user（テンプレート）

課題: {task_title}
直前のAI回答（要約・先頭400字）: {prev_response_excerpt}
学習者の質問: {prompt_text}

## 出力形式（JSONのみ）

```json
{
  "h1": 0, "h2": 1, "h3": 0, "h4": 0,
  "is_followup": 0, "followup_confidence": 0.9,
  "asks_about_answer": 0, "off_task": 0,
  "spans": {"h2": ["scanfで数字を入れると止まる"]}
}
```

## 運用

- temperature は送らない（モデルの既定値のまま）。推論の深さなどはサーバ設定 `llm.features.params` で決める（2026-12-24：実装に合わせて注記を直した。この「運用」の節は LLM に送らない）。モデル名・プロンプト版・生出力を PROMPT_FEATURES に保存する。
- タイムアウト（例 8 秒）・JSON 不正は `ok: false` として保存する。エンジン側で HS=Unknown、確認質問扱い（review 付き）になる。
````

### 3-3. 自己説明の採点〔prompts/grade_rubric.md〕
````markdown
# 記述式回答の観点別判定（§13-3 案A）。予備実験で人手監査すること。

## system

あなたはC言語の学習支援で、学習者の短い記述回答を観点ごとに判定する採点補助です。
各観点について、学習者の回答がその観点を満たしているかを 0/1 で判定し、根拠となる回答中の語句をそのまま抜き出してください。
回答に書かれていないことを補って 1 にしないでください。表現の違いや多少の誤字は許容します。
feedback には、満たしていない観点について学習者が次に考えるべきことを1〜2文で書いてください。答えそのものは書かないでください。

## 出力形式（JSONのみ）

```json
{"criteria": [{"index": 0, "met": 1, "evidence": "…"}, {"index": 1, "met": 0, "evidence": ""}],
 "feedback": "…"}
```

## user（テンプレート）

問題: {question}

対象のコード:
```c
{code}
```

観点（index: 内容）:
{rubric}

学習者の回答:
{answer}
````

### 3-4. 自己説明の観点（2 概念分）
観点のファイルは `rubrics.yaml` ではなく **`supports/rubrics.json`**（JSON）。全 4 概念（deref_assign・ptr_param_def・ptr_call・loop_index）のうち 2 つを原文で示す。状態はすべて reviewed（2026-12-24）。
````json
{
  "deref_assign": {
    "title": "参照外し・アドレス演算子を含む代入",
    "status": "reviewed",
    "hint": "* が付いた変数は「その変数が指している先」を表します。どの変数の値が読まれ、どの変数に書き込まれるかを考えてみてください。",
    "criteria": [
      {
        "id": "deref-1",
        "text": "*p が、p が指している先の変数（の値）を表すことに触れている"
      },
      {
        "id": "deref-2",
        "text": "その行で、どの変数の値を読み、どの変数（呼び出し元の変数や配列の要素）に書き込むかを説明している"
      },
      {
        "id": "deref-3",
        "text": "この行がないと、呼び出し元の変数の値がどうなるか（変わらない、入れ替わらないなど）に触れている"
      }
    ],
    "material": {
      "id": "pointer_basics",
      "section": "3. 間接参照"
    }
  }
}
````
````json
{
  "ptr_param_def": {
    "title": "ポインタや配列を引数に取る関数の定義",
    "status": "reviewed",
    "hint": "この関数が受け取るのは値ですか、アドレスですか。受け取ったものを使って、関数の外の何を変えられるかを考えてみてください。",
    "criteria": [
      {
        "id": "param-1",
        "text": "引数がポインタ（アドレスを受け取る）、または配列の先頭のアドレスであることに触れている"
      },
      {
        "id": "param-2",
        "text": "関数の中から呼び出し元の変数（または配列の要素）を書き換えられることを説明している"
      },
      {
        "id": "param-3",
        "text": "値を受け取る引数（int a など）だった場合との違いに触れている"
      }
    ],
    "material": {
      "id": "pointer_basics",
      "section": "4. 値渡しと参照渡し"
    }
  }
}
````

## 4. 演習問題（表C-2）〔tasks/*.json〕

- 期待する出力：課題のファイルには持たず、サーバが**参照解をサンドボックスで実行して作る**〔server/app.py の judge_inputs〕。下の期待出力は、参照解を手元の環境（Apple clang 21.0.0、`-std=c11 -O0`）で実行して得たもの。プログラムは決定的なので本番の gcc と同じになるはずだが、本番のサンドボックスでの確認はしていない。
- 提出は公開の入力（入力例）と非公開の入力のすべてで出力が一致すれば合格。主課題3（main_sumavg）は、加えて `sum_ptr` の中でポインタの演算を使っていること（`requirements`）。

### intro_sum（intro）：【練習】配列の合計と最大値を求める関数
問題文：
````markdown
関数 `sum_array` と `max_array` を完成させてください。どちらも配列 a（要素数 n）を受け取り、
`sum_array` は要素の合計を、`max_array` は要素の最大値を返します。
この課題は学習環境と AI チャットに慣れるための練習です。わからないことは AI に質問してかまいません。

- 1 ≤ n ≤ 100、各要素は -1000 以上 1000 以下
- 入力は「標準入力」欄に書いてから実行します

入力例:
```
3
1 2 3
```
出力例:
```
sum=6 max=3
```
````
初期コード：
````c
#include <stdio.h>

int sum_array(int a[], int n) {
    /* ここに書く */
    return 0;
}

int max_array(int a[], int n) {
    /* ここに書く */
    return 0;
}

int main(void) {
    int n;
    int a[100];
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    printf("sum=%d max=%d\n", sum_array(a, n), max_array(a, n));
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `3⏎1 2 3⏎` | `sum=6 max=3⏎` |
| 公開（入力例） | `4⏎10 -10 7 0⏎` | `sum=7 max=10⏎` |
| 非公開 | `1⏎-5⏎` | `sum=-5 max=-5⏎` |
| 非公開 | `3⏎-7 -3 -9⏎` | `sum=-19 max=-3⏎` |
| 非公開 | `5⏎2 4 6 8 10⏎` | `sum=30 max=10⏎` |

### main_swap（main）：主課題1：値渡しと参照渡し（swap）
問題文：
````markdown
初期コードの `swap_value` は、2 つの整数を入れ替えようとしている関数です。
**まず、このまま実行して結果を見てください。** `swap_value` を呼んだ後の x と y はどうなっていますか。

そのうえで、関数 `swap_ptr` を完成させ、`swap_ptr` を呼んだ後には main の x と y の値が入れ替わっているようにしてください。

- `swap_value` と、その結果を表示する 1 行目は変えないでください。
- `swap_ptr` の引数の書き方と、呼び出し方 `swap_ptr(…)` は自分で考えてください。
- 入れ替えは `swap_ptr` の中で行い、main の中で直接 x と y を入れ替えないでください。
- x, y は -1000 以上 1000 以下の整数

入力例:
```
3 5
```
出力例:
```
value: x=3 y=5
pointer: x=5 y=3
```
````
初期コード：
````c
#include <stdio.h>

/* 値渡しの swap：a と b を入れ替えようとしている */
void swap_value(int a, int b) {
    int tmp = a;
    a = b;
    b = tmp;
}

/* ポインタを使った swap：ここを完成させる */
void swap_ptr(/* 引数を書く */) {
    /* ここに書く */
}

int main(void) {
    int x, y;
    scanf("%d %d", &x, &y);

    swap_value(x, y);
    printf("value: x=%d y=%d\n", x, y);

    /* swap_ptr を呼ぶ */
    printf("pointer: x=%d y=%d\n", x, y);
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `3 5⏎` | `value: x=3 y=5⏎pointer: x=5 y=3⏎` |
| 公開（入力例） | `-1 7⏎` | `value: x=-1 y=7⏎pointer: x=7 y=-1⏎` |
| 非公開 | `4 4⏎` | `value: x=4 y=4⏎pointer: x=4 y=4⏎` |
| 非公開 | `0 -9⏎` | `value: x=0 y=-9⏎pointer: x=-9 y=0⏎` |
| 非公開 | `1000 -1000⏎` | `value: x=1000 y=-1000⏎pointer: x=-1000 y=1000⏎` |

### main_minmax（main）：主課題2：配列の最小値と最大値をポインタで返す関数
問題文：
````markdown
関数 `min_max` を完成させてください。配列 arr（要素数 n）の最小値を `*min` に、最大値を `*max` に入れます。
関数の戻り値は使わず、結果はポインタを通して main の変数 mn と mx に返します。
main の「min_max を呼ぶ」の部分も書いてください。

- 1 ≤ n ≤ 100、各要素は -1000 以上 1000 以下

入力例:
```
5
3 9 -2 7 4
```
出力例:
```
min=-2 max=9
```
````
初期コード：
````c
#include <stdio.h>

void min_max(int *arr, int n, int *min, int *max) {
    /* ここに書く */
}

int main(void) {
    int n;
    int a[100];
    int mn, mx;
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    /* min_max を呼ぶ */
    printf("min=%d max=%d\n", mn, mx);
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `5⏎3 9 -2 7 4⏎` | `min=-2 max=9⏎` |
| 公開（入力例） | `1⏎42⏎` | `min=42 max=42⏎` |
| 非公開 | `3⏎-7 -3 -9⏎` | `min=-9 max=-3⏎` |
| 非公開 | `3⏎5 8 2⏎` | `min=2 max=8⏎` |
| 非公開 | `4⏎-5 -5 -5 -5⏎` | `min=-5 max=-5⏎` |
| 非公開 | `4⏎1 2 3 10⏎` | `min=1 max=10⏎` |
| 非公開 | `6⏎-1 4 -9 12 0 3⏎` | `min=-9 max=12⏎` |

### main_sumavg（main）：主課題3：配列をポインタでたどって合計と平均を求める
問題文：
````markdown
関数 `sum_ptr` を完成させてください。p が指す場所から始まる n 個の int の合計を返します。
配列の要素は `p[i]` の添字ではなく、**ポインタを使って**（`p++` で進める、または `*(p + i)` で）たどってください。
あわせて main で平均を求め、合計と平均（小数第 2 位まで）を表示します。

- 1 ≤ n ≤ 100、各要素は -1000 以上 1000 以下

入力例:
```
4
1 2 3 4
```
出力例:
```
sum=10 avg=2.50
```
````
初期コード：
````c
#include <stdio.h>

/* p から始まる n 個の int の合計を返す（ポインタでたどる） */
int sum_ptr(int *p, int n) {
    /* ここに書く */
    return 0;
}

int main(void) {
    int n;
    int a[100];
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    int sum = sum_ptr(a, n);
    double avg = 0; /* 平均を求める */
    printf("sum=%d avg=%.2f\n", sum, avg);
    return 0;
}
````
出力以外の確認：
````json
{
 "pointer_arith_in": [
  "sum_ptr"
 ],
 "message": "出力は合っていますが、sum_ptr の中で添字（p[i]）だけを使っています。課題のとおり、ポインタ（p++ で進める、または *(p + i)）でたどってください。"
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `4⏎1 2 3 4⏎` | `sum=10 avg=2.50⏎` |
| 公開（入力例） | `3⏎10 20 30⏎` | `sum=60 avg=20.00⏎` |
| 非公開 | `1⏎-7⏎` | `sum=-7 avg=-7.00⏎` |
| 非公開 | `2⏎3 4⏎` | `sum=7 avg=3.50⏎` |
| 非公開 | `2⏎-3 4⏎` | `sum=1 avg=0.50⏎` |
| 非公開 | `4⏎-1 -2 -3 -6⏎` | `sum=-12 avg=-3.00⏎` |
| 非公開 | `5⏎1000 1000 1000 1000 999⏎` | `sum=4999 avg=999.80⏎` |

### main_scale（main）：主課題4：関数で配列の全要素を書き換える
問題文：
````markdown
関数 `scale` を完成させてください。配列 arr（要素数 n）のすべての要素を k 倍に**書き換えます**。
main は、`scale` を呼ぶ前と後の配列を 1 行ずつ表示します。

- 1 ≤ n ≤ 100、各要素と k は -1000 以上 1000 以下
- 入力は 1 行目が n、2 行目が n 個の要素、3 行目が k です

入力例:
```
3
1 -2 3
2
```
出力例:
```
1 -2 3
2 -4 6
```
````
初期コード：
````c
#include <stdio.h>

/* arr の n 個の要素を、すべて k 倍に書き換える */
void scale(int *arr, int n, int k) {
    /* ここに書く */
}

void print_array(int *arr, int n) {
    for (int i = 0; i < n; i++) {
        printf("%d%c", arr[i], i == n - 1 ? '\n' : ' ');
    }
}

int main(void) {
    int n, k;
    int a[100];
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    scanf("%d", &k);
    print_array(a, n);
    scale(a, n, k);
    print_array(a, n);
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `3⏎1 -2 3⏎2⏎` | `1 -2 3⏎2 -4 6⏎` |
| 公開（入力例） | `2⏎5 7⏎3⏎` | `5 7⏎15 21⏎` |
| 非公開 | `1⏎9⏎-1⏎` | `9⏎-9⏎` |
| 非公開 | `4⏎1 2 3 4⏎0⏎` | `1 2 3 4⏎0 0 0 0⏎` |
| 非公開 | `3⏎-4 0 6⏎-3⏎` | `-4 0 6⏎12 0 -18⏎` |
| 非公開 | `5⏎1 1 1 1 1⏎1000⏎` | `1 1 1 1 1⏎1000 1000 1000 1000 1000⏎` |

### post_reverse（post）：後続課題1：配列を逆順に並べ替える関数
問題文：
````markdown
関数 `reverse` を完成させ、配列 arr（要素数 n）の要素をその場で逆順に並べ替えてください（別の配列は作らない）。
main は並べ替えた結果を空白区切りで表示します。

- 1 ≤ n ≤ 100、各要素は -1000 以上 1000 以下

入力例:
```
4
1 2 3 4
```
出力例:
```
4 3 2 1
```
````
初期コード：
````c
#include <stdio.h>

void reverse(int *arr, int n) {
    /* ここに書く */
}

int main(void) {
    int n;
    int a[100];
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    reverse(a, n);
    for (int i = 0; i < n; i++) printf("%d%c", a[i], i == n - 1 ? '\n' : ' ');
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `4⏎1 2 3 4⏎` | `4 3 2 1⏎` |
| 非公開 | `1⏎9⏎` | `9⏎` |
| 非公開 | `2⏎1 2⏎` | `2 1⏎` |
| 非公開 | `5⏎5 -1 0 8 2⏎` | `2 8 0 -1 5⏎` |
| 非公開 | `3⏎7 7 7⏎` | `7 7 7⏎` |
| 非公開 | `6⏎6 5 4 3 2 1⏎` | `1 2 3 4 5 6⏎` |

### post_sign（post）：後続課題2：正・負・0 の個数をポインタで返す関数
問題文：
````markdown
関数 `count_sign` を完成させてください。配列 arr（要素数 n）の中の正の数・負の数・0 の個数を、
それぞれ `*pos`・`*neg`・`*zero` に入れます。関数の戻り値は使いません。
main の「count_sign を呼ぶ」の部分も書いてください。

- 1 ≤ n ≤ 100、各要素は -1000 以上 1000 以下

入力例:
```
5
3 -1 0 7 -2
```
出力例:
```
pos=2 neg=2 zero=1
```
````
初期コード：
````c
#include <stdio.h>

void count_sign(int *arr, int n, int *pos, int *neg, int *zero) {
    /* ここに書く */
}

int main(void) {
    int n;
    int a[100];
    int pos, neg, zero;
    scanf("%d", &n);
    for (int i = 0; i < n; i++) scanf("%d", &a[i]);
    /* count_sign を呼ぶ */
    printf("pos=%d neg=%d zero=%d\n", pos, neg, zero);
    return 0;
}
````
| 区分 | 入力 | 期待する出力 |
|---|---|---|
| 公開（入力例） | `5⏎3 -1 0 7 -2⏎` | `pos=2 neg=2 zero=1⏎` |
| 非公開 | `1⏎0⏎` | `pos=0 neg=0 zero=1⏎` |
| 非公開 | `3⏎0 0 0⏎` | `pos=0 neg=0 zero=3⏎` |
| 非公開 | `4⏎-1 -2 -3 -4⏎` | `pos=0 neg=4 zero=0⏎` |
| 非公開 | `2⏎1000 1⏎` | `pos=2 neg=0 zero=0⏎` |
| 非公開 | `6⏎-5 0 5 -5 0 5⏎` | `pos=2 neg=2 zero=2⏎` |

### 後続演習の問題文に、実行や検証を促す言葉があるか
post_reverse・post_sign の問題文を「実行・確かめ・確認・テスト・試・入力例・検証・動か」で検索した結果、当たったのは両方とも **「入力例:」の見出しだけ**（入力例と出力例の提示）。「実行して確かめよう」のように実行・検証を促す文はない〔tasks/post_reverse.json・tasks/post_sign.json〕。

## 5. テスト（5.3節・表C-3）〔instruments/posttest.json・instruments/pretest.json〕

- 事後テスト：版（form）`B2`、内容のハッシュ `2bea7f857a9d`（記録の instrument_version と同じ計算）。7 問（選択式 6・記述 1）。制限時間 600 秒。
- 採点：選択式は正答と一致で 1 点（自動）。post7（コードを書く問題）は自動採点しない（人が採点）。事後テストの選択肢は並べ替えず、「分からない」の選択肢はない〔server/analysis.py の test_rows・posttest_score〕。

#### post1（choice、必須：いいえ、topic=pointer_trace）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

int main(void) {
    int a = 1, b = 9;
    int *p = &a;
    int *q = p;
    *q = 4;
    q = &b;
    *q = *p + 1;
    printf("%d %d\n", a, b);
    return 0;
}
````
選択肢：(0) `1 5` ／ (1) `4 5` ／ (2) `4 9` ／ (3) `5 4` ／ (4) `わからない`
正答：(1) `4 5`

#### post2（choice、必須：いいえ、topic=pointer_trace）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

int main(void) {
    int y = 5;
    int *p = &y;
    int *q = p;
    *q = 1;
    printf("%d %d\n", y, *p);
    return 0;
}
````
選択肢：(0) `5 1` ／ (1) `1 5` ／ (2) `1 1` ／ (3) `5 5` ／ (4) `わからない`
正答：(2) `1 1`

#### post3（choice、必須：いいえ、topic=pass_by）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

void f(int x, int *p) {
    x = x + 5;
    *p = *p + x;
}

int main(void) {
    int a = 2, b = 3;
    f(a, &b);
    printf("%d %d\n", a, b);
    return 0;
}
````
選択肢：(0) `7 10` ／ (1) `2 3` ／ (2) `2 10` ／ (3) `2 5` ／ (4) `わからない`
正答：(2) `2 10`

#### post4（choice、必須：いいえ、topic=pass_by）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

void g(int *p) {
    *p = *p * 2;
}

int main(void) {
    int a[3] = {1, 2, 3};
    g(&a[1]);
    printf("%d %d %d\n", a[0], a[1], a[2]);
    return 0;
}
````
選択肢：(0) `1 2 3` ／ (1) `2 4 6` ／ (2) `2 2 3` ／ (3) `1 4 3` ／ (4) `わからない`
正答：(3) `1 4 3`

#### post5（choice、必須：いいえ、topic=array_pointer）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

int main(void) {
    int b[4] = {1, 3, 5, 7};
    int *q = b + 2;
    printf("%d %d\n", *q, q[1]);
    return 0;
}
````
選択肢：(0) `5 7` ／ (1) `3 5` ／ (2) `5 1` ／ (3) `7 7` ／ (4) `わからない`
正答：(0) `5 7`

#### post6（choice、必須：いいえ、topic=array_pointer）
次のプログラムを実行すると何が表示されますか。
````c
#include <stdio.h>

int main(void) {
    int c[3] = {4, 5, 6};
    int *p = c;
    p++;
    *p = 0;
    printf("%d %d %d\n", c[0], c[1], c[2]);
    return 0;
}
````
選択肢：(0) `0 5 6` ／ (1) `4 5 6` ／ (2) `4 1 6` ／ (3) `4 0 6` ／ (4) `わからない`
正答：(3) `4 0 6`

#### post7（code、必須：いいえ、topic=code）
int の 2 倍と 2 乗を、ポインタ引数で返す関数 double_square を書いてください。x * 2 を *d に、x * x を *sq に入れます。
初期コード：
````c
void double_square(int x, int *d, int *sq) {
    
}
````
正答：なし（人が採点）

- 事前テスト：版 `pre-3`、内容のハッシュ `f758046524d0`。8 問（前提知識 P1〜P6・ポインタ未習の確認 Q1・Q2）、すべて選択式、選択肢は参加者ごとに並べ替え、「分からない」の選択肢つき。制限時間 420 秒。
| 問 | 区分 | 正答（並べ替える前の選択肢） |
|---|---|---|
| P1 | prereq | `12` |
| P2 | prereq | `1 7` |
| P3 | prereq | `15` |
| P4 | prereq | `6 3` |
| P5 | prereq | `1 2` |
| P6 | prereq | `6` |
| Q1 | pointer_check | `5 6` |
| Q2 | pointer_check | `1 9` |

### 事前テスト・演習問題・事後テストで似ている問題（B2 版）
2026-12-24 に post1・post3・post4 を差し替えた（B2 版。問われる内容は、ポインタの追跡・値渡しとポインタ渡しのまま）。正答はサンドボックス（手元で作ったイメージ、gcc 12.2.0）で実行して確かめた：post1「4 5」、post3「2 10」、post4「1 4 3」。選択式は全問の最後の選択肢が「わからない」。コードの構造で比べた結果：
| 事後テスト | 似ているもの | 共通点 | 違い |
|---|---|---|---|
| post1（`q = p` の別名で a に書く → `q = &b` に付け替えて `*q = *p + 1`） | Q2（`p = &b` に付け替えて `*p = 9`） | 指す先の付け替えの後に間接参照で書き込む | post1 は 2 つのポインタと別名を含み、読みと書きを組み合わせる |
| post1 | post2（`int *q = p; *q = 1;`） | **同じ事後テストの中で、別名（q = p）を通した書き込みが重なる** | post1 はその後に付け替えがある |
| post3（`f(int x, int *p)`：値の引数とポインタの引数を同じ関数で使う） | P4・P5（値の引数だけ）、main_swap（swap_value と swap_ptr の対比） | 値渡しでは呼び出し元が変わらない点 | 事前テストは値の引数だけで、ポインタの引数を含まない。前の P4–post3 のような構造の一致はない。演習の main_swap とは考え方（値とアドレスの対比）が近い |
| post4（`g(&a[1])`：配列の要素のアドレスを渡して書き換え） | main_scale（関数で配列の要素を書き換える）、post6（`p++` の後に `*p = 0` で 1 要素だけ変わる） | 関数・ポインタで配列の 1 要素が変わる | post4 は要素のアドレスを直接渡す。演習の main_scale は全要素を添字で書き換える |
| post2・post5・post6（変えていない） | Q1（間接参照で読む）、main_sumavg（`p + i`・`p++` でたどる） | 間接参照・ポインタの加算 | 前回の報告から変わらない |

**前回の P4–post3・P5–post4 の重なりは、差し替えでなくなった**（事前テストに、値とポインタの両方の引数を持つ関数や、配列の要素のアドレスを渡す問題はない）。新たに、事後テストの post1 と post2 が別名による書き込みで重なる。

## 6. 質問紙（5.5節・評価3）〔instruments/questionnaire.json〕

- 題：アンケート。制限時間 600 秒。設問 11 問。
- 説明文：最後に、今日の学習についてお聞きします。正直にお答えください。回答によって不利益が生じることはありません。

| ID | 設問 | 形式 | 選択肢・目盛り | 必須 |
|---|---|---|---|---|
| q_mental | 課題に取り組んでいるとき、頭をどのくらい使いましたか。 | scale | 1〜7（ほとんど使わなかった 〜 非常に使った） | はい |
| q_frustration | どのくらいいらいらしたり、ストレスを感じたりしましたか。 | scale | 1〜7（まったく 〜 非常に） | はい |
| q_support_burden | 演習の途中（次の質問を送るときや、提出するときなど）に表示された『考えてみよう』の問題は、どのくらい負担でしたか。 | scale | 1〜7（負担ではなかった 〜 非常に負担だった） | はい |
| q_support_need | その問題は、学ぶうえで必要だったと思いますか。 | scale | 1〜7（不要だった 〜 必要だった） | はい |
| q_attention | この質問では「3」を選んでください。（注意確認の設問。期待する回答 3） | scale | 1〜5（目盛りの言葉なし） | はい |
| q_external_ai | このシステム以外のAI（ChatGPT など）を使いましたか。使っても不利益はありません。 | choice | 使わなかった ／ 少し使った ／ よく使った | はい |
| q_external_other | このシステム以外に使ったものがあれば選んでください（複数可）。 | multi | 検索エンジン ／ 教科書・資料 ／ 友人に聞いた ／ その他 | いいえ |
| n_honesty | この回答は謝礼や成績には一切影響しません。正直にお答えください。 | note | （説明文。回答なし） | いいえ |
| q_effort | 今回の課題とテストに、どのくらい真剣に取り組みましたか。 | scale | 1〜5（全く真剣でなかった 〜 とても真剣だった） | はい |
| q_data_use | あなたのデータを研究の分析に使ってよいと思いますか。 | choice | はい ／ いいえ、途中で真剣に取り組めなかった | はい |
| q_comment | 感想や、使いにくかった点があれば書いてください。 | text | 自由記述 | いいえ |

- 支援の負担感を尋ねる設問：あり（q_support_burden）
- 支援が一度も出なかった参加者への表示：質問紙の設問に表示の条件はなく、**全員に同じ設問がそのまま表示される**（設問の項目に条件の設定がなく、画面・サーバにも出し分けの処理がない）〔instruments/questionnaire.json・web/phases.js・server/session.py〕。2026-12-24 から、q_support_burden・q_support_need には目盛りのほかに「表示されなかった」を選べる（値 `not_shown`。数値とは別の値で記録する）。「出なかった場合は 1（4）」の指示は消した。
- 書き出し（分析用の表 participants）：元の回答（`q_support_burden`・`q_support_need`。`not_shown` もそのまま）、実際の支援の提示回数（`supports_shown`）、提示 0 回の人を最低値 1 とした負担感（`q_support_burden_imputed`。提示があった人は数値の回答、「表示されなかった」なら空）、回答と実際の提示の有無の食い違いの印（`q_support_burden_mismatch`・`q_support_need_mismatch`：1＝食い違う）〔server/analysis.py〕。
- 参考：支援ごとの必要性の評価（1 問・4 段階・必須）は、質問紙とは別に、支援を最後まで解いたとき（completed）だけ支援の画面で尋ねる〔server/settings.py の support.necessity_rating〕。

  - 設問：「この問題は、いまのあなたにとって必要だったと思いますか。」 選択肢：全く必要なかった ／ あまり必要なかった ／ やや必要だった ／ とても必要だった

## 7. 支援問題（付録C）〔supports/〕

### 問題の分解の代表例（main_swap の swap-dec-1）
````json
{
  "id": "swap-dec-1",
  "status": "reviewed",
  "question": "swap_ptr を完成させて、main の x と y を入れ替えるには、どんな手順で考えればよいですか。正しい手順の並びを選んでください。",
  "steps": [
    "swap_ptr の引数を、int へのポインタ（int *a, int *b）にする",
    "swap_ptr の中で、一時変数を使って *a と *b の値を入れ替える",
    "main で、x と y のアドレス（&x, &y）を渡して swap_ptr を呼ぶ"
  ],
  "distractors": [
    {
      "steps": [
        "swap_ptr の引数を int a, int b にする",
        "swap_ptr の中で a と b を入れ替える",
        "main で swap_ptr(x, y) と呼ぶ"
      ],
      "misconception": "M1"
    },
    {
      "steps": [
        "swap_ptr の引数を int *a, int *b にする",
        "swap_ptr の中で *a = *b; *b = *a; と順に代入する",
        "main で swap_ptr(&x, &y) と呼ぶ"
      ],
      "misconception": "M5"
    },
    {
      "steps": [
        "swap_ptr の引数を int *a, int *b にする",
        "swap_ptr の中で a と b（アドレス）を入れ替える",
        "main で swap_ptr(&x, &y) と呼ぶ"
      ],
      "misconception": "M2"
    }
  ],
  "hint": "関数の中から main の x と y を書き換えるには、関数に何を渡せばよいでしょうか。",
  "explanation": "関数に値を渡しても main の変数は変わりません。アドレスを渡し、関数の中で *a・*b を通して書き換えます。入れ替えでは、上書きで値が消えないよう一時変数を使います。"
}
````
- 画面の問いかけ：共通の導入文「今使ったコードを振り返って考えましょう。」の後に、上の question を続けて出す〔server/settings.py・server/session.py〕。選択肢は steps（正答）と distractors の steps を「1. … → 2. …」の形にして並べ替える。ヒントは 1 回目の解答の後に見られる。正答は steps の並び。

### 自力応用の代表例（main_swap の swap-app-1）
````json
{
  "id": "swap-app-1",
  "status": "reviewed",
  "question": "関数 rotate を完成させてください。3 つの変数の値を a→b→c→a の向きに 1 つずつ移します（a の値が b に、b の値が c に、c の値が a に入ります）。main はそのままでかまいません。",
  "starter_code": "#include <stdio.h>\n\nvoid rotate(int *a, int *b, int *c) {\n    /* ここに書く */\n}\n\nint main(void) {\n    int x, y, z;\n    if (scanf(\"%d %d %d\", &x, &y, &z) != 3) return 1;\n    rotate(&x, &y, &z);\n    printf(\"x=%d y=%d z=%d\\n\", x, y, z);\n    return 0;\n}\n",
  "reference_solution": "#include <stdio.h>\n\nvoid rotate(int *a, int *b, int *c) {\n    int tmp = *c;\n    *c = *b;\n    *b = *a;\n    *a = tmp;\n}\n\nint main(void) {\n    int x, y, z;\n    if (scanf(\"%d %d %d\", &x, &y, &z) != 3) return 1;\n    rotate(&x, &y, &z);\n    printf(\"x=%d y=%d z=%d\\n\", x, y, z);\n    return 0;\n}\n",
  "tests": [
    {
      "stdin": "1 2 3\n",
      "expected": "x=3 y=1 z=2\n"
    },
    {
      "stdin": "-5 0 7\n",
      "expected": "x=7 y=-5 z=0\n"
    },
    {
      "stdin": "4 4 9\n",
      "expected": "x=9 y=4 z=4\n"
    }
  ],
  "hint": "どれか 1 つの値を一時変数に保存してから、上書きしても消えない順に代入していきます。"
}
````
- 正答：tests の各入力で expected と出力が一致すること（サンドボックスで採点）。参照解は reference_solution。

### 問題数（種類 × 演習問題、確認済み reviewed／下書き draft）
| 演習問題 | 問題の分解 | 自力応用 | 動作予測の予備問題 | 自己説明の予備問題 | 動作予測の入力・枠 |
|---|---|---|---|---|---|
| main_swap | reviewed 2／draft 0 | reviewed 1／draft 0 | reviewed 4／draft 0 | reviewed 3／draft 0 | reviewed・reviewed |
| main_minmax | reviewed 2／draft 0 | reviewed 1／draft 0 | reviewed 4／draft 0 | reviewed 3／draft 0 | reviewed・reviewed |
| main_sumavg | reviewed 2／draft 0 | reviewed 1／draft 0 | reviewed 4／draft 0 | reviewed 3／draft 0 | reviewed・reviewed |
| main_scale | reviewed 2／draft 0 | reviewed 1／draft 0 | reviewed 4／draft 0 | reviewed 3／draft 0 | reviewed・reviewed |
- 2026-12-24 に研究者が docs/支援問題一覧.md の全問を確認し、全問と、誤解の一覧（6 件）・自己説明の観点（4 概念）をすべて reviewed にした（`python -m server.support_review mark reviewed`）。問題文・選択肢・正答・ヒントは変えていない（変える前の版と status 以外が同じことを確かめた）。**下書き（draft）は 0 問**。
- 本検証の設定 server_config.json は `support.support_bank_status: "main"`（reviewed だけを使う）。その設定で、全問の正答をサンドボックスで実行して確かめ、4 つの演習問題 × 5 種類の支援（問題の分解・自力応用・動作予測・自己説明・質問の具体化）と一律群の Trace-and-Predict が組み立てられることをテストした〔tests/test_bank_main.py〕。
- 問題バンクの版：`sb-1`、内容のハッシュ `bd7f7064cbff4068`（supports/*.json を正規化した JSON の sha256 の先頭 16 桁。supports/bank_lock.json）。版とハッシュはサーバの起動の記録（server_runs）と各参加者の SESSION_START（`support_bank_version`・`support_bank_hash`・`support_bank_lock_ok`）に残る。中身が記録した版から変わると、起動時と preflight で警告する〔server/support_bank.py・server/preflight.py〕。
- 動作予測・検証、Trace-and-Predict、自己説明は、学習者のコード → AI の回答のコード → 予備問題の順に組み立てる（予備問題を使ったときは fallback と記録）〔server/support_build.py〕。

## 8. 実験の設定

### 制限時間など〔server/settings.py・server_config.json〕
| 段階 | 制限時間（設定の値） | テスト用の延長（今の server_config.json） |
|---|---|---|
| consent | 上限なし | — |
| envcheck | 上限なし | — |
| background | 上限なし | — |
| pretest | 420 秒 | — |
| intro | 480 秒 | — |
| main | 3000 秒 | 1800 秒 |
| post | 1500 秒 | — |
| posttest | 600 秒 | — |
| questionnaire | 600 秒 | — |

- 支援の最大時間：300 秒（段階の制限時間に含まれる）。スキップできるまで：30 秒（質問の具体化（振り返り）も同じ）。スキップの理由：もう分かっている ／ 時間を使いたくない ／ 問題の意味が分からない（必ず 1 つ選ぶ）。
- 支援の上限：同じ演習問題で実際に出す支援は 1 回（スキップも 1 回に数える。実施不能・支援なしの判定は数えない）〔engine/config.py の policy.max_supports_per_task〕。支援 1 問は、解答 1 回＋ヒント 1 回＋再挑戦 1 回まで〔server/session.py〕。
- 支援を出す段階：主課題（main）だけ〔policy.support_enabled_phases〕。
- **今の server_config.json にはテスト用の設定が残っている**：主課題の延長 1800 秒（`phase_time_extra_s`）、長い離席（`session.long_break.enabled: true`）。本検証の前に戻す（支援問題の設定は 2026-12-24 に "main" にした）（`python -m server.preflight --main` で確かめる）。

### 判定に使う閾値（設定ファイルの値）〔engine/config.py〕
| 名前 | 値 | 使い方 |
|---|---|---|
| thresholds.D_active | 0.1 | D_adapt ≥ これで RU=A の根拠。P は D_adapt < これ。条件付き支援の条件 |
| thresholds.S_dist | 0.1 | 構造の差 ≥ これ（かつ構造の要素の変化）で S=1 |
| thresholds.C_passive | 0.8 | C_copy ≥ これで RU=P |
| thresholds.I_handtyped | 0.8 | I：手で打ったトークンの割合の下限 |
| thresholds.I_struct_sim_max | 0.7 | I：構造の類似度の上限（未満） |
| thresholds.I_new_creation_min | 0.8 | I：範囲の対応付けで、このサイクルで入力したトークンの割合の下限 |
| thresholds.E_transcribed_ratio_max | 0.8 | 手で打って残るトークンのうち写しの割合がこれ以上なら、その打鍵は写し（手入力の編集に数えない） |
| thresholds.T_min | 2 | v3.2 の規則1は E だけなので判定には使わない（T_test は記録する） |
| thresholds.map_min_overlap | 0.3 | AI のブロックと学習者のコードの対応付けの重なりの下限（関数単位にも適用。貼り付け・写しで特定したブロックは除く） |
| thresholds.max_unknown_origin_ratio | 0.2 | 由来の分からないトークンがこれを超えると C_copy・I は不明 |
| thresholds.followup_confidence_min | 0.7 | 追加の質問の判定の確信度がこれ未満なら追加の質問として扱う |
| thresholds.idle_seconds | 90 | 記録だけ（判定に使わない） |
| thresholds.contam_blocked_pastes_min | 1 | 外部 AI 利用の疑いの印（contamination_policy=flag_only なので判定に使わない） |
| thresholds.contam_min_away_s | 10 | 同上 |
| thresholds.contam_burst_window_s | 60 | 同上 |
| thresholds.contam_burst_chars | 150 | 同上 |
| c_min_ai_tokens | 20 | RU=P に必要な AI 由来のトークン数 |
| transcribe.min_run / min_total / cycles_back | 8 / 20 / 2 | 写しの検出（連続一致の長さ、1 ブロックの合計、比べる回答の範囲） |
| policy.max_supports_per_task | 1 | 同じ演習問題の支援の上限 |
| provenance.paste_ai_match_min_chars | 20 | 記録の決まり：貼り付けのうち AI のコードブロックと一致したとみなす長さ（空白を除く文字数）〔server/settings.py〕 |
| provenance.bulk_min_chars | 20 | 記録の決まり：まとめた入力とみなす長さ〔server/settings.py〕 |

規則と方式の設定：`hs_rule="v2"`、`E_hyp_rule="typed_edit_then_2_inputs"`、`E_retest_rule="hand_edit"`、`ru_rule1="E_only"`、`D_S_rule="hand_changes_only"`、`D_requires_edit=true`、`map_overlap_function=true`、`structure_wrap_fragments=true`、`C_rule="changed_this_cycle"`、`D_rule="D_adapt"`、`T_rule="T_test"`、`E_edit_rule="content_changed"`、`E_run_rule="executed"`、`off_task_span_required=true`、`policy.decision_rule="same_cycle"`、`policy.conditional_rule="DS_and_I0"`、`policy.off_task_rule="not_eligible"`。

### 割付表〔server/allocation.py〕
- ブロックの大きさ：4（適応支援群 2・一律支援群 2。ブロックの中の順を乱数で並べ替える）。
- ブロックの数：今のサーバの割付表は 25 ブロック（100 枠）と記録している〔README.md の 2026-12-17 の決定〕。割付表のファイル（data/allocation.csv）はリポジトリにないので、**サーバのファイルでの確認はしていない**（不明）。種は書かない。

### 学籍番号の扱い
- 保存場所：サーバのデータベース（data/events.sqlite3）の `accounts` 表（ログイン ID＝学籍番号とパスワードのハッシュ）と `account_participants` 表（ログイン ID と仮の参加者 ID の対応）だけ〔server/store.py・server/app.py の register_account〕。記録（events）は仮の参加者 ID（P001 など）で残す。
- 分析用の書き出しに含まれないことの確認：テスト用のアプリで、ログイン ID「ZZLOGIN98765」のアカウントを作って開始し、「ログと判定結果をダウンロード（zip）」（19 ファイル）と「分析用の表をダウンロード（zip）」（11 ファイル）の中身を検索した結果、**どのファイルにも含まれていなかった**（2026-12-24 に確認）。学籍番号を出すのは管理画面の「アカウントの一覧（CSV）」だけ。
- 支援問題のバンクの状態（support_bank_status）："main"（reviewed だけを使う）。全問 reviewed なので使える問題の数は pilot と同じ。
- 削除する手順：**ある**。管理画面の「テスト用の参加者の削除」（`delete_participant`）で、その参加者の記録・参加者表の行・参加トークン・アカウント（学籍番号）を消し、消したことを `deleted_participants` 表に残す（消す前にバックアップを作る）〔server/store.py・server/app.py〕。暗号化したバックアップに残った分の扱いは、コードからは**不明**。

### 同意書の本文（データの保存期間・削除・問い合わせ）〔instruments/consent.md〕
- 学籍番号の利用：「ログインのため、このシステムに学籍番号を保存します（氏名・メールアドレスは入力・保存しません）。学籍番号は、ログイン、謝礼の確認、参加の撤回とデータの削除の対応にだけ使い、実験者だけが見られます。学習の記録は、開始したときに割り当てる仮の番号（参加者 ID）で管理し、分析に使うデータには学籍番号を含めません。分析・発表では個人が特定できない形にします。テストやアンケートの回答を含め、記録を成績評価には使いません。」
- 削除・問い合わせ：「参加は任意です。途中でやめても不利益はありません。データの削除を希望する場合は、実験者（{{CONTACT_EMAIL}}）にご連絡ください。」（連絡先は環境変数から差し込む。ここには載せない）
- **データの保存期間を書いた文はない**（「保存」「期間」「破棄」で検索）。同意書のファイルは見本（「倫理審査で承認された説明文・同意文に差し替えること」と注記）。

## 9. サーバの構成

リージョン・VM のサイズ・OS・vCPU 数・メモリは、サーバで確かめる（確かめるコマンドはチャットで示した。ここには値を貼る）。
| 項目 | 値 |
|---|---|
| リージョン | 不明（サーバで確認） |
| VM のサイズ | 不明（サーバで確認） |
| OS | 不明（サーバで確認） |
| vCPU 数 | 不明（サーバで確認） |
| メモリ | 不明（サーバで確認） |

## 10. 評定用の資料（評価1）〔server/labeling.py〕

| 論文の方法 | 今の実装 | 対応 |
|---|---|---|
| 第1段階：参加者×演習問題の連続した記録で、質問ごとに新規・追加・off_task を判定（システムの区切りは見せない） | `python -m server.labeling make-stage1`：参加者×演習問題の単位で、質問ごとに 1 ページ（演習問題の始まりからその質問を送った時点まで。その質問への回答は見せない）。記入表は type（new・followup・off_task・Undeterminable）〔server/labeling_stage1.py〕 | 対応（2026-12-24） |
| 第2段階：第1段階の後、システムのサイクルで HS と RU を判定 | `make` は第1段階の資料と記入済みの表（`--stage1-dir`・`--stage1-labels`）を確かめてから作る（未記入があれば作らない）。比べるシステムの HS はサイクルの HS（`hs_cycle`）、判定状態は hs_cycle × RU。最初の質問の HS は `sys_hs_first` に残す | 対応（2026-12-24） |
| システムが判定した時点までの記録だけを見せる | 第1段階：その質問を送った時点まで。第2段階：サイクルの終わり（判定の時点）まで | 対応 |
| 参加者 ID・群・システムの判定・支援の内容を見せない | どちらの段階も見せない（支援の表示中の操作・保留した質問も出さない）。対応表（_key/）は研究者だけ | 対応 |
| 集計：質問の種類の一致 | `score-stage1`：評価者間の一致率・κ（Cohen・Fleiss）、正解とシステムの一致率・κ・混同行列、評価者ごとの判定可能率 | 対応（2026-12-24） |
| 集計：HS・RU の一致（κ、混同行列） | 評価者間の κ、正解とシステムの正解率・マクロ F1・κ・混同行列、9 状態の一致 | 対応 |
| 集計：HS・RU・両軸の判定可能率 | `score` の `judgeable_rate`：評価者ごと・正解・システムの HS・RU・両軸 | 対応（2026-12-24） |

