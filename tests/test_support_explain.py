"""2026-12-17：支援問題の解説（間違えたとき・スキップしたとき・時間切れ）と教材の対応する箇所、
教材バーの目立たせ、最初の画面の説明。"""
import json
import os

import pytest

from server.support_bank import BankError, load_bank, material_refs_in, validate_misconceptions
from server.support_explain import check_material_refs, find_section
from server_helpers import F, Script, make_app, start
from test_server import events_of, passive_cycle

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SP2 = {"support": {"support_generation": "rule", "skip_min_seconds": 30}}


class ManualClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def with_support(tmp_path, group="adaptive", q2=None):
    """主課題 main_swap：q1 → q2 で支援。適応群で q2 が P なら問題の分解（P-P）、A なら自己説明（A-P）。一律群は動作予測。"""
    clock = ManualClock()
    script = Script()
    app = make_app(tmp_path, script, server_overrides=SP2, clock=clock)
    s = start(app, group)
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = q2 if q2 is not None else F()
    s.submit_prompt("q2")
    assert s.support is not None
    return app, s, clock


def wrong_index(s):
    k = s.support["key"]
    return next(i for i, m in enumerate(k["choice_misconceptions"]) if i != k["answer_index"] and m)


def test_wrong_twice_gives_review_with_correct_answer_mistake_and_material(tmp_path):
    app, s, _ = with_support(tmp_path)
    sp = s.support
    assert sp["support_type"] == "decompose"
    opp, key, choices = sp["opportunity_id"], sp["key"], sp["public"]["choices"]
    w = wrong_index(s)
    r1 = s.support_answer(opp, w)
    assert r1["done"] is False and r1["result"]["correct"] is False
    assert "review" not in r1["result"]                                 # 再挑戦の前に正答は見せない
    assert r1["result"]["materials"] and all(m["id"] in app.material_by_id for m in r1["result"]["materials"])
    r2 = s.support_answer(opp, w)
    assert r2["done"] is True
    rv = r2["result"]["review"]
    assert rv["correct_index"] == key["answer_index"] and rv["correct_choice"] == choices[key["answer_index"]]
    assert rv["explanation"] and rv["your_mistake"] and rv["ended"] == "answered"
    mid = key["choice_misconceptions"][w]
    assert rv["your_mistake"] == app.bank.misconceptions[mid]["explanation"]
    # 教材の箇所：選んだ誤解の箇所が先、続いて課題の箇所。見出しは教材の表示どおり
    first = app.bank.misconceptions[mid]["material"]
    assert rv["materials"][0]["id"] == first["id"] and rv["materials"][0]["section"].startswith(first["section"])
    assert {"id", "title", "section"} <= set(rv["materials"][0])
    assert 1 <= len(rv["materials"]) <= 3
    # 画面の状態にも残る（読み込み直しても解説が出る）、記録にも残る
    assert s.state()["support"]["results"][-1]["review"] == rv
    assert events_of(app, s, "SUPPORT_ANSWER")[-1].payload["result"]["review"] == rv


def test_correct_answer_also_carries_material_links(tmp_path):
    app, s, _ = with_support(tmp_path)
    opp, key = s.support["opportunity_id"], s.support["key"]
    r = s.support_answer(opp, key["answer_index"])
    assert r["done"] and r["result"]["correct"] is True
    assert r["result"]["review"]["materials"][0]["id"] == "pointer_basics"


def test_skip_returns_review_and_records_it(tmp_path):
    app, s, clock = with_support(tmp_path, group="uniform")      # 動作予測（Trace-and-Predict）
    sp = s.support
    opp = sp["opportunity_id"]
    clock.t = sp["shown_t"] + 31
    r = s.support_end(opp, "skipped", skip_reason=0)
    rv = r["review"]
    assert rv["ended"] == "skipped" and rv["correct_index"] == sp["key"]["answer_index"]
    assert rv["actual_output"] == sp["key"]["actual_output"] and rv["explanation"]
    assert "your_mistake" not in rv                                 # 何も選んでいない
    assert rv["materials"] and rv["materials"][0]["title"] == "ポインタの基本"
    assert events_of(app, s, "SUPPORT_END")[-1].payload["review"] == rv
    assert s.support is None


def test_timeout_returns_review_but_completed_does_not_repeat_it(tmp_path):
    app, s, clock = with_support(tmp_path)
    opp = s.support["opportunity_id"]
    assert s.support_end(opp, "timeout")["review"]["ended"] == "timeout"
    app2, s2, _ = with_support(tmp_path / "b")
    opp2, key2 = s2.support["opportunity_id"], s2.support["key"]
    s2.support_answer(opp2, key2["answer_index"])
    r = s2.support_end(opp2, "completed", necessity=0)
    assert "review" not in r and "review" not in events_of(app2, s2, "SUPPORT_END")[-1].payload


def test_self_explain_review_has_rubric_and_concept_material(tmp_path):
    app, s, clock = with_support(tmp_path, q2=F(h2=1))           # A-P → 自己説明
    sp = s.support
    assert sp["support_type"] == "self_explain"
    clock.t = sp["shown_t"] + 31
    rv = s.support_end(sp["opportunity_id"], "skipped", skip_reason=0)["review"]
    assert rv["rubric"] == sp["key"]["rubric"] and rv["explanation"] == sp["key"]["hint"]
    concept = app.bank.rubrics[sp["line_reason"]]["material"]
    assert rv["materials"][0]["id"] == concept["id"] and rv["materials"][0]["section"].startswith(concept["section"])


def test_all_material_refs_in_bank_exist_in_materials(tmp_path):
    app = make_app(tmp_path, Script(), server_overrides=SP2)
    # 本番の主課題 4 つすべてのバンクを読む（テスト用の流れは主課題が 2 つだけなので）
    tids = ("main_swap", "main_minmax", "main_sumavg", "main_scale")
    bank = load_bank(os.path.join(ROOT, "supports"), list(tids))
    refs = material_refs_in(bank)
    assert len(refs) >= 6 + 4 + 4                                   # 誤解 6・概念 4・課題 4 以上
    assert check_material_refs(refs, app.material_by_id) == []
    for tid in tids:
        assert bank.task_materials(tid)


def test_bad_material_ref_is_detected():
    md = "# t\n\n### 3. 間接参照 `*`\n本文\n"
    assert find_section(md, "3. 間接参照") == "3. 間接参照 *"
    assert find_section(md, "9. ない") is None
    mats = {"pointer_basics": {"title": "ポインタの基本", "content": md}}
    errs = check_material_refs([("x", {"id": "pointer_basics", "section": "9. ない"}),
                                ("y", {"id": "nothing", "section": "1."})], mats)
    assert len(errs) == 2
    with pytest.raises(BankError, match="material"):
        validate_misconceptions({"items": [{"id": "M1", "status": "draft", "text": "t", "explanation": "e",
                                            "material": {"id": "pointer_basics"}}]})


def test_app_refuses_to_start_with_bad_material_ref(tmp_path):
    import shutil
    sup = tmp_path / "supports"
    shutil.copytree(os.path.join(ROOT, "supports"), sup)
    d = json.loads((sup / "misconceptions.json").read_text(encoding="utf-8"))
    d["items"][0]["material"] = {"id": "pointer_basics", "section": "99. ない見出し"}
    (sup / "misconceptions.json").write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="99. ない見出し"):
        make_app(tmp_path / "d", Script(), server_overrides={"support": {"support_generation": "rule",
                                                                         "supports_dir": str(sup)}})


def test_pointer_basics_is_highlighted_in_materials_bar(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "adaptive")
    mats = {m["id"]: m for m in s.state()["materials"]}
    assert mats["pointer_basics"]["highlight"] is True
    assert mats["howto"]["highlight"] is False


def test_first_screen_explains_final_test_without_ai():
    sentence = "演習の途中で表示される問題も、学習の一部です。できるだけ取り組んでください。"
    with open(os.path.join(ROOT, "instruments", "consent.md"), encoding="utf-8") as f:
        consent = f.read()
    assert sentence in consent and "AI を使わずに自分だけで解くテスト" in consent
    with open(os.path.join(ROOT, "web", "index.html"), encoding="utf-8") as f:
        html = f.read()
    assert sentence in html and "最後のテスト（AI なし）" in html
