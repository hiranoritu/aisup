"""参加者ごとの時系列（管理画面・読み取り専用。server/timeline.py。2026-12-01）。"""
import dataclasses
import json

from server.timeline import build_timeline, compare_decisions, ru_rules
from engine.core import replay
from server_helpers import F, PC_INFO
from test_analysis_tables import build
from test_server import _req, events_of, http_app  # noqa: F401（fixture）


def _tl(app, s):
    return build_timeline(s.pid, "adaptive", app.store.events(s.pid), app.engine_cfg)


def test_timeline_orders_kinds_and_matches_stored_decisions(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    for s in (s1, s2):
        tl = _tl(app, s)
        assert tl["consistency"]["matches"] is True and tl["consistency"]["stored"] == len(events_of(app, s, "DECISION"))
        ts = [it["t"] for it in tl["items"]]
        assert ts == sorted(ts)
        kinds = {it["kind"] for it in tl["items"]}
        assert {"question", "ai", "edit", "run", "judge", "phase", "task"} <= kinds
        closes = [it for it in tl["items"] if it["type"] == "CYCLE_CLOSE"]
        assert [c["cycle_id"] for c in closes] == [c["cycle_id"] for c in tl["cycles"]] == \
            [c.cycle_id for c in s.engine.cycles]
    tl = _tl(app, s1)
    assert any(it["kind"] == "support" and "必要性の評価" in it["title"] for it in tl["items"])
    # 質問・AI 回答・貼り付け・実行はサイクルに結び付く
    for it in tl["items"]:
        if it["type"] in ("PROMPT_DRAFT_SUBMIT", "AI_RESPONSE", "RUN") and it["task_id"].startswith("main"):
            assert it["cycle_id"], it


def test_cycle_rules_agree_with_engine(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    for s in (s1, s2):
        for cy in _tl(app, s)["cycles"]:
            rules = {r["rule"]: r["holds"] for r in cy["ru_rules"]}
            reason = cy["ru_reason"]
            if reason in ("rule1", "rule2", "rule3"):
                # 実際に使われた規則は ✓、それより上の規則は ✗
                order = ["rule1", "rule2", "rule3"]
                assert rules[reason] is True, cy["cycle_id"]
                assert all(rules[r] is False for r in order[:order.index(reason)]), cy["cycle_id"]
            elif reason.endswith("_undetermined"):
                assert rules[reason.split("_")[0]] is None
            if cy["state"] == "Pending":
                assert cy["pending_reasons"], cy["cycle_id"]
            else:
                assert cy["pending_reasons"] == []


def test_pending_reasons_explain_unknown_side():
    cfg = {"thresholds": {"T_min": 2, "D_active": 0.1, "C_passive": 0.8}, "D_rule": "D_adapt", "T_rule": "T_test"}
    from server.timeline import pending_reasons
    c = {"hs": "Active", "hs_reason": "h2", "ru": "Unknown", "ru_reason": "rule4_insufficient_evidence",
         "unknown_reasons": ["C:no_edit_events"]}
    r = pending_reasons(c)
    assert r[0].startswith("RU が Unknown：どの規則にも当てはまらない") and "C:no_edit_events" in r[1]
    rows = ru_rules({"E": 0, "T_test": 3, "I": 0, "D_adapt": None, "S": 0, "Q": 0, "C": None}, cfg)
    assert [x["holds"] for x in rows[:3]] == [False, None, None]
    assert "D_adapt>=0.1" in rows[1]["text"] and "T_test>=2" in rows[0]["text"]


def test_consistency_detects_mismatch(tmp_path):
    app, s1, _, _ = build(tmp_path)
    evs = app.store.events(s1.pid)
    i = next(k for k, e in enumerate(evs) if e.type == "DECISION")
    bad = dict(evs[i].payload, support_type="trace_predict")
    evs2 = evs[:i] + [dataclasses.replace(evs[i], payload=bad)] + evs[i + 1:]
    c = compare_decisions(replay(evs2, app.engine_cfg), evs2)
    assert c["matches"] is False and c["mismatches"][0]["fields"] == ["support_type"]


def test_timeline_http_requires_admin_and_is_read_only(http_app):  # noqa: F811
    app, base, script = http_app
    p = app.create_participant(None, "adaptive")
    s = app.session(p["participant_id"])
    s.hello("page1", PC_INFO)
    s.consent(True)
    s.env_check(PC_INFO)
    script.features["q1"] = F(h2=1)
    s.submit_prompt("q1")
    url = f"{base}/api/admin/timeline?id={p['participant_id']}"
    assert _req(url)[0] == 403
    n_before = len(app.store.events(p["participant_id"]))
    st, body = _req(url, headers={"X-Admin-Token": "admintoken"})
    assert st == 200
    d = json.loads(body)
    assert d["participant_id"] == p["participant_id"] and d["consistency"]["matches"] is True
    assert any(it["kind"] == "question" and it["detail"] == "q1" for it in d["items"])
    assert p["token"] not in body.decode()                                     # 参加コードは出さない
    assert len(app.store.events(p["participant_id"])) == n_before              # 記録を増やさない
    assert _req(f"{base}/api/admin/timeline?id=nope", headers={"X-Admin-Token": "admintoken"})[0] == 400
