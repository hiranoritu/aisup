"""v3-same-cycle（2026-12-24）：サーバの流れ。提出・新しい質問・次の課題へでサイクルを閉じて判定し、支援を先に出す。"""
import pytest

from engine import make_config, replay
from server.timeline import compare_decisions
from server_helpers import F, PROG_A, Script, make_app, paste_from_response, start, type_at
from test_server import events_of

V3 = make_config()
RULE = {"support": {"support_generation": "rule", "skip_min_seconds": 0}}


def app_v3(tmp_path, group="adaptive", script=None):
    script = script or Script()
    app = make_app(tmp_path, script, server_overrides=RULE, engine_cfg=V3)
    return app, start(app, group), script


def full_code_paste(s, script, q="全部書いて", feats=None):
    script.features[q] = feats or F(h1=1)
    r = s.submit_prompt(q)
    paste_from_response(s)
    return r


def end_support(s, reason="skipped"):
    sp = s.support
    s.support_end(sp["opportunity_id"], reason, skip_reason=0)


def test_submit_shows_decompose_before_grading_then_resubmit_is_graded(tmp_path):
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    r = s.task_submit(s.engine.doc.text)
    assert r["held_for_support"] is True and r["passed"] is None
    sp = r["state"]["support"]
    assert (sp["support_type"], sp["trigger"]) == ("decompose", "submission")
    intro = app.server_cfg["support"]["decompose_intro"]
    bank_q = events_of(app, s, "SUPPORT_SHOWN")[-1].payload["bank_question"]
    assert sp["public"]["question"] == intro + "\n" + bank_q and bank_q          # 共通の導入文＋元の問い
    task = s.task.task_id
    subs = lambda: [e for e in events_of(app, s, "TASK_SUBMIT") if e.task_id == task]
    assert not subs()                                                # 採点の前に支援
    d = events_of(app, s, "DECISION")[-1].payload
    assert (d["decision_rule"], d["trigger"], d["decision_cell"], d["rule_version"]) == \
        ("same_cycle", "submission", "P-P", "v3.2-same-cycle")
    shown = events_of(app, s, "SUPPORT_SHOWN")[-1].payload
    assert shown["cycle_id"] == d["cycle_id"] and shown["timing"] == "cycle_end"
    end_support(s)
    r = s.task_submit(s.engine.doc.text)                             # 編集せずに再提出 → 採点に進む
    assert "held_for_support" not in r and subs()
    assert len(events_of(app, s, "DECISION")) == 1
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]


def test_new_question_holds_draft_until_support_ends(tmp_path):
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    script.features["次の疑問"] = F(h1=1)
    r = s.submit_prompt("次の疑問")
    assert r["stage"] == "held_for_support"
    assert r["state"]["support"]["trigger"] == "new_question"
    held = events_of(app, s, "PROMPT_HELD")[-1].payload
    sent = [e.payload["prompt_event_id"] for e in events_of(app, s, "PROMPT_SENT")]
    assert held["prompt_event_id"] not in sent                       # AI には送っていない
    end_support(s)
    r = s.submit_prompt("次の疑問")                                  # 入力欄に残った下書きを本人が送る
    assert r["stage"] == "done"
    assert len(events_of(app, s, "DECISION")) == 1                   # 送り直しでは判定しない
    assert s.engine.open is not None and len(s.engine.open.prompts) == 1
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]


def test_reflect_for_PA_records_rewrite_and_does_not_send_to_ai(tmp_path):
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    type_at(s, "int *p = &a;", "\n    *p = *p + 10;\n    if (*p > 5) {\n        printf(\"big\\n\");\n    }")
    s.run_code(s.engine.doc.text, "")
    n_sent = len(events_of(app, s, "PROMPT_SENT"))
    r = s.task_submit(s.engine.doc.text)
    sp = r["state"]["support"]
    assert sp["support_type"] == "clarify_question" and sp["public"]["kind"] == "reflect"
    assert sp["public"]["original_text"] == "全部書いて"
    assert sp["public"]["question"] == app.server_cfg["support"]["reflect_question"]
    a = s.support_answer(sp["opportunity_id"], "swap で値が入れ替わらない理由が分からない、と書く")
    assert a["done"] is True and a["result"]["reflect"] is True
    s.support_end(sp["opportunity_id"], "completed", necessity=1)
    assert len(events_of(app, s, "PROMPT_SENT")) == n_sent             # 書き直しは AI に送らない


def test_condition_unmet_records_infeasible_and_grades(tmp_path):
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    script.features["この *a = *b はなぜ必要？"] = F(followup=1, asks=1)
    s.submit_prompt("この *a = *b はなぜ必要？")
    r = s.task_submit(s.engine.doc.text)
    assert "held_for_support" not in r and r["state"]["support"] is None
    inf = events_of(app, s, "SUPPORT_INFEASIBLE")[-1].payload
    assert (inf["support_type"], inf["reason"]) == ("clarify_question", "condition_unmet")
    assert events_of(app, s, "TASK_SUBMIT")


def test_task_next_with_open_cycle_is_judged_first(tmp_path):
    app, s, script = app_v3(tmp_path)
    s.task_submit(s.engine.doc.text)                                 # サイクルなしで提出（偽の採点で合格）
    assert s.task_passed
    full_code_paste(s, script, q="合格の後の質問")                     # 合格の後に質問して貼る
    r = s.task_next()
    assert r.get("held_for_support") is True and r["state"]["support"]["trigger"] == "task_end"
    task = s.task.task_id
    end_support(s)
    s.task_next()                                                    # もう一度押すと進む
    assert s.task.task_id != task


def test_uniform_gets_trace_predict_at_submission(tmp_path):
    app, s, script = app_v3(tmp_path, group="uniform")
    full_code_paste(s, script)
    r = s.task_submit(s.engine.doc.text)
    d = events_of(app, s, "DECISION")[-1].payload
    assert (d["support_type"], d["shadow_support_type"]) == ("trace_predict", "decompose")
    if r.get("held_for_support"):
        assert r["state"]["support"]["support_type"] == "trace_predict"
    else:                                                             # 偽のサンドボックスで組み立てられないとき
        assert events_of(app, s, "SUPPORT_INFEASIBLE")[-1].payload["support_type"] == "trace_predict"


def test_edits_after_support_carry_support_id(tmp_path):
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    s.task_submit(s.engine.doc.text)
    opp = s.support["opportunity_id"]
    end_support(s)
    type_at(s, "int *p = &a;", "\n")
    s.run_code(s.engine.doc.text, "")
    assert events_of(app, s, "CODE_EDIT")[-1].payload["after_support"] == opp
    assert events_of(app, s, "RUN")[-1].payload["after_support"] == opp


def test_restart_does_not_record_decisions_again(tmp_path):
    from server.app import App
    app, s, script = app_v3(tmp_path)
    full_code_paste(s, script)
    s.task_submit(s.engine.doc.text)
    n = len(events_of(app, s, "DECISION"))
    app2 = App(app.server_cfg, str(tmp_path), llm=app.llm, sandbox=app.sandbox, admin_token="t",
               engine_cfg=app.engine_cfg)
    s2 = app2.session(s.pid)
    s2.support_end(s2.support["opportunity_id"], "skipped", skip_reason=0)
    assert len([e for e in app2.store.events(s.pid) if e.type == "DECISION"]) == n
