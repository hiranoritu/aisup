"""v3-same-cycle（2026-12-24）：判定を「同じサイクルの HS × RU」に変える。

サイクルが終わるとき（次の新しい質問・提出・次の課題へ・時間切れ）に一度だけ判定する。
支援は判定したサイクルの質問・回答・コードに対して出す。指示の「9. テスト」の場合を確かめる。
"""
import pytest

from engine import make_config, replay
from engine.core import Engine
from engine.events import ordered

from builder import LEGACY, PROG_A, PROG_B, F, Log, code_block

V3 = make_config()


def submit(log):
    return log.add("TASK_SUBMIT_REQUEST", {"code_hash": "x"})


def decs(log, cfg=V3):
    return replay(log.events, cfg).decisions


def full_code_cycle(log, feats=None, prog=PROG_A):
    """「全部書いて」→ 完成コード → そのまま貼る（RU=P の材料）。"""
    p = log.ask("全部書いて", feats or F(h1=1))
    r = log.respond(code_block(prog), p)
    log.paste_replace_all(prog, r)
    return p, r


def test_config_and_rule_version():
    assert V3["rule_version"] == "v3-same-cycle" and V3["policy"]["decision_rule"] == "same_cycle"
    assert LEGACY["policy"]["decision_rule"] == "hs_now_ru_prev"


# ---------------------------------------------------------------- 提出で判定する
def test_first_task_full_code_paste_submit_is_judged_PP_decompose():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    log.run("")
    sid = submit(log)
    eng = replay(log.events, V3)
    [d] = eng.decisions
    assert (d.trigger, d.trigger_event_id, d.cycle_id) == ("submission", sid, "c1")
    assert (d.hs_cycle, d.ru_cycle, d.decision_cell) == ("P", "P", "P-P")
    assert (d.outcome, d.reason, d.support_type, d.timing) == ("support", "decompose", "decompose", "cycle_end")
    assert eng.cycles[0].close_reason == "submission"
    assert d.legacy_shadow["reason"] == "no_opportunity"  # 旧方式は提出では判定しなかった
    assert d.hs_now is None and d.ru_prev is None         # v1.5 の「質問 n」「n−1」の項目は使わない


def test_resubmit_after_support_without_new_question_is_not_judged_again():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    submit(log)
    log.support("decompose", "o1")
    submit(log)                                          # 編集せずに再提出
    log.type_at("return 0;", "\n")                       # 編集・再提出しても新しいサイクルは始まらない
    submit(log)
    assert len(decs(log)) == 1


def test_followup_and_verification_make_RU_C_none_by_state():
    log = Log()
    log.task("m1")
    p, r = full_code_cycle(log, prog=PROG_B)
    p2 = log.ask("なぜ a[0] から始めるの？", F(followup=1, asks=1))
    log.respond("負の数でも正しく求めるためです。", p2)
    log.run("1")
    log.run("2")
    log.type_at("swap(&a, &b);", "\n    swap(&a, &b);")
    log.run("1")                                        # 2 種類の入力 → 修正 → 前の入力で再実行（E=1, T_test≥2）
    submit(log)
    eng = replay(log.events, V3)
    d = eng.decisions[0]
    assert eng.cycles[0].ru == "Constructive" and eng.cycles[0].features["E"] == 1
    assert (d.decision_cell, d.outcome, d.reason) == ("P-C", "no_intervention", "none_by_state")


def test_hypothesis_and_verification_stays_C_even_if_ai_code_pasted_later():
    log = Log()
    log.task("m1")
    p = log.ask("値渡しだから変わらないのだと思う", F(h2=1, h3=1))
    r = log.respond(code_block(PROG_A), p)
    log.type_replace_all(PROG_B)
    log.run("1")
    log.run("2")
    log.type_at("swap(&a, &b);", "\n    swap(&a, &b);")
    log.run("1")
    log.paste_replace_all(PROG_A, r)                     # 後で AI のコードを貼る
    submit(log)
    eng = replay(log.events, V3)
    assert eng.cycles[0].ru == "Constructive"
    assert eng.decisions[0].reason == "none_by_state"


def test_PA_with_Q_only_is_condition_unmet():
    log = Log()
    log.task("m1")
    p, r = full_code_cycle(log)
    p2 = log.ask("この *a = *b はなぜ必要？", F(followup=1, asks=1))
    log.respond("値を入れ替えるためです。", p2)
    submit(log)
    eng = replay(log.events, V3)
    c, d = eng.cycles[0], eng.decisions[0]
    assert (c.ru, c.ru_basis) == ("Active", ["Q"])
    assert (d.decision_cell, d.outcome, d.reason, d.infeasible_support_type) == \
        ("P-A", "infeasible", "condition_unmet", "clarify_question")


def test_PA_with_clear_edit_and_no_E_I_gives_reflect():
    log = Log()
    log.task("m1")
    log.cycle_active_modify(F(h1=1))                     # 貼って手で書き足す（D_adapt ≥ 0.10）、実行 1 回（E=0）
    submit(log)
    eng = replay(log.events, V3)
    c, d = eng.cycles[0], eng.decisions[0]
    assert c.ru == "Active" and "D_adapt" in c.ru_basis and c.features["E"] == 0 and c.features["I"] == 0
    assert (d.decision_cell, d.support_type) == ("P-A", "clarify_question")


def test_CA_with_edit_and_no_E_I_gives_apply_variation():
    log = Log()
    log.task("m1")
    p = log.ask("値渡しだから変わらないのだと思う", F(h3=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    log.type_at("int *p = &a;", "\n    *p = *p + 10;\n    if (*p > 5) {\n        printf(\"big\\n\");\n    }")
    submit(log)                                          # 実行していない → E=0、I=0
    eng = replay(log.events, V3)
    c, d = eng.cycles[0], eng.decisions[0]
    assert (c.hs, c.ru, c.features["E"], c.features["I"]) == ("Constructive", "Active", 0, 0)
    assert (d.decision_cell, d.support_type) == ("C-A", "apply_variation")


def test_CA_with_E1_but_T_below_2_is_condition_unmet():
    log = Log()
    log.task("m1")
    log.cycle_active_modify(F(h3=1))                     # 仮説 → 編集 → 実行（E=1）、T_test=1、I=0 → RU=A
    submit(log)
    eng = replay(log.events, V3)
    c, d = eng.cycles[0], eng.decisions[0]
    assert (c.ru, c.features["E"], c.features["T_test"]) == ("Active", 1, 1)
    assert (d.decision_cell, d.reason, d.infeasible_support_type) == ("C-A", "condition_unmet", "apply_variation")


def test_condition_unknown_is_distinguished():
    from engine.models import CycleResult
    from engine.policy import choose_same_cycle
    base = dict(cycle_id="c1", task_id="t", phase="main", start_t=0, end_t=1, close_reason="submission",
                prompt_event_ids=[], hs="Passive", hs_cycle="Passive", hs_reason="", hs_conflict=False, hs_features=None,
                ru="Active", ru_reason="rule2", ru_basis=["D_adapt"], unknown_reasons=[], state="P-A",
                intervened=False, support_types=[], off_task=False, idle_gaps=0, review=[], event_ids=[],
                rule_version="v3", config_hash="")
    c = CycleResult(features={"D_adapt": 0.5, "S": 0, "E": None, "I": 0}, **base)
    assert choose_same_cycle(c, V3)[2] == "condition_unknown"
    c = CycleResult(features={"D_adapt": 0.5, "S": 0, "E": 0, "I": 0}, **base)
    assert choose_same_cycle(c, V3)[1] == "clarify_question"


# ---------------------------------------------------------------- 新しい質問で判定する
def test_new_question_closes_and_judges_previous_cycle_first():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    log.run("")
    q2 = log.ask("次の疑問", F(h1=1))
    eng = Engine(V3)
    for ev in ordered(log.events):
        eng.ingest(ev)
    [d] = eng.decisions
    assert (d.trigger, d.trigger_event_id, d.cycle_id, d.decision_cell) == ("new_question", q2, "c1", "P-P")
    assert d.legacy_shadow is not None and d.legacy_shadow["decision_cell"] == "P-P"   # 旧方式：HS(q2)×RU(c1)
    assert eng.open is not None and eng.open.prompts[0].event_id == q2


def test_prompt_held_discards_the_new_cycle_and_resend_starts_fresh():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    q2 = log.ask("次の疑問", F(h1=1))
    log.add("PROMPT_HELD", {"prompt_event_id": q2})
    log.support("decompose", "o1")
    q3 = log.ask("次の疑問", F(h1=1))                     # 支援の後、下書きを送り直す
    eng = Engine(V3)
    for ev in ordered(log.events):
        eng.ingest(ev)
    assert len(eng.decisions) == 1                       # 送り直しで二重には判定しない
    assert eng.open.prompts[0].event_id == q3 and len(eng.open.prompts) == 1


def test_cap_reached_after_one_support_in_task():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    submit(log)
    log.support("decompose", "o1")
    full_code_cycle(log)
    submit(log)
    d = decs(log)[1]
    assert (d.outcome, d.reason, d.decision_cell) == ("not_eligible", "cap_reached", "P-P")
    assert (d.hs_cycle, d.ru_cycle) == ("P", "P")        # 上限の後も記録する


def test_hold_does_not_count_toward_cap():
    log = Log()
    log.task("m1")
    p = log.ask("1", F(h1=1))
    log.respond("説明だけです。", p)                     # コードなし → RU 保留
    full_code_cycle(log)                                 # 新しい質問 → c1 を判定（保留）
    submit(log)
    d1, d2 = decs(log)
    assert (d1.reason, d2.reason, d2.support_type) == ("hold_ru", "decompose", "decompose")


def test_read_only_then_new_question_is_hold_ru():
    log = Log()
    log.task("m1")
    p = log.ask("1", F(h1=1))
    log.respond(code_block(PROG_A), p)                   # 読むだけで編集・実行なし
    log.ask("2", F())
    d = decs(log)[0]
    assert (d.decision_cell, d.outcome, d.reason) == ("Pending", "no_intervention", "hold_ru")


def test_uniform_gets_trace_predict_even_when_pending():
    log = Log(group="uniform")
    log.task("m1")
    p = log.ask("1", F(h1=1))
    log.respond(code_block(PROG_A), p)
    submit(log)
    d = decs(log)[0]
    assert (d.decision_cell, d.support_type, d.reason, d.outcome) == \
        ("Pending", "trace_predict", "trace_predict", "support")
    assert d.shadow_support_type is None


def test_uniform_and_adaptive_have_same_opportunities():
    out = {}
    for g in ("adaptive", "uniform"):
        log = Log(group=g)
        log.task("m1")
        full_code_cycle(log)
        submit(log)
        log.support("decompose" if g == "adaptive" else "trace_predict", "o1")
        full_code_cycle(log)
        submit(log)
        out[g] = decs(log)
    assert [(d.eligible, d.reason if not d.eligible else "") for d in out["adaptive"]] == \
        [(d.eligible, d.reason if not d.eligible else "") for d in out["uniform"]]
    assert out["uniform"][0].shadow_support_type == "decompose"


def test_phase_time_limit_records_timeout_without_support():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    log.add("TASK_END", {"reason": "timeout"})
    d = decs(log)[0]
    assert (d.trigger, d.outcome, d.reason, d.support_type) == ("timeout", "not_eligible", "timeout", None)
    assert d.decision_cell == "P-P"


def test_practice_and_post_are_judged_but_no_support():
    log = Log()
    log.task("i1", phase="intro")
    full_code_cycle(log)
    submit(log)
    d = decs(log)[0]
    assert (d.decision_cell, d.reason, d.support_type) == ("P-P", "support_disabled_phase", None)


def test_first_main_question_is_judged_no_first_in_phase():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    submit(log)
    assert all(d.reason != "first_in_phase" for d in decs(log))


# ---------------------------------------------------------------- サイクル内の HS・off_task
def test_cycle_hs_is_the_deepest_question_in_the_cycle():
    log = Log()
    log.task("m1")
    p, r = full_code_cycle(log)                          # 最初の質問は P
    p2 = log.ask("値渡しだから変わらないのでは？", F(followup=1, h3=1))   # 追加の質問は C
    log.respond("そうです。", p2)
    submit(log)
    eng = replay(log.events, V3)
    c = eng.cycles[0]
    assert (c.hs_cycle, c.hs, c.hs_first) == ("Constructive", "Passive", "Passive")   # hs は v1.5 の意味（最初の質問）
    assert c.state == "P-P" and eng.decisions[0].decision_cell == "C-P"             # 判定はサイクルの HS × RU
    assert [x["role"] for x in c.prompts_detail] == ["new", "followup"]
    assert [x["hs"] for x in c.prompts_detail] == ["Passive", "Constructive"]


def test_off_task_question_neither_starts_nor_ends_a_cycle():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    o = log.ask("今日の昼ごはん何にしよう", F(off=1))
    log.respond("```c\nint lunch = 1;\n```", o)
    submit(log)
    eng = replay(log.events, V3)
    assert len(eng.cycles) == 1 and len(eng.decisions) == 1
    assert o not in eng.cycles[0].prompt_event_ids
    assert len(eng.cycles[0].response_ids) == 1           # off_task の質問への回答は入れない


# ---------------------------------------------------------------- 後続課題の E（サイクルの有無によらない）
def test_post_task_E_without_any_question():
    log = Log()
    log.task("p1", phase="post", starter=PROG_A)
    log.run("1")
    log.run("2")
    log.type_at("int *p = &a;", "\n    *p = *p + 1;")
    log.run("1")
    log.add("TASK_END", {"reason": "completed"})
    eng = replay(log.events, V3)
    assert eng.cycles == [] and eng.task_E["p1"]["E"] == 1
    log2 = Log()
    log2.task("p1", phase="post", starter=PROG_A)
    log2.run("1")
    log2.add("TASK_END", {"reason": "completed"})
    assert replay(log2.events, V3).task_E["p1"]["E"] == 0


# ---------------------------------------------------------------- 再生
def test_replay_reproduces_same_decisions():
    log = Log()
    log.task("m1")
    full_code_cycle(log)
    submit(log)
    log.support("decompose", "o1")
    log.cycle_active_modify(F(h3=1))
    log.ask("次", F(h1=1))
    a, b = replay(log.events, V3), replay(log.events, V3)
    assert [d.to_dict() for d in a.decisions] == [d.to_dict() for d in b.decisions]
    live = Engine(V3)
    got = [d for ev in ordered(log.events) if (d := live.ingest(ev)) is not None]
    assert [d.to_dict() for d in got] == [d.to_dict() for d in a.decisions]
    assert all(d.rule_version == "v3-same-cycle" for d in a.decisions)


# ---------------------------------------------------------------- RU の特徴量：複数のブロック
def test_D_adapt_takes_max_over_used_blocks():
    log = Log()
    log.task("m1")
    p = log.ask("全部書いて", F(h1=1))
    r = log.respond(code_block(PROG_A) + "\n\n" + code_block(PROG_B), p)
    log.paste_replace_all(PROG_A, r)
    log.type_at("int *p = &a;", "\n    *p = *p + 10;\n    if (*p > 5) {\n        printf(\"big\\n\");\n    }")
    submit(log)
    c = replay(log.events, V3).cycles[0]
    assert c.features["n_code_blocks"] == 2 and len(c.features["blocks"]) >= 1
    assert c.features["D_adapt"] == max(b["D_adapt"] for b in c.features["blocks"])
    assert c.features["D_block"] in [b["block"] for b in c.features["blocks"]]
    assert c.features["ai_tokens"] >= 1 and "used_blocks_by_origin" in c.features


# ---------------------------------------------------------------- 2026-12-24 追加の確認
def test_C_copy_denominator_counts_only_tokens_remaining_at_judgment():
    """貼り付けた後に削除したトークンは C_copy の分母・分子に入らない（判定の時点で残っているものだけ）。"""
    from engine.clex import lex
    log = Log()
    log.task("m1")
    p = log.ask("全部書いて", F(h1=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    keep = PROG_A.split("int main")[0]                    # main 関数を丸ごと削除する
    log.edit(len(keep), len(PROG_A) - len(keep), "")
    log.edit(len(keep), 0, "int x;\n")                    # 手で 1 行足す
    submit(log)
    c = replay(log.events, V3).cycles[0]
    remaining = keep + "int x;\n"
    n_left = len(lex(remaining).tokens)
    n_typed = len(lex("int x;").tokens)
    assert c.features["c_den"] == n_left                  # 削除した main のトークンは数えない
    assert c.features["c_num"] == n_left - n_typed
    assert c.features["C"] == round((n_left - n_typed) / n_left, 4)


def test_legacy_shadow_no_opportunity_for_submission_task_end_and_timeout():
    for end in ("submit", "next", "timeout"):
        log = Log()
        log.task("m1")
        full_code_cycle(log)
        if end == "submit":
            submit(log)
        elif end == "next":
            log.add("TASK_NEXT_REQUEST", {})
        else:
            log.add("TASK_END", {"reason": "timeout"})
        d = decs(log)[0]
        assert d.legacy_shadow == {"decision_cell": None, "support_type": None, "reason": "no_opportunity",
                                   "infeasible_support_type": None}, end


def test_response_rows_have_hs_question_and_hs_cycle_in_v3_and_keep_hs_now_in_v15():
    from server.analysis import response_rows
    log = Log()
    log.task("m1")
    p, r = full_code_cycle(log)
    p2 = log.ask("値渡しだから？", F(followup=1, h3=1))
    log.respond("そうです。", p2)
    submit(log)
    rows = response_rows("p01", "adaptive", replay(log.events, V3), log.events)
    assert [(x["hs_question"], x["hs_cycle"], x["followup"], x["hs_now"]) for x in rows] == \
        [("P", "C", False, None), ("C", "C", True, None)]
    old = response_rows("p01", "adaptive", replay(log.events, LEGACY), log.events)
    assert old[0]["hs_now"] == "P" and old[0]["hs_question"] is None     # v1.5 の記録は hs_now の意味のまま
