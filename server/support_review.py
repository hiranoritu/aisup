"""支援問題バンクの確認状態（status）を一覧・変更する（2026-12-15）。研究者が問題を確認したら reviewed にする。

    python -m server.support_review list                       # 課題・種類ごとの status と、足りない数（main の設定で）
    python -m server.support_review mark reviewed swap-dec-1 swap-pre-2 ...   # ID を指定して変える
    python -m server.support_review mark reviewed --all-of main_swap           # その課題の全項目
    python -m server.support_review mark reviewed --shared     # 誤解の一覧と採点の観点

    python -m server.support_review lock --version sb-1     # 今の中身を、確認した版として記録する（2026-12-24）

変更したら python -m server.support_catalog で docs/支援問題一覧.md を作り直す（このコマンドが自動で行う）。
ID は supports/*.json と docs/支援問題一覧.md にある。predict_inputs・predict_harness は "<課題>:predict_inputs" のように指定する。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from .settings import abspath
from .support_bank import STATUSES, load_bank, lock_status, write_lock
from .support_catalog import TASKS, main as catalog_main

KINDS = ("decompose", "apply_variation", "predict_fallback", "self_explain_fallback")
PARTS = ("predict_inputs", "predict_harness")


def _path(name: str) -> str:
    return abspath(os.path.join("supports", f"{name}.json"))


def _load(name: str) -> dict:
    with open(_path(name), encoding="utf-8") as f:
        return json.load(f)


def _save(name: str, d: dict) -> None:
    with open(_path(name), "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
        f.write("\n")


def cmd_list() -> int:
    for mode in ("pilot", "main"):
        b = load_bank(abspath("supports"), list(TASKS), mode)
        if mode == "main":
            print("main（評価実験）の設定で足りないもの：" if b.warnings else "main の設定で足りないものはありません")
            for w in b.warnings:
                print("  - " + w)
    for tid in TASKS:
        d = _load(tid)
        print(f"\n{tid}")
        for k in KINDS:
            print(f"  {k:24s} " + "  ".join(f"{x['id']}={x['status']}" for x in d[k]))
        for k in PARTS:
            print(f"  {k:24s} {tid}:{k}={d[k]['status']}")
    mis, rub = _load("misconceptions"), _load("rubrics")
    print("\n誤解の一覧  " + "  ".join(f"{m['id']}={m['status']}" for m in mis["items"]))
    print("採点の観点  " + "  ".join(f"{c}={r['status']}" for c, r in rub["concepts"].items()))
    return 0


def cmd_mark(status: str, ids: list[str], all_of: list[str], shared: bool) -> int:
    if status not in STATUSES:
        raise SystemExit(f"status は {STATUSES} のどれか")
    want = set(ids)
    changed = []
    for tid in TASKS:
        d = _load(tid)
        for k in KINDS:
            for x in d[k]:
                if x["id"] in want or tid in all_of:
                    if x["status"] != status:
                        x["status"] = status
                        changed.append(x["id"])
                    want.discard(x["id"])
        for k in PARTS:
            key = f"{tid}:{k}"
            if key in want or tid in all_of:
                if d[k]["status"] != status:
                    d[k]["status"] = status
                    changed.append(key)
                want.discard(key)
        _save(tid, d)
    if shared:
        mis, rub = _load("misconceptions"), _load("rubrics")
        for m in mis["items"]:
            if m["status"] != status:
                m["status"] = status
                changed.append(m["id"])
        for c, r in rub["concepts"].items():
            if r["status"] != status:
                r["status"] = status
                changed.append(f"rubric:{c}")
        _save("misconceptions", mis)
        _save("rubrics", rub)
    if want:
        raise SystemExit(f"見つからない ID：{sorted(want)}")
    load_bank(abspath("supports"), list(TASKS), "pilot")      # 形式が崩れていないか
    catalog_main([])
    print(f"{len(changed)} 件を {status} にしました：{', '.join(changed) or '（変更なし）'}")
    if changed and lock_status(abspath("supports"))["problem"]:
        print("中身が記録した版と違います。確かめ終わったら python -m server.support_review lock --version <版>")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    m = sub.add_parser("mark")
    m.add_argument("status", choices=STATUSES)
    m.add_argument("ids", nargs="*")
    m.add_argument("--all-of", action="append", default=[], choices=TASKS)
    m.add_argument("--shared", action="store_true", help="誤解の一覧と採点の観点も変える")
    lk = sub.add_parser("lock", help="今の中身を、確認した版として supports/bank_lock.json に記録する")
    lk.add_argument("--version", required=True)
    lk.add_argument("--note", default="")
    a = ap.parse_args(argv)
    if a.cmd == "list":
        return cmd_list()
    if a.cmd == "lock":
        d = write_lock(abspath("supports"), a.version, a.note)
        print(f"版 {d['bank_version']}（{d['content_hash']}）を記録しました")
        return 0
    return cmd_mark(a.status, a.ids, a.all_of, a.shared)


if __name__ == "__main__":
    sys.exit(main())
