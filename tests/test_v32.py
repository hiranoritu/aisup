"""v3.2-same-cycle（2026-12-24）：D_adapt・S は手入力の変更だけを数える、E の再テスト型の間の編集は手入力に限る。
判定規則の順番と閾値は変えない。"""
import json
import os

import pytest

from engine import make_config, replay
from engine.config import config_for_rule_version

from builder import F, Log, code_block

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V32 = make_config()
V31 = config_for_rule_version("v3.1-same-cycle")
_T = json.load(open(os.path.join(ROOT, "tasks", "main_swap.json"), encoding="utf-8"))
REF, ST = _T["reference_solution"], _T["starter_code"]
GOOD = "    int tmp = *a;\n    *a = *b;\n    *b = tmp;"
BAD = "    int *tmp = a;\n    a = b;\n    b = tmp;"
R1 = REF.replace(GOOD, BAD)
# 違いの大きい 1 回目の回答（swap の中身・呼び出し・表示・初期化・余分な行）
R1_BIG = (R1.replace("swap_ptr(&x, &y);", "swap_ptr(x, y);")
          .replace('printf("pointer: x=%d y=%d\\n", x, y);', 'printf("%d %d\\n", x, y);')
          .replace("void swap_value(int a, int b) {", "void swap_value(int a, int b) {\n    printf(\"start\\n\");")
          .replace("int x, y;", "int x = 0, y = 0;"))
HAND = "\n    int unused = 0;\n    unused = unused + 1;\n    if (unused > 5) {\n        printf(\"big\\n\");\n    }"


def submit(log):
    log.add("TASK_SUBMIT_REQUEST", {})


def fix_scenario(kind, first=R1):
    log = Log()
    log.task("main_swap", starter=ST)
    p = log.ask("全部書いて", F(h1=1))
    r1 = log.respond(code_block(first), p)
    log.paste_replace_all(first, r1)
    log.run("3 5")
    p2 = log.ask("動かないから直して", F(followup=1, h1=1, h2=1))
    if kind == "fragment":
        r2 = log.respond(code_block(GOOD.strip()), p2)
        off = log.doc.index(BAD)
        log.edit(off, len(BAD), GOOD, "paste", {"type": "ai", "response_id": r2, "block_id": "0"})
    else:
        r2 = log.respond(code_block(REF), p2)
        log.paste_replace_all(REF, r2)
    if kind == "hand":
        log.type_at("int tmp = *a;", HAND)
    log.run("3 5")
    submit(log)
    return log


@pytest.mark.parametrize("kind,first,ru", [
    ("whole", R1, "Passive"),        # 場面1：全体を貼る → 直ったコード全体を貼り直す
    ("fragment", R1, "Passive"),     # 場面2：2 回目は修正の断片だけを貼る
    ("hand", R1, "Active"),          # 場面3：その後に手入力で書き換える（D_adapt ≥ 0.10）
    ("whole", R1_BIG, "Passive"),    # 違いの大きい場面：1 回目の回答が最後のコードに残っていない
])
def test_D_adapt_counts_only_hand_changes(kind, first, ru):
    c = replay(fix_scenario(kind, first).events, V32).cycles[0]
    assert c.ru == ru, (c.ru_reason, c.features["D_adapt"], c.features.get("blocks"))
    if ru == "Passive":
        assert c.features["ai_tokens"] >= 20 and c.features["D_adapt"] == 0.0 and c.features["S"] == 0
    else:
        assert c.features["D_adapt"] >= 0.10 and c.features["hand_change"] is True


def test_big_difference_was_active_in_v31():
    c = replay(fix_scenario("whole", R1_BIG).events, V31).cycles[0]
    assert (c.ru, c.ru_basis) == ("Active", ["D_adapt"])


def test_block_not_in_final_code_is_excluded():
    c = replay(fix_scenario("whole", R1_BIG).events, V32).cycles[0]
    assert len(c.features["blocks_not_in_final_code"]) == 1
    assert [b["block"] for b in c.features["blocks"]] == [c.features["D_block"]]


def retest_scenario(hand):
    log = Log()
    log.task("main_swap", starter=ST)
    p = log.ask("全部書いて", F(h1=1))
    r1 = log.respond(code_block(R1), p)
    log.paste_replace_all(R1, r1)
    log.run("3 5")
    log.run("-2 7")                                       # 2 種類の入力で実行
    if hand:
        off = log.doc.index(BAD)
        log.edit(off, len(BAD), GOOD, "typed")            # 間の編集が手入力
    else:
        p2 = log.ask("直して", F(followup=1, h1=1))
        r2 = log.respond(code_block(REF), p2)
        log.paste_replace_all(REF, r2)                    # 間の編集が貼り付け
    log.run("3 5")                                        # 前の入力で再実行
    submit(log)
    return log


def test_retest_with_paste_in_between_is_not_E():
    c = replay(retest_scenario(False).events, V32).cycles[0]
    assert (c.features["E"], c.ru) == (0, "Passive")
    assert replay(retest_scenario(False).events, V31).cycles[0].features["E"] == 1    # v3.1 は貼り付けでも E=1


def test_retest_with_hand_edit_in_between_is_E():
    c = replay(retest_scenario(True).events, V32).cycles[0]
    assert (c.features["E"], c.ru) == (1, "Constructive")


def test_hand_typing_overwritten_by_later_paste_still_counts():
    """手で打った文字が後の貼り付けで消えても、写しの証拠がなければ手入力の編集に数える（仮説と検証の後に貼っても C）。"""
    from builder import PROG_A, PROG_B
    log = Log()
    log.task("m1")
    p = log.ask("値渡しだから変わらないのだと思う", F(h2=1, h3=1))
    r = log.respond(code_block(PROG_A), p)
    log.type_replace_all(PROG_B)
    log.run("1")
    log.run("2")
    log.type_at("swap(&a, &b);", "\n    swap(&a, &b);")
    log.run("1")
    log.paste_replace_all(PROG_A, r)
    submit(log)
    c = replay(log.events, V32).cycles[0]
    assert c.ru == "Constructive" and c.features["typing_counts_as_hand"] is True


def test_post_task_E_retest_needs_hand_edit():
    log = Log()
    log.task("p1", phase="post", starter=REF)
    log.run("3 5")
    log.run("-2 7")
    log.edit(0, len(REF), R1, "bulk")                     # まとめた入力（手入力ではない）
    log.run("3 5")
    log.add("TASK_END", {"reason": "completed"})
    assert replay(log.events, V32).task_E["p1"]["E"] == 0
    assert replay(log.events, V31).task_E["p1"]["E"] == 1


def test_selection_from_question_side_is_ai_for_code_part(tmp_path):
    """D（rec-2）：自分の質問の途中から選択してコピーして貼っても、コード部分は AI 由来。"""
    from server_helpers import PROG_A, Script, cev, make_app, start
    from engine.document import origin_kind
    script = Script()
    app = make_app(tmp_path, script, engine_cfg=V32)
    s = start(app, "adaptive")
    script.features["全部書いて"] = F(h1=1)
    s.submit_prompt("全部書いて")
    head = "書いて\nAI\n"
    ins = head + PROG_A
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": 0, "delete_len": len(s.engine.doc.text),
                                              "insert_text": ins, "kind": "paste"}}])
    labels = s.engine.doc.origins
    assert all(origin_kind(labels[i]) == "external" for i in range(len(head)))
    assert all(origin_kind(labels[i]) == "ai" for i in range(len(head), len(ins) - 1))


def test_versions():
    from engine.config import config_hash
    assert V32["rule_version"] == "v3.2-same-cycle"
    assert config_hash(V31) == "906ad083e2ce6c3d" and "D_S_rule" not in V31
