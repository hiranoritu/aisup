"""写し入力の検出（v1.5-dev.3、2026-12-14）。engine/transcribe.py。

AI の回答のコードを見ながら手で打ち直した文字を、由来 ai_transcribed として C に含める。
判定規則（RU の P/A/C/保留）は変えない。閾値は engine/config.py の transcribe（暫定）。
"""
import json

from engine import replay
from engine.config import config_for_rule_version, make_config
from engine.document import origin_kind

from builder import LEGACY, PROG_B, F, Log, code_block


def only(eng):
    """最初のサイクル（再生の終わりに "next" のサイクルも閉じるので、2つ目は見ない）。"""
    return eng.cycles[0]


def one_cycle(edit_fn, prog=PROG_B, run=True, starter=""):
    log = Log()
    log.task("t1", starter=starter)
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(prog), p)
    edit_fn(log, r)
    if run:
        log.run("")
    log.ask("next", F(h2=1))
    return log, r


def test_retyped_almost_verbatim_is_transcribed_and_passive():
    log, r = one_cycle(lambda log, r: log.type_replace_all(PROG_B))
    c = only(replay(log.events, LEGACY))
    f = c.features
    assert f["C_transcribed"] >= 0.8 and f["C_paste"] == 0 and f["C"] == f["C_transcribed"]
    assert f["transcribe_matches"][0]["response_id"] == r and f["transcribe_matches"][0]["normalized"] == 0
    assert c.ru == "Passive" and c.ru_reason == "rule3"


def test_retyped_with_renamed_variable_is_found_by_normalized_comparison():
    renamed = PROG_B.replace("tmp", "t")
    log, _ = one_cycle(lambda log, r: log.type_replace_all(renamed))
    c = only(replay(log.events, LEGACY))
    m = c.features["transcribe_matches"][0]
    assert m["normalized"] > 0 and m["exact"] > 0          # 名前を変えた所は識別子をそろえた比較で一致
    assert c.features["C_transcribed"] >= 0.8
    assert c.features["D_adapt"] < 0.10 and c.ru == "Passive"


def test_retyped_with_structural_change_is_transcribed_and_active_by_S():
    changed = PROG_B.replace("    swap(&a, &b);\n",
                             "    if (a > b) {\n        swap(&a, &b);\n    }\n    for (int i = 0; i < 2; i++) {\n"
                             "        printf(\"%d\\n\", i);\n    }\n")
    log, _ = one_cycle(lambda log, r: log.type_replace_all(changed))
    c = only(replay(log.events, LEGACY))
    assert c.features["transcribed_tokens"] > 0
    assert c.features["S"] == 1 and c.ru == "Active" and "S" in c.ru_basis


def test_own_code_matching_only_boilerplate_is_not_transcribed():
    own = """#include <stdio.h>
int main(void) {
    int n;
    scanf("%d", &n);
    while (n > 0) {
        n--;
    }
    return 0;
}"""
    log, _ = one_cycle(lambda log, r: log.type_replace_all(own))
    c = only(replay(log.events, LEGACY))
    assert c.features["transcribed_tokens"] == 0 and c.features["transcribe_matches"] == []


def test_paste_then_modify_is_unchanged_from_previous_version():
    def edit(log, r):
        log.paste_replace_all(PROG_B, r)
        log.type_at("int tmp = *x;", "\n    if (*x > 0) {\n        printf(\"pos\\n\");\n    }")
    log, _ = one_cycle(edit)
    new, old = only(replay(log.events, LEGACY)), only(replay(log.events, config_for_rule_version("v1.5-dev.2")))
    assert (new.ru, new.ru_reason, new.features["C"], new.features["D_adapt"], new.features["S"]) == \
        (old.ru, old.ru_reason, old.features["C"], old.features["D_adapt"], old.features["S"])
    assert new.features["transcribed_tokens"] == 0 and new.features["C_transcribed"] == 0


def test_mixed_paste_and_transcription_counts_both():
    head, tail = PROG_B.split("int main(void) {")
    tail = "int main(void) {" + tail

    def edit(log, r):
        log.paste_replace_all(head, r)                 # swap 関数は貼り付け
        log.edit(len(log.doc), 0, tail, "typed")        # main は見ながら手入力
    log, _ = one_cycle(edit)
    f = only(replay(log.events, LEGACY)).features
    assert f["C_paste"] > 0 and f["C_transcribed"] > 0
    assert abs(f["C"] - (f["C_paste"] + f["C_transcribed"])) < 1e-3


def test_code_typed_before_the_response_is_not_transcribed():
    log = Log()
    log.task("t1")
    p = log.ask("q", F(h2=1))
    log.type_replace_all(PROG_B)                       # 回答が表示される前に打った
    log.respond(code_block(PROG_B), p)
    log.run("")
    log.ask("next", F(h2=1))
    f = only(replay(log.events, LEGACY)).features
    assert f["transcribed_tokens"] == 0 and f["C"] == 0


def test_transcribed_code_tested_fixed_and_retested_is_constructive():
    def edit(log, r):
        log.type_replace_all(PROG_B)
        for stdin in ("1", "2"):
            log.add("COMPILE", {"ok": True})
            log.run(stdin)
        log.type_at("int a = 1, b = 2;", "\n    a = a + 1;")
        log.add("COMPILE", {"ok": True})
        log.run("1")
    log, _ = one_cycle(edit, run=False)
    c = only(replay(log.events, LEGACY))
    assert c.features["C_transcribed"] > 0.5
    assert c.features["E"] == 1 and c.features["T_test"] >= 2 and c.ru == "Constructive"


def test_transcription_is_reproducible_on_replay_and_tracked_as_origin():
    log, r = one_cycle(lambda log, r: log.type_replace_all(PROG_B))
    e1, e2 = replay(log.events, LEGACY), replay(log.events, LEGACY)
    assert e1.cycles[0].features == e2.cycles[0].features
    assert e1.doc.origins == e2.doc.origins
    kinds = {origin_kind(o) for o in e1.doc.origins}
    assert "ai_transcribed" in kinds
    assert any(o.endswith(f"@{r}:0") for o in e1.doc.origins if o.startswith("ai_transcribed@c1@"))


def test_responses_from_older_cycles_within_range():
    """前のサイクルの回答を見ながら、次のサイクルで打った場合も比べる（cycles_back の範囲内）。"""
    log = Log()
    log.task("t1")
    p = log.ask("q1", F(h2=1))
    log.respond(code_block(PROG_B), p)
    p2 = log.ask("q2", F(h2=1))
    log.respond("説明だけです。", p2)
    log.type_replace_all(PROG_B)
    log.run("")
    log.ask("q3", F(h2=1))
    eng = replay(log.events, LEGACY)
    assert eng.cycles[1].features["transcribed_tokens"] > 0
    far = make_config({"transcribe": {"cycles_back": 0}})
    assert replay(log.events, far).cycles[1].features["transcribed_tokens"] == 0


def test_real_task_filling_blanks_by_typing_matches_pasting_the_same_parts():
    """実際の課題（main_swap）で初期コードの空欄を埋める場合：手入力の写しは、同じ部分の貼り付けと同じ C になる。"""
    d = json.load(open("tasks/main_swap.json", encoding="utf-8"))
    st, ref = d["starter_code"], d["reference_solution"]
    parts = [("/* 引数を書く */", "int *a, int *b"),
             ("/* ここに書く */", "int tmp = *a;\n    *a = *b;\n    *b = tmp;"),
             ("/* swap_ptr を呼ぶ */", "swap_ptr(&x, &y);")]

    def fill(kind):
        def edit(log, r):
            src = {"type": "ai", "response_id": r, "block_id": "0"} if kind == "paste" else None
            for old, new in parts:
                i = log.doc.index(old)
                log.edit(i, len(old), new, kind, src)
        log, _ = one_cycle(edit, prog=ref, starter=st)
        return only(replay(log.events, LEGACY)).features
    typed, pasted = fill("typed"), fill("paste")
    assert typed["C"] == pasted["C"] and typed["C_transcribed"] == pasted["C_paste"] > 0
