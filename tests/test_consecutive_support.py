"""v1.5-dev.5（2026-12-17）：連続して介入できるようにする。

- 支援を出したサイクルの直後の質問を除外しない（prev_intervened をやめる）
- 演習問題ごとの支援の上限を 1 回にする（cap_reached。数えるのは SUPPORT_SHOWN。質問の明確化を含み、実施不能は含まない）
- 主課題（main）の最初の質問は、練習（intro）の最後のサイクルの RU を RU(n−1) に使う（prev_cycle_source=practice_carryover）
  → v1.5-dev.7（2026-12-22）でやめた。引き継ぎのテストは dev.6 の設定（DEV6）での再生として残す。
    dev.7 の動きは tests/test_no_practice_carryover.py。上限・支援の直後のテストは、主課題の別の課題で 1 問目を済ませて作る

どれも両群に同じく当てはめる。期待値は適応群のもの。一律群では介入するところで毎回 Trace-and-Predict。
"""
import pytest

from engine import make_config, replay
from engine.config import config_for_rule_version
from engine.core import Engine
from engine.events import ordered

from builder import LEGACY, PROG_A, F, Log, code_block

NEW = LEGACY      # 2026-12-24：v1.5 の動き（v3-same-cycle の前）を確かめるテスト
DEV4 = config_for_rule_version("v1.5-dev.4")
DEV6 = config_for_rule_version("v1.5-dev.6")     # 練習からの引き継ぎがある最後の版
MAIN = ["m1", "m2", "m3", "m4"]


def sup(group, adaptive_type="decompose"):
    return adaptive_type if group == "adaptive" else "trace_predict"


def main_task_answer_seeking(log, tid, support_type=None, opp=""):
    """主課題の 1 課題：答えを求める質問（HS=P）→ AI のコード → （支援）→ そのまま貼って実行 → 課題終了。"""
    log.task(tid)
    p = log.ask(f"{tid} の答えを教えて", F())
    r = log.respond(code_block(PROG_A), p)
    if support_type:
        log.support(support_type, opp)
    log.paste_replace_all(PROG_A, r)
    log.run("")
    log.end_task()


def practice(log, kind="passive"):
    log.task("i1", phase="intro")
    if kind == "passive":
        log.cycle_passive_adopt(F(h2=1))          # RU=P
    elif kind == "active":
        log.cycle_active_modify(F(h2=1))          # RU=A（明確な変更 D）
    elif kind == "unknown":
        p = log.ask("質問", F(h2=1))
        log.respond("ポインタはアドレスを保持する変数です。", p)   # コードのない回答 → RU=Unknown
        log.run("")
    log.end_task()


def main_warmup(log, kind="passive"):
    """主課題の別の課題（m0）で 1 問目（first_in_phase）を済ませ、そのサイクルを n−1 にする（v1.5-dev.7）。"""
    log.task("m0")
    if kind == "passive":
        log.cycle_passive_adopt(F(h2=1))          # RU=P
    else:
        log.cycle_active_modify(F(h2=1))          # RU=A（明確な変更 D）
    log.end_task()


def check_uniform(da, du):
    """判定の機会と理由は両群で同じ。一律群は介入するところで毎回 trace_predict。"""
    assert [(d.eligible, d.reason if not d.eligible else "") for d in da] == \
        [(d.eligible, d.reason if not d.eligible else "") for d in du]
    for x, y in zip(da, du):
        assert y.prev_cycle_source == x.prev_cycle_source and y.prev_supported == x.prev_supported
        if y.eligible:
            assert (y.support_type, y.timing, y.reason) == ("trace_predict", "post_response", "uniform")


# ---------------------------------------------------------------- 練習で AI を使わない → 1問目だけ判定しない
@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_no_practice_ai_first_not_eligible_then_every_task(group):
    log = Log(group=group)
    log.task("i1", phase="intro")
    log.end_task()
    main_task_answer_seeking(log, "m1")
    for i, tid in enumerate(MAIN[1:], start=2):
        main_task_answer_seeking(log, tid, sup(group), f"o{i}")
    ds = [d for d in replay(log.events, NEW).decisions if d.phase_name == "main"]
    assert (ds[0].outcome, ds[0].reason, ds[0].prev_cycle_source) == ("not_eligible", "first_in_phase", None)
    for d in ds[1:]:
        assert d.outcome == "support" and d.support_type == sup(group) and d.prev_cycle_source == "same_phase"
        if group == "adaptive":
            assert (d.decision_cell, d.reason) == ("P-P", "candidate")
    # dev.4 の規則では 3 問目が prev_intervened で出ない（変更の理由）
    old = [d for d in replay(log.events, DEV4).decisions if d.phase_name == "main"]
    assert [d.reason for d in old][2] == "prev_intervened"


def test_no_practice_ai_uniform_matches_adaptive_opportunities():
    logs = {}
    for g in ("adaptive", "uniform"):
        log = Log(group=g); log.task("i1", phase="intro"); log.end_task()
        main_task_answer_seeking(log, "m1")
        for i, tid in enumerate(MAIN[1:], start=2):
            main_task_answer_seeking(log, tid, sup(g), f"o{i}")
        logs[g] = replay(log.events, NEW).decisions
    check_uniform(logs["adaptive"], logs["uniform"])


# ---------------------------------------------------------------- 練習の最後のサイクル RU=P → 1問目から介入
@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_practice_carryover_supports_from_first_question(group):
    # dev.6 の再生（dev.7 では引き継がない）
    log = Log(group=group)
    practice(log, "passive")
    for i, tid in enumerate(MAIN, start=2):
        main_task_answer_seeking(log, tid, sup(group), f"o{i}")
    eng = replay(log.events, DEV6)
    ds = [d for d in eng.decisions if d.phase_name == "main"]
    assert len(ds) == 4
    assert (ds[0].prev_cycle_id, ds[0].prev_cycle_source, ds[0].ru_prev) == ("c1", "practice_carryover", "P")
    assert eng.cycles[0].phase == "intro" and eng.cycles[0].close_reason == "task_end"
    assert all(d.outcome == "support" and d.support_type == sup(group) for d in ds)
    assert [d.prev_cycle_source for d in ds] == ["practice_carryover"] + ["same_phase"] * 3
    if group == "adaptive":
        assert all(d.decision_cell == "P-P" for d in ds)
    else:
        assert ds[0].shadow_support_type == "decompose"


def test_practice_carryover_uniform_matches_adaptive_opportunities():
    # dev.6 の再生（dev.7 では引き継がない）
    out = {}
    for g in ("adaptive", "uniform"):
        log = Log(group=g); practice(log, "passive")
        for i, tid in enumerate(MAIN, start=2):
            main_task_answer_seeking(log, tid, sup(g), f"o{i}")
        out[g] = replay(log.events, DEV6).decisions
    check_uniform(out["adaptive"], out["uniform"])


def test_practice_decisions_themselves_stay_not_eligible():
    log = Log(); practice(log, "passive")
    d = replay(log.events, NEW).decisions[0]
    assert (d.phase_name, d.reason) == ("intro", "support_disabled_phase")


# ---------------------------------------------------------------- 練習の最後のサイクルの RU が保留
def test_practice_carryover_unknown_ru_is_pending():
    # dev.6 の再生（dev.7 では引き継がない）
    log = Log(); practice(log, "unknown")
    log.task("m1"); log.ask("1", F())
    d = replay(log.events, DEV6).decisions[-1]
    assert (d.prev_cycle_source, d.ru_prev, d.decision_cell) == ("practice_carryover", "Unknown", "Pending")
    assert (d.outcome, d.reason, d.support_type) == ("no_intervention", "pending_ru", None)


def test_practice_client_gap_at_close_makes_carryover_pending():
    """（dev.6 の再生）練習の最後のサイクルに記録の欠落があれば、確定時に RU は保留（従来どおり）→ 主課題の1問目も保留。"""
    log = Log()
    log.task("i1", phase="intro")
    p = log.ask("質問", F(h2=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    log.add("CLIENT_GAP", {"from_seq": 5, "to_seq": 7})
    log.run("")
    log.end_task()
    log.task("m1"); log.ask("1", F())
    eng = replay(log.events, DEV6)
    assert eng.cycles[0].ru == "Unknown"
    d = eng.decisions[-1]
    assert (d.prev_cycle_source, d.reason, d.support_type) == ("practice_carryover", "pending_ru", None)


def test_practice_cycle_closed_by_phase_end_only():
    """（dev.6 の再生）練習が時間切れで PHASE_END だけが来ても、開いているサイクルを確定して RU を計算し、引き継ぐ。"""
    log = Log()
    log.task("i1", phase="intro")
    log.cycle_passive_adopt(F(h2=1))
    log.add("PHASE_END", {"phase": "intro", "reason": "timeout"})
    log.task("m1"); log.ask("1", F())
    eng = replay(log.events, DEV6)
    assert (eng.cycles[0].close_reason, eng.cycles[0].ru) == ("phase_end", "Passive")
    d = eng.decisions[-1]
    assert (d.prev_cycle_id, d.prev_cycle_source, d.support_type) == ("c1", "practice_carryover", "decompose")


def test_carryover_is_only_from_practice_to_main():
    """後続演習（post）は支援を出さない段階なので、主課題からは引き継がない。"""
    assert DEV6["policy"]["prev_cycle_carryover"] == {"main": "intro"}
    assert NEW["policy"]["prev_cycle_carryover"] == {}                  # dev.7 では引き継がない
    log = Log(); log.task("m1"); log.cycle_passive_adopt(F(h2=1)); log.end_task()
    log.task("p1", phase="post"); log.ask("1", F())
    d = replay(log.events, DEV6).decisions[-1]
    assert (d.reason, d.prev_cycle_id, d.prev_cycle_source) == ("support_disabled_phase", None, None)


# ---------------------------------------------------------------- 同じ演習問題での上限
@pytest.mark.parametrize("group", ["adaptive", "uniform"])
def test_same_task_second_answer_seeking_is_cap_reached(group):
    log = Log(group=group); main_warmup(log, "passive")
    log.task("m1")
    p = log.ask("答えを教えて", F())
    r = log.respond(code_block(PROG_A), p)
    log.support(sup(group), "o2")
    log.paste_replace_all(PROG_A, r); log.run("")
    log.ask("次の答えも教えて", F())
    d1, d2 = replay(log.events, NEW).decisions[1:]
    assert d1.outcome == "support" and d1.support_type == sup(group)
    assert (d2.outcome, d2.reason, d2.support_type, d2.prev_supported) == ("not_eligible", "cap_reached", None, 1)
    assert d2.decision_cell == "P-P"                     # 判定状態は記録する


def test_cap_counts_only_shown_supports_no_intervention_first():
    """1回目が介入しない（A-A）なら、同じ課題の 2 回目（P-P）は介入する。"""
    log = Log(); main_warmup(log, "active")              # RU=A
    log.task("m1")
    log.cycle_passive_adopt(F(h2=1))                     # HS=A × RU=A → A-A（非候補）。このサイクルは RU=P
    log.ask("答えを教えて", F())                          # HS=P × RU=P → P-P
    d1, d2 = replay(log.events, NEW).decisions[1:]
    assert (d1.decision_cell, d1.outcome) == ("A-A", "no_intervention")
    assert (d2.decision_cell, d2.outcome, d2.support_type, d2.prev_cycle_source) == \
        ("P-P", "support", "decompose", "same_phase")


def test_infeasible_does_not_count_toward_cap():
    log = Log(); main_warmup(log, "passive")
    log.task("m1")
    p = log.ask("答えを教えて", F())                      # P-P → 分解を選ぶが組み立てに失敗
    r = log.respond(code_block(PROG_A), p)
    log.infeasible("o2")
    log.paste_replace_all(PROG_A, r); log.run("")
    log.ask("もう一度", F())
    d1, d2 = replay(log.events, NEW).decisions[1:]
    assert d1.support_type == "decompose"
    assert (d2.eligible, d2.reason, d2.support_type, d2.prev_supported) == (True, "candidate", "decompose", 0)


def test_clarify_question_counts_toward_cap():
    log = Log(); main_warmup(log, "active")              # RU=A（明確な変更）
    log.task("m1")
    p = log.ask("答えを教えて", F())                      # HS=P × RU=A → P-A：送信前に質問の明確化
    log.support("clarify_question", "o2")
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r); log.run("")
    log.ask("別の質問", F())
    d1, d2 = replay(log.events, NEW).decisions[1:]
    assert (d1.decision_cell, d1.support_type, d1.timing) == ("P-A", "clarify_question", "pre_send")
    assert (d2.outcome, d2.reason) == ("not_eligible", "cap_reached")


def test_after_supported_cycle_is_judged_with_prev_supported():
    log = Log(); main_warmup(log, "passive")
    main_task_answer_seeking(log, "m1", "decompose", "o2")
    main_task_answer_seeking(log, "m2", "decompose", "o3")
    ds = replay(log.events, NEW).decisions[1:]
    assert [d.prev_supported for d in ds] == [0, 1]       # m0 のサイクルは支援なし／m1 のサイクルは支援あり
    assert ds[1].eligible and ds[1].reason == "candidate" and ds[1].prev_cycle_id == "c2"


def test_config_keys_and_old_versions():
    pol = NEW["policy"]
    assert (pol["max_supports_per_task"], pol["exclude_prev_intervened"]) == (1, False)
    assert NEW["rule_version"] >= "v1.5-dev.5"                          # dev.6 以降も同じ設定を引き継ぐ
    dev5 = config_for_rule_version("v1.5-dev.5")
    assert dev5["policy"]["max_supports_per_task"] == 1 and dev5["policy"]["exclude_prev_intervened"] is False
    assert "exclude_prev_intervened" not in DEV4["policy"] and "prev_cycle_carryover" not in DEV4["policy"]
    assert DEV4["policy"]["max_supports_per_task"] is None and DEV4["rule_version"] == "v1.5-dev.4"


# ---------------------------------------------------------------- 再生
def test_replay_reproduces_same_decisions():
    log = Log(); main_warmup(log, "passive")
    main_task_answer_seeking(log, "m1", "decompose", "o2")
    log.task("m2")
    p = log.ask("答え", F()); r = log.respond(code_block(PROG_A), p); log.support("decompose", "o3")
    log.paste_replace_all(PROG_A, r); log.run("")
    log.ask("もう一回", F())                              # cap_reached
    a, b = replay(log.events, NEW), replay(log.events, NEW)
    assert [d.to_dict() for d in a.decisions] == [d.to_dict() for d in b.decisions]
    live = Engine(NEW)
    got = [d for ev in ordered(log.events) if (d := live.ingest(ev)) is not None]
    assert [d.to_dict() for d in got] == [d.to_dict() for d in a.decisions]
    assert [d.reason for d in a.decisions] == ["first_in_phase", "candidate", "candidate", "cap_reached"]


# ---------------------------------------------------------------- サーバ：練習から引き継いだときの支援問題の組み立て
def test_server_carryover_does_not_use_learner_program(tmp_path):
    from server.timeline import compare_decisions
    from server_helpers import Script, make_app, start, to_phase
    from test_server import events_of, passive_cycle
    script = Script()
    # dev.6 の設定で動かす（dev.7 では引き継がないので、この分岐はその版の記録の再生と同じ条件でだけ通る）
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "rule"}}, engine_cfg=DEV6)
    s = start(app, "adaptive", phase="intro")
    passive_cycle(s, "練習の質問", F(h2=1), script)        # 練習で AI のコードをそのまま使う（RU=P）
    to_phase(s, "main")
    seen = []
    orig = app.rule_builder.generate

    def spy(support_type, opp, ctx):
        seen.append(ctx)
        return orig(support_type, opp, ctx)
    app.rule_builder.generate = spy
    script.features["主課題の答えを教えて"] = F()
    s.submit_prompt("主課題の答えを教えて")
    dec = events_of(app, s, "DECISION")[-1].payload
    assert (dec["prev_cycle_source"], dec["ru_prev"], dec["support_type"]) == ("practice_carryover", "P", "decompose")
    assert dec["prev_supported"] == 0
    assert len(seen) == 1 and seen[0].learner_ai_lines is None   # 学習者のプログラムは使わない
    shown = events_of(app, s, "SUPPORT_SHOWN") + events_of(app, s, "SUPPORT_INFEASIBLE")
    assert shown and all(e.payload.get("source") != "learner_program" for e in shown)
    assert compare_decisions(replay(app.store.events(s.pid), app.engine_cfg), app.store.events(s.pid))["matches"]
