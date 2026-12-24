"""v1.5-dev.6（2026-12-22）：HS の規則 v2（論文の操作的定義に合わせる）と、P-A の追加条件の整理。

  1 特徴が読めない・1 とした特徴の根拠の箇所がない → 保留
  2 h3=1 かつ h1=0                              → C
  3 h2=1・h3=1・h4=1 のいずれか                  → A
  4 それ以外                                    → P
"""
import pytest

from engine import make_config, replay
from engine.config import config_for_rule_version
from engine.hs import classify_hs, parse_prompt_features
from engine.policy import choose_by_decision_state
from server.compare_hs import compare_hs

from builder import LEGACY, PROG_A, F, Log, code_block

NEW = LEGACY      # 2026-12-24：v1.5 の動き（v3-same-cycle の前）を確かめるテスト
DEV5 = config_for_rule_version("v1.5-dev.5")


@pytest.mark.parametrize("text,h,label,rule_no", [
    ("値渡しだから変わらないのだと思う", (0, 0, 1, 0), "Constructive", 2),
    ("答えではなくヒントだけください", (0, 0, 0, 1), "Active", 3),
    ("この for 文の条件がおかしいと思うので、完成コードを全部書いて", (1, 1, 1, 0), "Active", 3),
    ("値渡しのせいだと思うので、直したコードを全部書いて", (1, 0, 1, 0), "Active", 3),
    ("`*p = 3` の `*` は宣言の `*` と同じ？", (0, 1, 0, 0), "Active", 3),
    ("swap 関数を全部書いて", (1, 0, 0, 0), "Passive", 4),
    ("ポインタってなに？", (0, 0, 0, 0), "Passive", 4),
    ("ヒントだけで、仮説は○○です", (0, 0, 1, 1), "Constructive", 2),
])
def test_hs_rule_v2_table(text, h, label, rule_no):
    f, err = parse_prompt_features(F(*h))
    r = classify_hs(f, err, "v2")
    assert (r.label, r.rule_no) == (label, rule_no), text
    assert r.conflict is False                         # 人手確認の印は使わない


@pytest.mark.parametrize("key", ["h1", "h2", "h3", "h4"])
def test_missing_span_is_pending(key):
    raw = F(**{key: 1})
    raw["spans"] = {}
    f, err = parse_prompt_features(raw)
    r = classify_hs(f, err, "v2")
    assert (r.label, r.rule_no) == (None, 1) and r.reason == f"features_unavailable:missing_span_{key}"


def test_unreadable_output_is_pending():
    f, err = parse_prompt_features("{not json")
    assert classify_hs(f, err, "v2").label is None


def test_v1_is_kept_for_replay():
    f, _ = parse_prompt_features(F(h4=1))
    assert classify_hs(f, "", "v1").label == "Constructive"
    f, _ = parse_prompt_features(F(h1=1, h3=1))
    r = classify_hs(f, "", "v1")
    assert r.label == "Constructive" and r.conflict
    with pytest.raises(ValueError):
        classify_hs(f, "", "v3")


def test_config_and_versions():
    assert NEW["rule_version"] >= "v1.5-dev.6" and NEW["hs_rule"] == "v2"          # dev.7 以降も v2
    assert config_for_rule_version("v1.5-dev.6")["hs_rule"] == "v2"
    assert "hs_rule" not in DEV5 and DEV5["rule_version"] == "v1.5-dev.5"
    assert config_for_rule_version("v1.5") == NEW


def two_questions(q2):
    log = Log()
    log.task("t1")
    log.cycle_passive_adopt(F(h2=1))                   # c1：RU=P
    log.ask("2", q2)
    return log


def test_engine_records_rule_number_and_h_values_in_decision_and_cycle():
    log = two_questions(F(h1=1, h3=1))
    log.respond(code_block(PROG_A), log.events[-2].event_id)
    eng = replay(log.events, NEW)
    d = eng.decisions[1]
    assert (d.hs_now, d.hs_reason, d.hs_rule_no) == ("A", "rule3_h2_or_h3_or_h4", 3)
    assert d.hs_features == {"h1": 1, "h2": 0, "h3": 1, "h4": 0}
    assert (d.decision_cell, d.support_type) == ("A-P", "self_explain")
    eng.finish()
    c2 = eng.cycles[-1]
    assert (c2.hs, c2.hs_reason, c2.hs_conflict) == ("Active", "rule3_h2_or_h3_or_h4", False)
    assert "hs_conflict_h1_with_h3h4" not in c2.review
    # dev.5（v1）では C-P → 動作予測、人手確認の印あり
    old = replay(log.events, DEV5)
    assert (old.decisions[1].decision_cell, old.decisions[1].support_type) == ("C-P", "predict_verify")
    old.finish()
    assert "hs_conflict_h1_with_h3h4" in old.cycles[-1].review


def test_h4_only_changes_from_CP_to_AP():
    d = replay(two_questions(F(h4=1)).events, NEW).decisions[1]
    assert (d.hs_now, d.decision_cell, d.support_type) == ("A", "A-P", "self_explain")
    d = replay(two_questions(F(h4=1)).events, DEV5).decisions[1]
    assert (d.hs_now, d.decision_cell, d.support_type) == ("C", "C-P", "predict_verify")


def test_hypothesis_without_full_code_stays_constructive():
    d = replay(two_questions(F(h3=1, h4=1)).events, NEW).decisions[1]
    assert (d.hs_now, d.hs_rule_no, d.decision_cell, d.support_type) == ("C", 2, "C-P", "predict_verify")


# ---------------------------------------------------------------- P-A の追加条件
def test_PA_with_clear_modification_gives_clarify():
    log = Log(); log.task("t1")
    log.cycle_active_modify(F(h2=1))                   # c1：D_adapt ≧ 0.10 → RU=A
    log.ask("2", F())                                  # HS=P → P-A
    eng = replay(log.events, NEW)
    assert eng.cycles[0].ru == "Active" and "D_adapt" in eng.cycles[0].ru_basis
    d = eng.decisions[1]
    assert (d.decision_cell, d.support_type, d.timing) == ("P-A", "clarify_question", "pre_send")


def test_PA_with_Q_only_is_condition_unmet():
    log = Log(); log.task("t1")
    p = log.ask("1", F(h2=1))
    log.respond(code_block(PROG_A), p)
    p2 = log.ask("この *p は何？", F(followup=1, asks=1))
    log.respond("a を指しています。", p2)
    log.ask("2", F())
    eng = replay(log.events, NEW)
    assert eng.cycles[0].ru_basis == ["Q"]
    d = eng.decisions[2]
    assert (d.decision_cell, d.outcome, d.infeasible_support_type, d.infeasible_reason) == \
        ("P-A", "infeasible", "clarify_question", "condition_unmet")


def test_PA_condition_no_longer_reads_h2():
    """h2 の値を見ない：HS=P の判定状態で、h2 の特徴を渡さなくても、直前の明確な変更だけで決まる。"""
    log = Log(); log.task("t1"); log.cycle_active_modify(F(h2=1))
    prev = replay(log.events, NEW).cycles[0]
    for feats in (None, {"h1": 0, "h2": 0, "h3": 0, "h4": 0}, {"h1": 0, "h2": 1, "h3": 0, "h4": 0}):
        cell, sup, why, inf = choose_by_decision_state("Passive", feats, None, prev, [prev], NEW)
        assert (cell, sup, why, inf) == ("P-A", "clarify_question", "candidate", None)


# ---------------------------------------------------------------- 再生の比較（集計スクリプト）
def test_compare_hs_lists_changed_questions_and_transitions():
    a = two_questions(F(h4=1))                         # C → A
    b = two_questions(F(h1=1, h3=1))                   # C → A
    c = two_questions(F(h3=1))                         # 変わらない
    res = compare_hs({"a": a.events, "b": b.events, "c": c.events})
    assert res["new_questions"] == 6 and res["hs_changed"] == 2
    assert res["hs_transitions"] == {"C → A": 2}
    assert res["decision_cell_transitions"] == {"C-P → A-P": 2}
    assert res["support_transitions"] == {"predict_verify → self_explain": 2}
    assert res["cycle_state_changed"] >= 0
    row = res["changed"][0]
    assert row["text"] == "2" and len(row["text"]) <= 50
    assert (row["hs_v1.5-dev.5"], row["hs_v1.5-dev.6"], row["hs_rule_v2"]) == ("C", "A", "rule3_h2_or_h3_or_h4")


def test_compare_hs_truncates_text_to_50_chars():
    log = Log(); log.task("t1"); log.cycle_passive_adopt(F(h2=1)); log.ask("あ" * 80, F(h4=1))
    row = compare_hs({"x": log.events})["changed"][0]
    assert row["text"] == "あ" * 50
