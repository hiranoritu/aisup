"""支援問題バンクの全問題を、論文の付録用に一覧にする（sp-2、2026-12-15）。

    python -m server.support_catalog            # docs/支援問題一覧.md に書き出す
    python -m server.support_catalog --out -    # 標準出力に出す

問題バンク（supports/）と課題（tasks/）を読むだけで、LLM もサンドボックスも使わない。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .settings import abspath
from .support_bank import load_bank
from .support_rules import CATEGORY_ORDER

DEFAULT_OUT = "docs/支援問題一覧.md"
TASKS = ("main_swap", "main_minmax", "main_sumavg", "main_scale")
TRANSFORM_LABEL = {
    "remove_pointer_calls": "& を付けて渡し、関数の中で書き込む関数の呼び出し文を取り除く",
    "remove_array_calls": "配列を渡し、関数の中で要素を書き込む関数の呼び出し文を取り除く",
    "swap_without_temp": "一時変数を使った交換（t = X; X = Y; Y = t;）を X = Y; Y = X; にする",
    "loop_skip_first": "for 文の始まりの値を 1 増やす（最初の要素を飛ばす）",
    "loop_skip_last": "for 文の終わりの条件 i < E を i < (E) - 1 にする（最後の要素を飛ばす）",
}
LINE_REASON = {
    "deref_assign": "1. ポインタの参照外し・アドレス演算子を含む代入",
    "ptr_param_def": "2. ポインタや配列を引数に取る関数の定義の行",
    "ptr_call": "3. ポインタや配列を渡す関数の呼び出し",
    "loop_index": "4. ループの中での配列の添字の操作",
}


def _code(s: str) -> str:
    return "```c\n" + s.rstrip("\n") + "\n```\n"


def _pre(s: str) -> str:
    return "```\n" + (s.rstrip("\n") or "（空）") + "\n```\n"


def _numbered(code: str, lines: list[int]) -> str:
    out = []
    for i, ln in enumerate(code.splitlines(), 1):
        mark = "▶" if i in lines else " "
        out.append(f"{mark}{i:>3}| {ln}")
    return "```\n" + "\n".join(out) + "\n```\n"


def render(bank, titles: dict[str, str]) -> str:
    o: list[str] = []
    o.append("# 支援問題一覧（支援問題の仕様 sp-2）\n\n")
    o.append("このファイルは `python -m server.support_catalog` で `supports/` から作る。手で直さない。"
             "各問題の status（draft＝下書き、reviewed＝研究者が確認済み）を付ける。評価実験では reviewed だけを使う。\n\n")
    o.append("## 1. 作り方の概要\n\n")
    o.append("| 支援 | 作り方 |\n|---|---|\n"
             "| 問題の分解（P-P） | 問題バンク（課題ごとに事前に用意）。画面では共通の導入文「今使ったコードを振り返って考えましょう。」"
             "の後に、下の問いを続けて出す |\n"
             "| 自力応用（C-A） | 問題バンク（課題ごとに事前に用意） |\n"
             "| 動作予測・検証（C-P）、一律群の Trace-and-Predict | ルールで組み立てる。作れなければ予備問題 |\n"
             "| 自己説明（A-P） | ルールで組み立てる。作れなければ予備問題 |\n"
             "| 質問の具体化（振り返り。P-A） | 決まった形式：判定したサイクルで最初に送った質問を示し、何が分からなかったのかが"
             "伝わるように書き直してもらう（AI には送らない。正誤・ヒント・再挑戦なし） |\n\n")
    o.append("v3-same-cycle（2026-12-24）：支援はサイクルが終わるとき（次の新しい質問・提出・次の課題へ）に、判定したサイクルの"
             "質問・回答・コードに対して出す。組み立てに使うコードの出どころ（優先順）：(1) 判定したサイクルで AI 由来（貼り付け・写し）"
             "と判定されたコードがエディタに残っていれば、学習者の現在のプログラム　(2) 判定したサイクルの AI の回答のコード"
             "（完成プログラム、または関数だけなら課題の枠のプログラムに組み込む）　(3) 予備問題。\n\n")
    o.append("動作予測の誤りの選択肢は、下の誤解の変換規則でプログラムを書き換えて実際に実行した出力。正答と同じ出力・"
             "重複は除き、2 つ以上作れたときだけ出す（最大 3 つ）。自己説明で説明させる行は、次の優先順で 1〜3 行選ぶ："
             + "、".join(LINE_REASON[c] for c in CATEGORY_ORDER) + "。\n\n")
    o.append("## 2. よくある誤解\n\n")
    o.append("| ID | 誤解 | フィードバックの説明文 | 変換規則 | status |\n|---|---|---|---|---|\n")
    for mid, m in bank.misconceptions.items():
        tr = "<br>".join(TRANSFORM_LABEL[t] for t in m.get("transforms", [])) or "なし"
        o.append(f"| {mid} | {m['text']} | {m['explanation']} | {tr} | {m['status']} |\n")
    o.append("\n## 3. 自己説明の採点の観点\n")
    for cid in CATEGORY_ORDER:
        r = bank.rubrics[cid]
        o.append(f"### {LINE_REASON[cid]}（{cid}、{r['status']}）\n\n")
        for c in r["criteria"]:
            o.append(f"- `{c['id']}` {c['text']}\n")
        o.append(f"\nヒント：{r['hint']}\n\n")
    for n, tid in enumerate(TASKS, 4):
        t = bank.tasks[tid]
        o.append(f"## {n}. {titles.get(tid, tid)}（{tid}）\n\n")
        o.append("### 問題の分解\n\n")
        for x in t["decompose"]:
            o.append(f"#### {x['id']}（{x['status']}）\n\n{x['question']}\n\n")
            o.append("- 正しい手順：" + " → ".join(f"{i + 1}. {s}" for i, s in enumerate(x["steps"])) + "\n")
            for d in x["distractors"]:
                o.append(f"- 誤り（{d.get('misconception') or '—'}）："
                         + " → ".join(f"{i + 1}. {s}" for i, s in enumerate(d["steps"])) + "\n")
            o.append(f"- ヒント：{x['hint']}\n")
            if x.get("explanation"):
                o.append(f"- 解説：{x['explanation']}\n")
            o.append("\n")
        o.append("### 自力応用\n\n")
        for x in t["apply_variation"]:
            o.append(f"#### {x['id']}（{x['status']}）\n\n{x['question']}\n\n初期コード：\n\n{_code(x['starter_code'])}\n"
                     f"模範解答（学習者には見せない）：\n\n{_code(x['reference_solution'])}\n")
            o.append("| 入力 | 期待する出力 |\n|---|---|\n")
            for tc in x["tests"]:
                cell = lambda v: "`" + v.strip().replace("\n", "`<br>`") + "`" if v.strip() else "（なし）"
                o.append(f"| {cell(tc['stdin'])} | {cell(tc['expected'])} |\n")
            o.append(f"\nヒント：{x['hint']}\n\n")
        o.append("### 動作予測の予備問題\n\n")
        for x in t["predict_fallback"]:
            o.append(f"#### {x['id']}（{x['status']}）\n\n{_code(x['program'])}\n\n")
            if x["stdin"]:
                o.append(f"入力：\n\n{_pre(x['stdin'])}\n")
            o.append(f"正答（実行結果）：\n\n{_pre(x['answer'])}\n")
            for d in x["distractors"]:
                o.append(f"- 誤り（{d.get('misconception') or '—'}）：`{d['output']}`\n")
            o.append(f"- ヒント：{x['hint']}\n\n")
        o.append("### 自己説明の予備問題\n\n")
        for x in t["self_explain_fallback"]:
            o.append(f"#### {x['id']}（{x['status']}）\n\n説明させる行：{x['lines']}（{LINE_REASON[x['concept']]}）"
                     f"　観点：{', '.join(x['rubric_ids'])}\n\n{_numbered(x['code'], x['lines'])}\nヒント：{x['hint']}\n\n")
        pi, ph = t["predict_inputs"], t["predict_harness"]
        o.append(f"### 動作予測に使う入力（{pi['status']}）\n\n\n")
        for s in pi["inputs"]:
            o.append(_pre(s))
        o.append(f"\n### 関数だけの AI のコードを組み込む枠（{ph['status']}）\n\n{_code(ph['program'])}\n")
    return "".join(o)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--supports", default="supports")
    ap.add_argument("--out", default=DEFAULT_OUT)
    a = ap.parse_args(argv)
    bank = load_bank(abspath(a.supports), list(TASKS), "pilot")
    titles = {}
    for tid in TASKS:
        with open(abspath(os.path.join("tasks", f"{tid}.json")), encoding="utf-8") as f:
            titles[tid] = json.load(f)["title"]
    text = render(bank, titles)
    if a.out == "-":
        sys.stdout.write(text)
    else:
        with open(abspath(a.out), "w", encoding="utf-8") as f:
            f.write(text)
        print(f"{a.out} に書き出しました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
