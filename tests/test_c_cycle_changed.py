"""C の分母の変更（v1.5-dev.4、2026-12-14）と AI 由来トークンの最小量（c_min_ai_tokens）。

C ＝ このサイクルで入力・変更され終了時点で残っているトークンのうち、AI 由来（貼り付け・写し）の割合。
初期コードや前のサイクルから変わらずに残っている部分は分母に入れない（D_adapt で組み込みのための変更を
除くのと同じ考え方）。旧定義（対象範囲全体を分母とする値）は C_range として記録だけ残す。
AI 由来のトークンが c_min_ai_tokens 未満のサイクルには、C による規則3（Passive）を当てはめない。
"""
import json

from engine import replay
from engine.config import config_for_rule_version

from builder import LEGACY, PROG_B, F, Log, code_block

DEV3 = config_for_rule_version("v1.5-dev.3")

_TASK = json.load(open("tasks/main_swap.json", encoding="utf-8"))
STARTER, REF = _TASK["starter_code"], _TASK["reference_solution"]
BLANK_ARGS, BLANK_BODY, BLANK_CALL = "/* 引数を書く */", "/* ここに書く */", "/* swap_ptr を呼ぶ */"
ANS_ARGS, ANS_BODY, ANS_CALL = "int *a, int *b", "int tmp = *a;\n    *a = *b;\n    *b = tmp;", "swap_ptr(&x, &y);"


def swap_cycle(edit_fn, prog=REF, starter=STARTER):
    """課題 main_swap：質問 → AI がコードを回答 → 編集 → 実行1回 → 次の質問（Q=0）。最初のサイクルを返す。"""
    log = Log()
    log.task("main_swap", starter=starter)
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(prog), p)
    edit_fn(log, r)
    log.run("")
    log.ask("next", F(h2=1))
    return log, replay(log.events, LEGACY).cycles[0]


def fill(log, old, new, kind="typed", r=None):
    i = log.doc.index(old)
    log.edit(i, len(old), new, kind, {"type": "ai", "response_id": r, "block_id": "0"} if kind == "paste" else None)


def fill_all(kind):
    def edit(log, r):
        for old, new in ((BLANK_ARGS, ANS_ARGS), (BLANK_BODY, ANS_BODY), (BLANK_CALL, ANS_CALL)):
            fill(log, old, new, kind, r)
    return edit


def test_filling_blanks_by_transcribing_is_passive():
    _, c = swap_cycle(fill_all("typed"))
    f = c.features
    assert f["Q"] == 0
    assert f["C"] >= 0.95 and f["C_transcribed"] == f["C"] and f["c_num"] >= 20
    assert f["C_range"] < 0.5                                   # 旧定義では初期コードで薄まっていた
    assert c.ru == "Passive" and c.ru_reason == "rule3"


def test_filling_blanks_by_pasting_is_passive():
    _, c = swap_cycle(fill_all("paste"))
    f = c.features
    assert f["C"] >= 0.95 and f["C_paste"] == f["C"] and f["C_range"] < 0.5
    assert c.ru == "Passive" and c.ru_reason == "rule3"
    # dev.3 では同じログが Passive にならない（C は対象範囲全体が分母）
    old = replay(swap_cycle(fill_all("paste"))[0].events, DEV3).cycles[0]
    assert old.features["C"] == f["C_range"] and old.ru != "Passive"


def test_whole_paste_is_passive_as_before():
    log, c = swap_cycle(lambda log, r: log.paste_replace_all(REF, r))
    assert c.features["C"] == 1.0 and c.ru == "Passive"
    old = replay(log.events, DEV3).cycles[0]
    assert (old.features["C"], old.ru) == (1.0, "Passive")


def test_filling_blanks_with_own_code_is_not_passive():
    def edit(log, r):
        fill(log, BLANK_ARGS, "int *p, int *q")
        fill(log, BLANK_BODY, "if (p == q) return;\n    *p = *p + *q;\n    *q = *p - *q;\n    *p = *p - *q;")
        fill(log, BLANK_CALL, "swap_ptr(&x, &y);")
    _, c = swap_cycle(edit)
    f = c.features
    assert f["transcribed_tokens"] == 0 and f["C"] < 0.2
    assert c.ru != "Passive"


def test_half_pasted_half_own_is_not_passive():
    def edit(log, r):
        fill(log, BLANK_ARGS, ANS_ARGS, "paste", r)
        fill(log, BLANK_BODY, ANS_BODY, "paste", r)
        fill(log, BLANK_CALL, "swap_ptr(&x, &y);\n    if (x > y) {\n        printf(\"x > y\\n\");\n    }")
    _, c = swap_cycle(edit)
    f = c.features
    assert 0.4 <= f["C"] <= 0.6
    assert c.ru != "Passive"


SMALL_START = """#include <stdio.h>
void swap(int *x, int *y) {
    int tmp = *x;
    *x = *x;
    *y = tmp;
}
int main(void) {
    int a = 1, b = 2;
    swap(&a, &b);
    printf("%d %d\\n", a, b);
    return 0;
}"""
SMALL_FIX = "    *x = *y;\n    *y = tmp;"


def small_fix_log():
    """1〜2行（20トークン未満）の修正例を貼り付けただけ。"""
    log = Log()
    log.task("t1")
    p0 = log.ask("q0", F(h2=1))
    log.respond("説明だけです。", p0)
    log.type_replace_all(SMALL_START)                 # 前のサイクルで自分で書いたコード
    log.run("")
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(SMALL_FIX), p)
    i = log.doc.index("    *x = *x;\n    *y = tmp;")
    log.edit(i, len("    *x = *x;\n    *y = tmp;"), SMALL_FIX, "paste", {"type": "ai", "response_id": r, "block_id": "0"})
    log.run("")
    log.ask("next", F(h2=1))
    return log


def test_small_fix_paste_is_unknown_below_min():
    log = small_fix_log()
    c = replay(log.events, LEGACY).cycles[1]
    f = c.features
    assert f["c_num"] < 20 and f["C"] >= 0.8
    assert c.ru == "Unknown" and c.ru_reason == "ai_tokens_below_min"
    assert "C:ai_tokens_below_min" in c.unknown_reasons
    old = replay(log.events, DEV3).cycles[1]
    assert old.ru == "Passive"                          # dev.3 では P だった


def test_paste_then_structural_change_is_active():
    def edit(log, r):
        log.paste_replace_all(REF, r)
        log.type_at("swap_ptr(&x, &y);", "\n    for (int i = 0; i < 3; i++) {\n        if (x > y) {\n"
                    "            swap_ptr(&x, &y);\n        }\n        printf(\"%d\\n\", i);\n    }")
    log, c = swap_cycle(edit)
    assert c.ru == "Active" and ("S" in c.ru_basis or "D_adapt" in c.ru_basis)
    old = replay(log.events, DEV3).cycles[0]
    assert (old.ru, old.ru_basis) == (c.ru, c.ru_basis)


def test_no_starter_whole_program_cycles_unchanged():
    """初期コードのない演習で、1サイクル目に全体を作る場合は dev.3 と結果が変わらない。"""
    for edit in (lambda log, r: log.paste_replace_all(PROG_B, r),
                 lambda log, r: log.type_replace_all(PROG_B),
                 lambda log, r: (log.paste_replace_all(PROG_B, r),
                                 log.type_at("int tmp = *x;", "\n    if (*x > 0) {\n        printf(\"pos\\n\");\n    }"))):
        log, c = swap_cycle(edit, prog=PROG_B, starter="")
        old = replay(log.events, DEV3).cycles[0]
        assert (c.ru, c.ru_reason, c.features["C"]) == (old.ru, old.ru_reason, old.features["C"])
        assert c.features["C_range"] == c.features["C"]


def test_tokens_typed_and_deleted_within_cycle_are_not_counted():
    def edit(log, r):
        fill_all("paste")(log, r)
        log.type_at(ANS_CALL, "\n    int junk = 1 + 2 + 3 + 4 + 5 + 6;")
        i = log.doc.index("\n    int junk")
        log.edit(i, len("\n    int junk = 1 + 2 + 3 + 4 + 5 + 6;"), "", "typed")
    _, c = swap_cycle(edit)
    _, ref = swap_cycle(fill_all("paste"))
    assert (c.features["c_den"], c.features["c_num"]) == (ref.features["c_den"], ref.features["c_num"])
