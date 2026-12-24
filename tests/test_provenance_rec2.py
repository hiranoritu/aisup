"""記録の版 rec-2（2026-12-24）：まとめた入力（bulk）と、貼り付けの由来（AI のコードブロックと一致した部分だけ AI 由来）。
判定規則（rule_version）と閾値は変えない。"""
import json
import os

from engine import make_config, replay
from engine.document import OriginDoc, edit_origin, origin_kind
from server_helpers import F, PROG_A, Script, cev, code_block, make_app, start
from test_server import events_of

from builder import Log

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V3 = make_config()


def app_with_answer(tmp_path):
    script = Script()
    app = make_app(tmp_path, script, engine_cfg=V3)
    s = start(app, "adaptive")
    script.features["全部書いて"] = F(h1=1)
    s.submit_prompt("全部書いて")                       # 回答は PROG_A のコードブロック
    return app, s


def paste(s, text, offset=0, delete_len=None):
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": offset,
                                              "delete_len": len(s.engine.doc.text) if delete_len is None else delete_len,
                                              "insert_text": text, "kind": "paste"}}])


# ---------------------------------------------------------------- 貼り付けの由来
def test_selection_from_question_side_gives_ai_origin_only_to_code_part(tmp_path):
    app, s = app_with_answer(tmp_path)
    rid = [m for m in s.state()["chat"] if m["role"] == "assistant"][-1]["response_id"]
    head = "あなた\n全部書いて\nAI\n"                     # 自分の質問文と表示名から選択を始めた
    ins = head + PROG_A + "\nコピー\n"
    paste(s, ins)
    ed = events_of(app, s, "CODE_EDIT")[-1].payload
    assert ed["source"]["type"] == "ai_partial" and not ed.get("unblocked_external")
    [[st, en, r, b]] = ed["source"]["spans"]
    assert (r, b) == (rid, "0") and ins[st:en].strip() == PROG_A.strip()
    labels = s.engine.doc.origins
    assert all(origin_kind(labels[i]) == "external" for i in range(len(head)))         # 質問文・表示名は AI 由来にしない
    assert all(origin_kind(labels[i]) == "ai" for i in range(st, en))
    assert (rid, "0") in s.engine._used_blocks


def test_partial_code_selection_is_ai(tmp_path):
    app, s = app_with_answer(tmp_path)
    part = PROG_A[PROG_A.index("int a = 3;"):PROG_A.index("return 0;")]   # コードの一部だけを選んだ
    assert len("".join(part.split())) >= 20
    paste(s, part, offset=0, delete_len=0)
    assert events_of(app, s, "CODE_EDIT")[-1].payload["source"]["type"] == "ai_partial"


def test_short_match_or_own_text_stays_external(tmp_path):
    app, s = app_with_answer(tmp_path)
    paste(s, "int tmp = *a;", offset=0, delete_len=0)             # 空白を除いて 20 文字未満
    assert events_of(app, s, "CODE_EDIT")[-1].payload["source"]["type"] == "external"
    paste(s, "全部書いてください。よろしくお願いします。", offset=0, delete_len=0)
    assert events_of(app, s, "CODE_EDIT")[-1].payload["source"]["type"] == "external"


def test_exact_copy_record_still_takes_priority(tmp_path):
    from server_helpers import paste_from_response
    app, s = app_with_answer(tmp_path)
    paste_from_response(s)
    assert events_of(app, s, "CODE_EDIT")[-1].payload["source"]["type"] == "ai"


def test_ai_partial_counts_in_C_copy():
    log = Log()
    log.task("m1")
    p = log.ask("全部書いて", F(h1=1))
    r = log.respond(code_block(PROG_A), p)
    ins = "AI\n" + PROG_A
    log.edit(0, 0, ins, "paste", {"type": "ai_partial", "spans": [[3, 3 + len(PROG_A), r, "0"]]})
    log.add("TASK_SUBMIT_REQUEST", {})
    c = replay(log.events, V3).cycles[0]
    assert c.features["C"] > 0.95 and c.features["ai_tokens"] >= 20 and c.ru == "Passive"


# ---------------------------------------------------------------- まとめた入力（bulk）
def test_bulk_origin_is_external():
    assert edit_origin({"kind": "bulk", "insert_text": "x" * 30}, "c1") == "external@c1"


def test_bulk_is_not_hand_edit_for_E_nor_ai():
    log = Log()
    log.task("m1", starter=PROG_A)
    p = log.ask("値渡しだから変わらないのだと思う", F(h3=1))
    log.respond(code_block(PROG_A), p)
    off = log.doc.index("int *p = &a;") + len("int *p = &a;")
    log.edit(off, 0, "\n    *p = *p + 1;  /* まとめて入った行 */", "bulk")
    log.run("1")
    log.run("2")
    log.add("TASK_SUBMIT_REQUEST", {})
    c = replay(log.events, V3).cycles[0]
    assert c.features["E"] == 0                           # 手入力の編集ではない
    assert c.features["ai_tokens"] == 0                   # AI 由来でもない
    assert c.features["typed_tokens_remain"] is False


def test_bulk_count_in_overview_analysis_and_record_version(tmp_path):
    app, s = app_with_answer(tmp_path)
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": 0, "delete_len": 0, "insert_text": "int x = 12345678901234567890;\n",
                                              "kind": "bulk", "bulk_len": 30}}])
    ed = events_of(app, s, "CODE_EDIT")[-1].payload
    assert (ed["kind"], ed["bulk_len"]) == ("bulk", 30)
    row = next(r for r in app.overview() if r["participant_id"] == s.pid)
    assert (row["bulk_inserts"], row["bulk_chars"]) == (1, 30)
    assert events_of(app, s, "SESSION_START")[0].payload["record_version"] == "rec-2"
    parts = {r["participant_id"]: r for r in app.analysis_tables()["participants"][1]}
    assert (parts[s.pid]["bulk_inserts"], parts[s.pid]["bulk_chars"], parts[s.pid]["record_version"]) == (1, 30, "rec-2")
    assert s.state()["settings"]["bulk_min_chars"] == 20


def test_client_marks_bulk_with_exclusions():
    with open(os.path.join(ROOT, "web", "app.js"), encoding="utf-8") as f:
        js = f.read()
    i = js.index("const bulkLen")
    rule = js[i:i + 300]
    assert 'e.inputType === "insertText"' in rule and "!e.isComposing" in rule and "!codeAutoEdit" in rule
    assert 'replace(/\\s/g, "")' in rule and "bulk_len" in js
