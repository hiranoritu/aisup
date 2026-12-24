"""仕様 v1.4 §10 の受け入れ条件（RU 特徴量の見直し）。"""
from engine import make_config, replay
from engine.config import config_for_rule_version, config_hash

from builder import PROG_A, F, Log, code_block

V13 = config_for_rule_version("v1.3")
V14 = config_for_rule_version("v1.4")   # v1.5 では介入判定だけが変わる（RU の規則は v1.4 と同じ）

# ---------------------------------------------------------------- 共通の部品
STARTER_MAIN = """#include <stdio.h>

int main(void) {
    int x, y;
    scanf("%d %d", &x, &y);
    printf("%d %d\\n", x, y);
    return 0;
}"""

AI_SWAP_PROGRAM = """#include <stdio.h>
void swap(int *a, int *b) {
    int tmp = *a;
    *a = *b;
    *b = tmp;
}
int main(void) {
    int x = 1, y = 2;
    swap(&x, &y);
    printf("%d %d\\n", x, y);
    return 0;
}"""

AI_SWAP_FUNC = """void swap(int *a, int *b) {
    int tmp = *a;
    *a = *b;
    *b = tmp;
}"""

SWAP_FUNC_PASTE = AI_SWAP_FUNC + "\n"


def ai_src(r: str) -> dict:
    return {"type": "ai", "response_id": r, "block_id": "0"}


def paste_at(log: Log, anchor: str, text: str, r: str, after: bool = False) -> None:
    i = log.doc.index(anchor) + (len(anchor) if after else 0)
    log.edit(i, 0, text, "paste", ai_src(r))


def rename_all(log: Log, old: str, new: str, start_anchor: str) -> None:
    """start_anchor 以降の識別子 old を new に打ち直す（1個ずつ）。"""
    import re
    base = log.doc.index(start_anchor)
    while True:
        m = re.search(rf"\b{old}\b", log.doc[base:])
        if not m:
            return
        log.edit(base + m.start(), len(old), new, "typed")


def compile_fail(log: Log) -> None:
    log.add("COMPILE", {"ok": False, "exit_code": 1, "diagnostics": "error: expected ';'"})


def only(eng):
    assert len(eng.cycles) == 1
    return eng.cycles[0]


# ---------------------------------------------------------------- D_adapt：既存コードの挿入
def integration_log() -> Log:
    """自分の #include と main（scanf 付き）に、AI の swap 関数と呼び出しを貼っただけ。"""
    log = Log()
    log.task("t1", starter=STARTER_MAIN)
    p = log.ask("swap を使いたい", F(h2=1))
    r = log.respond(code_block(AI_SWAP_PROGRAM), p)
    paste_at(log, "int main(void)", SWAP_FUNC_PASTE, r)
    paste_at(log, "    printf", "    swap(&x, &y);\n", r)
    log.run("3 4")
    return log


def test_existing_code_wrapping_is_not_counted_in_D_adapt():
    c = only(replay(integration_log().events, V14))
    f = c.features
    assert f["mapping_kind"] == "function"
    # 自分の main にもともとあった scanf の行（初期コード由来）は D の挿入には入るが、D_adapt からは除かれる
    assert f["D_integration_tokens"] > 0
    assert f["D_integration_inserted"] == f["D_integration_tokens"]
    assert f["D"] >= 0.10
    assert f["D_adapt"] < f["D"]
    assert f["D_adapt"] < 0.10
    assert "D_adapt" not in c.ru_basis


# ---------------------------------------------------------------- D_adapt：既存の名前への置き換え
STARTER_WITH_SWAP = """#include <stdio.h>
void swap(int *p, int *q) {
}
int main(void) {
    int x = 1, y = 2;
    swap(&x, &y);
    printf("%d %d\\n", x, y);
    return 0;
}"""


def rename_to_existing_log() -> Log:
    """AI の swap を貼り、変数名 a・b をサイクル開始時のコードにある p・q に打ち直しただけ。"""
    log = Log()
    log.task("t1", starter=STARTER_WITH_SWAP)
    p = log.ask("swap の中身は？", F(h2=1))
    r = log.respond(code_block(AI_SWAP_FUNC), p)
    i = log.doc.index("void swap")
    j = log.doc.index("int main")
    log.edit(i, j - i, SWAP_FUNC_PASTE, "paste", ai_src(r))   # 自分の空の swap を AI の swap で置き換える
    rename_all(log, "a", "p", "void swap")
    rename_all(log, "b", "q", "void swap")
    log.run("")
    return log


def test_rename_to_existing_names_keeps_D_adapt_below_threshold():
    c = only(replay(rename_to_existing_log().events, V14))
    f = c.features
    assert f["D"] >= 0.10                      # D は 0.10 以上でもよい
    assert f["D_adapt"] < 0.10
    assert f["D_integration_replaced"] >= 6    # a・b の出現それぞれ
    assert c.ru != "Active" or "D_adapt" not in c.ru_basis


def test_rename_to_existing_names_was_active_under_v13():
    """規則変更の影響：v1.3（D）では Active、v1.4（D_adapt）では D による Active にならない。"""
    log = rename_to_existing_log()
    c13 = only(replay(log.events, V13))
    c14 = only(replay(log.events, V14))
    assert c13.ru == "Active" and c13.ru_basis == ["D"]
    assert c14.ru != "Active"
    assert c13.rule_version == "v1.2-dev.2" and c14.rule_version == "v1.4-dev.1"


# ---------------------------------------------------------------- D_adapt：従来どおり数えるもの
def test_rename_to_new_names_is_counted():
    log = Log()
    log.task("t1", starter=STARTER_MAIN)
    p = log.ask("swap の書き方", F(h2=1))
    r = log.respond(code_block(AI_SWAP_FUNC), p)
    paste_at(log, "int main(void)", SWAP_FUNC_PASTE, r)
    rename_all(log, "a", "first", "void swap")    # サイクル開始時のコードにない名前
    rename_all(log, "b", "second", "void swap")
    log.run("")
    c = only(replay(log.events, V14))
    f = c.features
    assert f["D_integration_tokens"] == 0
    assert f["D_adapt"] == f["D"] and f["D_adapt"] >= 0.10
    assert c.ru == "Active" and "D_adapt" in c.ru_basis


def test_added_processing_is_counted():
    log = Log()
    log.task("t1")
    log.cycle_active_modify(F(h2=1))
    c = only(replay(log.events, V14))
    f = c.features
    assert f["D_integration_tokens"] == 0
    assert f["D_adapt"] == f["D"] and f["D_adapt"] >= 0.10
    assert c.ru == "Active" and "D_adapt" in c.ru_basis


# ---------------------------------------------------------------- T_test・T_fix・E
def compile_error_log(with_failed_runs: bool) -> Log:
    """仮説を述べて質問 → AI コードを貼る → 修正とコンパイルの失敗を繰り返すだけ。"""
    log = Log()
    log.task("t1")
    p = log.ask("値渡しだから変わらないのだと思う", F(h2=1, h3=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    for k, stdin in enumerate(("1", "2", "1", "2")):
        log.type_at("return 0;", f" /* {k} */")          # 中身の変わる修正
        compile_fail(log)
        if with_failed_runs:
            # 端末側が失敗した実行も RUN として送った場合（サーバは送らないが、来ても数えない）
            log.add("RUN", {"stdin": stdin, "stdout": "", "exit_code": None, "compile_ok": False})
    return log


def test_compile_error_fixing_does_not_count_as_testing():
    for with_failed_runs in (False, True):
        c = only(replay(compile_error_log(with_failed_runs).events, V14))
        f = c.features
        assert f["T_test"] == 0
        assert f["T_fix"] == 4
        assert f["E"] == 0
        assert c.ru != "Constructive"


def test_failed_runs_were_constructive_under_v13():
    """規則変更の影響：失敗した実行を RUN として数えると、v1.3 では E=1・T>=2 で Constructive になっていた。"""
    log = compile_error_log(with_failed_runs=True)
    c13 = only(replay(log.events, V13))
    assert c13.features["T"] >= 2 and c13.features["E"] == 1 and c13.ru == "Constructive"


def test_runtime_errors_count_as_tests():
    log = Log()
    log.task("t1")
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    log.add("COMPILE", {"ok": True})
    log.add("RUN", {"stdin": "1", "exit_code": -11, "signal": 11})   # 異常終了も動作を確かめた結果
    log.add("COMPILE", {"ok": True})
    log.add("RUN", {"stdin": "2", "exit_code": 0})
    c = only(replay(log.events, V14))
    assert c.features["T_test"] == 2 and c.features["T_fix"] == 0


def test_verification_sequence_with_real_runs_is_constructive():
    """E②：異なる入力2種類でテスト → 修正 → 前のテストを再実行（すべて実際に動いた実行）。"""
    log = Log()
    log.task("t1")
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(PROG_A), p)
    log.paste_replace_all(PROG_A, r)
    for stdin in ("1", "2"):
        log.add("COMPILE", {"ok": True})
        log.run(stdin)
    log.type_at("int a = 3;", " a = a + 1;")
    log.add("COMPILE", {"ok": True})
    log.run("1")
    c = only(replay(log.events, V14))
    assert c.features["E"] == 1 and c.features["T_test"] >= 2 and c.ru == "Constructive"


# ---------------------------------------------------------------- response_latency
def latency_log(away_s: float, with_support: bool = False, read_s: float = 2) -> Log:
    log = Log()
    log.task("t1")
    p = log.ask("q", F(h2=1))
    text = code_block(PROG_A)
    r = log.respond(text, p)
    if with_support:
        log.support("self_explain", "o1")
    log.add("FOCUS_CHANGE", {"away": True, "page_id": "p1", "client_t": 10_000}, dt=1)
    log.add("FOCUS_CHANGE", {"away": False, "page_id": "p1", "client_t": 10_000 + away_s * 1000}, dt=away_s)
    log.add("COPY_FROM_AI", {"response_id": r, "block_id": "0"}, dt=read_s)
    log.paste_replace_all(PROG_A, r)
    log.run("")
    return log


def test_response_latency_excludes_time_away():
    c = only(replay(latency_log(30).events, V14))
    assert c.features["response_latency"] == 3.0      # 経過 33 秒 − 離脱 30 秒
    n = len(code_block(PROG_A))
    assert c.features["response_latency_per_100chars"] == round(3.0 / (n / 100), 2)
    assert c.features["response_latency_reason"] == ""


def test_response_latency_starts_after_support_end():
    log = latency_log(0, with_support=True)
    end_t = next(e.t for e in log.events if e.type == "SUPPORT_END")
    copy_t = next(e.t for e in log.events if e.type == "COPY_FROM_AI")
    c = only(replay(log.events, V14))
    assert c.features["response_latency"] == round(copy_t - end_t, 1)


def test_response_latency_does_not_change_states():
    base = replay(latency_log(30).events, V14)
    for away_s, read_s, want in ((5, 2, 3.0), (30, 62, 63.0), (0, 0.5, 1.5)):
        e = replay(latency_log(away_s, read_s=read_s).events, V14)
        assert e.cycles[0].features["response_latency"] == want
        assert [c.state for c in e.cycles] == [c.state for c in base.cycles]
        assert [(c.ru, c.ru_basis) for c in e.cycles] == [(c.ru, c.ru_basis) for c in base.cycles]
        assert [d.support_type for d in e.decisions] == [d.support_type for d in base.decisions]


def test_response_latency_unknown_after_reload_while_away():
    log = Log()
    log.task("t1")
    p = log.ask("q", F(h2=1))
    r = log.respond(code_block(PROG_A), p)
    log.add("FOCUS_CHANGE", {"away": True, "page_id": "p1", "client_t": 1000})
    log.add("FOCUS_CHANGE", {"away": False, "page_id": "p2", "client_t": 50})   # 離脱中に読み直した
    log.paste_replace_all(PROG_A, r)
    c = only(replay(log.events, V14))
    assert c.features["response_latency"] is None
    assert c.features["response_latency_reason"] == "away_length_unknown"


# ---------------------------------------------------------------- v1.3 の規則での再生
def test_v13_rule_version_reproduces_previous_config():
    assert V13["rule_version"] == "v1.2-dev.2"
    assert config_hash(V13) == "3f029787d1bc84d3"     # v1.4 にする前の既定設定のハッシュ
    assert config_for_rule_version("v1.2-dev.2") == V13
    assert config_for_rule_version("v1.4") == V14
    assert V14["rule_version"] == "v1.4-dev.1"
    assert config_hash(V14) == "1e4830b6240290fe"     # v1.5 にする前の既定設定のハッシュ
    v15 = config_for_rule_version("v1.5")
    # 2026-12-24：既定は v3-same-cycle になった。v1.5 の別名は v1.5 系の最後の版（dev.8）
    assert v15 == config_for_rule_version("v1.5-dev.8") and v15["policy"]["decision_rule"] == "hs_now_ru_prev"
    assert make_config()["policy"]["decision_rule"] == "same_cycle"
    # サイクル状態の規則は v1.4 と同じ（違うのは介入判定の設定、off_task の根拠の要否、v1.5-dev.3 の写し入力の検出）
    strip = lambda c: {k: v for k, v in c.items()
                       if k not in ("rule_version", "policy", "ru_finalize_timeout_ms", "off_task_span_required",
                                    "transcribe", "C_rule", "c_min_ai_tokens", "hs_rule", "D_requires_edit")}
    assert strip(v15) == strip(V14)
    # v1.5-dev.1（off_task を変える前）の設定も再現できる
    v151 = config_for_rule_version("v1.5-dev.1")
    assert config_hash(v151) == "953a14554fdaf793" and "off_task_rule" not in v151["policy"]
    # v1.5-dev.2（写し入力の検出を入れる前）の設定も再現できる
    v152 = config_for_rule_version("v1.5-dev.2")
    assert config_hash(v152) == "4079956cf7fc9950" and "transcribe" not in v152
    # v1.5-dev.3（C の分母を変える前）の設定も再現できる
    v153 = config_for_rule_version("v1.5-dev.3")
    assert config_hash(v153) == "f31ecc76927f0008" and "C_rule" not in v153 and "transcribe" in v153


def test_same_log_replays_under_both_rule_versions():
    log = integration_log()
    e13, e14 = replay(log.events, V13), replay(log.events, V14)
    assert [c.cycle_id for c in e13.cycles] == [c.cycle_id for c in e14.cycles]
    assert e13.cycles[0].config_hash == "3f029787d1bc84d3"
    assert e14.cycles[0].config_hash == config_hash(V14)


def test_unknown_rule_version_is_rejected():
    import pytest
    with pytest.raises(ValueError):
        config_for_rule_version("v9.9")
