"""HS の規則の比較（2026-12-22）：同じログを HS の規則 v1（v1.5-dev.5）と v2（v1.5-dev.6）で再生し、
HS が変わった質問と、判定状態・支援の種類の変化を集計する。

    python -m server.compare_hs --sqlite data/events.sqlite3 --csv data/hs_changed.csv
    python -m server.compare_hs --zip export.zip --csv data/hs_changed.csv

LLM は呼ばない（保存済みの特徴抽出の結果で再生する）。HS の規則はサイクルの区切りに影響しないので、
判定（DECISION）は opportunity_id、サイクルは cycle_id で対応づける。
CSV の質問文は先頭 50 字まで。参加者の質問文が入るので、CSV はリポジトリに入れない（data/ に置く）。
注意：ログにある支援の提示（SUPPORT_SHOWN）は実際の規則で出たもので、どちらの再生でもそのまま入る。
比べられるのは「同じ行動列に対して各規則が何を選ぶか」まで。
"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from typing import Any

from engine.config import config_for_rule_version
from engine.core import replay
from engine.events import Event

from .compare_rules import from_jsonl, from_sqlite, from_zip, write_csv

TEXT_MAX = 50


def _support(d) -> str:
    """その機会に選ばれた支援。一律群は「出した支援（適応群ならの支援）」。なければ outcome。"""
    if d.group == "uniform" and d.support_type:
        return f"{d.support_type}（適応群なら {d.shadow_support_type or '非介入'}）"
    s = d.support_type
    if s:
        return s
    if d.outcome == "infeasible":
        return f"infeasible:{d.infeasible_support_type}"
    return d.outcome


def compare_hs(sources: dict[str, list[Event]], versions: tuple[str, str] = ("v1.5-dev.5", "v1.5-dev.6")) -> dict[str, Any]:
    va, vb = versions
    ca, cb = config_for_rule_version(va), config_for_rule_version(vb)
    rows: list[dict[str, Any]] = []
    hs_tr: Counter = Counter()
    cell_tr: Counter = Counter()
    support_tr: Counter = Counter()
    cycle_tr: Counter = Counter()
    n_q = n_changed = n_cycles = n_cycles_changed = 0
    for label, evs in sources.items():
        text = {e.event_id: str(e.payload.get("text", "")) for e in evs if e.type == "PROMPT_DRAFT_SUBMIT"}
        ea, eb = replay(evs, ca), replay(evs, cb)
        a_by = {d.opportunity_id: d for d in ea.decisions}
        for d in eb.decisions:
            a = a_by.get(d.opportunity_id)
            if a is None or d.reason == "followup":
                continue
            n_q += 1
            if a.hs_now == d.hs_now:
                continue
            n_changed += 1
            hs_tr[(a.hs_now, d.hs_now)] += 1
            if a.decision_cell or d.decision_cell:
                cell_tr[(a.decision_cell, d.decision_cell)] += 1
            if d.eligible or a.eligible:
                support_tr[(_support(a), _support(d))] += 1
            f = d.hs_features or {}
            rows.append({
                "source": label, "participant_id": evs[0].participant_id if evs else "", "group": d.group,
                "opportunity_id": d.opportunity_id, "phase": d.phase_name, "task_id": d.task_id,
                "text": text.get(d.prompt_event_id, "")[:TEXT_MAX],
                **{k: f.get(k) for k in ("h1", "h2", "h3", "h4")},
                f"hs_{va}": a.hs_now, f"hs_{vb}": d.hs_now, "hs_rule_v2": d.hs_reason,
                f"cell_{va}": a.decision_cell, f"cell_{vb}": d.decision_cell,
                f"reason_{va}": a.reason, f"reason_{vb}": d.reason,
                f"support_{va}": _support(a) if a.eligible else "", f"support_{vb}": _support(d) if d.eligible else "",
            })
        c_by = {c.cycle_id: c for c in ea.cycles}
        for c in eb.cycles:
            a = c_by.get(c.cycle_id)
            if a is None:
                continue
            n_cycles += 1
            if a.state != c.state:
                n_cycles_changed += 1
                cycle_tr[(a.state, c.state)] += 1
    fmt = lambda cnt: {f"{x} → {y}": n for (x, y), n in cnt.most_common()}
    return {
        "versions": [va, vb], "participants": len(sources),
        "new_questions": n_q, "hs_changed": n_changed, "hs_transitions": fmt(hs_tr),
        "decision_cell_transitions": fmt(cell_tr), "support_transitions": fmt(support_tr),
        "cycles": n_cycles, "cycle_state_changed": n_cycles_changed, "cycle_state_transitions": fmt(cycle_tr),
        "changed": rows,
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="同じログを HS の規則 v1・v2 で再生し、HS が変わった質問を一覧にする")
    ap.add_argument("--zip", help="管理画面で書き出した zip")
    ap.add_argument("--sqlite", help="サーバのイベントストア（読み取り専用で開く）")
    ap.add_argument("--jsonl", nargs="*", default=[], help="イベントの JSONL")
    ap.add_argument("--include-loadtest", action="store_true")
    ap.add_argument("--csv", help="HS が変わった質問を CSV に保存する（質問文は先頭 50 字。リポジトリに入れない）")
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
    res = compare_hs(src)
    rows = res.pop("changed")
    if a.csv:
        write_csv(a.csv, rows)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if a.csv:
        print(f"HS が変わった質問 {len(rows)} 件を {a.csv} に保存しました")


if __name__ == "__main__":
    main()
