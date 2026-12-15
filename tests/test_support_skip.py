"""sp-2（2026-12-15）作業A：スキップは 30 秒たってから・理由を必ず選ぶ・形だけの解答の印。"""
import json

import pytest

from server.session import BadRequest, low_engagement
from server_helpers import F, Script, cev, make_app, start
from test_server import events_of, passive_cycle

GRADE = json.dumps({"criteria": [{"index": 0, "met": 1, "evidence": "アドレス"}, {"index": 1, "met": 0, "evidence": ""},
                                 {"index": 2, "met": 0, "evidence": ""}], "feedback": "もう少し"})
SP2 = {"support": {"support_generation": "rule", "skip_min_seconds": 30}}


class ManualClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def with_support(tmp_path, group="uniform"):
    """主課題で q1（フェーズ最初）→ q2 で支援が出るところまで進める。一律群は動作予測（選択式）、適応群は自己説明。"""
    clock = ManualClock()
    script = Script()
    script.grade = lambda u: GRADE
    app = make_app(tmp_path, script, server_overrides=SP2, clock=clock)
    s = start(app, group)
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    assert s.support is not None
    return app, s, clock


def test_skip_before_30_seconds_is_rejected_and_recorded(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp, t0 = s.support["opportunity_id"], s.support["shown_t"]
    clock.t = t0 + 29
    with pytest.raises(BadRequest, match="skip_rejected_early"):
        s.support_end(opp, "skipped", skip_reason=0)
    rej = events_of(app, s, "SUPPORT_SKIP_REJECTED")
    assert len(rej) == 1 and rej[0].payload["reason"] == "skip_rejected_early" and rej[0].payload["elapsed_s"] == 29
    assert s.support is not None                                   # 支援は続いている
    clock.t = t0 + 30
    s.support_end(opp, "skipped", skip_reason=1)
    end = events_of(app, s, "SUPPORT_END")[-1].payload
    assert end["reason"] == "skipped" and end["skip_reason"] == "時間を使いたくない" and end["skip_reason_index"] == 1
    assert s.support is None


def test_skip_requires_a_reason(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    clock.t = s.support["shown_t"] + 31
    for bad in (None, 3, True, "0"):
        with pytest.raises(BadRequest, match="skip_reason"):
            s.support_end(opp, "skipped", skip_reason=bad)
    assert s.support is not None
    s.support_end(opp, "skipped", skip_reason=2)
    assert events_of(app, s, "SUPPORT_END")[-1].payload["skip_reason"] == "問題の意味が分からない"


def test_back_from_reason_screen_returns_to_support(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    clock.t = s.support["shown_t"] + 40
    s.support_skip_dialog(opp, "open")
    s.support_skip_dialog(opp, "back")
    acts = [e.payload["action"] for e in events_of(app, s, "SUPPORT_SKIP_DIALOG")]
    assert acts == ["open", "back"]
    assert s.state()["support"]["opportunity_id"] == opp
    r = s.support_answer(opp, 0)                                   # 支援に戻って解答できる
    assert "result" in r


def test_skip_wait_is_sent_to_the_page(tmp_path):
    _, s, _ = with_support(tmp_path)
    st = s.state()
    assert st["settings"]["skip_min_seconds"] == 30 and len(st["settings"]["skip_reasons"]) == 3
    assert st["support"]["skip_after_t"] == pytest.approx(s.support["shown_t"] + 30)


@pytest.mark.parametrize("after, flag", [(5, 1), (10, 0)])
def test_choice_answer_speed_marks_low_engagement(tmp_path, after, flag):
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    clock.t = s.support["shown_t"] + after
    s.support_answer(opp, 0)
    p = events_of(app, s, "SUPPORT_ANSWER")[-1].payload
    assert p["low_engagement"] == flag
    assert p["low_engagement_conditions"] == (["choice_fast"] if flag else [])
    assert p["response_s"] == pytest.approx(after, abs=0.01) and p["hidden_s"] == 0


def test_retry_is_timed_from_the_hint(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    key = s.support["key"]["answer_index"]
    wrong = (key + 1) % len(s.support["public"]["choices"])
    clock.t = s.support["shown_t"] + 20
    s.support_answer(opp, wrong)
    clock.t += 30
    s.support_hint(opp)
    clock.t += 3                                                   # ヒントを見てから 3 秒で再挑戦
    s.support_answer(opp, key)
    ans = [e.payload for e in events_of(app, s, "SUPPORT_ANSWER")]
    assert [a["low_engagement"] for a in ans] == [0, 1]
    assert ans[1]["response_s"] == pytest.approx(3, abs=0.01)


def test_hidden_tab_time_is_subtracted(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp, t0 = s.support["opportunity_id"], s.support["shown_t"]
    clock.t = t0 + 2
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": True, "reason": "hidden"}}])
    clock.t = t0 + 22
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": False, "reason": "visible"}}])
    clock.t = t0 + 25                                              # 表示から 25 秒、そのうち 20 秒は非表示
    s.support_answer(opp, 0)
    p = events_of(app, s, "SUPPORT_ANSWER")[-1].payload
    assert p["hidden_s"] == pytest.approx(20, abs=0.01)
    assert p["response_s"] == pytest.approx(5, abs=0.02) and p["low_engagement"] == 1


def test_short_text_answer_is_low_engagement(tmp_path):
    app, s, clock = with_support(tmp_path, group="adaptive")
    assert s.support["support_type"] == "self_explain"
    opp = s.support["opportunity_id"]
    clock.t = s.support["shown_t"] + 60
    s.support_answer(opp, "アドレスを渡す。")                       # 8 文字
    p = events_of(app, s, "SUPPORT_ANSWER")[-1].payload
    assert p["answer_chars"] == 8 and p["low_engagement"] == 1 and p["low_engagement_conditions"] == ["text_short"]
    # 観点ごとの判定と根拠の箇所が記録される（人手の確認用）
    crit = p["result"]["criteria"]
    assert [c["id"] for c in crit] == s.support["key"]["rubric_ids"] and crit[0]["evidence"] == "アドレス"


def test_low_engagement_rules():
    cfg = {"choice_min_s": 8, "text_min_chars": 10, "text_min_s": 15, "code_min_changed_tokens": 5}
    assert low_engagement("text", "p は a のアドレスを持っていて *p で値を書き換える", 20, 0, "", cfg)["low_engagement"] == 0
    assert low_engagement("text", "p は a のアドレスを持っていて *p で値を書き換える", 10, 0, "", cfg)[
        "low_engagement_conditions"] == ["text_fast"]
    starter = "int f(int *a) {\n    /* ここに書く */\n    return 0;\n}"
    few = low_engagement("code", "int f(int *a) {\n    return 1;\n}", 99, 0, starter, cfg)
    many = low_engagement("code", "int f(int *a) {\n    *a = *a + 1;\n    return *a;\n}", 99, 0, starter, cfg)
    assert few["low_engagement"] == 1 and few["changed_tokens"] < 5
    assert many["low_engagement"] == 0 and many["changed_tokens"] >= 5


def test_clarify_question_keeps_its_own_skip(tmp_path):
    """質問の具体化は「元のまま送る」を選べる形式なので、30 秒の待ちと理由の選択はかけない。"""
    from test_server import active_cycle
    clock = ManualClock()
    script = Script()
    app = make_app(tmp_path, script, server_overrides=SP2, clock=clock)
    s = start(app, "adaptive")
    active_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F()                                    # 曖昧な質問 → P-A
    s.submit_prompt("q2")
    if s.support is None or s.support["support_type"] != "clarify_question":
        pytest.skip("この台本では P-A にならない")
    s.clarify_submit(s.support["opportunity_id"], None, "", "skipped")
    assert not events_of(app, s, "SUPPORT_SKIP_REJECTED")


def test_summary_table_counts_skips_and_low_engagement(tmp_path):
    from server.analysis import summarize_supports
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    clock.t = s.support["shown_t"] + 3
    with pytest.raises(BadRequest):
        s.support_end(opp, "skipped", skip_reason=0)
    s.support_answer(opp, 0)
    clock.t += 40
    if s.support is not None:
        s.support_end(opp, "skipped", skip_reason=0) if not s.support["done"] else None
    cols, rows = app.analysis_tables()["supports"]
    r = [x for x in rows if x["opportunity_id"] == opp][0]
    assert r["skip_rejected_early"] == 1 and r["low_engagement_answers"] == 1 and r["source"] in ("fallback",
                                                                                                    "learner_program",
                                                                                                    "ai_response")
    summ = summarize_supports(rows)
    mine = [x for x in summ if x["participant_id"] == s.pid and x["support_type"] == "trace_predict"][0]
    allg = [x for x in summ if x["participant_id"] == "ALL" and x["support_type"] == "trace_predict"][0]
    assert mine["skip_rejected_early"] == 1 and mine["low_engagement_rate"] == 1.0 and allg["shown"] >= 1
    assert mine[f"source_{r['source']}_ratio"] == 1.0
