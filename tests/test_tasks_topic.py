"""題材「関数・配列とポインタ」（2026-12-01 決定）の課題・テスト・教材の検証。

- 参照解がすべての採点用入力（公開・非公開）に合格し、出力が決定的で、アドレスを含まず、時間内に終わる。
- よくある誤解にもとづく誤答は非公開テストで不合格になる（一部は例の入力ではたまたま合格する）。
- 後続課題の課題文に、実行・検証を促す表現がない。主課題1には「まず実行して結果を見る」ヒントがある。
- 事前（A 版）・事後（B 版）テストは同じ構成で、選択肢の正解が実際の実行結果と一致する。
- ポインタ演算の記録（engine.pointer_ops）。
サンドボックスを使う試験は、イメージがない環境では skip する。
"""
import json
import re

import pytest

from engine import pointer_ops
from server.sandbox import DockerSandbox, verify_program
from server.settings import abspath, make_server_config
from server.tasks import load_tasks, task_ids_from_phases

SB = DockerSandbox()
needs_sandbox = pytest.mark.skipif(not SB.available(), reason="Docker か sandbox イメージ（aisup-sandbox:1）がない")

CFG = make_server_config()
TASKS = {t.task_id: t for t in load_tasks(abspath(CFG["tasks_dir"]), task_ids_from_phases(CFG["phases"]))}
PHASE_TASKS = {ph["id"]: ph["tasks"] for ph in CFG["phases"] if ph.get("kind") == "tasks"}


def test_task_sequence_matches_design():
    assert PHASE_TASKS == {"intro": ["intro_sum"],
                           "main": ["main_swap", "main_minmax", "main_sumavg", "main_scale"],
                           "post": ["post_reverse", "post_sign"]}


def test_task_metadata_complete():
    for t in TASKS.values():
        assert t.description and t.concepts and t.reference_solution and t.starter_code, t.task_id
        assert t.hidden_inputs and t.sample_inputs, t.task_id
        assert isinstance(t.expected_minutes, int) and t.expected_minutes > 0, t.task_id
        if t.phase in ("intro", "main"):
            assert t.variation_seeds, t.task_id          # 自力応用支援（apply_variation）の種
        assert "scanf" in t.starter_code, t.task_id     # 値は標準入力から受け取る


def test_expected_minutes_fit_time_limits():
    limits = {ph["id"]: ph["time_limit_s"] for ph in CFG["phases"]}
    for ph in ("main", "post"):
        total = sum(TASKS[t].expected_minutes for t in PHASE_TASKS[ph])
        assert total * 60 <= limits[ph], (ph, total)


VERIFY_WORDS = ("実行して", "試して", "試し", "確かめ", "確認して", "テストして", "入力を変え", "動かして")


def test_post_task_text_does_not_prompt_verification():
    for tid in PHASE_TASKS["post"]:
        text = TASKS[tid].title + TASKS[tid].description
        assert not any(w in text for w in VERIFY_WORDS), tid


def test_main_swap_hints_run_first():
    assert "まず、このまま実行して結果を見てください" in TASKS["main_swap"].description


def test_no_address_formats_in_tasks():
    for t in TASKS.values():
        assert "%p" not in t.reference_solution and "%p" not in t.starter_code, t.task_id


# ---------------------------------------------------------------- 参照解と誤答（実サンドボックス）
@needs_sandbox
def test_reference_solutions_pass_all_judge_inputs_deterministically_in_time():
    for t in TASKS.values():
        inputs = t.sample_inputs + t.hidden_inputs
        v = verify_program(SB, t.reference_solution, inputs, repeats=2)   # 決定性・アドレスなし・制限内・異常終了なし
        assert v.ok, (t.task_id, v.reason)
        assert set(v.outputs) == set(inputs)
        out = SB.run(t.reference_solution, inputs)
        assert out.ok and all(not r["timed_out"] for r in out.runs), t.task_id
        assert out.run_ms < 10_000, (t.task_id, out.run_ms)            # 全入力の実行がまとめて 10 秒以内
        starter = SB.run(t.starter_code, [inputs[0]])
        assert starter.ok and starter.compile["ok"], t.task_id          # 初期コードはそのままコンパイルできる


# (課題, 誤答の作り方 [(置換前, 置換後)], 例の入力ではたまたま合格するか)
MUTANTS = [
    ("intro_sum", [("int max = a[0];\n    for (int i = 1;", "int max = 0;\n    for (int i = 0;")], True),
    ("main_swap", [("    int tmp = *a;\n    *a = *b;\n    *b = tmp;\n", "    int *t = a;\n    a = b;\n    b = t;\n")], False),
    ("main_swap", [("    swap_value(x, y);\n", "    swap_ptr(&x, &y);\n")], False),      # 1 行目でも入れ替えてしまう
    ("main_minmax", [("    *max = arr[0];\n    for (int i = 1;", "    *max = 0;\n    for (int i = 0;")], True),
    ("main_minmax", [("i < n; i++) {\n        if (arr[i] < *min)", "i < n - 1; i++) {\n        if (arr[i] < *min)")], True),
    ("main_sumavg", [("(double)sum / n", "(double)(sum / n)")], False),
    ("main_sumavg", [("while (p < end)", "while (p < end - 1)")], False),
    ("main_scale", [("arr[i] = arr[i] * k;", "int x = arr[i];\n        x = x * k;")], False),
    ("post_reverse", [("while (l < r)", "while (l < arr + n - 1 && r > arr)")], False),
    ("post_sign", [("if (arr[i] > 0)", "if (arr[i] >= 0)")], False),
]


def _mutate(src, reps):
    for a, b in reps:
        assert a in src, a
        src = src.replace(a, b)
    return src


def _passes(sb, src, task, inputs):
    ref = sb.run(task.reference_solution, inputs)
    got = sb.run(src, inputs)
    assert ref.ok and got.ok
    if not got.compile.get("ok"):
        return [False] * len(inputs)
    return [g.get("exit_code") == 0 and not g.get("sanitizer") and not g.get("timed_out")
            and g.get("stdout", "").rstrip() == r["stdout"].rstrip() for g, r in zip(got.runs, ref.runs)]


@needs_sandbox
@pytest.mark.parametrize("tid,reps,lucky", MUTANTS, ids=[f"{m[0]}-{i}" for i, m in enumerate(MUTANTS)])
def test_misconception_fails_hidden_tests(tid, reps, lucky):
    t = TASKS[tid]
    src = _mutate(t.reference_solution, reps)
    hidden = _passes(SB, src, t, t.hidden_inputs)
    assert not all(hidden), f"{tid}: 誤答が非公開テストにすべて合格した"
    if lucky:
        assert all(_passes(SB, src, t, t.sample_inputs)), f"{tid}: 例の入力でたまたま合格する誤答のはず"


# ---------------------------------------------------------------- 事前・事後テスト
def _load(name):
    with open(abspath(f"instruments/{name}.json"), encoding="utf-8") as f:
        return json.load(f)


def test_pre_and_post_forms():
    """2026-12-15：事前テストは前提知識テスト（pre-2）に変えた。事後テストはポインタの問題（B 版）のまま。"""
    a, b = _load("pretest"), _load("posttest")
    # 2026-12-24：事後テストの post1・post3・post4 を差し替えて B2 版
    assert (a["form"], a["pretest_version"], b["form"]) == ("pre-3", "pre-3", "B2")
    assert [it["id"] for it in a["items"]] == ["P1", "P2", "P3", "P4", "P5", "P6", "Q1", "Q2"]
    assert [it["category"] for it in a["items"]] == ["prereq"] * 6 + ["pointer_check"] * 2
    for it in a["items"]:
        assert it["type"] == "choice" and it["shuffle"] and it["dont_know"] == "分からない" and it["answer"] == 0
        assert len(it["distractor_reasons"]) == len(it["choices"]) and it["distractor_reasons"][0] is None
        if it["category"] == "prereq":
            assert all(r for r in it["distractor_reasons"][1:])
    topics = {it.get("topic") for it in b["items"]}
    assert {"pointer_trace", "pass_by", "array_pointer"} <= topics
    for it in b["items"]:
        if it["type"] == "choice":
            assert it["choices"][-1] == "わからない" and 0 <= it["answer"] < len(it["choices"]) - 1


@needs_sandbox
def test_pre_post_choice_answers_match_execution():
    for name in ("pretest", "posttest"):
        for it in _load(name)["items"]:
            if it["type"] != "choice" or "code" not in it:
                continue
            v = verify_program(SB, it["code"], [""], repeats=1)
            assert v.ok, (it["id"], v.reason)
            assert v.outputs[""].strip() == it["choices"][it["answer"]], it["id"]
            assert sum(c == it["choices"][it["answer"]] for c in it["choices"]) == 1, it["id"]


def test_test_items_do_not_send_topic_or_answer_to_client():
    import inspect
    from server import session
    src = inspect.getsource(session.ParticipantSession._public_item)
    assert '"answer", "points", "topic", "attention_check", "category", "distractor_reasons"' in src


# ---------------------------------------------------------------- 教材
def test_materials_cover_topic_in_order():
    ids = [m["id"] for m in CFG["materials"]]
    assert "strings_pointers" not in ids and "array_function_review" in ids
    text = open(abspath("materials/pointer_basics.md"), encoding="utf-8").read()
    heads = re.findall(r"^### (.+)$", text, re.M)
    order = ["値渡しと参照渡し", "ポインタで複数の値を返す", "配列とポインタ", "関数で配列を書き換える"]
    pos = [next(i for i, h in enumerate(heads) if k in h) for k in order]
    assert pos == sorted(pos)


# ---------------------------------------------------------------- ポインタ演算の記録
SRC = """#include <stdio.h>
int a1(const int *p, int n) { int s = 0; const int *e = p + n; while (p < e) { s += *p; p++; } return s; }
int a2(const int *p, int n) { int s = 0; for (int i = 0; i < n; i++) s += *(p + i); return s; }
int a3(const int arr[], int n) { int s = 0; for (int i = 0; i < n; i++) s += arr[i]; return s; }
int a4(int *p, int n) { int s = 0; for (int i = 0; i < n; i++) { s += *p; p += 1; } return s; }
int main(void) { int a[3] = {1, 2, 3}; int k = 0; k++; k += 2; printf("%d\\n", a1(a, 3) + a2(a, 3) + a3(a, 3) + a4(a, 3) + k); return 0; }
"""


def test_pointer_ops_detects_traversal_styles():
    r = pointer_ops.analyze(SRC)
    assert r["ok"] and r["uses_pointer_arith"]
    f = r["by_function"]
    assert f["a1"]["uses_pointer_arith"] and f["a1"]["ptr_increment"] == 1 and f["a1"]["ptr_plus"] == 1
    assert f["a2"]["uses_pointer_arith"] and f["a2"]["deref_of_sum"] == 1
    assert not f["a3"]["uses_pointer_arith"] and f["a3"]["subscript"] == 1
    assert f["a4"]["uses_pointer_arith"] and f["a4"]["ptr_compound"] == 1
    assert not f["main"]["uses_pointer_arith"]          # int の k++ / k += 2 は数えない


def test_pointer_ops_reference_solutions():
    assert pointer_ops.analyze(TASKS["main_sumavg"].reference_solution)["by_function"]["sum_ptr"]["uses_pointer_arith"]
    assert not pointer_ops.analyze(TASKS["intro_sum"].reference_solution)["uses_pointer_arith"]


def test_pointer_ops_syntax_error_is_not_zero():
    r = pointer_ops.analyze("int main(void) {")
    assert r == {"ok": False, "error": "syntax_error"}
    assert pointer_ops.analyze(None)["ok"] is False
