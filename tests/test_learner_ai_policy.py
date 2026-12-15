"""学習者用 AI の回答方針（learner-v2、2026-12-14）と回答の監視（full_program_in_response）。"""
import pytest

import server.response_check as rc
from server.prompts import load_prompt

from server_helpers import Script, make_app, start

FULL_PROGRAM = """ここが違います。直した全体です。
```c
#include <stdio.h>

void swap(int *a, int *b) {
    int t = *a;
    *a = *b;
    *b = t;
}

int main(void) {
    int x = 1, y = 2;
    swap(&x, &y);
    printf("%d %d\\n", x, y);
    return 0;
}
```
"""

SNIPPET = """3 行目が問題です。
```c
int t = *a;
*a = *b;
*b = t;
printf("%d\\n", *a);
return;
```
"""

TARGET_FUNCTION = """swap は次のように書けます。
```c
void swap(int *a, int *b) {
    int t = *a;
    *a = *b;
    *b = t;
}
```
"""

PLACEHOLDER = """```c
void swap(int *a, int *b) {
    /* ここに書く */
}
```
"""


@pytest.fixture(params=["tree_sitter_c", "lexer"])
def method(request, monkeypatch):
    if request.param == "lexer":       # Tree-sitter のない環境での代わりの判定
        monkeypatch.setattr(rc, "_parser", None)
        monkeypatch.setattr(rc, "_parser_err", "disabled for test")
    return request.param


@pytest.mark.parametrize("text, expected, main, targets", [
    (FULL_PROGRAM, 1, True, ["swap"]),
    (SNIPPET, 0, False, []),
    (TARGET_FUNCTION, 1, False, ["swap"]),
    (PLACEHOLDER, 0, False, []),
    ("コードはありません。", 0, False, []),
])
def test_full_program_in_response(method, text, expected, main, targets):
    r = rc.check_response("r1", text, ["swap"])
    assert r["full_program_in_response"] == expected
    det = r["full_program_detail"]
    assert (det["main"], det["target_functions"], det["method"]) == (main, targets, method)


def test_prompt_loaded_and_version_recorded_on_ai_response(tmp_path):
    p = load_prompt("prompts/learner_system.md")
    assert p.version.startswith("learner-v2:")
    assert "{snippet_max_lines}" in p.system and "完成" in p.system
    seen = []
    script = Script()
    orig = script.__call__

    def spy(role, messages):
        if role == "chat":
            seen.append(messages[0]["content"])
        return orig(role, messages)

    app = make_app(tmp_path, spy)
    s = start(app, "adaptive")
    s.submit_prompt("q1")
    ev = [e for e in app.store.events(s.pid) if e.type == "AI_RESPONSE"][-1]
    assert ev.payload["learner_ai_prompt_version"] == app.prompts["learner_system"].version
    assert ev.payload["full_program_in_response"] in (0, 1) and "full_program_detail" in ev.payload
    assert "5 行以内" in seen[-1] and "{snippet_max_lines}" not in seen[-1]
    # 両群で同じシステムプロンプト
    s2 = start(app, "uniform")
    s2.submit_prompt("q1")
    assert seen[-1] == seen[0]


def test_responses_table_and_summary(tmp_path):
    from server.analysis import summarize_responses
    script = Script()
    script.chat = lambda q: FULL_PROGRAM
    app = make_app(tmp_path, script)
    s = start(app, "adaptive")
    s.submit_prompt("q1")
    cols, rows = app.analysis_tables()["responses"]
    assert rows and rows[0]["full_program_in_response"] == 1 and rows[0]["hs_now"]
    summ = summarize_responses(rows)
    assert summ[0]["responses"] == 1 and summ[0]["full_program_ratio"] == 1.0
