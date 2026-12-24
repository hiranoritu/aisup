"""2026-12-22：予備実験（研究室のメンバーの試行）で見つかった点の修正。

（範囲選択のコピーを AI からの貼り付けとする修正は、研究者の指示で取り下げた）
2. サイクル中に編集が 1 つもなければ、D・S を根拠にしない（rule_version v1.5-dev.8。説明だけの質問で RU=Active にしない）
3. 主課題3（main_sumavg）は、出力が合っていても、sum_ptr の中でポインタの演算を使っていなければ不合格
"""
import copy
import json
import os

from engine import make_config, replay
from engine.config import config_for_rule_version
from engine import pointer_ops
from server.session import check_requirements
from server.tasks import load_task
from server_helpers import TEST_PHASES, F, Script, cev, make_app, start, PROG_A, code_block
from test_server import events_of

from builder import LEGACY, Log

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NEW = LEGACY      # 2026-12-24：v1.5 の動き（v3-same-cycle の前）を確かめるテスト
DEV7 = config_for_rule_version("v1.5-dev.7")


# ---------------------------------------------------------------- 2. 編集のないサイクル
def explain_only_cycle():
    starter = json.load(open(os.path.join(ROOT, "tasks", "main_swap.json"), encoding="utf-8"))["starter_code"]
    log = Log()
    log.task("main_swap", starter=starter)
    log.run("3 5")
    p = log.ask("アドレスとポインタと間接参照について教えて", F())
    log.respond("説明\n\n```c\nint score = 10;\nint *p = &score;\n*p = 15;\n```\n\n説明", p)
    log.ask("空いているところを埋めて", F(h1=1))      # 次の質問（HS=P）
    return log


def test_cycle_without_edits_is_not_active_by_D():
    log = explain_only_cycle()
    old = replay(log.events, DEV7)
    assert (old.cycles[0].ru, old.cycles[0].ru_basis) == ("Active", ["D_adapt"])     # dev.7：説明の例との違いで A
    assert (old.decisions[1].decision_cell, old.decisions[1].support_type) == ("P-A", "clarify_question")
    eng = replay(log.events, NEW)
    c = eng.cycles[0]
    assert c.ru == "Unknown" and c.features["D_adapt"] is None and c.features["S"] is None
    assert "D:no_edit_in_cycle" in c.unknown_reasons
    d = eng.decisions[1]
    assert (d.decision_cell, d.reason, d.support_type) == ("Pending", "pending_ru", None)


def test_cycle_without_edits_but_followup_question_is_still_active_by_Q():
    # 確認の質問（回答の中身を問う）があれば Q=1 で Active（D・S が Unknown でも）
    log = Log()
    log.task("t1")
    p = log.ask("1", F(h2=1))
    log.respond(code_block(PROG_A), p)
    p2 = log.ask("この *p は何？", F(followup=1, asks=1))
    log.respond("a を指しています。", p2)
    log.ask("2", F())
    c = replay(log.events, NEW).cycles[0]
    assert (c.ru, c.ru_basis) == ("Active", ["Q"])


def test_cycle_with_paste_still_uses_D():
    log = Log()
    log.task("t1")
    log.cycle_active_modify(F(h2=1))
    log.ask("2", F())
    c = replay(log.events, NEW).cycles[0]
    assert c.ru == "Active" and "D_adapt" in c.ru_basis


def test_rule_version_and_old_versions():
    assert NEW["rule_version"] == "v1.5-dev.8" and NEW["D_requires_edit"] is True
    assert "D_requires_edit" not in DEV7
    from engine.config import config_hash
    assert config_hash(DEV7) == "628b618e3b01a58a"


# ---------------------------------------------------------------- 3. 主課題3 はポインタでたどる
SUMAVG = load_task(os.path.join(ROOT, "tasks", "main_sumavg.json"))
INDEX_VERSION = SUMAVG.reference_solution.replace(
    "    int *end = p + n;\n    while (p < end) {\n        sum = sum + *p;\n        p++;\n    }",
    "    for (int i = 0; i < n; i++) {\n        sum = sum + p[i];\n    }")


def test_requirement_check():
    assert INDEX_VERSION != SUMAVG.reference_solution
    assert check_requirements(SUMAVG, pointer_ops.analyze(SUMAVG.reference_solution))["ok"] is True
    r = check_requirements(SUMAVG, pointer_ops.analyze(INDEX_VERSION))
    assert r["ok"] is False and r["unmet"] == ["sum_ptr"] and "ポインタ" in r["message"]
    deref = INDEX_VERSION.replace("sum + p[i]", "sum + *(p + i)")
    assert check_requirements(SUMAVG, pointer_ops.analyze(deref))["ok"] is True
    # 構文木を作れないときは確かめられない（不合格にしない）
    assert check_requirements(SUMAVG, {"ok": False, "error": "syntax_error"})["ok"] is None
    assert check_requirements(load_task(os.path.join(ROOT, "tasks", "main_swap.json")), {}) is None


def test_every_task_reference_solution_meets_its_requirements():
    for name in sorted(os.listdir(os.path.join(ROOT, "tasks"))):
        t = load_task(os.path.join(ROOT, "tasks", name))
        r = check_requirements(t, pointer_ops.analyze(t.reference_solution))
        assert r is None or r["ok"] is True, name


def test_server_submit_with_index_is_not_passed_and_shows_message(tmp_path):
    phases = copy.deepcopy(TEST_PHASES)
    next(p for p in phases if p["id"] == "main")["tasks"] = ["main_sumavg"]
    app = make_app(tmp_path, Script(), server_overrides={"phases": phases})
    s = start(app, "adaptive")
    assert s.task.task_id == "main_sumavg"
    r = s.task_submit(INDEX_VERSION)                    # 偽のサンドボックスなので出力は合う
    assert r["passed"] is False and not r["state"]["task_passed"]
    sub = events_of(app, s, "TASK_SUBMIT")[-1].payload
    assert sub["outputs_passed"] is True and sub["requirement"]["ok"] is False
    pub = r["state"]["last_submit"]
    assert pub["requirement"]["ok"] is False and pub["requirement"]["message"]
    r = s.task_submit(SUMAVG.reference_solution)
    assert r["passed"] is True and r["state"]["task_passed"]
    assert events_of(app, s, "TASK_SUBMIT")[-1].payload["requirement"]["ok"] is True


# ---------------------------------------------------------------- 2026-12-23：コピーボタン・確認の質問の特徴
def test_copy_button_remembers_clip_so_paste_into_editor_is_allowed():
    """ボタンのコピー（navigator.clipboard）は copy イベントを通らないので、覚えないと貼り付けが遮断されていた。"""
    with open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8") as f:
        js = f.read()
    body = js[js.index("async function copyBlock"):js.index("async function writeClipboard")]
    assert body.index("rememberClip(seg.code)") < body.index('method: "button" });\n  toast("コピーしました")')


def test_features_prompt_v7_excludes_fix_requests_from_asks_about_answer():
    from server.prompts import load_prompt
    p = load_prompt(os.path.join(ROOT, "prompts", "prompt_features.md"))
    assert p.version.startswith("features-v7:")
    assert "「sum=6 max=0 これは何が違うのですか」→ asks_about_answer=0" in p.system
    assert "エラーメッセージだけを貼った質問 → asks_about_answer=0" in p.system
    assert "「&x ってxの住所を渡してるってこと？」→ asks_about_answer=1" in p.system
