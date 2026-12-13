"""コード欄の自動の字下げ（2026-12-13）。画面は insertText の1回の編集として送り、auto を付ける。"""
import os

from server_helpers import Script, cev, make_app, start


def test_auto_indent_edit_is_recorded_as_one_typed_edit(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "adaptive")
    text = s.engine.doc.text
    pos = text.index("{") + 1
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": pos, "delete_len": 0, "insert_text": "\n    ",
                                              "kind": "typed", "input_type": "insertText", "auto": "indent"}}])
    assert s.engine.doc.text == text[:pos] + "\n    " + text[pos:]
    ev = [e for e in app.store.events(s.pid) if e.type == "CODE_EDIT"][-1]
    assert ev.payload["auto"] == "indent" and ev.payload["kind"] == "typed"
    assert not s.engine.anomalies


def test_editor_page_loads_code_keys():
    web = os.path.join(os.path.dirname(__file__), "..", "web")
    html = open(os.path.join(web, "index.html"), encoding="utf-8").read()
    assert html.index("/highlight.js") < html.index("/codekeys.js") < html.index("/phases.js")
    assert "attachCodeKeys(codeEl" in open(os.path.join(web, "app.js"), encoding="utf-8").read()
