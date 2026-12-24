"""予備実験の記録を v3-same-cycle で再生して集計する（2026-12-24）。

    python -m server.compare_same_cycle --zip ~/Downloads/aisup_export_<数字>.zip --csv data/v3_decisions.csv

v1.5 の記録をそのまま v3 の規則で判定し直す。v1.5 の記録には v3 のきっかけの記録がないので、次のように補う（推定）：
- 提出（TASK_SUBMIT）の直前に、提出の要求（TASK_SUBMIT_REQUEST）を入れる（v3 では採点の前に判定する）。
- 記録に残っている支援（v1.5 の規則で出したもの）の記録は除き、v3 の判定で支援を出すところで支援を出したことにする
  （課題ごとの上限 1 回を v3 の判定どおりに数えるため）。支援の中の操作（in_support）は、どちらでも特徴量に入らない。
- v3 では新しい質問の前に支援を出すと、その質問をいったん保留するが、記録では質問はそのまま送られている。保留の後の送り直しは
  再現できないので、質問はそのまま送られたものとして扱う。
学習者の行動は v1.5 の画面で記録されたものなので、「同じ行動列に対して v3 なら何を判定するか」までが分かる。
CSV（判定ごと）には質問文を入れない。参加者のデータなのでリポジトリに入れない（data/ に置く）。
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from typing import Any

from engine.config import make_config
from engine.core import Engine
from engine.events import Event, ordered

from .compare_rules import from_jsonl, from_sqlite, from_zip, write_csv

DROP = {"DECISION", "SUPPORT_SHOWN", "SUPPORT_END", "SUPPORT_INFEASIBLE", "SUPPORT_ANSWER", "SUPPORT_HINT",
        "SUPPORT_RATING", "SUPPORT_SKIP_DIALOG", "SUPPORT_SKIP_REJECTED", "PROMPT_HELD"}


def simulate(evs: list[Event], cfg: dict) -> Engine:
    eng = Engine(cfg)
    k = 0
    for ev in ordered(evs):
        if ev.type in DROP:
            continue
        seq = [ev]
        if ev.type == "TASK_SUBMIT":
            seq = [Event(f"sim_req{ev.event_id}", "TASK_SUBMIT_REQUEST", round(ev.t - 0.0005, 4), ev.participant_id,
                         ev.task_id, {"simulated": True}, False), ev]
        for e in seq:
            d = eng.ingest(e)
            if d is not None and d.support_type:
                k += 1
                for typ in ("SUPPORT_SHOWN", "SUPPORT_END"):
                    eng.ingest(Event(f"sim_sup{k}_{typ}", typ, e.t, e.participant_id, d.task_id,
                                     {"opportunity_id": d.opportunity_id, "support_type": d.support_type,
                                      "cycle_id": d.cycle_id, "reason": "completed", "simulated": True}, False))
    eng.finish()
    return eng


def summarize(sources: dict[str, list[Event]], cfg: dict | None = None, examples: int = 10) -> dict[str, Any]:
    cfg = cfg or make_config()
    rows: list[dict[str, Any]] = []
    for label, evs in sources.items():
        eng = simulate(evs, cfg)
        for d in eng.decisions:
            ls = d.legacy_shadow or {}
            rows.append({
                "source": label, "participant_id": evs[0].participant_id if evs else "", "group": d.group,
                "phase": d.phase_name, "task_id": d.task_id, "cycle_id": d.cycle_id, "trigger": d.trigger,
                "hs_cycle": d.hs_cycle, "ru_cycle": d.ru_cycle, "decision_cell": d.decision_cell,
                "outcome": d.outcome, "reason": d.reason, "support_type": d.support_type,
                "shadow_support_type": d.shadow_support_type,
                "legacy_reason": ls.get("reason"), "legacy_cell": ls.get("decision_cell"),
                "legacy_support_type": ls.get("support_type"),
            })
    main = [r for r in rows if r["phase"] == "main"]
    adaptive_choice = lambda r: r["support_type"] if r["group"] == "adaptive" else r["shadow_support_type"]

    def changed(r: dict) -> bool:
        if r["legacy_reason"] == "no_opportunity":
            return True                   # 旧方式には判定の機会がなかった
        return (r["legacy_support_type"] or None) != (adaptive_choice(r) or None) or r["legacy_cell"] != r["decision_cell"]

    ch = [r for r in main if changed(r)]
    ex = [{k: r[k] for k in ("participant_id", "group", "task_id", "trigger", "decision_cell", "reason",
                             "support_type", "shadow_support_type", "legacy_reason", "legacy_cell",
                             "legacy_support_type")} for r in ch[:examples]]
    cnt = lambda key, rs: dict(Counter(str(r[key]) for r in rs).most_common())
    return {
        "rule_version": cfg["rule_version"], "participants": len(sources),
        "decisions_all_phases": len(rows), "decisions_main": len(main),
        "opportunities_main": sum(1 for r in main if r["outcome"] != "not_eligible"),
        "by_trigger_main": cnt("trigger", main), "by_decision_cell_main": cnt("decision_cell", main),
        "by_reason_main": cnt("reason", main),
        "supports_main": {g: cnt("support_type", [r for r in main if r["group"] == g and r["support_type"]])
                          for g in ("adaptive", "uniform")},
        "adaptive_choice_main": cnt("support_type", [{"support_type": adaptive_choice(r)} for r in main
                                                     if r["outcome"] != "not_eligible" and adaptive_choice(r)]),
        "changed_from_legacy_main": len(ch),
        "changed_breakdown_main": {
            "no_opportunity_in_legacy": sum(1 for r in ch if r["legacy_reason"] == "no_opportunity"),
            "different_judgment": sum(1 for r in ch if r["legacy_reason"] != "no_opportunity"),
        },
        "examples": ex, "rows": rows,
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="予備実験の記録を v3-same-cycle で再生して集計する")
    ap.add_argument("--zip")
    ap.add_argument("--sqlite")
    ap.add_argument("--jsonl", nargs="*", default=[])
    ap.add_argument("--include-loadtest", action="store_true")
    ap.add_argument("--csv", help="判定ごとの表（質問文は入れない。リポジトリに入れない）")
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
    res = summarize(src)
    rows = res.pop("rows")
    if a.csv:
        write_csv(a.csv, rows)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
