"""作業0（2026-12-14）：エディタの操作で、CODE_EDIT の再生とスナップショットが食い違わないことの確認。

画面（web/app.js）は、input イベントごとに「選択範囲と入力文字から作る正確な編集」か、作れないときは
直前の内容との差分（diffEdit）を送る。ここでは画面が送るのと同じ形の編集の列を作ってサーバに送り、
最後のスナップショットと一致する（snapshot_mismatch が出ない）ことを確かめる。
ブラウザ自体の動き（日本語入力の変換中に input が出る順番など）はここでは再現できないので、REPORT に手順を書く。
"""
import pytest

from server_helpers import F, Script, cev, make_app, start


def diff_edit(a: str, b: str) -> dict:
    """web/app.js の diffEdit と同じ計算（共通の接頭辞・接尾辞を除いた1つの置換）。"""
    p = 0
    n = min(len(a), len(b))
    while p < n and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    return {"offset": p, "delete_len": len(a) - p - s, "insert_text": b[p:len(b) - s]}


def send_states(s, states, kind="typed", input_type="insertText"):
    """エディタの内容が states の順に変わったときに画面が送る記録。"""
    prev = s.engine.doc.text
    items = []
    for cur in states:
        e = diff_edit(prev, cur)
        if e["delete_len"] or e["insert_text"]:
            items.append({"type": "CODE_EDIT", "payload": {**e, "kind": kind, "input_type": input_type,
                                                           "task_id": s.task.task_id}})
        prev = cur
    cev(s, items)
    return prev


def check_snapshot(s, text):
    cev(s, [{"type": "CODE_SNAPSHOT", "payload": {"text": text, "reason": "interval", "task_id": s.task.task_id}}])
    assert s.engine.doc.text == text
    assert not [a for a in s.engine.anomalies if a["anomaly"] == "snapshot_mismatch"]


@pytest.fixture
def s(tmp_path):
    return start(make_app(tmp_path, Script()), "adaptive")


def test_ime_composition_in_comment_and_string(s):
    base = s.engine.doc.text
    pos = base.index("{") + 1
    pre, post = base[:pos], base[pos:]
    # 変換中は insertCompositionText が続き、未確定の文字が何度も置き換わる（差分で送る）
    steps = ["\n    // n", "\n    // に", "\n    // にほ", "\n    // にほん", "\n    // 日本", "\n    // 日本語",
             "\n    // 日本語です", "\n    // 日本語です\n    printf(\"か\");", "\n    // 日本語です\n    printf(\"確認\");"]
    final = send_states(s, [pre + x + post for x in steps], input_type="insertCompositionText")
    check_snapshot(s, final)


def test_undo_redo(s):
    base = s.engine.doc.text
    a = send_states(s, [base + "int x;\n", base + "int x;\nint y;\n"])
    send_states(s, [base + "int x;\n", base], kind="undo", input_type="historyUndo")
    final = send_states(s, [base + "int x;\n", a], kind="redo", input_type="historyRedo")
    check_snapshot(s, final)


def test_multiline_select_replace_and_line_delete_and_move(s):
    base = s.engine.doc.text
    lines = base.split("\n")
    replaced = "\n".join(lines[:2] + ["/* 置き換え */"] + lines[5:])            # 複数行を選んで打ち替え
    deleted = "\n".join(replaced.split("\n")[:1] + replaced.split("\n")[2:])    # 1行削除
    ls = deleted.split("\n")
    moved = "\n".join([ls[1], ls[0]] + ls[2:])                                   # 行の入れ替え（切り取り→貼り付け相当）
    final = send_states(s, [replaced, deleted, moved], kind="other", input_type="insertReplacementText")
    check_snapshot(s, final)


def test_auto_indent_and_dedent_edits(s):
    """codekeys.js：{ の後の改行（字下げつき）と、空白だけの行での } の字下げそろえは、範囲を置き換える1回の編集。"""
    base = s.engine.doc.text
    pos = base.index("{") + 1
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": pos, "delete_len": 0, "insert_text": "\n    if (1) {\n        ",
                                              "kind": "typed", "auto": "indent", "task_id": s.task.task_id}}])
    t = s.engine.doc.text
    at = pos + len("\n    if (1) {\n        ")
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": at, "delete_len": 0, "insert_text": "x = 1;\n        ",
                                              "kind": "typed", "auto": "indent", "task_id": s.task.task_id}}])
    ls = s.engine.doc.text.rfind("\n", 0, at + len("x = 1;\n        ")) + 1
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": ls, "delete_len": 8, "insert_text": "    }",
                                              "kind": "typed", "auto": "dedent", "task_id": s.task.task_id}}])
    expected = t[:at] + "x = 1;\n    }" + t[at:]
    check_snapshot(s, expected)


def test_snapshot_mismatch_makes_ru_unknown_with_reasons(tmp_path):
    """由来を信用できない範囲を含むサイクルは RU を保留にし、理由を残す（既存の動きの確認）。"""
    script = Script()
    script.features = {"q1": F(h2=1), "q2": F(h2=1)}
    app = make_app(tmp_path, script)
    s = start(app, "adaptive")
    s.submit_prompt("q1")
    cev(s, [{"type": "CODE_SNAPSHOT", "payload": {"text": s.engine.doc.text + "/* 記録にない変更 */",
                                                  "task_id": s.task.task_id}}])
    s.run_code(s.engine.doc.text, "")
    s.submit_prompt("q2")
    c = s.engine.cycles[-1]
    assert c.ru == "Unknown"
    assert "snapshot_mismatch" in c.features["gap_reasons"]
    assert any(r.startswith("origin:") or r.endswith("edit_log_gap") for r in c.unknown_reasons)
