"""規則の版の比較（仕様 v1.4 §9 RQ1(b)(c)、§10）：同じログを2つの規則の版で再生し、判定が変わったサイクルを一覧にする。

    python -m server.compare_rules --zip export.zip [--versions v1.3,v1.4] [--csv changed.csv]
    python -m server.compare_rules --sqlite data/events.sqlite3
    python -m server.compare_rules --jsonl examples/sample_events.jsonl
    python -m server.compare_rules --zip export.zip --decision-rules     # v1.5：介入判定の規則の比較

LLM は呼ばない（保存済みの特徴抽出の結果で再生する）。サイクルの区切りは規則の版に依存しないので、cycle_id で対応づける。
介入判断（decisions）は「その版の規則ならどうしたか」を再計算したもの。実際に出た支援はログのとおり。

--decision-rules（仕様 v1.5 §5）：同じログを介入判定の 2 つの規則（hs_now_ru_prev／window2_cooldown）で再生し、
参加者ごと・全体の介入回数（支援を選んだ回数）と支援の種類を出す。サイクル状態の規則は同じ。
注意：ログに残っている支援の提示（SUPPORT_SHOWN）は実際の規則で出たもので、どちらの再生でも「介入したサイクル」は
ログのとおりになる（別の規則なら出ていたはずの支援の影響は再現できない）。比べられるのは「同じ行動列に対して各規則が
どの機会に何を選ぶか」まで。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
from collections import Counter
from typing import Any, Iterable

from engine.config import config_for_rule_version, make_config
from engine.core import replay
from engine.events import Event, load_jsonl

FEATS = ("D", "D_adapt", "D_integration_tokens", "S", "C", "T", "T_test", "T_fix", "E", "I", "Q")


def compare(sources: dict[str, list[Event]], versions: tuple[str, str] = ("v1.3", "v1.4")) -> dict[str, Any]:
    """sources：{ラベル: イベント列}。戻り値：集計と、状態または RU が変わったサイクルの一覧。"""
    va, vb = versions
    ca, cb = config_for_rule_version(va), config_for_rule_version(vb)
    changed: list[dict[str, Any]] = []
    transitions: Counter = Counter()
    n_cycles = n_dec = n_dec_changed = 0
    for label, evs in sources.items():
        ea, eb = replay(evs, ca), replay(evs, cb)
        a_by = {c.cycle_id: c for c in ea.cycles}
        for c in eb.cycles:
            a = a_by.get(c.cycle_id)
            if a is None:
                continue
            n_cycles += 1
            if (a.state, a.ru) != (c.state, c.ru):
                transitions[(a.state, c.state)] += 1
                changed.append({
                    "source": label, "participant_id": evs[0].participant_id if evs else "",
                    "cycle_id": c.cycle_id, "task_id": c.task_id, "phase": c.phase,
                    f"state_{va}": a.state, f"state_{vb}": c.state,
                    f"ru_{va}": a.ru, f"ru_{vb}": c.ru,
                    f"ru_basis_{va}": "+".join(a.ru_basis), f"ru_basis_{vb}": "+".join(c.ru_basis),
                    **{k: c.features.get(k) for k in FEATS},
                })
        da = {d.opportunity_id: d for d in ea.decisions}
        for d in eb.decisions:
            if d.opportunity_id in da:
                n_dec += 1
                if da[d.opportunity_id].support_type != d.support_type:
                    n_dec_changed += 1
    return {
        "versions": {va: ca["rule_version"], vb: cb["rule_version"]},
        "sources": len(sources), "cycles": n_cycles, "changed_cycles": len(changed),
        "transitions": {f"{x} → {y}": n for (x, y), n in transitions.most_common()},
        "decisions": n_dec, "decisions_with_different_support": n_dec_changed,
        "changed": changed,
    }


DECISION_RULES = ("hs_now_ru_prev", "window2_cooldown")


def _decision_summary(decs) -> dict[str, Any]:
    return {
        "new_questions": sum(1 for d in decs if d.reason != "followup"),
        "opportunities": sum(1 for d in decs if d.eligible),
        "interventions": sum(1 for d in decs if d.support_type),
        "support_types": dict(Counter(d.support_type for d in decs if d.support_type).most_common()),
        "reasons": dict(Counter(d.reason for d in decs).most_common()),
    }


def compare_decision_rules(sources: dict[str, list[Event]],
                           rules: tuple[str, str] = DECISION_RULES) -> dict[str, Any]:
    """同じログを介入判定の 2 つの規則で再生し、介入回数と支援の種類を比べる（v1.5 §5）。"""
    per: list[dict[str, Any]] = []
    total: dict[str, list] = {r: [] for r in rules}
    for label, evs in sources.items():
        row: dict[str, Any] = {"source": label, "participant_id": evs[0].participant_id if evs else ""}
        for r in rules:
            eng = replay(evs, make_config({"policy": {"decision_rule": r}}))
            row["group"] = eng.group
            row[r] = _decision_summary(eng.decisions)
            total[r].extend(eng.decisions)
        per.append(row)
    return {"rules": list(rules), "sources": len(sources),
            "total": {r: _decision_summary(total[r]) for r in rules}, "per_source": per}


def from_sqlite(path: str, include_loadtest: bool = False) -> dict[str, list[Event]]:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        parts = db.execute("SELECT participant_id, note FROM participants").fetchall()
        out = {}
        for pid, note in parts:
            if note == "loadtest" and not include_loadtest:
                continue
            rows = db.execute("SELECT event_id, type, t, participant_id, task_id, payload, in_support FROM events"
                              " WHERE participant_id=? ORDER BY seq", (pid,)).fetchall()
            if rows:
                out[pid] = [Event(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), bool(r[6])) for r in rows]
        return out
    finally:
        db.close()


def from_zip(path: str, include_loadtest: bool = False) -> dict[str, list[Event]]:
    from .labeling import read_zip
    manifest, logs = read_zip(path)
    notes = {p["participant_id"]: p.get("note", "") for p in manifest.get("participants", [])}
    return {pid: evs for pid, evs in logs.items() if include_loadtest or notes.get(pid) != "loadtest"}


def from_jsonl(paths: Iterable[str]) -> dict[str, list[Event]]:
    out: dict[str, list[Event]] = {}
    for p in paths:
        for ev in load_jsonl(p):
            out.setdefault(f"{os.path.basename(p)}:{ev.participant_id}", []).append(ev)
    return out


def write_csv(path: str, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["cycle_id"])
        w.writeheader()
        w.writerows(rows)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="同じログを2つの規則の版で再生し、判定が変わったサイクルを一覧にする")
    ap.add_argument("--zip", help="管理画面で書き出した zip")
    ap.add_argument("--sqlite", help="サーバのイベントストア（読み取り専用で開く）")
    ap.add_argument("--jsonl", nargs="*", default=[], help="イベントの JSONL")
    ap.add_argument("--versions", default="v1.3,v1.4")
    ap.add_argument("--include-loadtest", action="store_true")
    ap.add_argument("--csv", help="変わったサイクルを CSV に保存する")
    ap.add_argument("--decision-rules", action="store_true",
                    help="介入判定の規則（hs_now_ru_prev と window2_cooldown）で介入回数と支援の種類を比べる")
    a = ap.parse_args(argv)
    src: dict[str, list[Event]] = {}
    if a.zip:
        src.update(from_zip(a.zip, a.include_loadtest))
    if a.sqlite:
        src.update(from_sqlite(a.sqlite, a.include_loadtest))
    if a.jsonl:
        src.update(from_jsonl(a.jsonl))
    if not src:
        ap.error("--zip / --sqlite / --jsonl のどれかを指定してください")
    if a.decision_rules:
        res_d = compare_decision_rules(src)
        if a.csv:
            write_csv(a.csv, [{"source": r["source"], "participant_id": r["participant_id"], "group": r["group"],
                               **{f"{k}_{x}": json.dumps(r[k][x], ensure_ascii=False) if isinstance(r[k][x], dict)
                                  else r[k][x] for k in res_d["rules"] for x in r[k]}}
                              for r in res_d["per_source"]])
        print(json.dumps({k: v for k, v in res_d.items() if k != "per_source"}, ensure_ascii=False, indent=2))
        for r in res_d["per_source"]:
            print(f"  {r['source']}（{r['group']}）: " + " / ".join(
                f"{k} 介入 {r[k]['interventions']}・機会 {r[k]['opportunities']} {r[k]['support_types']}"
                for k in res_d["rules"]))
        return
    vs = tuple(v.strip() for v in a.versions.split(","))
    if len(vs) != 2:
        ap.error("--versions は2つ（例 v1.3,v1.4）")
    res = compare(src, vs)  # type: ignore[arg-type]
    if a.csv:
        write_csv(a.csv, res["changed"])
    print(json.dumps({k: v for k, v in res.items() if k != "changed"}, ensure_ascii=False, indent=2))
    for r in res["changed"]:
        va, vb = vs
        print(f"  {r['source']} {r['cycle_id']}: {r[f'state_{va}']}（{r[f'ru_basis_{va}'] or '-'}）"
              f" → {r[f'state_{vb}']}（{r[f'ru_basis_{vb}'] or '-'}）  D={r['D']} D_adapt={r['D_adapt']}"
              f" T={r['T']} T_test={r['T_test']} T_fix={r['T_fix']} E={r['E']}")


if __name__ == "__main__":
    main()
