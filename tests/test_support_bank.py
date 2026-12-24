"""sp-2（2026-12-15）作業B：問題バンクとルールによる支援問題の組み立て。

実際の実行結果が要るもの（模範解答がテストを通る、予備問題の正答が実行結果と一致する、誤解の変換で誤りの選択肢を
作る）は Docker のサンドボックスで確かめる（ない環境では飛ばす）。それ以外は決定的な偽サンドボックスで確かめる。
"""
import copy
import os
import json

import pytest

from server.sandbox import DockerSandbox, verify_program
from server.settings import make_server_config
from server.support import norm_output
from server.support_bank import BankError, load_bank, validate_misconceptions, validate_rubrics, validate_task_bank
from server.support_build import RuleContext, RuleSupportBuilder, pick_bank_item
from server.support_rules import apply_transform, pick_lines
from server.tasks import load_task
from server_helpers import F, FakeSandbox, Script, make_app, paste_from_response, start
from test_server import events_of, passive_cycle

TASKS = ["main_swap", "main_minmax", "main_sumavg", "main_scale"]
SB = DockerSandbox()
needs_docker = pytest.mark.skipif(not SB.available(), reason="Docker か sandbox イメージ（aisup-sandbox:1）がない")
CFG = make_server_config()


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def bank(mode="pilot"):
    return load_bank("supports", TASKS, mode)


def task(tid="main_swap"):
    return load_task(f"tasks/{tid}.json")


def ai_text(code):
    return f"回答です。\n```c\n{code}\n```\n"


def ctx(tid="main_swap", code=None, text=None, learner=None, lines=None, pid="p1", shown=None):
    t = task(tid)
    return RuleContext(pid, t, "r1", text if text is not None else (ai_text(code) if code else ""),
                       learner or "", lines, shown or {})


# ---------------------------------------------------------------------- 問題バンクの形式と中身
def test_bank_loads_and_pilot_has_no_warnings():
    b = bank()
    assert set(b.tasks) == set(TASKS) and b.warnings == []
    for tid in TASKS:
        assert len(b.items(tid, "decompose")) >= 2 and len(b.items(tid, "apply_variation")) >= 1
        assert len(b.items(tid, "predict_fallback")) == 4 and len(b.items(tid, "self_explain_fallback")) == 3


def test_schema_validation_fails_on_missing_items():
    raw = json.load(open("supports/main_swap.json", encoding="utf-8"))
    mis = validate_misconceptions(json.load(open("supports/misconceptions.json", encoding="utf-8")))
    rub = validate_rubrics(json.load(open("supports/rubrics.json", encoding="utf-8")))
    validate_task_bank(raw, "main_swap", mis, rub)
    for breaker in (lambda d: d["decompose"][0].pop("hint"),
                    lambda d: d["apply_variation"][0].pop("tests"),
                    lambda d: d["predict_fallback"][0]["distractors"][0].pop("misconception"),
                    lambda d: d["predict_fallback"][0]["distractors"][0].update(misconception="M99"),
                    lambda d: d["self_explain_fallback"][0].update(lines=[999]),
                    lambda d: d["decompose"][1].update(status="ok"),
                    lambda d: d["predict_harness"].update(program="int main(void){return 0;}"),
                    lambda d: d.pop("predict_inputs")):
        d = copy.deepcopy(raw)
        breaker(d)
        with pytest.raises(BankError):
            validate_task_bank(d, "main_swap", mis, rub)


def _drafted_dir(tmp_path):
    """2026-12-24 に全問を reviewed にしたので、下書きの扱いは、写したバンクをすべて draft に戻して確かめる。"""
    import shutil
    d = tmp_path / "supports"
    shutil.copytree(os.path.join(ROOT, "supports"), d)
    for f in d.glob("*.json"):
        data = json.loads(f.read_text(encoding="utf-8"))
        def walk(x):
            if isinstance(x, dict):
                if x.get("status") in ("draft", "reviewed"):
                    x["status"] = "draft"
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(data)
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return str(d)


def test_all_items_are_reviewed():
    b = bank("main")
    assert not b.warnings and all(b.items(t, "decompose") for t in TASKS)


def test_draft_items_are_not_used_in_main_mode(tmp_path):
    b = load_bank(_drafted_dir(tmp_path), list(TASKS), "main")
    assert b.items("main_swap", "decompose") == [] and b.warnings      # 下書きのままなので警告が出る
    rb = RuleSupportBuilder(FakeSandbox(), CFG, b)
    g = rb.generate("decompose", "o1", ctx())
    assert not g.ok and g.reason == "no_bank_item"
    g = rb.generate("predict_verify", "o1", ctx(code=task().reference_solution))
    assert not g.ok and g.meta["construction_tried"][0]["reason"] == "predict_inputs_unavailable"


def test_main_mode_warns_at_startup(tmp_path, capsys):
    app = make_app(tmp_path / "app", Script(), server_overrides={"support": {"support_generation": "rule",
                                                                             "support_bank_status": "main",
                                                                             "supports_dir": _drafted_dir(tmp_path)}})
    assert app.bank_warnings and any("main_swap" in w for w in app.bank_warnings)
    assert "支援問題バンク" in capsys.readouterr().err


@needs_docker
def test_bank_programs_pass_the_sandbox_checks():
    b = bank()
    for tid in TASKS:
        for a in b.tasks[tid]["apply_variation"]:
            v = verify_program(SB, a["reference_solution"], [t["stdin"] for t in a["tests"]])
            assert v.ok, (a["id"], v.reason)
            for t in a["tests"]:
                assert norm_output(v.outputs[t["stdin"]]) == norm_output(t["expected"]), (a["id"], t)
            assert SB.run(a["starter_code"], []).compile.get("ok"), a["id"]
        for p in b.tasks[tid]["predict_fallback"]:
            v = verify_program(SB, p["program"], [p["stdin"]])
            assert v.ok, (p["id"], v.reason)
            assert norm_output(v.outputs[p["stdin"]]) == norm_output(p["answer"]), p["id"]
            assert all(norm_output(d["output"]) != norm_output(p["answer"]) for d in p["distractors"]), p["id"]
        ph = b.tasks[tid]["predict_harness"]["program"]
        ref = task(tid).reference_solution
        # 枠のプログラムに課題の関数（模範解答から main を除いたもの）を入れると、入力ごとに検査を通る
        funcs = ref[:ref.index("int main(void)")]
        from server.support_rules import embed_in_harness
        v = verify_program(SB, embed_in_harness(ph, funcs), b.tasks[tid]["predict_inputs"]["inputs"])
        assert v.ok, (tid, v.reason)


# ---------------------------------------------------------------------- 誤解の変換規則と行の選び方
def test_transforms_on_reference_solutions():
    swap = task("main_swap")
    m1 = apply_transform("remove_pointer_calls", swap.reference_solution, swap.target_functions)
    assert "swap_ptr(&x, &y);" not in m1 and "swap_value(x, y);" in m1
    m5 = apply_transform("swap_without_temp", swap.reference_solution, swap.target_functions)
    assert "*a = *b;\n    *b = *a;" in m5 and "int tmp = a;" in m5          # 課題の関数（swap_ptr）だけを書き換える
    scale = task("main_scale")
    m4 = apply_transform("remove_array_calls", scale.reference_solution, scale.target_functions)
    assert "scale(a, n, k);" not in m4 and m4.count("print_array(a, n);") == 2   # 書き込まない関数は残す
    mm = task("main_minmax")
    assert "int i = 2;" in apply_transform("loop_skip_first", mm.reference_solution, mm.target_functions)
    assert "i < (n) - 1" in apply_transform("loop_skip_last", mm.reference_solution, mm.target_functions)
    # 値が入っていない変数を渡す呼び出しは取り除かない（初期化していない値を出力しないため）
    assert apply_transform("remove_pointer_calls", mm.reference_solution, mm.target_functions) is None


def test_self_explain_picks_pointer_assignment_lines():
    code = "void f(int *p) {\n    int x = 1;\n    *p = x + 1;\n}\nint main(void) {\n    int a = 0;\n    f(&a);\n    return 0;\n}"
    pick = pick_lines(code, ["f", "main"], 3)
    assert pick.category == "deref_assign" and pick.lines == [3]
    assert pick_lines(code, ["f", "main"], 3, allowed={1, 7}).category == "ptr_param_def"
    assert pick_lines("int main(void) {\n    int a = 1;\n    return a;\n}", ["main"], 3) is None


# ---------------------------------------------------------------------- 動作予測：組み立て・予備問題・実施不能
@needs_docker
def test_predict_built_from_ai_code_includes_m1_output():
    t = task("main_swap")
    rb = RuleSupportBuilder(SB, CFG, bank())
    g = rb.generate("predict_verify", "opp-1", ctx(code=t.reference_solution))
    assert g.ok and g.meta["source"] == "ai_response" and g.meta["support_spec_version"] == "sp-3"
    mids = {d["misconception"] for d in g.meta["distractor_misconceptions"]}
    assert "M1" in mids
    m1 = [d for d in g.meta["distractor_misconceptions"] if d["misconception"] == "M1"][0]
    x, y = g.meta["input"].split()
    # M1：swap_ptr の呼び出しがない場合の出力（pointer の行が入れ替わらない）
    assert g.public["choices"][m1["choice_index"]] == f"value: x={x} y={y}\npointer: x={x} y={y}"
    assert g.public["choices"][g.key["answer_index"]] == f"value: x={x} y={y}\npointer: x={y} y={x}"
    assert g.meta["input"] in bank().tasks["main_swap"]["predict_inputs"]["inputs"]


@needs_docker
def test_predict_built_from_function_only_code_uses_harness():
    t = task("main_scale")
    func = "void scale(int *arr, int n, int k) {\n    for (int i = 0; i < n; i++) {\n        arr[i] = arr[i] * k;\n    }\n}"
    g = RuleSupportBuilder(SB, CFG, bank()).generate("trace_predict", "opp-2", ctx("main_scale", code=func))
    assert g.ok and g.meta["source"] == "ai_response" and "scanf" in g.public["code"]
    assert {d["misconception"] for d in g.meta["distractor_misconceptions"]} >= {"M4", "M3"}


@needs_docker
def test_predict_prefers_learner_program_with_ai_code_from_previous_cycle():
    t = task("main_swap")
    learner = t.reference_solution
    g = RuleSupportBuilder(SB, CFG, bank()).generate(
        "predict_verify", "opp-3", ctx(learner=learner, lines={11, 12, 13, 14, 24}, text="説明だけです。"))
    assert g.ok and g.meta["source"] == "learner_program" and g.public["code"] == learner


def test_predict_falls_back_when_two_distractors_cannot_be_made():
    # 偽サンドボックスはどのプログラムにも同じ出力を返すので、誤解の出力はすべて正答と同じになる
    t = task("main_swap")
    g = RuleSupportBuilder(FakeSandbox(), CFG, bank()).generate("predict_verify", "opp-4",
                                                                ctx(code=t.reference_solution))
    assert g.ok and g.meta["source"] == "fallback" and g.meta["bank_kind"] == "predict_fallback"
    assert g.meta["construction_tried"][0]["reason"] == "insufficient_distractors"
    assert g.meta["bank_status"] == "reviewed" and g.meta["repeat_shown"] == 0
    assert len(g.public["choices"]) >= 3


def test_predict_without_code_uses_fallback_and_infeasible_without_items():
    b = bank()
    g = RuleSupportBuilder(FakeSandbox(), CFG, b).generate("trace_predict", "opp-5", ctx(text="説明だけです。"))
    assert g.ok and g.meta["source"] == "fallback"
    b.tasks["main_swap"]["predict_fallback"] = []
    g = RuleSupportBuilder(FakeSandbox(), CFG, b).generate("trace_predict", "opp-5", ctx(text="説明だけです。"))
    assert not g.ok and g.reason == "no_fallback_item"


# ---------------------------------------------------------------------- 自己説明：組み立て・予備問題・実施不能
def test_self_explain_built_from_ai_code():
    t = task("main_swap")
    g = RuleSupportBuilder(FakeSandbox(), CFG, bank()).generate("self_explain", "o", ctx(code=t.reference_solution))
    assert g.ok and g.meta["source"] == "ai_response" and g.meta["line_reason"] == "deref_assign"
    assert g.public["highlight_lines"] == [12, 13, 14] and g.meta["rubric_ids"] == ["deref-1", "deref-2", "deref-3"]
    assert g.public["question"] == CFG["support"]["self_explain_question"]


def test_self_explain_from_learner_program_uses_only_ai_lines():
    t = task("main_swap")
    g = RuleSupportBuilder(FakeSandbox(), CFG, bank()).generate(
        "self_explain", "o", ctx(learner=t.reference_solution, lines={24}, text=""))
    assert g.ok and g.meta["source"] == "learner_program" and g.public["highlight_lines"] == [24]
    assert g.meta["line_reason"] == "ptr_call"


def test_self_explain_fallback_and_infeasible():
    plain = "#include <stdio.h>\nint main(void) {\n    int a = 1;\n    printf(\"%d\\n\", a);\n    return 0;\n}"
    b = bank()
    g = RuleSupportBuilder(FakeSandbox(), CFG, b).generate("self_explain", "o", ctx(code=plain))
    assert g.ok and g.meta["source"] == "fallback" and g.meta["bank_kind"] == "self_explain_fallback"
    assert g.meta["construction_tried"] == [{"source": "ai_response", "reason": "no_line_matched"}]
    b.tasks["main_swap"]["self_explain_fallback"] = []
    g = RuleSupportBuilder(FakeSandbox(), CFG, b).generate("self_explain", "o", ctx(code=plain))
    assert not g.ok and g.reason == "no_fallback_item"


# ---------------------------------------------------------------------- 問題の分解・自力応用
def test_decompose_and_apply_from_bank_and_infeasible():
    b = bank()
    rb = RuleSupportBuilder(FakeSandbox(), CFG, b)
    d = rb.generate("decompose", "o", ctx())
    assert d.ok and d.meta["source"] == "bank" and d.meta["bank_item_id"].startswith("swap-dec-")
    assert d.public["choices"][d.key["answer_index"]].startswith("1. swap_ptr の引数") or \
        d.public["choices"][d.key["answer_index"]].startswith("1. swap_value")
    assert sum(m is None for m in d.key["choice_misconceptions"]) == 1
    a = rb.generate("apply_variation", "o", ctx())
    assert a.ok and a.public["kind"] == "code" and a.key["expected"]["1 2 3\n"] == "x=3 y=1 z=2\n"
    b.tasks["main_swap"]["decompose"] = []
    assert rb.generate("decompose", "o", ctx()).reason == "no_bank_item"


def test_bank_items_rotate_without_repeating_until_all_shown():
    items = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
    shown: list[str] = []
    seen = []
    for _ in range(4):
        it, rep = pick_bank_item(items, "p1:t:k", shown)
        seen.append((it["id"], rep))
        shown.append(it["id"])
    assert sorted(x for x, _ in seen[:3]) == ["a", "b", "c"] and [r for _, r in seen] == [0, 0, 0, 1]
    assert seen[3][0] == seen[0][0]                                 # 一巡したら最初に戻る
    assert pick_bank_item(items, "p2:t:k", [])[0]["id"] in "abc"


def test_same_record_reproduces_same_question_and_choice_order():
    t = task("main_swap")
    rb = RuleSupportBuilder(FakeSandbox(), CFG, bank())
    for st in ("predict_verify", "self_explain", "decompose", "apply_variation"):
        g1 = rb.generate(st, "opp-x", ctx(code=t.reference_solution))
        g2 = rb.generate(st, "opp-x", ctx(code=t.reference_solution))
        assert (g1.public, g1.key, g1.meta) == (g2.public, g2.key, g2.meta)


# ---------------------------------------------------------------------- サーバでの記録
def test_session_records_spec_version_source_and_rotation(tmp_path):
    script = Script()
    script.chat = lambda q: ai_text(task().reference_solution)
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "rule"}})
    s = start(app, "uniform")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    sh = events_of(app, s, "SUPPORT_SHOWN")[-1].payload
    assert sh["support_spec_version"] == "sp-3" and sh["generation"] == "rule"
    # 直前のサイクルで貼った AI のコードが残っているので、まず学習者のプログラムで組み立てを試みる
    # （偽サンドボックスでは誤りの選択肢が作れず、予備問題になる）
    assert [x["source"] for x in sh["construction_tried"]][:1] == ["learner_program"]
    assert sh["source"] == "fallback" and sh["bank_item_id"] and sh["repeat_shown"] == 0
    assert s.bank_shown[("main_swap", "predict_fallback")] == [sh["bank_item_id"]]
    # 再開（イベントの再生）でも、出した問題の記録が戻る
    s2 = app.session(s.pid)
    assert s2.bank_shown == s.bank_shown


def test_learner_lines_come_from_previous_cycle_ai_code(tmp_path):
    script = Script()
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "rule"}})
    s = start(app, "uniform")
    script.features["q1"] = F(h2=1)
    s.submit_prompt("q1")
    paste_from_response(s)
    prev = s.engine.open.cycle_id
    s.run_code(s.engine.doc.text, "")
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    c = s._rule_context(task(), "r", "", prev)
    assert c.learner_ai_lines and max(c.learner_ai_lines) <= len(s.engine.doc.text.splitlines())
    assert s._rule_context(task(), "r", "", None).learner_ai_lines is None


def test_llm_generation_still_available(tmp_path):
    from test_server import SELF_EXPLAIN
    script = Script()
    script.support = lambda sysmsg, msgs: SELF_EXPLAIN
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "llm"}})
    s = start(app, "adaptive")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    sh = events_of(app, s, "SUPPORT_SHOWN")[-1].payload
    assert sh["generation"] == "llm" and sh["support_spec_version"] == "sp-3" and "support" in script.calls


def test_grading_csv_has_one_row_per_criterion(tmp_path):
    script = Script()
    script.grade = lambda u: json.dumps({"criteria": [{"index": i, "met": i % 2, "evidence": f"e{i}"} for i in range(3)],
                                         "feedback": "f"})
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "rule"}})
    s = start(app, "adaptive")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    assert s.support["support_type"] == "self_explain"
    s.support_answer(s.support["opportunity_id"], "p は a のアドレスで、*p で a の値を読みます")
    cols, rows = app.analysis_tables()["self_explain_grading"]
    assert "human_met" in cols and len(rows) == len(s.support["key"]["rubric_ids"])
    assert [r["evidence"] for r in rows] == ["e0", "e1", "e2"][:len(rows)] and rows[0]["highlighted_code"]


def test_catalog_is_up_to_date():
    from server.support_catalog import TASKS as CT, render
    titles = {tid: task(tid).title for tid in CT}
    text = render(load_bank("supports", list(CT), "pilot"), titles)
    for tid in CT:
        for kind in ("decompose", "apply_variation", "predict_fallback", "self_explain_fallback"):
            for it in bank().tasks[tid][kind]:
                assert it["id"] in text
    with open("docs/支援問題一覧.md", encoding="utf-8") as f:
        assert f.read() == text, "python -m server.support_catalog で docs/支援問題一覧.md を作り直す"


def test_support_shows_learner_code_as_context(tmp_path):
    """sp-3：支援の画面に学習者の今のコードを一緒に出す（問題のコードと同じなら重ねない）。"""
    script = Script()
    app = make_app(tmp_path, script, server_overrides={"support": {"support_generation": "rule"}})
    s = start(app, "uniform")
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    s.submit_prompt("q2")
    sh = events_of(app, s, "SUPPORT_SHOWN")[-1].payload
    assert sh["support_spec_version"] == "sp-3"
    if sh["public"].get("code") == s.engine.doc.text:
        assert "context_code" not in sh["public"]
    else:
        assert sh["public"]["context_code"] == s.engine.doc.text
    assert s.state()["support"]["public"].get("context_code", s.engine.doc.text) == s.engine.doc.text

