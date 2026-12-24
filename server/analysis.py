"""分析用の表（2026-12-01）。保存済みのイベントと、ログの再生による判定から 5 つの表を作る。

- participants  1 行 = 参加者
- cycles        1 行 = サイクル（判定エンジンの単位）
- opportunities 1 行 = 判定（質問の送信ごと。v1.5 では確認の質問も reason=followup として 1 行）
- supports      1 行 = 提示した支援
- tests         1 行 = 参加者 × 事前・事後テストの設問

各表の列の意味は docs/data_dictionary.md。参加者 ID は匿名 ID のまま（参加コードは出さない）。
判定（cycles・opportunities）は保存済みイベントの再生で作る（LLM は呼ばない。§10）。
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any, Callable, Optional

from engine.core import Engine, replay
from engine.events import Event
from engine.policy import abbr
from engine.export import _CYCLE_COLS, _DECISION_COLS, DECISION_REASONS

from .instruments import choice_text, is_shuffled, pretest_scores, result_of, to_choice

TABLES = ("participants", "cycles", "opportunities", "supports", "tests", "responses", "self_explain_grading")


def _cell(v: Any) -> Any:
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, float):
        return round(v, 3)
    return v


def _secs(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else round(b - a, 3)


def _last_answers(evs: list[Event], typ: str) -> dict[str, dict[str, Any]]:
    """フェーズ → 設問 → 最後の回答イベントの payload。"""
    out: dict[str, dict[str, Any]] = defaultdict(dict)
    for e in evs:
        if e.type == typ:
            out[e.payload.get("phase", "")][e.payload.get("item_id", "")] = e.payload
    return out


def away_time(evs: list[Event]) -> tuple[int, float, int]:
    """タブ離脱の回数・合計秒数（同じページの client_t の差）・長さが分からない離脱の数。"""
    n = unknown = 0
    total = 0.0
    start: Optional[Event] = None
    for e in evs:
        if e.type != "FOCUS_CHANGE":
            continue
        if e.payload.get("away"):
            if start is None:
                start = e
                n += 1
        elif start is not None:
            a, b = start.payload.get("client_t"), e.payload.get("client_t")
            if start.payload.get("page_id") == e.payload.get("page_id") and isinstance(a, (int, float)) \
                    and isinstance(b, (int, float)) and b >= a:
                total += (b - a) / 1000
            else:
                unknown += 1
            start = None
    if start is not None:
        unknown += 1
    return n, round(total, 3), unknown


def hidden_between(evs: list[Event], t0: float, t1: float) -> float:
    """サーバの受信時刻で、[t0, t1] のうちタブが非表示（フォーカスを失っていた）だった秒数（pre-2 の解答時間に使う）。"""
    total, since = 0.0, None
    for e in evs:
        if e.type != "FOCUS_CHANGE":
            continue
        if e.payload.get("away"):
            if since is None:
                since = e.t
        elif since is not None:
            total += max(0.0, min(e.t, t1) - max(since, t0))
            since = None
    if since is not None:
        total += max(0.0, t1 - max(since, t0))
    return round(total, 3)


def _interval(evs: list[Event], a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    return round(b - a - hidden_between(evs, a, b), 3)


def _test_results(pid: str, inst: dict[str, Any], got: dict[str, dict[str, Any]]) -> dict[str, Optional[str]]:
    """pre-2：設問 → correct / wrong / dont_know / None（表示の番号から instrument の並びに戻して採点し直す）。"""
    out = {}
    for it in inst.get("items", []):
        if is_shuffled(it):
            out[it["id"]] = result_of(it, to_choice(it, pid, got.get(it["id"], {}).get("answer")))
    return out


# ======================================================================== 参加者表
def participant_row(p: dict[str, Any], evs: list[Event], eng: Engine, instruments: dict[str, dict],
                    phase_instrument: dict[str, str], phase_tasks: dict[str, list[str]],
                    cost_of: Callable[[dict], float]) -> dict[str, Any]:
    pid = p["participant_id"]
    by_type: dict[str, list[Event]] = defaultdict(list)
    for e in evs:
        by_type[e.type].append(e)
    first = lambda t: by_type[t][0] if by_type[t] else None   # noqa: E731
    last = lambda t: by_type[t][-1] if by_type[t] else None   # noqa: E731
    ss = first("SESSION_START")
    row: dict[str, Any] = {
        "participant_id": pid, "group": p.get("group") or p.get("grp"), "allocation_slot": p.get("slot"),
        "note": p.get("note", ""), "loadtest": p.get("note") == "loadtest", "created_t": p.get("created_t"),
        "session_start_t": ss.t if ss else None,
        "rule_version": ss.payload.get("rule_version") if ss else None,
        "config_hash": ss.payload.get("config_hash") if ss else None,
        "server_config_hash": ss.payload.get("server_config_hash") if ss else None,
    }
    # 状態
    if last("SESSION_END"):
        status = "declined" if last("SESSION_END").payload.get("reason") == "declined" else "completed"
    elif by_type["PARTICIPANT_STOPPED"]:
        status = "stopped"
    elif by_type["SESSION_EXPIRED"]:
        status = "expired"
    elif ss:
        status = "in_progress"
    else:
        status = "not_started"
    reached = [e.payload.get("phase") for e in by_type["PHASE_START"]]
    row.update({"status": status, "phases_reached": reached, "last_phase": reached[-1] if reached else None,
                "consent": last("CONSENT").payload.get("agree") if last("CONSENT") else None})
    env = last("ENV_CHECK")
    row.update({"env_ok": env.payload.get("ok") if env else None, "mobile": env.payload.get("mobile") if env else None})
    # 対象条件と履修状況
    el = last("ELIGIBILITY")
    row["eligible"] = el.payload.get("eligible") if el else None
    q = _last_answers(evs, "QUESTIONNAIRE_ANSWER")
    for k in ("bg1", "bg2", "bg3"):
        row[k] = q.get("background", {}).get(k, {}).get("answer")
    # フェーズの時間と終わり方
    starts = {e.payload.get("phase"): e.t for e in by_type["PHASE_START"]}
    ends = {e.payload.get("phase"): e for e in by_type["PHASE_END"]}
    for ph in ("intro", "pretest", "main", "post", "posttest", "questionnaire"):
        end = ends.get(ph)
        row[f"{ph}_time_s"] = _secs(starts.get(ph), end.t if end else None)
        row[f"{ph}_end_reason"] = end.payload.get("reason") if end else None
    # 一時停止（2026-12-13）。フェーズ・課題の所要時間（*_time_s）は実時間で、停止した時間を含む
    pause_by_phase: Counter = Counter()
    pause_by_task: Counter = Counter()
    for e in by_type["PAUSE_END"]:
        d = float(e.payload.get("paused_s") or 0.0)
        pause_by_phase[e.payload.get("phase")] += d
        if e.task_id:
            pause_by_task[e.task_id] += d
    for ph in ("intro", "pretest", "main", "post", "posttest", "questionnaire"):
        row[f"{ph}_pause_s"] = round(pause_by_phase.get(ph, 0.0), 3)
    # 課題ごと：合格・所要時間・提出回数・終了時のポインタ演算
    task_start: dict[str, float] = {}
    task_end: dict[str, Event] = {}
    for e in by_type["TASK_START"]:
        task_start.setdefault(e.task_id, e.t)
    for e in by_type["TASK_END"]:
        task_end[e.task_id] = e
    submits = Counter(e.task_id for e in by_type["TASK_SUBMIT"])
    passed = {e.task_id for e in by_type["TASK_SUBMIT"] if e.payload.get("passed")}
    for ph in ("intro", "main", "post"):
        tids = phase_tasks.get(ph, [])
        row[f"{ph}_tasks_total"] = len(tids)
        row[f"{ph}_tasks_passed"] = sum(1 for t in tids if t in passed)
        for tid in tids:
            end = task_end.get(tid)
            row[f"{tid}_reached"] = tid in task_start
            row[f"{tid}_passed"] = tid in passed if tid in task_start else None
            row[f"{tid}_time_s"] = _secs(task_start.get(tid), end.t if end else None)
            row[f"{tid}_pause_s"] = round(pause_by_task.get(tid, 0.0), 3)
            row[f"{tid}_submits"] = submits.get(tid, 0)
            # v3-same-cycle：課題ごとの E（サイクルの有無によらない。後続課題の評価の主要指標）。不明は None
            row[f"{tid}_E"] = (eng.task_E.get(tid) or {}).get("E") if tid in task_start else None
            po = (end.payload.get("final_pointer_ops") or {}) if end else {}
            row[f"{tid}_final_pointer_arith"] = po.get("uses_pointer_arith") if po.get("ok") else None
    # 質問と介入
    drafts = by_type["PROMPT_DRAFT_SUBMIT"]
    phase_of_task = {t: ph for ph, ts in phase_tasks.items() for t in ts}
    row["questions"] = len(drafts)
    for ph in ("intro", "main", "post"):
        row[f"questions_{ph}"] = sum(1 for e in drafts if phase_of_task.get(e.task_id) == ph)
    row["ai_errors"] = len(by_type["AI_ERROR"])
    # rec-2：まとめた入力（1 回の insertText で空白を除いて 20 文字以上。判定には使わない）の回数と文字数
    bulk = [e for e in by_type["CODE_EDIT"] if e.payload.get("kind") == "bulk"]
    row["bulk_inserts"] = len(bulk)
    row["bulk_chars"] = sum(int(e.payload.get("bulk_len") or 0) for e in bulk)
    row["record_version"] = (by_type["SESSION_START"][0].payload.get("record_version") if by_type["SESSION_START"]
                             else None) or "rec-1"
    decs = eng.decisions
    row["decision_rule"] = decs[0].decision_rule if decs else eng.decision_rule
    row["new_questions"] = sum(1 for d in decs if d.reason != "followup")       # 新しい質問の数（判定の数）
    row["opportunities_eligible"] = sum(1 for d in decs if d.eligible)            # 判定機会の数
    row["interventions"] = len(by_type["SUPPORT_SHOWN"])                          # 介入数（提示した支援）
    rc = Counter(d.reason for d in decs)
    for r in DECISION_REASONS:
        row[f"reason_{r}"] = rc.get(r, 0)
    row["reason_other"] = sum(n for r, n in rc.items() if r not in DECISION_REASONS)
    row["supports_decided"] = sum(1 for d in decs if d.support_type)
    row["supports_shown"] = len(by_type["SUPPORT_SHOWN"])
    row["supports_infeasible"] = len(by_type["SUPPORT_INFEASIBLE"])
    sup = support_rows(pid, row["group"], evs)
    row["support_time_excl_rating_s"] = round(sum(r["duration_excl_rating_s"] or 0 for r in sup), 3)
    ratings = [r["rating"] for r in sup if r["rating"] is not None]
    row["necessity_rating_mean"] = round(sum(ratings) / len(ratings), 3) if ratings else None
    row["necessity_ratings_n"] = len(ratings)
    # テストの得点（選択式。記述の設問は人手で採点する）
    t = _last_answers(evs, "TEST_ANSWER")
    for ph in ("pretest", "posttest"):
        inst = instruments.get(phase_instrument.get(ph, ""), {})
        items = [it for it in inst.get("items", []) if it.get("type") == "choice" and "answer" in it]
        got = t.get(ph, {})
        if inst.get("pretest_version"):
            # pre-2（前提知識テスト）：得点は prereq_score（共変量）と pointer_check_score・pointer_prior_flag。
            # pretest_score（ポインタの事前テストの得点）は使わない
            sc = pretest_scores(inst, _test_results(pid, inst, got)) if ph in starts else {}
            row[f"{ph}_score"] = None
            for k in ("pretest_version", "prereq_score", "pointer_check_score", "pointer_prior_flag", "dont_know_count"):
                row[k] = sc.get(k)
        else:
            row[f"{ph}_score"] = sum(1 for it in items if got.get(it["id"], {}).get("answer") == it["answer"]) \
                if ph in starts else None
        row[f"{ph}_choice_items"] = len(items)
        row[f"{ph}_answered"] = sum(1 for it in inst.get("items", []) if got.get(it["id"], {}).get("answer") not in (None, ""))
    # 質問紙（負担・必要性・データの質）
    qn = q.get("questionnaire", {})
    qinst = instruments.get(phase_instrument.get("questionnaire", ""), {})
    for it in qinst.get("items", []):
        if it.get("type") == "note":
            continue
        row[it["id"]] = qn.get(it["id"], {}).get("answer")
        if it.get("na"):
            # 2026-12-24：「表示されなかった」と実際の支援の提示回数の食い違いの印（1＝食い違う、0＝合う、None＝回答なし）
            a, shown = row[it["id"]], row.get("supports_shown", 0)
            said_none = a == it["na"]["value"]
            row[f"{it['id']}_mismatch"] = None if a in (None, "") else int(said_none != (shown == 0))
            if "impute_if_no_support" in it:
                # 提示 0 回の人を最低値（1）とした値。提示があった人は数値の回答（「表示されなかった」なら None）
                row[f"{it['id']}_imputed"] = it["impute_if_no_support"] if shown == 0 else \
                    (a if isinstance(a, int) else None)
    att = next((it for it in qinst.get("items", []) if it.get("attention_check")), None)
    if att is not None:
        a = row.get(att["id"])
        row["attention_pass"] = None if a is None else a == att["attention_check"]["expected"]
    # 取り組み方の記録
    n_away, away_s, away_unknown = away_time(evs)
    row.update({"away_count": n_away, "away_s": away_s, "away_unknown": away_unknown,
                "pastes_blocked": len(by_type["PASTE_BLOCKED"]),
                "unblocked_external_pastes": sum(1 for e in by_type["CODE_EDIT"] if e.payload.get("unblocked_external")),
                "resumes": len(by_type["SESSION_RESUME"]),
                "resume_gap_s": round(sum(float(e.payload.get("gap_s") or 0) for e in by_type["SESSION_RESUME"]), 3),
                "resumes_over_limit": sum(1 for e in by_type["SESSION_RESUME"] if e.payload.get("over_limit")),
                "pauses": len(by_type["PAUSE_START"]),
                "pause_s": round(sum(float(e.payload.get("paused_s") or 0) for e in by_type["PAUSE_END"]), 3),
                "pauses_auto_resumed": sum(1 for e in by_type["PAUSE_END"] if e.payload.get("by") == "limit"),
                "client_gaps": len(by_type["CLIENT_GAP"]),
                "page_opens": sum(1 for e in by_type["CLIENT_INFO"] if e.payload.get("event") == "page_open"),
                "sandbox_errors": len(by_type["SANDBOX_ERROR"])})
    # 費用
    calls = [e.payload for e in by_type["LLM_CALL"]]
    research = ("features_shadow", "features_revised")
    row["llm_calls"] = len(calls)
    row["llm_cost_usd"] = round(sum(cost_of(c) for c in calls if c.get("purpose") not in research), 6)
    row["llm_cost_research_usd"] = round(sum(cost_of(c) for c in calls if c.get("purpose") in research), 6)
    row["llm_tokens_input"] = sum(((c.get("tokens") or {}).get("input") or 0) for c in calls)
    row["llm_tokens_output"] = sum(((c.get("tokens") or {}).get("output") or 0) for c in calls)
    return row


# ======================================================================== サイクル表・介入の機会の表
def cycle_rows(pid: str, group: str, eng: Engine) -> list[dict[str, Any]]:
    out = []
    for c in eng.cycles:
        d = c.to_dict()
        row = {"participant_id": pid, "group": group}
        for k in _CYCLE_COLS:
            row[k] = d[k] if k in d else c.features.get(k)
        out.append(row)
    return out


# final_outcome：判定時の outcome に、後から分かった実施不能（生成の失敗など）を反映したもの
OPPORTUNITY_EXTRA = ["final_outcome", "shown", "infeasible_event_reason", "support_end_reason"]


def opportunity_rows(pid: str, group: str, eng: Engine, evs: list[Event]) -> list[dict[str, Any]]:
    task_of = {e.event_id: e.task_id for e in evs if e.type == "PROMPT_DRAFT_SUBMIT"}
    shown = {e.payload.get("opportunity_id") for e in evs if e.type == "SUPPORT_SHOWN"}
    infeasible = {e.payload.get("opportunity_id"): e.payload.get("reason") for e in evs if e.type == "SUPPORT_INFEASIBLE"}
    ended = {e.payload.get("opportunity_id"): e.payload.get("reason") for e in evs if e.type == "SUPPORT_END"}
    # RU(n−1) の確定にかかった時間はサーバが測って DECISION に記録したもの（再生では出ない）
    fin_ms = {e.payload.get("prompt_event_id"): e.payload.get("ru_finalize_ms") for e in evs if e.type == "DECISION"}
    out = []
    for d in eng.decisions:
        x = d.to_dict()
        row = {"participant_id": pid, **{k: x[k] for k in _DECISION_COLS}}
        row["group"] = group
        row["task_id"] = row["task_id"] or task_of.get(d.prompt_event_id, "")
        if row["ru_finalize_ms"] is None:
            row["ru_finalize_ms"] = fin_ms.get(d.prompt_event_id)
        oid = d.opportunity_id
        final = d.outcome
        if final == "support" and oid in infeasible and oid not in shown:
            final = "infeasible"
        row.update({"final_outcome": final, "shown": oid in shown,
                    "infeasible_event_reason": infeasible.get(oid), "support_end_reason": ended.get(oid)})
        out.append(row)
    return out


# ======================================================================== 支援表
SUPPORT_COLS = [
    "participant_id", "group", "opportunity_id", "task_id", "support_type", "timing", "prompt_event_id",
    "decision_t", "shown_t", "end_t", "end_reason", "end_by", "decision_to_shown_s", "duration_s", "rating_s",
    "duration_excl_rating_s", "answers", "retried", "hint_used", "skipped", "support_runs", "correct",
    "met_count", "rubric_n", "send_mode", "rating", "rating_label", "generation_attempts", "generation_ms",
    # sp-2（2026-12-15）：作り方・スキップ・形だけの解答
    "support_spec_version", "generation", "source", "bank_item_id", "bank_status", "repeat_shown", "input",
    "lines", "line_reason", "distractor_misconceptions", "skip_reason", "skip_rejected_early", "skip_dialog_opened",
    "skip_dialog_back", "low_engagement_answers", "low_engagement", "low_engagement_conditions", "first_response_s",
]


def support_rows(pid: str, group: str, evs: list[Event]) -> list[dict[str, Any]]:
    rows: dict[str, dict[str, Any]] = {}
    dec_t = {e.payload.get("opportunity_id"): e.t for e in evs if e.type == "DECISION"}
    for e in evs:
        p = e.payload
        oid = p.get("opportunity_id")
        if e.type == "SUPPORT_SHOWN":
            gens = p.get("generation_attempts") or []
            rows[oid] = {"participant_id": pid, "group": group, "opportunity_id": oid, "task_id": e.task_id,
                         "support_type": p.get("support_type"), "timing": p.get("timing"),
                         "prompt_event_id": p.get("prompt_event_id"), "decision_t": dec_t.get(oid), "shown_t": e.t,
                         "end_t": None, "end_reason": None, "end_by": None, "answers": 0, "hint_used": False,
                         "support_runs": 0, "correct": None, "met_count": None, "rubric_n": None, "send_mode": None,
                         "rating": None, "rating_label": None, "rating_ms": None,
                         "support_spec_version": p.get("support_spec_version"), "generation": p.get("generation"),
                         "source": p.get("source"), "bank_item_id": p.get("bank_item_id"),
                         "bank_status": p.get("bank_status"), "repeat_shown": p.get("repeat_shown"),
                         "input": p.get("input"), "lines": p.get("lines"), "line_reason": p.get("line_reason"),
                         "distractor_misconceptions": [d.get("misconception") for d in
                                                       p.get("distractor_misconceptions") or []] or None,
                         "skip_reason": None, "skip_rejected_early": 0, "skip_dialog_opened": 0, "skip_dialog_back": 0,
                         "low_engagement_answers": 0, "low_engagement_conditions": [], "first_response_s": None,
                         "generation_attempts": len(gens),
                         "generation_ms": sum(int(g.get("elapsed_ms") or 0) for g in gens) if gens else None}
            continue
        r = rows.get(oid)
        if r is None:
            continue
        if e.type == "SUPPORT_ANSWER":
            if p.get("self_assessment") is None:
                r["answers"] += 1
                if r["first_response_s"] is None:
                    r["first_response_s"] = p.get("response_s")
                if p.get("low_engagement"):
                    r["low_engagement_answers"] += 1
                    r["low_engagement_conditions"] += [c for c in p.get("low_engagement_conditions") or []
                                                       if c not in r["low_engagement_conditions"]]
            res = p.get("result") or {}
            for k in ("correct", "met_count", "rubric_n"):
                if k in res:
                    r[k] = res[k]
        elif e.type == "SUPPORT_HINT":
            r["hint_used"] = True
        elif e.type == "SUPPORT_SKIP_REJECTED":
            r["skip_rejected_early"] += 1
        elif e.type == "SUPPORT_SKIP_DIALOG":
            r["skip_dialog_opened" if p.get("action") == "open" else "skip_dialog_back"] += 1
        elif e.type == "SUPPORT_RUN":
            r["support_runs"] += 1
        elif e.type == "SUPPORT_RATING":
            r.update({"rating": p.get("rating"), "rating_label": p.get("rating_label"), "rating_ms": p.get("rating_ms")})
        elif e.type == "SUPPORT_END" and r["end_t"] is None:
            r.update({"end_t": e.t, "end_reason": p.get("reason"), "end_by": p.get("by"), "send_mode": p.get("send_mode"),
                      "skip_reason": p.get("skip_reason")})
    out = []
    for r in rows.values():
        dur = _secs(r["shown_t"], r["end_t"])
        rating_s = None if r["rating_ms"] is None else round(r["rating_ms"] / 1000, 3)
        r.update({"decision_to_shown_s": _secs(r["decision_t"], r["shown_t"]), "duration_s": dur, "rating_s": rating_s,
                  "duration_excl_rating_s": None if dur is None else round(max(0.0, dur - (rating_s or 0.0)), 3),
                  "retried": r["answers"] >= 2, "skipped": r["end_reason"] == "skipped",
                  "low_engagement": (1 if r["low_engagement_answers"] else 0) if r["answers"] else None,
                  "low_engagement_conditions": r["low_engagement_conditions"] or None})
        out.append({k: r.get(k) for k in SUPPORT_COLS})
    return out


SUPPORT_SUMMARY_SOURCES = ("learner_program", "ai_response", "fallback", "bank", "llm")
SUPPORT_SUMMARY_COLS = [
    "participant_id", "group", "support_type", "shown", "skipped", "skip_rate", "skip_reason_counts",
    "skip_rejected_early", "answers", "low_engagement_answers", "low_engagement_rate", "repeat_shown",
] + [f"source_{s}" for s in SUPPORT_SUMMARY_SOURCES] + [f"source_{s}_ratio" for s in SUPPORT_SUMMARY_SOURCES]


def summarize_supports(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """sp-2：参加者ごと・群ごと（participant_id="ALL"）・支援の種類ごとの、スキップの割合と理由の内訳、
    30 秒前のスキップの拒否の件数、形だけの解答の割合、問題の出どころ（source）の割合。質問の具体化は除く。"""
    agg: dict[tuple, dict[str, Any]] = {}
    for r in rows:
        if r.get("support_type") == "clarify_question":
            continue
        for pid in (r["participant_id"], "ALL"):
            k = (pid, r["group"], r["support_type"])
            a = agg.setdefault(k, {"shown": 0, "skipped": 0, "reasons": {}, "rejected": 0, "answers": 0, "low": 0,
                                   "repeat": 0, "src": {s: 0 for s in SUPPORT_SUMMARY_SOURCES}})
            a["shown"] += 1
            if r.get("skipped"):
                a["skipped"] += 1
                if r.get("skip_reason"):
                    a["reasons"][r["skip_reason"]] = a["reasons"].get(r["skip_reason"], 0) + 1
            a["rejected"] += int(r.get("skip_rejected_early") or 0)
            a["answers"] += int(r.get("answers") or 0)
            a["low"] += int(r.get("low_engagement_answers") or 0)
            a["repeat"] += int(r.get("repeat_shown") or 0)
            if r.get("source") in a["src"]:
                a["src"][r["source"]] += 1
    out = []
    for (pid, grp, st), a in sorted(agg.items(), key=lambda kv: (kv[0][0] == "ALL", str(kv[0]))):
        row = {"participant_id": pid, "group": grp, "support_type": st, "shown": a["shown"], "skipped": a["skipped"],
               "skip_rate": round(a["skipped"] / a["shown"], 3), "skip_reason_counts": _cell(a["reasons"]) if a["reasons"] else None,
               "skip_rejected_early": a["rejected"], "answers": a["answers"], "low_engagement_answers": a["low"],
               "low_engagement_rate": round(a["low"] / a["answers"], 3) if a["answers"] else None,
               "repeat_shown": a["repeat"]}
        for s in SUPPORT_SUMMARY_SOURCES:
            row[f"source_{s}"] = a["src"][s]
            row[f"source_{s}_ratio"] = round(a["src"][s] / a["shown"], 3)
        out.append(row)
    return out


# ======================================================================== 自己説明の採点の確認用
SELF_EXPLAIN_GRADING_COLS = [
    "participant_id", "group", "opportunity_id", "task_id", "attempt", "source", "line_reason", "lines",
    "highlighted_code", "answer", "rubric_id", "criterion", "met", "evidence", "feedback", "llm_call_id",
    "human_met", "human_note",
]


def self_explain_grading_rows(pid: str, group: str, evs: list[Event]) -> list[dict[str, Any]]:
    """sp-2：自己説明の解答ごと・観点ごとの LLM の判定と根拠の箇所（人手の確認用。human_met・human_note は空欄）。"""
    shown: dict[str, dict[str, Any]] = {}
    out = []
    for e in evs:
        p = e.payload
        if e.type == "SUPPORT_SHOWN" and p.get("support_type") == "self_explain":
            shown[p.get("opportunity_id")] = {**p, "task_id": e.task_id}
        elif e.type == "SUPPORT_ANSWER" and p.get("opportunity_id") in shown and p.get("self_assessment") is None:
            s = shown[p["opportunity_id"]]
            res = p.get("result") or {}
            code = (s.get("public") or {}).get("code", "").splitlines()
            lines = (s.get("public") or {}).get("highlight_lines") or []
            hl = "\n".join(code[i - 1] for i in lines if 1 <= i <= len(code))
            for c in res.get("criteria") or [{"index": None, "id": None, "text": None, "met": None, "evidence": None}]:
                out.append({"participant_id": pid, "group": group, "opportunity_id": p["opportunity_id"],
                            "task_id": s["task_id"], "attempt": p.get("attempt"), "source": s.get("source"),
                            "line_reason": s.get("line_reason"), "lines": lines, "highlighted_code": hl,
                            "answer": p.get("answer"), "rubric_id": c.get("id"), "criterion": c.get("text"),
                            "met": c.get("met"), "evidence": c.get("evidence"), "feedback": res.get("feedback"),
                            "llm_call_id": p.get("llm_call_id"), "human_met": None, "human_note": None})
    return out


# ======================================================================== テスト表
TEST_COLS = [
    "participant_id", "group", "phase", "form", "instrument_version", "item_id", "item_no", "topic", "type",
    "answered", "answer", "correct", "manual_score", "first_input_client_t", "last_input_client_t", "changes",
    "focus_ms", "time_to_first_input_ms", "submitted",
    # pre-2（2026-12-15）：選んだ選択肢（instrument の並びの番号か dont_know）、correct / wrong / dont_know、
    # 解答時間（フェーズの開始からその設問の最初・最後の回答を受けるまでの秒数。サーバの受信時刻で、タブの非表示を除く）
    "category", "pretest_version", "choice", "choice_text", "result", "answer_first_s", "answer_last_s",
    # pre-3：問ごとの時間。その問に最初に答えるまでの、直前の回答（どの問でも。最初の回答ならフェーズの開始）からの秒数
    "item_s",
]


def test_rows(pid: str, group: str, evs: list[Event], instruments: dict[str, dict],
              phase_instrument: dict[str, str]) -> list[dict[str, Any]]:
    ans = _last_answers(evs, "TEST_ANSWER")
    started = {e.payload.get("phase"): e.payload for e in evs if e.type == "PHASE_START"}
    started_t = {e.payload.get("phase"): e.t for e in evs if e.type == "PHASE_START"}
    forms = {e.payload.get("phase"): e.payload for e in evs if e.type == "FORM_SUBMIT"}
    out = []
    for ph in ("pretest", "posttest"):
        if ph not in started:
            continue
        inst = instruments.get(phase_instrument.get(ph, ""), {})
        fs = forms.get(ph, {})
        shown = fs.get("shown_client_t")
        t0 = started_t.get(ph)
        first_t: dict[str, float] = {}
        last_t: dict[str, float] = {}
        prev_t: dict[str, Optional[float]] = {}     # その問の最初の回答の直前の回答の時刻
        latest = t0
        for e in evs:
            if e.type == "TEST_ANSWER" and e.payload.get("phase") == ph:
                iid = e.payload.get("item_id")
                if iid not in first_t:
                    first_t[iid] = e.t
                    prev_t[iid] = latest
                last_t[iid] = e.t
                latest = e.t

        def secs(t):
            return None if t is None or t0 is None else round(t - t0 - hidden_between(evs, t0, t), 3)
        for no, it in enumerate([i for i in inst.get("items", []) if i.get("type") != "note"], 1):
            a = ans.get(ph, {}).get(it["id"], {})
            answer = a.get("answer")
            # 提出時の値を優先し、なければ最後の回答イベントの値（時間切れで提出されなかったとき）
            tm = (fs.get("timing") or {}).get(it["id"]) or a.get("timing") or {}
            answered = answer not in (None, "")
            correct = None
            extra: dict[str, Any] = {"category": it.get("category"), "pretest_version": inst.get("pretest_version")}
            if is_shuffled(it):
                ch = to_choice(it, pid, answer)
                res = result_of(it, ch)
                correct = res == "correct"
                extra.update({"choice": ch, "choice_text": choice_text(it, ch), "result": res,
                              "answer_first_s": secs(first_t.get(it["id"])),
                              "answer_last_s": secs(last_t.get(it["id"])),
                              "item_s": _interval(evs, prev_t.get(it["id"]), first_t.get(it["id"]))})
            elif it.get("type") == "choice" and "answer" in it:
                correct = (answer == it["answer"]) if answered else False
            first = tm.get("first_input_client_t")
            out.append({"participant_id": pid, "group": group, "phase": ph, "form": inst.get("form"),
                        "instrument_version": started[ph].get("instrument_version"), "item_id": it["id"],
                        "item_no": no, "topic": it.get("topic"), "type": it.get("type"), "answered": answered,
                        "answer": answer, "correct": correct, "manual_score": None,
                        "first_input_client_t": first, "last_input_client_t": tm.get("last_input_client_t"),
                        "changes": tm.get("changes"), "focus_ms": tm.get("focus_ms"),
                        "time_to_first_input_ms": first - shown if isinstance(first, int) and isinstance(shown, int) else None,
                        "submitted": ph in forms, **extra})
    return out


PRETEST_SUMMARY_COLS = ["subset", "group", "n", "prereq_mean", "prereq_sd", "prereq_distribution",
                        "pointer_check_mean", "pointer_prior_n"]


def summarize_pretest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """pre-2：群ごとの prereq_score の平均・標準偏差・分布と、pointer_prior_flag の人数。
    subset=all（全員）と excl_pointer_prior（ポインタ既習の疑いの参加者を除く）の両方を出す。事前テストに到達していない
    参加者（prereq_score が空）は数えない。"""
    def num(v):
        return None if v in (None, "") else int(v)
    out = []
    for subset in ("all", "excl_pointer_prior"):
        groups = sorted({r.get("group") for r in rows if r.get("group")}) + ["ALL"]
        for g in groups:
            sel = [r for r in rows if num(r.get("prereq_score")) is not None and (g == "ALL" or r.get("group") == g)
                   and not (subset == "excl_pointer_prior" and num(r.get("pointer_prior_flag")) == 1)]
            sc = [num(r["prereq_score"]) for r in sel]
            n = len(sc)
            mean = sum(sc) / n if n else None
            sd = (sum((x - mean) ** 2 for x in sc) / (n - 1)) ** 0.5 if n >= 2 else None
            pcs = [num(r.get("pointer_check_score")) for r in sel if num(r.get("pointer_check_score")) is not None]
            out.append({"subset": subset, "group": g, "n": n,
                        "prereq_mean": None if mean is None else round(mean, 3),
                        "prereq_sd": None if sd is None else round(sd, 3),
                        "prereq_distribution": _cell({str(k): sc.count(k) for k in range(7)}),
                        "pointer_check_mean": round(sum(pcs) / len(pcs), 3) if pcs else None,
                        "pointer_prior_n": sum(1 for r in sel if num(r.get("pointer_prior_flag")) == 1)})
    return out


# ======================================================================== 学習者用 AI の回答（2026-12-14）
RESPONSE_COLS = [
    "participant_id", "group", "phase", "task_id", "response_id", "prompt_event_id", "opportunity_id",
    "followup", "hs_now", "hs_question", "hs_cycle", "revised", "learner_ai_prompt_version", "n_code_blocks",
    "full_program_in_response", "full_program_main", "full_program_targets", "full_program_method",
]


def response_rows(pid: str, group: str, eng: Engine, evs: list[Event]) -> list[dict[str, Any]]:
    """回答ごと：その質問の HS（判定時の hs_now）と、回答に完成コードが含まれたか。
    learner-v2 の方針が守られているかを、質問の HS ごとの割合で確かめる（集計は summarize_responses）。"""
    dec = {d.prompt_event_id: d for d in eng.decisions}
    # v3-same-cycle：質問ごとの HS（hs_question）と、その質問が入ったサイクルの HS（hs_cycle）。
    # hs_now は v1.5 の意味（判定時の質問 n の HS）のまま。v3 の記録では判定に「質問 n」がないので空
    qinfo = {x["prompt_event_id"]: (c, x) for c in eng.cycles for x in (c.prompts_detail or [])}
    v3 = eng.decision_rule == "same_cycle"
    sent = {e.payload.get("prompt_event_id"): e.payload for e in evs if e.type == "PROMPT_SENT"}
    phase_of_task = {e.task_id: e.payload.get("phase") for e in evs if e.type == "TASK_START"}
    out = []
    for e in evs:
        if e.type != "AI_RESPONSE":
            continue
        p = e.payload
        pe = p.get("prompt_event_id")
        d = None if v3 else dec.get(pe)
        cq = qinfo.get(pe)
        det = p.get("full_program_detail") or {}
        out.append({
            "participant_id": pid, "group": group, "phase": phase_of_task.get(e.task_id), "task_id": e.task_id,
            "response_id": p.get("response_id"), "prompt_event_id": pe,
            "opportunity_id": d.opportunity_id if d else None,
            "followup": (None if cq is None else cq[1]["role"] == "followup") if v3
            else (None if d is None else d.reason == "followup"),
            "hs_now": d.hs_now if d else None,
            "hs_question": None if cq is None else abbr(cq[1]["hs"]),
            "hs_cycle": None if cq is None else abbr(cq[0].hs_cycle),
            "revised": (sent.get(pe) or {}).get("revised"),
            "learner_ai_prompt_version": p.get("learner_ai_prompt_version"),
            "n_code_blocks": det.get("n_code_blocks"),
            "full_program_in_response": p.get("full_program_in_response"),
            "full_program_main": det.get("main"), "full_program_targets": det.get("target_functions"),
            "full_program_method": det.get("method"),
        })
    return out


def summarize_responses(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """質問の HS（確認の質問は別に分ける）ごとの、完成コードを含んだ回答の数と割合。"""
    agg: dict[tuple, list[int]] = {}
    for r in rows:
        if r.get("full_program_in_response") in (None, ""):
            continue           # learner-v2 より前の記録
        key = (r.get("hs_now") or r.get("hs_question") or "?", bool(r.get("followup")))
        a = agg.setdefault(key, [0, 0])
        a[0] += 1
        a[1] += int(r["full_program_in_response"])
    return [{"hs_now": k[0], "followup": k[1], "responses": n, "full_program": f,
             "full_program_ratio": round(f / n, 3) if n else None}
            for k, (n, f) in sorted(agg.items())]


# ======================================================================== まとめ
def build_tables(participants: list[dict[str, Any]], events_of: Callable[[str], list[Event]], engine_cfg: dict,
                 instruments: dict[str, dict], phases: list[dict], cost_of: Callable[[dict], float],
                 include_loadtest: bool = False) -> dict[str, tuple[list[str], list[dict[str, Any]]]]:
    phase_instrument = {ph["id"]: ph["instrument"] for ph in phases if ph.get("instrument")}
    phase_tasks = {ph["id"]: list(ph.get("tasks", [])) for ph in phases if ph.get("kind") == "tasks"}
    rows: dict[str, list[dict[str, Any]]] = {k: [] for k in TABLES}
    for p in participants:
        if p.get("note") == "loadtest" and not include_loadtest:
            continue
        pid = p["participant_id"]
        group = p.get("group") or p.get("grp")
        evs = events_of(pid)
        eng = replay(evs, engine_cfg)
        rows["participants"].append(participant_row(p, evs, eng, instruments, phase_instrument, phase_tasks, cost_of))
        rows["cycles"].extend(cycle_rows(pid, group, eng))
        rows["opportunities"].extend(opportunity_rows(pid, group, eng, evs))
        rows["supports"].extend(support_rows(pid, group, evs))
        rows["tests"].extend(test_rows(pid, group, evs, instruments, phase_instrument))
        rows["responses"].extend(response_rows(pid, group, eng, evs))
        rows["self_explain_grading"].extend(self_explain_grading_rows(pid, group, evs))
    cols = {
        "participants": _union_cols(rows["participants"]),
        "cycles": ["participant_id", "group"] + _CYCLE_COLS,
        "opportunities": ["participant_id", "group"] + _DECISION_COLS + OPPORTUNITY_EXTRA,
        "supports": SUPPORT_COLS,
        "tests": TEST_COLS,
        "responses": RESPONSE_COLS,
        "self_explain_grading": SELF_EXPLAIN_GRADING_COLS,
    }
    return {k: (cols[k], [{c: _cell(r.get(c)) for c in cols[k]} for r in rows[k]]) for k in TABLES}


def _union_cols(rows: list[dict[str, Any]]) -> list[str]:
    seen: dict[str, None] = {}
    for r in rows:
        for k in r:
            seen.setdefault(k, None)
    return list(seen) or ["participant_id"]


# ======================================================================== 管理画面：参加者ごとの結果（2026-12-17）
SUPPORT_TYPE_LABELS = {"decompose": "問題の分解", "clarify_question": "質問の具体化", "self_explain": "自己説明",
                       "predict_verify": "動作予測・検証", "trace_predict": "動作予測（一律）",
                       "apply_variation": "自力応用"}


def admin_results(pid: str, group: str, evs: list[Event], instruments: dict[str, dict],
                  phases: list[dict]) -> dict[str, Any]:
    """管理画面で見る、テスト（事前・事後）と支援問題の回答と結果（読み取り専用。記録は増やさない）。
    テストは分析用の表（tests）と同じ採点。支援問題は提示した問題・各回の回答・採点・ヒント・終わり方・必要性の評価。"""
    phase_instrument = {ph["id"]: ph["instrument"] for ph in phases if ph.get("instrument")}
    tests: dict[str, Any] = {}
    for r in test_rows(pid, group, evs, instruments, phase_instrument):
        ph = r["phase"]
        inst = instruments.get(phase_instrument.get(ph, ""), {})
        it = next((i for i in inst.get("items", []) if i["id"] == r["item_id"]), {})
        ans = r["answer"]
        if r.get("choice_text") is not None or r.get("choice") is not None:
            shown = r.get("choice_text") if r.get("choice") != "dont_know" else "わからない"
        elif it.get("type") == "choice" and isinstance(ans, int) and 0 <= ans < len(it.get("choices") or []):
            shown = it["choices"][ans]
        else:
            shown = ans
        correct_text = None
        if it.get("type") == "choice" and isinstance(it.get("answer"), int) and it["answer"] < len(it.get("choices") or []):
            correct_text = it["choices"][it["answer"]]
        t = tests.setdefault(ph, {"title": inst.get("title", ph), "submitted": r["submitted"], "items": []})
        t["items"].append({"no": r["item_no"], "item_id": r["item_id"], "type": r["type"],
                           "prompt": it.get("prompt", ""), "code": it.get("code"), "answered": r["answered"],
                           "answer": shown, "correct": r["correct"], "correct_answer": correct_text})
    for t in tests.values():
        auto = [i for i in t["items"] if i["correct"] is not None]
        t["score"] = sum(1 for i in auto if i["correct"])
        t["auto_n"] = len(auto)
        t["manual_n"] = sum(1 for i in t["items"] if i["correct"] is None)
    supports: list[dict[str, Any]] = []
    by_oid: dict[str, dict[str, Any]] = {}
    for e in evs:
        p = e.payload
        oid = p.get("opportunity_id")
        if e.type == "SUPPORT_SHOWN":
            key = p.get("key") or {}
            r = {"opportunity_id": oid, "t": e.t, "task_id": e.task_id, "support_type": p.get("support_type"),
                 "label": SUPPORT_TYPE_LABELS.get(p.get("support_type"), p.get("support_type")),
                 "timing": p.get("timing"), "public": p.get("public") or {},
                 "answer_index": key.get("answer_index"), "actual_output": key.get("actual_output"),
                 "rubric": key.get("rubric"), "answers": [], "hint_used": False, "hint": None,
                 "end_reason": None, "end_by": None, "skip_reason": None, "rating": None, "rating_label": None}
            by_oid[oid] = r
            supports.append(r)
            continue
        r = by_oid.get(oid)
        if r is None:
            continue
        if e.type == "SUPPORT_ANSWER":
            res = p.get("result") or {}
            r["answers"].append({"attempt": p.get("attempt"), "t": e.t, "answer": p.get("answer"),
                                 "self_assessment": p.get("self_assessment"), "correct": res.get("correct"),
                                 "met": res.get("met"), "unmet": res.get("unmet"), "met_count": res.get("met_count"),
                                 "rubric_n": res.get("rubric_n"), "passed": res.get("passed"),
                                 "feedback": res.get("feedback")})
        elif e.type == "SUPPORT_HINT":
            r["hint_used"] = True
            r["hint"] = p.get("hint")
        elif e.type == "SUPPORT_RATING":
            r["rating"], r["rating_label"] = p.get("rating"), p.get("rating_label")
        elif e.type == "SUPPORT_END" and r["end_reason"] is None:
            r["end_reason"], r["end_by"], r["skip_reason"] = p.get("reason"), p.get("by"), p.get("skip_reason")
    return {"participant_id": pid, "group": group, "tests": tests, "supports": supports}
