"""分析に備えた記録の追加（2026-12-01 決定）。

1 設問ごとの回答時間 / 2 質問紙のデータの質の設問 / 3 履修状況と対象条件 / 4 LLM 呼び出しごとの費用・トークン数 /
5 サンドボックスの待ち時間・実行時間 / 6 課題・測定具の版 / 8 書き換えた文面の質問特徴 / 9 支援ごとの必要性の評価。
いずれもエンジンの判定には影響しない（再生した判定が保存済みの DECISION と一致する）。
"""
import pytest

from engine.core import replay
from server.app import normalize_usage
from server.session import BadRequest, eligibility
from server_helpers import (OLD_RULE, F, PC_INFO, QUALITY_ANSWERS, TEST_PHASES, FakeSandbox, Script, make_app, start,
                            to_phase)
from test_server import active_cycle, events_of


# ---------------------------------------------------------------- 1 設問ごとの回答時間
def test_answer_timing_recorded_per_item_and_on_submit(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "adaptive", phase="pretest")
    tm = {"P1": {"first_input_client_t": 5000, "last_input_client_t": 7000, "changes": 2, "focus_ms": 2500,
                   "extra": 1},
          "nope": {"first_input_client_t": 1}, "P2": {"changes": "x"}}
    s.save_answers({"P1": 0}, final=False, timing=tm, shown_client_t=1000, page_id="page1")
    ans = events_of(app, s, "TEST_ANSWER")[-1].payload
    assert ans["timing"] == {"first_input_client_t": 5000, "last_input_client_t": 7000, "changes": 2, "focus_ms": 2500}
    s.save_answers({"P1": 0, "P2": 1}, final=True, timing=tm, shown_client_t=1000, page_id="page1")
    sub = events_of(app, s, "FORM_SUBMIT")[-1].payload
    assert sub["phase"] == "pretest" and sub["shown_client_t"] == 1000 and sub["page_id"] == "page1"
    assert set(sub["timing"]) == {"P1", "P2"}                     # 知らない設問は捨てる
    assert sub["timing"]["P2"]["changes"] is None                   # 型の違う値は None（0 にしない）
    assert events_of(app, s, "PHASE_END")[-1].payload["phase"] == "pretest"


# ---------------------------------------------------------------- 2 質問紙のデータの質
def test_questionnaire_quality_items(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "adaptive", phase="questionnaire")
    inst = s.state()["instrument"]
    ids = [it["id"] for it in inst["items"]]
    assert ids.index("q_attention") < ids.index("q_effort") < ids.index("q_data_use")   # 注意確認は途中、真剣さは最後
    note = next(it for it in inst["items"] if it["id"] == "n_honesty")
    assert note["type"] == "note" and "謝礼や成績には一切影響しません" in note["prompt"]
    assert ids.index("n_honesty") == ids.index("q_effort") - 1
    att = next(it for it in inst["items"] if it["id"] == "q_attention")
    assert "attention_check" not in att and "「3」" in att["prompt"]     # 期待値は画面に送らない
    with pytest.raises(BadRequest):
        s.save_answers({"n_honesty": 1}, final=False)                    # 前置きには回答できない
    eff = next(it for it in inst["items"] if it["id"] == "q_effort")
    assert (eff["min"], eff["max"], eff["required"]) == (1, 5, True)
    du = next(it for it in inst["items"] if it["id"] == "q_data_use")
    assert du["choices"] == ["はい", "いいえ、途中で真剣に取り組めなかった"]
    with pytest.raises(BadRequest):
        s.save_answers({"q_mental": 4, "q_frustration": 1, "q_support_burden": 1, "q_support_need": 1}, final=True)
    s.save_answers({"q_mental": 4, "q_frustration": 1, "q_support_burden": 1, "q_support_need": 1, "q_external_ai": 0,
                    **QUALITY_ANSWERS}, final=True)
    assert s.status == "done"


# ---------------------------------------------------------------- 3 履修状況と対象条件
BG_PHASES = TEST_PHASES[:2] + [{"id": "background", "kind": "questionnaire", "time_limit_s": None,
                                "instrument": "instruments/background.json"}] + TEST_PHASES[2:]


@pytest.mark.parametrize("answers,eligible", [
    ({"bg1": 0, "bg2": 0, "bg3": 0}, True),
    ({"bg1": 0, "bg2": 1, "bg3": 2}, False),       # ポインタを少し学んだことがある
    ({"bg1": 2, "bg2": 0, "bg3": 0}, False),       # 配列と関数を学んだか「わからない」
])
def test_background_eligibility_recorded_and_participation_continues(tmp_path, answers, eligible):
    app = make_app(tmp_path, Script(), server_overrides={"phases": BG_PHASES})
    p = app.create_participant(None, "adaptive")
    s = app.session(p["participant_id"])
    s.hello("page1", PC_INFO)
    s.consent(True)
    s.env_check(PC_INFO)
    assert s.phase()["id"] == "background"
    with pytest.raises(BadRequest):
        s.save_answers({"bg1": 0}, final=True)                          # 3 問とも必須
    s.save_answers(answers, final=True)
    el = events_of(app, s, "ELIGIBILITY")[-1].payload
    assert el["eligible"] is eligible and el["answers"] == {"bg1": answers["bg1"], "bg2": answers["bg2"]}
    assert s.phase()["id"] == "intro"                                    # 条件に合わなくても続けられる


def test_eligibility_unknown_when_unanswered():
    rule = {"all": [{"item": "bg1", "in": [0]}, {"item": "bg2", "in": [0]}]}
    assert eligibility(rule, {"bg1": 0})["eligible"] is None


def test_production_flow_has_background_after_envcheck():
    from server.settings import DEFAULT_SERVER_CONFIG as D
    ids = [p["id"] for p in D["phases"]]
    # 2026-12-15：事前テストを導入の練習の前に移した（介入前の力を測るため）
    assert ids == ["consent", "envcheck", "background", "pretest", "intro", "main", "post", "posttest", "questionnaire"]


# ---------------------------------------------------------------- 4 LLM 呼び出しごとの費用
def test_normalize_usage_formats():
    chat = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120,
            "prompt_tokens_details": {"cached_tokens": 64}, "completion_tokens_details": {"reasoning_tokens": 8}}
    assert normalize_usage(chat) == {"input": 100, "output": 20, "cached_input": 64, "reasoning": 8, "total": 120}
    resp = {"input_tokens": 50, "output_tokens": 5, "output_tokens_details": {"reasoning_tokens": 0}}
    assert normalize_usage(resp) == {"input": 50, "output": 5, "cached_input": None, "reasoning": 0, "total": 55}
    assert normalize_usage(None)["input"] is None


def test_llm_call_records_cost_price_and_tokens(tmp_path):
    app = make_app(tmp_path, Script())
    d = app.llm_cost_detail("gpt-6-luna", {"prompt_tokens": 1_000_000, "completion_tokens": 2_000_000})
    assert d["cost_usd"] == pytest.approx(0.1 + 1.0) and d["price_usd_per_mtok"] == [0.1, 0.5]
    assert d["price_source"] == "table" and d["tokens"]["input"] == 1_000_000
    s = start(app, "adaptive")
    s.submit_prompt("q1")
    for c in events_of(app, s, "LLM_CALL"):
        p = c.payload
        assert {"cost_usd", "price_usd_per_mtok", "price_source", "tokens", "latency_ms", "model"} <= set(p)
        assert p["price_source"] == "none" and p["cost_usd"] == 0.0     # 台本の LLM（model=scripted）は 0


def test_recorded_cost_is_used_when_counting(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "adaptive")
    before = s.cost_usd
    s.emit("LLM_CALL", {"purpose": "chat", "model": "gpt-6-luna", "usage": {"prompt_tokens": 1_000_000},
                        "cost_usd": 0.25})
    assert s.cost_usd == pytest.approx(before + 0.25)                    # 料金表ではなく記録時の値で数える
    s.emit("LLM_CALL", {"purpose": "features_revised", "model": "gpt-6-luna", "usage": {}, "cost_usd": 1.0})
    assert s.cost_usd == pytest.approx(before + 0.25) and s.shadow_cost_usd == pytest.approx(1.0)


# ---------------------------------------------------------------- 5 サンドボックスの時間 / 6 版
def test_sandbox_times_and_versions_recorded(tmp_path):
    app = make_app(tmp_path, Script(), sandbox=FakeSandbox())
    s = start(app, "adaptive")
    s.run_code(s.engine.doc.text, "3 5\n")
    s.task_submit(s.engine.doc.text)
    for typ in ("COMPILE", "RUN", "TASK_SUBMIT"):
        p = events_of(app, s, typ)[-1].payload
        assert "wait_ms" in p and "run_ms" in p, typ
    ts = events_of(app, s, "TASK_START")[-1].payload
    assert ts["task_version"] == app.task_by_id["main_swap"].version and len(ts["task_version"]) == 12
    ps = {e.payload["phase"]: e.payload for e in events_of(app, s, "PHASE_START")}
    assert ps["pretest"]["instrument_version"] == app.instruments["instruments/pretest.json"]["version"]
    assert ps["consent"]["doc_version"] == app.docs["instruments/consent.md"]["version"]
    assert ps["main"]["task_versions"]["main_swap"] == ts["task_version"]


# ---------------------------------------------------------------- 8 書き換えた文面の質問特徴
def _pa(tmp_path, mode):
    script = Script()
    app = make_app(tmp_path, script, engine_cfg=OLD_RULE)
    s = start(app, "adaptive")
    active_cycle(s, "q1", F(), script)
    active_cycle(s, "q2", F(), script)
    script.features["q3"] = F()
    script.features["q3\nswap の引数の書き方が知りたい"] = F(h2=1)
    sup = s.submit_prompt("q3")["state"]["support"]
    sentence = "swap の引数の書き方が知りたい" if mode == "appended" else ""
    s.clarify_submit(sup["opportunity_id"], 0, sentence, mode)
    return app, s


def test_revised_prompt_features_recorded_but_not_used(tmp_path):
    app, s = _pa(tmp_path, "appended")
    rev = events_of(app, s, "PROMPT_FEATURES_REVISED")
    assert len(rev) == 1 and rev[0].payload["features"]["h2"] == 1
    draft = events_of(app, s, "PROMPT_DRAFT_SUBMIT")[-1]
    assert rev[0].payload["prompt_event_id"] == draft.event_id
    call = next(e for e in events_of(app, s, "LLM_CALL") if e.event_id == rev[0].payload["llm_call_id"])
    assert call.payload["purpose"] == "features_revised"
    assert "swap の引数の書き方が知りたい" in call.payload["messages"][-1]["content"]
    # 判定は原文（h2=0 → Passive）のまま。再生しても保存済みの判定と同じ
    s.force_next_phase()
    assert s.engine.cycles[-1].hs == "Passive"
    eng = replay(app.store.events(s.pid), app.engine_cfg)
    assert [d.to_dict() for d in eng.decisions] == [e.payload for e in events_of(app, s, "DECISION")]


@pytest.mark.parametrize("mode", ["original", "skipped"])
def test_no_revised_features_without_rewrite(tmp_path, mode):
    app, s = _pa(tmp_path, mode)
    assert events_of(app, s, "PROMPT_FEATURES_REVISED") == []


# ---------------------------------------------------------------- 9 支援ごとの必要性の評価
def test_necessity_rating_settings_sent_to_both_groups(tmp_path):
    app = make_app(tmp_path, Script())
    a = start(app, "adaptive").state()["settings"]["necessity_rating"]
    u = start(app, "uniform").state()["settings"]["necessity_rating"]
    assert a == u and a["choices"] == ["全く必要なかった", "あまり必要なかった", "やや必要だった", "とても必要だった"]
    assert a["prompt"] == "この問題は、いまのあなたにとって必要だったと思いますか。"


def test_necessity_rating_not_asked_on_skip(tmp_path):
    from test_server import SELF_EXPLAIN, passive_cycle
    script = Script()
    script.support = lambda sysmsg, msgs: SELF_EXPLAIN
    app = make_app(tmp_path, script, engine_cfg=OLD_RULE)
    s = start(app, "adaptive")
    passive_cycle(s, "q1", F(h2=1), script)
    passive_cycle(s, "q2", F(h2=1), script)
    script.features["q3"] = F(h2=1)
    opp = s.submit_prompt("q3")["state"]["support"]["opportunity_id"]
    s.support_end(opp, "skipped", skip_reason=0)
    assert events_of(app, s, "SUPPORT_RATING") == []
    assert events_of(app, s, "SUPPORT_END")[-1].payload["reason"] == "skipped"


def test_necessity_rating_rejects_bad_values(tmp_path):
    from test_server import SELF_EXPLAIN, passive_cycle
    import json
    script = Script()
    script.support = lambda sysmsg, msgs: SELF_EXPLAIN
    script.grade = lambda u: json.dumps({"criteria": [{"index": 0, "met": 1, "evidence": "a"},
                                                      {"index": 1, "met": 1, "evidence": "b"}], "feedback": ""})
    app = make_app(tmp_path, script, engine_cfg=OLD_RULE)
    s = start(app, "adaptive")
    passive_cycle(s, "q1", F(h2=1), script)
    passive_cycle(s, "q2", F(h2=1), script)
    script.features["q3"] = F(h2=1)
    opp = s.submit_prompt("q3")["state"]["support"]["opportunity_id"]
    s.support_answer(opp, "答え")
    for bad in (None, 4, -1, True, "2"):
        with pytest.raises(BadRequest):
            s.support_end(opp, "completed", bad)
    s.support_end(opp, "completed", 3, 800)
    types = [e.type for e in events_of(app, s)]
    assert types.index("SUPPORT_RATING") == types.index("SUPPORT_END") - 1
    r = events_of(app, s, "SUPPORT_RATING")[-1]
    assert r.in_support and r.payload["rating"] == 4 and r.payload["scale_max"] == 4
    # 評価は判定に影響しない
    eng = replay(app.store.events(s.pid), app.engine_cfg)
    assert [d.to_dict() for d in eng.decisions] == [e.payload for e in events_of(app, s, "DECISION")]


def test_rating_can_be_disabled(tmp_path):
    from server.settings import make_server_config
    cfg = make_server_config({"support": {**make_server_config()["support"], "necessity_rating": None}})
    assert cfg["support"]["necessity_rating"] is None


def test_to_phase_helper_unchanged():
    assert callable(to_phase)
