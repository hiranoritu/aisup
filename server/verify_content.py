"""問題の正答をサンドボックスで確かめる（2026-12-15。サーバの CPU の種類が変わったとき・構築したときに実行する）。

    python -m server.verify_content                 # 本番のサーバでは: docker compose --env-file deploy/.env exec app python -m server.verify_content
    python -m server.verify_content --image aisup-sandbox:1

確かめること（tests/ の検証テストと同じ内容。pytest のないサーバでも実行できるようにした）：
  - 支援問題バンク：自力応用の模範解答がテストケースをすべて通り、初期コードがコンパイルできる。動作予測の予備問題の正答が
    実際の実行結果と一致し、誤りの選択肢のどれとも一致しない。枠のプログラムに課題の関数を入れると検査を通る
  - 事前テスト：各問のコードが検査（警告オプション付きのコンパイル、ASan/UBSan、3 回の実行で出力が一致）を通り、
    警告がなく、出力が正答と一致し、誤りの選択肢のどれとも一致しない
  - 課題：参照解が採点用の入力すべてで検査を通る
検査は -Wall -Wextra -fsanitize=address,undefined（server/sandbox.py の CFLAGS）。失敗があれば終了コード 1。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys

from .sandbox import DockerSandbox, SandboxConfig, verify_program
from .settings import abspath
from .support import norm_output
from .support_bank import load_bank
from .support_rules import embed_in_harness
from .tasks import load_task

TASKS = ("main_swap", "main_minmax", "main_sumavg", "main_scale")


def run(image: str) -> list[str]:
    sb = DockerSandbox(SandboxConfig(image=image))
    if not sb.available():
        return [f"サンドボックスのイメージ {image} がない"]
    errs: list[str] = []
    bank = load_bank(abspath("supports"), list(TASKS), "pilot")
    for tid in TASKS:
        t = bank.tasks[tid]
        for a in t["apply_variation"]:
            v = verify_program(sb, a["reference_solution"], [x["stdin"] for x in a["tests"]])
            if not v.ok:
                errs.append(f"{a['id']}: 模範解答が検査を通らない（{v.reason}）")
                continue
            for x in a["tests"]:
                if norm_output(v.outputs[x["stdin"]]) != norm_output(x["expected"]):
                    errs.append(f"{a['id']}: 入力 {x['stdin']!r} の出力が期待と違う")
            if not sb.run(a["starter_code"], []).compile.get("ok"):
                errs.append(f"{a['id']}: 初期コードがコンパイルできない")
        for p in t["predict_fallback"]:
            v = verify_program(sb, p["program"], [p["stdin"]])
            if not v.ok:
                errs.append(f"{p['id']}: 検査を通らない（{v.reason}）")
                continue
            out = norm_output(v.outputs[p["stdin"]])
            if out != norm_output(p["answer"]):
                errs.append(f"{p['id']}: 正答 {p['answer']!r} と実行結果 {out!r} が違う")
            if any(norm_output(d["output"]) == out for d in p["distractors"]):
                errs.append(f"{p['id']}: 誤りの選択肢が実行結果と同じ")
        ref = load_task(abspath(os.path.join("tasks", f"{tid}.json"))).reference_solution
        funcs = ref[:ref.index("int main(void)")]
        v = verify_program(sb, embed_in_harness(t["predict_harness"]["program"], funcs), t["predict_inputs"]["inputs"])
        if not v.ok:
            errs.append(f"{tid}: 枠のプログラムが検査を通らない（{v.reason}）")
    with open(abspath("instruments/pretest.json"), encoding="utf-8") as f:
        pre = json.load(f)
    for it in pre["items"]:
        v = verify_program(sb, it["code"], [""], repeats=3)
        if not v.ok:
            errs.append(f"事前テスト {it['id']}: 検査を通らない（{v.reason}）")
            continue
        diag = (v.outcome or {}).get("compile", {}).get("diagnostics", "")
        if "warning" in diag:
            errs.append(f"事前テスト {it['id']}: コンパイルの警告がある")
        out = norm_output(v.outputs[""])
        if out != it["choices"][it["answer"]]:
            errs.append(f"事前テスト {it['id']}: 正答と実行結果 {out!r} が違う")
        if any(norm_output(c) == out for i, c in enumerate(it["choices"]) if i != it["answer"]):
            errs.append(f"事前テスト {it['id']}: 誤りの選択肢が実行結果と同じ")
    for tid in TASKS + ("intro_sum", "post_reverse", "post_sign"):
        t = load_task(abspath(os.path.join("tasks", f"{tid}.json")))
        v = verify_program(sb, t.reference_solution, list(dict.fromkeys(t.sample_inputs + t.hidden_inputs)))
        if not v.ok:
            errs.append(f"課題 {tid}: 参照解が検査を通らない（{v.reason}）")
    return errs


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", default="aisup-sandbox:1")
    a = ap.parse_args(argv)
    print(f"ホスト: {platform.machine()}  サンドボックス: {a.image}")
    errs = run(a.image)
    for e in errs:
        print("NG  " + e)
    print("すべて通りました" if not errs else f"{len(errs)} 件の問題があります")
    return 0 if not errs else 1


if __name__ == "__main__":
    sys.exit(main())
