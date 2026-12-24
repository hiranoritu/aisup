"""v1.5 の介入判定：判定状態＝HS(質問 n)×RU(直前の完了サイクル n−1)（仕様 v1.5 §5。2026-12-03）。

受け入れ条件 1〜15。旧規則（window2_cooldown）のテストは各ファイルで OLD_RULE を明示して残している。
"""
import pytest

from engine import make_config, replay
from engine.core import Engine
from engine.events import ordered
from server.compare_rules import compare_decision_rules
from server.timeline import compare_decisions

from builder import LEGACY, PROG_A, PROG_B, F, Log, code_block

NEW = LEGACY      # 2026-12-24：v1.5 の動き（v3-same-cycle の前）を確かめるテスト
# v1.5-dev.4（2026-12-17 まで）：支援の直後を除外（prev_intervened）・上限なし・フェーズをまたがない。再生比較用
from engine.config import config_for_rule_version
DEV4 = config_for_rule_version("v1.5-dev.4")


def cycle_constructive(log, feats):
    """2種類の入力でテスト → 修正 → 以前の入力で再実行（E=1, T_test>=2 → RU=Constructive）。"""
    p = log.ask("質問", feats)
    r = log.respond(code_block(PROG_B), p)
    log.paste_replace_all(PROG_B, r)
    log.run("1")
    log.run("2")
    log.type_at("swap(&a, &b);", "\n    swap(&a, &b);")
    log.run("1")


def cycle_unknown(log, feats):
    """コードのない回答（RU=Unknown）。"""
    p = log.ask("質問", feats)
    log.respond("ポインタとはアドレスを保持する変数です。", p)
    log.run("")


def decs(log, cfg=None):
    return replay(log.events, cfg or NEW).decisions


# ---------------------------------------------------------------- 1. フェーズ最初の質問
def test_1_first_question_in_phase_is_not_eligible():
    log = Log()
    log.task("t1")
    log.ask("1", F())
    d = decs(log)[0]
    assert (d.outcome, d.reason, d.support_type, d.eligible) == ("not_eligible", "first_in_phase", None, False)
    assert d.decision_rule == "hs_now_ru_prev" and d.prev_cycle_id is None and d.hs_now == "P"


# ---------------------------------------------------------------- 2. 2回目の質問で介入
def test_2_second_question_PP_gives_decompose():
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))          # c1：A-P（サイクル状態）、RU=P
    log.ask("2", F())                          # HS(2)=P
    eng = replay(log.events, NEW)
    d = eng.decisions[1]
    assert eng.cycles[0].ru == "Passive"
    assert (d.hs_now, d.ru_prev, d.decision_cell, d.prev_cycle_cell) == ("P", "P", "P-P", "A-P")
    assert (d.outcome, d.reason, d.support_type, d.timing) == ("support", "candidate", "decompose", "post_response")
    assert d.prev_cycle_id == "c1" and d.cycle_id == "c2"


# ---------------------------------------------------------------- 3. HS(n) が Unknown
def test_3_unknown_hs_now_is_pending_hs():
    # 同じ課題でサイクルが開いているときに特徴抽出が失敗すると確認の質問扱いになる（サイクルの区切りは変えない）。
    # HS(n) が Unknown の新しい質問は、課題が変わった直後に起きる
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))
    log.end_task()
    log.task("t2")
    log.ask("特徴抽出が失敗した質問", None, ok=False)
    d = decs(log)[1]
    assert (d.hs_now, d.ru_prev, d.decision_cell) == ("Unknown", "P", "Pending")
    assert (d.outcome, d.reason, d.support_type, d.eligible) == ("no_intervention", "pending_hs", None, True)


# ---------------------------------------------------------------- 4. RU(n−1) が Unknown
def test_4_unknown_ru_prev_is_pending_ru():
    log = Log()
    log.task("t1")
    cycle_unknown(log, F(h2=1))
    log.ask("2", F())
    d = decs(log)[1]
    assert (d.hs_now, d.ru_prev, d.decision_cell) == ("P", "Unknown", "Pending")
    assert (d.outcome, d.reason, d.support_type) == ("no_intervention", "pending_ru", None)


# ---------------------------------------------------------------- 5. RU(n−1)=C は非候補
@pytest.mark.parametrize("feats,hs", [(F(), "P"), (F(h2=1), "A"), (F(h3=1), "C")])
def test_5_constructive_prev_is_non_candidate(feats, hs):
    log = Log()
    log.task("t1")
    cycle_constructive(log, F(h2=1))
    log.ask("2", feats)
    eng = replay(log.events, NEW)
    assert eng.cycles[0].ru == "Constructive"
    d = eng.decisions[1]
    assert d.decision_cell == f"{hs}-C"
    assert (d.outcome, d.reason, d.support_type) == ("no_intervention", "non_candidate", None)


# ---------------------------------------------------------------- 6. 介入の直後（dev.4 の規則。dev.5 は test_consecutive_support.py）
def test_6_after_intervention_skip_one_then_use_fresh_evidence():
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))                    # c1
    p = log.ask("2", F())                               # c2：P-P → 分解
    r = log.respond(code_block(PROG_A), p)
    log.support("decompose", "o2")
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.cycle_passive_adopt(F())                        # 質問3（c3）：直前の c2 に介入した
    log.ask("4", F(h2=1))                               # 質問4：RU(c3)=P × HS=A → A-P
    eng = replay(log.events, DEV4)
    d2, d3, d4 = eng.decisions[1:4]
    assert d2.support_type == "decompose" and eng.cycles[1].intervened
    assert (d3.outcome, d3.reason, d3.support_type, d3.prev_cycle_id) == ("not_eligible", "prev_intervened", None, "c2")
    assert (d4.prev_cycle_id, d4.decision_cell, d4.support_type, d4.reason) == ("c3", "A-P", "self_explain", "candidate")


# ---------------------------------------------------------------- 7. 実施不能
def test_7_infeasible_cycle_is_not_intervened():
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))
    p = log.ask("2", F())                               # P-P → 分解を選ぶが生成に失敗
    r = log.respond(code_block(PROG_A), p)
    log.infeasible("o2")
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.ask("3", F())
    eng = replay(log.events, NEW)
    assert eng.decisions[1].support_type == "decompose" and not eng.cycles[1].intervened
    d3 = eng.decisions[2]
    assert d3.eligible and (d3.reason, d3.support_type) == ("candidate", "decompose")


# ---------------------------------------------------------------- 8. 前回のサイクル状態を条件にしない
def test_8_prev_cell_non_candidate_does_not_matter():
    log = Log()
    log.task("t1")
    log.cycle_active_modify(F(h2=1))                    # c1：A-A（非候補）
    log.ask("2", F())                                   # HS=P × RU(c1)=A → P-A
    eng = replay(log.events, NEW)
    assert eng.cycles[0].state == "A-A"
    d = eng.decisions[1]
    assert (d.prev_cycle_cell, d.decision_cell) == ("A-A", "P-A")
    assert (d.support_type, d.timing, d.outcome) == ("clarify_question", "pre_send", "support")


def test_8b_PA_condition_unmet_is_infeasible():
    """P-A は条件付き：n−1 の Active が明確な変更（D・S）でなく確認の質問（Q）だけなら実施不能。"""
    log = Log()
    log.task("t1")
    p = log.ask("1", F(h2=1))
    log.respond(code_block(PROG_A), p)
    p2 = log.ask("この *p は何？", F(followup=1, asks=1))
    log.respond("a を指しています。", p2)
    log.ask("2", F())
    eng = replay(log.events, NEW)
    assert eng.cycles[0].ru == "Active" and eng.cycles[0].ru_basis == ["Q"]
    d = eng.decisions[2]
    assert d.decision_cell == "P-A" and d.support_type is None
    assert (d.outcome, d.reason, d.infeasible_support_type, d.infeasible_reason) == \
        ("infeasible", "candidate", "clarify_question", "condition_unmet")


# ---------------------------------------------------------------- 9. フォローアップ
def test_9_followup_is_recorded_and_does_not_close_cycle():
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))                    # c1
    p = log.ask("2", F())                               # c2
    log.respond(code_block(PROG_A), p)
    log.ask("この回答の *p は？", F(followup=1, asks=1))
    eng = Engine(NEW)
    for ev in ordered(log.events):
        eng.ingest(ev)
    d = eng.decisions[-1]
    assert (d.outcome, d.reason, d.support_type, d.cycle_id) == ("not_eligible", "followup", None, "c2")
    assert eng.open is not None and eng.open.cycle_id == "c2" and len(eng.cycles) == 1


# ---------------------------------------------------------------- 10. 課題・フェーズをまたぐ
def test_10_across_tasks_but_not_across_phases():
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))
    log.end_task()
    log.task("t2")
    log.ask("課題2の最初", F())
    d = decs(log)[1]
    assert (d.prev_cycle_id, d.decision_cell, d.support_type, d.task_id) == ("c1", "P-P", "decompose", "t2")

    log = Log()
    log.task("i1", phase="intro")
    log.cycle_passive_adopt(F(h2=1))
    log.end_task()
    log.task("m1", phase="main")
    log.ask("主課題の最初", F())
    # v1.5-dev.7：フェーズをまたがない（練習のサイクルを主課題の判定に使わない）
    d = decs(log)[1]
    assert (d.outcome, d.reason, d.prev_cycle_id, d.prev_cycle_source) == ("not_eligible", "first_in_phase", None, None)
    # v1.5-dev.5・dev.6 では練習（intro）の最後のサイクルを主課題の最初の判定の n−1 に使っていた（再生用）
    d = decs(log, config_for_rule_version("v1.5-dev.6"))[1]
    assert (d.prev_cycle_id, d.prev_cycle_source, d.decision_cell, d.support_type) == \
        ("c1", "practice_carryover", "P-P", "decompose")
    # dev.4 まではフェーズをまたがない
    d = decs(log, DEV4)[1]
    assert (d.outcome, d.reason, d.prev_cycle_id, d.prev_cycle_source) == ("not_eligible", "first_in_phase", None, None)


# ---------------------------------------------------------------- 11. 一律支援群
def _scenarios(group):
    """受け入れ条件 1〜10 の場面（群だけを変える）。"""
    out = {}
    log = Log(group=group); log.task("t1"); log.ask("1", F()); out["first"] = log
    log = Log(group=group); log.task("t1"); log.cycle_passive_adopt(F(h2=1)); log.ask("2", F()); out["PP"] = log
    log = Log(group=group); log.task("t1"); log.cycle_passive_adopt(F(h2=1)); log.end_task(); log.task("t2")
    log.ask("x", None, ok=False); out["pending_hs"] = log
    log = Log(group=group); log.task("t1"); cycle_unknown(log, F(h2=1)); log.ask("2", F()); out["pending_ru"] = log
    log = Log(group=group); log.task("t1"); cycle_constructive(log, F(h2=1)); log.ask("2", F()); out["non_cand"] = log
    log = Log(group=group); log.task("t1"); log.cycle_passive_adopt(F(h2=1))
    p = log.ask("2", F()); r = log.respond(code_block(PROG_A), p); log.support("x", "o2")
    log.paste_replace_all(PROG_A, r); log.run(""); log.ask("3", F()); out["after"] = log
    log = Log(group=group); log.task("t1"); log.cycle_passive_adopt(F(h2=1))
    p = log.ask("2", F()); log.respond("…", p); log.ask("この回答は？", F(followup=1)); out["followup"] = log
    log = Log(group=group); log.task("i1", phase="intro"); log.cycle_passive_adopt(F(h2=1)); log.end_task()
    log.task("m1"); log.ask("1", F()); out["phase"] = log
    log = Log(group=group); log.task("t1"); log.cycle_active_modify(F(h2=1)); log.ask("2", F()); out["PA"] = log
    # v1.5-dev.2：学習目標外の質問（P-P の場面）。両群で判定の機会にしない
    log = Log(group=group); log.task("t1"); log.cycle_passive_adopt(F(h2=1)); log.ask("2", F(off=1))
    out["off_task"] = log
    return out


def test_11_uniform_same_opportunities_and_trace_predict_with_shadow():
    a, u = _scenarios("adaptive"), _scenarios("uniform")
    for name in a:
        da, du = decs(a[name]), decs(u[name])
        assert [d.eligible for d in da] == [d.eligible for d in du], name               # 判定機会の有無は両群で同じ
        assert [d.reason for d in da if not d.eligible] == [d.reason for d in du if not d.eligible], name
        assert [d.decision_cell for d in da] == [d.decision_cell for d in du], name
        for x, y in zip(da, du):
            if y.eligible:
                # pending・non_candidate でも毎回 trace_predict（回答後）。shadow は適応群なら選ばれた支援
                assert (y.support_type, y.timing, y.reason, y.outcome) == \
                    ("trace_predict", "post_response", "uniform", "support"), name
                assert y.shadow_support_type == x.support_type, name
            else:
                assert y.support_type is None and y.shadow_support_type is None, name
    assert decs(u["pending_ru"])[1].support_type == "trace_predict"
    assert decs(u["non_cand"])[1].support_type == "trace_predict"
    assert decs(u["PP"])[1].shadow_support_type == "decompose"
    assert decs(u["PA"])[1].shadow_support_type == "clarify_question"


# ---------------------------------------------------------------- 12. 上限
@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_12_cap_per_task(group):
    cfg = LEGACY                                         # v1.5-dev.5 から：上限 1・支援の直後も除外しない
    log = Log(group=group)
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))                    # 質問1
    p = log.ask("2", F())                               # 質問2：支援（1回目）
    r = log.respond(code_block(PROG_A), p)
    log.support("decompose" if group == "adaptive" else "trace_predict", "o2")
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.cycle_passive_adopt(F())                        # 質問3：上限（dev.4 では prev_intervened）
    log.cycle_passive_adopt(F())                        # 質問4：上限
    log.end_task()
    log.task("t2")
    log.ask("5", F())                                   # 課題が変われば数え直す
    ds = decs(log, cfg)
    assert [d.reason for d in ds] == ["first_in_phase", "candidate" if group == "adaptive" else "uniform",
                                      "cap_reached", "cap_reached",
                                      "candidate" if group == "adaptive" else "uniform"]
    assert ds[3].outcome == "not_eligible" and ds[3].support_type is None
    assert make_config()["policy"]["max_supports_per_task"] == 1         # dev.5 の既定
    assert DEV4["policy"]["max_supports_per_task"] is None               # dev.4 までは無効
    assert [d.reason for d in decs(log, DEV4)][2:4] == ["prev_intervened", "candidate" if group == "adaptive" else "uniform"]


# ---------------------------------------------------------------- 13. 再現性
def test_13_replay_is_deterministic_and_matches_incremental():
    log = _scenarios("adaptive")["after"]
    a, b = replay(log.events, NEW), replay(log.events, NEW)
    assert [d.to_dict() for d in a.decisions] == [d.to_dict() for d in b.decisions]
    live = Engine(NEW)
    got = [d for ev in ordered(log.events) if (d := live.ingest(ev)) is not None]
    assert [d.to_dict() for d in got] == [d.to_dict() for d in a.decisions]
    assert all(d.ru_finalize_ms is None for d in a.decisions)      # サーバの計測値は再生では出ない


# ---------------------------------------------------------------- 14. 再生比較
def test_14_compare_new_and_old_rules():
    src = {f"{g}:{k}": v.events for g in ("adaptive", "uniform") for k, v in _scenarios(g).items()}
    res = compare_decision_rules(src)
    assert res["rules"] == ["hs_now_ru_prev", "window2_cooldown"]
    new, old = res["total"]["hs_now_ru_prev"], res["total"]["window2_cooldown"]
    for k in ("new_questions", "opportunities", "interventions", "support_types", "reasons"):
        assert k in new and k in old
    assert new["new_questions"] == old["new_questions"]          # 同じログなので新しい質問の数は同じ
    assert old["interventions"] == 0                             # 旧規則は 3 回目の質問まで介入しない
    assert new["interventions"] > 0
    row = next(r for r in res["per_source"] if r["source"] == "adaptive:PP")
    assert row["hs_now_ru_prev"]["support_types"] == {"decompose": 1}
    assert row["window2_cooldown"]["reasons"] == {"insufficient_cycles(0)": 1, "insufficient_cycles(1)": 1}


# ---------------------------------------------------------------- 15. タイムアウト（サーバ）
def test_15_followup_feature_timeout_gives_pending_ru_without_blocking(tmp_path):
    from server_helpers import Script, make_app, start, paste_from_response
    from test_server import events_of
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "adaptive")
    script.features["q1"] = F(h2=1)
    s.submit_prompt("q1")
    paste_from_response(s)
    s.run_code(s.engine.doc.text, "")
    script.fail_roles = {"features"}                    # 追加の質問の特徴抽出が時間切れ → Q を確定できない
    r = s.submit_prompt("この回答の *p は？")
    script.fail_roles = set()
    assert r["stage"] == "done"                         # 送信は止まらない
    script.features["q2"] = F()
    r = s.submit_prompt("q2")
    assert r["stage"] == "done" and r["state"]["support"] is None
    c1 = s.engine.cycles[-1]
    assert c1.ru == "Unknown" and "Q:followup_features_unavailable" in c1.unknown_reasons
    dec = events_of(app, s, "DECISION")[-1].payload
    assert (dec["reason"], dec["outcome"], dec["ru_prev"]) == ("pending_ru", "no_intervention", "Unknown")
    assert isinstance(dec["ru_finalize_ms"], float) and dec["ru_finalize_ms"] >= 0
    assert events_of(app, s, "AI_RESPONSE")[-1].payload["prompt_event_id"] == dec["prompt_event_id"]


# ---------------------------------------------------------------- サーバでの流れ（新規則）
def test_server_second_question_pre_send_and_post_response(tmp_path):
    from server_helpers import Script, make_app, start
    from test_server import active_cycle, events_of, passive_cycle
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "adaptive")
    active_cycle(s, "q1", F(h2=1), script)               # c1：A-A
    script.features["q2"] = F()
    r = s.submit_prompt("q2")                            # P-A → 送信前に質問の明確化（2回目の質問）
    assert r["stage"] == "pre_send_support" and r["state"]["support"]["support_type"] == "clarify_question"
    assert not events_of(app, s, "PROMPT_SENT") or events_of(app, s, "PROMPT_SENT")[-1].payload["prompt_event_id"] != \
        events_of(app, s, "DECISION")[-1].payload["prompt_event_id"]
    s.clarify_submit(r["state"]["support"]["opportunity_id"], 0, "a の値が変わる理由を知りたい", "appended")
    passive_cycle(s, "q3", F(), script)                  # 同じ課題で支援を 1 回出した → cap_reached（dev.4 では prev_intervened）
    d = events_of(app, s, "DECISION")[-1].payload
    assert d["reason"] == "cap_reached" and d["prev_supported"] == 1
    # 再生した判定は保存済みの DECISION と一致する（ru_finalize_ms はサーバの計測値なので除く）
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]


def test_server_condition_unmet_records_infeasible_and_next_is_eligible(tmp_path):
    from server_helpers import Script, make_app, start
    from test_server import events_of
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "adaptive")
    script.chat = lambda u: "ポインタはアドレスを保持する変数です。"     # コードなし（D・S は決まらない）
    script.features["q1"] = F(h2=1)
    s.submit_prompt("q1")
    script.features["この *p は？"] = F(followup=1, asks=1)
    s.submit_prompt("この *p は？")                       # c1 は Q だけで Active（明確な変更なし）
    script.features["q2"] = F()
    r = s.submit_prompt("q2")                            # P-A だが条件を満たさない → 実施不能・送信はそのまま
    assert s.engine.cycles[-1].ru_basis == ["Q"]
    assert r["stage"] == "done" and r["state"]["support"] is None
    inf = events_of(app, s, "SUPPORT_INFEASIBLE")[-1].payload
    assert (inf["support_type"], inf["reason"]) == ("clarify_question", "condition_unmet")
    script.features["q3"] = F()
    s.submit_prompt("q3")
    assert events_of(app, s, "DECISION")[-1].payload["reason"] != "prev_intervened"   # 介入したサイクルに含めない


def test_server_uniform_supports_from_second_question(tmp_path):
    from server_helpers import Script, make_app, start
    from test_server import events_of, passive_cycle
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "uniform")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    d = events_of(app, s, "DECISION")[-1].payload
    assert (d["support_type"], d["reason"], d["shadow_support_type"], d["group"]) == \
        ("trace_predict", "uniform", "self_explain", "uniform")


# ---------------------------------------------------------------- v1.5-dev.2：学習目標外（off_task）
def _off_task_log(group, off_feats):
    """c1：A-P → 質問2（学習目標外かどうかを off_feats で変える） → 質問3（P-P になる新しい質問）。"""
    log = Log(group=group)
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))
    p = log.ask("今日の昼ごはん何にしようかな", off_feats)
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.ask("3", F())
    return log


def test_off_task_not_eligible_in_both_groups():
    da, du = decs(_off_task_log("adaptive", F(off=1))), decs(_off_task_log("uniform", F(off=1)))
    # 判定の機会は両群で一致し、off_task の質問はどちらの群でも支援なし
    assert [(d.eligible, d.reason if not d.eligible else "") for d in da] == \
        [(d.eligible, d.reason if not d.eligible else "") for d in du]
    for d in (da[1], du[1]):
        assert (d.outcome, d.reason, d.support_type, d.shadow_support_type) == \
            ("not_eligible", "off_task", None, None)
        assert d.decision_cell == "P-P"                   # 判定状態は記録する
    # 支援を出していないので、次の質問は prev_intervened にならず判定の機会がある
    assert (da[2].reason, da[2].support_type) == ("candidate", "decompose")
    assert (du[2].reason, du[2].support_type) == ("uniform", "trace_predict")


def test_off_task_without_span_is_unknown_and_treated_as_not_off_task():
    log = _off_task_log("adaptive", F(off=1, off_span=False))
    eng = replay(log.events, NEW)
    c2 = eng.cycles[1]
    assert c2.off_task is None                            # 0 にせず不明のまま記録
    assert c2.hs_features["off_task"] is None
    assert "off_task_missing_span" in c2.review
    assert c2.hs == "Passive"                             # HS はそのまま判定する
    d = eng.decisions[1]
    assert d.eligible and (d.reason, d.support_type) == ("candidate", "decompose")
    # 根拠があれば off_task
    assert replay(_off_task_log("adaptive", F(off=1)).events, NEW).cycles[1].off_task is True


def test_off_task_reason_order():
    # 支援しないフェーズ・確認の質問は off_task より先に判定する。フェーズ最初の質問より off_task が先
    log = Log(); log.task("i1", phase="intro"); log.cycle_passive_adopt(F(h2=1)); log.ask("x", F(off=1))
    assert decs(log)[-1].reason == "support_disabled_phase"
    log = Log(); log.task("t1"); log.cycle_passive_adopt(F(h2=1))
    p = log.ask("2", F()); log.respond("…", p); log.ask("昼ごはん？", F(followup=1, off=1))
    assert decs(log)[-1].reason == "followup"
    log = Log(); log.task("t1"); log.ask("昼ごはん？", F(off=1))
    assert decs(log)[0].reason == "off_task"


def test_v15_dev1_keeps_previous_off_task_handling():
    from engine.config import config_for_rule_version
    dev1 = config_for_rule_version("v1.5-dev.1")
    da = replay(_off_task_log("adaptive", F(off=1)).events, dev1).decisions
    du = replay(_off_task_log("uniform", F(off=1)).events, dev1).decisions
    assert (da[1].eligible, da[1].outcome, da[1].reason) == (True, "no_intervention", "off_task")
    assert (du[1].support_type, du[1].reason) == ("trace_predict", "uniform")
    # dev.1 は根拠を求めない
    eng = replay(_off_task_log("adaptive", F(off=1, off_span=False)).events, dev1)
    assert eng.cycles[1].off_task is True and eng.decisions[1].reason == "off_task"


def test_server_uniform_off_task_gets_no_support(tmp_path):
    from server_helpers import Script, make_app, start
    from test_server import events_of, passive_cycle
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "uniform")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["今日の天気は？"] = F(off=1)
    r = s.submit_prompt("今日の天気は？")
    d = events_of(app, s, "DECISION")[-1].payload
    assert (d["outcome"], d["reason"], d["support_type"]) == ("not_eligible", "off_task", None)
    assert r["state"]["support"] is None and not events_of(app, s, "SUPPORT_SHOWN")
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]
