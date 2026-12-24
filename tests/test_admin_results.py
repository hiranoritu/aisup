"""管理画面の結果（2026-12-17）：参加者ごとのテスト（事前・事後）と支援問題の回答と採点を見る（読み取り専用）。"""
import json
import threading

from server.app import make_server

from server_helpers import Script, make_app, start, to_phase
from test_server import _req

ADMIN = {"X-Admin-Token": "admintoken"}


def _with_support_and_posttest(app):
    s = start(app, "adaptive", phase="main")
    s.emit("SUPPORT_SHOWN", {"opportunity_id": "o9", "support_type": "decompose", "timing": "post_response",
                             "public": {"kind": "choice", "question": "手順はどれ？", "choices": ["A", "B", "C"]},
                             "key": {"answer_index": 2, "hint": "ヒント"}})
    s.emit("SUPPORT_ANSWER", {"opportunity_id": "o9", "attempt": 1, "answer": 0, "result": {"correct": False}, "done": False})
    s.emit("SUPPORT_HINT", {"opportunity_id": "o9", "hint": "ヒント"})
    s.emit("SUPPORT_ANSWER", {"opportunity_id": "o9", "attempt": 2, "answer": 2,
                              "result": {"correct": True, "answer_index": 2}, "done": True})
    s.emit("SUPPORT_RATING", {"opportunity_id": "o9", "rating": 3, "rating_label": "やや必要だった"})
    s.emit("SUPPORT_END", {"opportunity_id": "o9", "reason": "completed"})
    to_phase(s, "posttest")
    # post1 の正答は 1（B2 版。2026-12-24 に差し替え）、post2 の正答は 2。post7 はコードを書く問題（自動採点なし）
    s.save_answers({"post1": 1, "post2": 1, "post7": "int main(void){return 0;}"}, final=True)
    return s


def test_admin_results_shows_tests_and_supports(tmp_path):
    app = make_app(tmp_path, Script())
    app.sandbox.running = app.sandbox.waiting = 0
    s = _with_support_and_posttest(app)
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert _req(base + f"/api/admin/results?id={s.pid}")[0] == 403
        st, body = _req(base + f"/api/admin/results?id={s.pid}", headers=ADMIN)
        assert st == 200
        d = json.loads(body)
        post = d["tests"]["posttest"]
        assert post["score"] == 1 and post["auto_n"] == 6 and post["manual_n"] == 1 and post["submitted"]
        items = {i["item_id"]: i for i in post["items"]}
        assert items["post1"]["correct"] is True and items["post2"]["correct"] is False
        assert items["post2"]["correct_answer"] is not None and isinstance(items["post2"]["answer"], str)
        assert items["post7"]["correct"] is None and "int main" in items["post7"]["answer"]
        sup = d["supports"]
        assert len(sup) == 1
        r = sup[0]
        assert r["label"] == "問題の分解" and r["answer_index"] == 2 and r["hint_used"]
        assert [(a["attempt"], a["answer"], a["correct"]) for a in r["answers"]] == [(1, 0, False), (2, 2, True)]
        assert r["end_reason"] == "completed" and r["rating"] == 3
        ov = json.loads(_req(base + "/api/admin/overview", headers=ADMIN)[1])
        row = next(p for p in ov["participants"] if p["participant_id"] == s.pid)
        assert row["posttest"] == {"score": 1, "n": 6}
        assert _req(base + "/api/admin/results?id=P999", headers=ADMIN)[0] == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_overview_posttest_is_empty_before_posttest(tmp_path):
    app = make_app(tmp_path, Script())
    s = start(app, "uniform", phase="main")
    row = next(p for p in app.overview() if p["participant_id"] == s.pid)
    assert row["posttest"] is None
