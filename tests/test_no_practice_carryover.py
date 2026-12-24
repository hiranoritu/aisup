"""v1.5-dev.7（2026-12-22）：練習の最後のサイクルを主課題の判定に使うのをやめる。

- 主課題の最初の新しい質問は、練習にサイクルがあってもなくても first_in_phase（判定しない）
- n−1 として参照するのは同じフェーズのサイクルだけ（prev_cycle_source は same_phase か、n−1 がなければ None）
- 練習の終了時のサイクルの確定と RU の記録は分析用に残す（判定には使わない）
- 支援の直後も判定する・演習問題ごとに支援は 1 回まで（cap_reached）は v1.5-dev.5 のまま
"""
import pytest

from engine import make_config, replay
from engine.config import config_for_rule_version
from engine.core import Engine
from engine.events import ordered

from builder import LEGACY, PROG_A, F, Log, code_block

NEW = LEGACY      # 2026-12-24：v1.5 の動き（v3-same-cycle の前）を確かめるテスト
DEV6 = config_for_rule_version("v1.5-dev.6")


def answer_task(log, tid, support=None, opp=""):
    log.task(tid)
    p = log.ask(f"{tid} の答えを教えて", F())
    r = log.respond(code_block(PROG_A), p)
    if support:
        log.support(support, opp)
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.end_task()


def with_practice(log, use_ai=True):
    log.task("i1", phase="intro")
    if use_ai:
        log.cycle_passive_adopt(F(h2=1))          # 練習の最後のサイクル：RU=P
    log.end_task()


def main_decisions(eng):
    return [d for d in eng.decisions if d.phase_name == "main"]


@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_practice_with_ai_first_main_question_is_first_in_phase(group):
    log = Log(group=group)
    with_practice(log, use_ai=True)
    answer_task(log, "m1")
    eng = replay(log.events, NEW)
    assert eng.cycles[0].phase == "intro" and eng.cycles[0].ru == "Passive"    # 確定と RU の記録は残る
    d = main_decisions(eng)[0]
    assert (d.outcome, d.reason, d.support_type, d.prev_cycle_id, d.prev_cycle_source, d.ru_prev) == \
        ("not_eligible", "first_in_phase", None, None, None, None)
    # dev.6 の再生では引き継いでいた
    assert main_decisions(replay(log.events, DEV6))[0].prev_cycle_source == "practice_carryover"


@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_second_main_question_uses_first_main_cycle(group):
    log = Log(group=group)
    with_practice(log, use_ai=True)
    answer_task(log, "m1")
    answer_task(log, "m2", "decompose" if group == "adaptive" else "trace_predict", "o3")
    eng = replay(log.events, NEW)
    d1, d2 = main_decisions(eng)
    m1_cycle = next(c for c in eng.cycles if c.task_id == "m1")
    assert d1.reason == "first_in_phase"
    assert (d2.prev_cycle_id, d2.prev_cycle_source, d2.ru_prev, d2.decision_cell) == \
        (m1_cycle.cycle_id, "same_phase", "P", "P-P")
    if group == "adaptive":
        assert (d2.outcome, d2.reason, d2.support_type) == ("support", "candidate", "decompose")
    else:
        assert (d2.support_type, d2.reason, d2.shadow_support_type) == ("trace_predict", "uniform", "decompose")


def test_practice_without_ai_first_main_question_is_first_in_phase():
    log = Log()
    with_practice(log, use_ai=False)
    answer_task(log, "m1")
    d = main_decisions(replay(log.events, NEW))[0]
    assert (d.reason, d.prev_cycle_id, d.prev_cycle_source) == ("first_in_phase", None, None)


def test_prev_cycle_is_always_from_the_same_phase():
    """どの判定でも、n−1 のサイクルは判定するフェーズと同じフェーズのもの。"""
    log = Log()
    with_practice(log, use_ai=True)
    for i, tid in enumerate(("m1", "m2", "m3"), start=2):
        answer_task(log, tid, "decompose" if i > 2 else None, f"o{i}")
    log.task("p1", phase="post")
    log.cycle_passive_adopt(F(h2=1))
    log.ask("後半の質問", F())
    eng = replay(log.events, NEW)
    phase_of = {c.cycle_id: c.phase for c in eng.cycles}
    for d in eng.decisions:
        if d.prev_cycle_id is not None:
            assert phase_of[d.prev_cycle_id] == d.phase_name, d
            assert d.prev_cycle_source == "same_phase"
        else:
            assert d.prev_cycle_source is None
    assert NEW["policy"]["prev_cycle_carryover"] == {}


def test_replay_is_deterministic():
    log = Log()
    with_practice(log, use_ai=True)
    answer_task(log, "m1")
    answer_task(log, "m2", "decompose", "o3")
    a, b = replay(log.events, NEW), replay(log.events, NEW)
    assert [d.to_dict() for d in a.decisions] == [d.to_dict() for d in b.decisions]
    live = Engine(NEW)
    got = [d for ev in ordered(log.events) if (d := live.ingest(ev)) is not None]
    assert [d.to_dict() for d in got] == [d.to_dict() for d in a.decisions]
    assert [(d.phase_name, d.reason) for d in a.decisions] == \
        [("intro", "support_disabled_phase"), ("main", "first_in_phase"), ("main", "candidate")]


def test_consecutive_and_cap_rules_are_kept():
    pol = NEW["policy"]
    assert (pol["exclude_prev_intervened"], pol["max_supports_per_task"]) == (False, 1)
    assert NEW["rule_version"] >= "v1.5-dev.7" and NEW["policy"]["prev_cycle_carryover"] == {}


def test_server_first_main_question_after_practice_gets_no_support(tmp_path):
    from server.timeline import compare_decisions
    from server_helpers import Script, make_app, start, to_phase
    from test_server import events_of, passive_cycle
    script = Script()
    app = make_app(tmp_path, script)
    s = start(app, "adaptive", phase="intro")
    passive_cycle(s, "練習の質問", F(h2=1), script)
    to_phase(s, "main")
    script.features["主課題の答えを教えて"] = F()
    r = s.submit_prompt("主課題の答えを教えて")
    assert r["state"]["support"] is None
    dec = events_of(app, s, "DECISION")[-1].payload
    assert (dec["reason"], dec["prev_cycle_id"], dec["prev_cycle_source"]) == ("first_in_phase", None, None)
    assert dec["rule_version"] == NEW["rule_version"]
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]


def test_old_records_with_practice_carryover_do_not_break_tables():
    """dev.6 の設定で記録された（practice_carryover を含む）ログも、今の設定で書き出せる。"""
    from engine.export import _DECISION_COLS
    log = Log(); with_practice(log, use_ai=True); answer_task(log, "m1", "decompose", "o2")
    old = replay(log.events, DEV6)
    assert main_decisions(old)[0].prev_cycle_source == "practice_carryover"
    row = {k: main_decisions(old)[0].to_dict().get(k) for k in _DECISION_COLS}
    assert row["prev_cycle_source"] == "practice_carryover"
    new = replay(log.events, NEW)                       # 同じログを今の規則で再生しても壊れない
    assert main_decisions(new)[0].reason == "first_in_phase"
