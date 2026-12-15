"""課題の切替直後に届いた前の課題の記録（2026-12-13 の不具合の再発防止）。

フェーズの時間切れで次の課題に移った直後に、画面から前の課題のコード全文（定期スナップショット）が届き、
新しい課題のエディタの内容が前の課題のコードで上書きされていた。画面は記録に task_id を付けて送り、
サーバは今の課題と違う記録をエディタに反映せず CLIENT_INFO（stale_task）として残す。
"""
from server_helpers import Clock, Script, cev, make_app, start


def events_of(app, s, typ):
    return [e for e in app.store.events(s.pid) if e.type == typ]


def _timeout_into_post(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock)
    s = start(app, "adaptive")                         # main_swap
    old = s.engine.doc.text + "\n/* 書きかけ */\n"
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": len(s.engine.doc.text), "delete_len": 0,
                                              "insert_text": "\n/* 書きかけ */\n", "kind": "typed",
                                              "task_id": "main_swap"}}])
    clock.t += 3001                                    # 主課題の時間切れ → 後続課題へ
    s.tick()
    assert s.task.task_id == "post_reverse"
    return app, s, old


def test_stale_snapshot_and_edit_do_not_overwrite_new_task(tmp_path):
    app, s, old = _timeout_into_post(tmp_path)
    starter = app.task_by_id["post_reverse"].starter_code
    assert s.engine.doc.text == starter
    cev(s, [{"type": "CODE_SNAPSHOT", "payload": {"text": old, "reason": "interval", "task_id": "main_swap"}},
            {"type": "CODE_EDIT", "payload": {"offset": 0, "delete_len": 0, "insert_text": "x", "kind": "typed",
                                              "task_id": "main_swap"}}])
    assert s.engine.doc.text == starter and s.state()["code"] == starter
    assert not s.engine.anomalies
    info = [e.payload for e in events_of(app, s, "CLIENT_INFO") if e.payload.get("reason") == "stale_task"]
    assert [(i["ignored_type"], i["client_task_id"], i["current_task_id"]) for i in info] == [
        ("CODE_SNAPSHOT", "main_swap", "post_reverse"), ("CODE_EDIT", "main_swap", "post_reverse")]
    assert info[0]["payload"]["text"] == old           # 届いた内容は記録に残す
    assert not [e for e in events_of(app, s, "CODE_SNAPSHOT") if e.task_id == "post_reverse"]


def test_current_task_events_still_apply(tmp_path):
    app, s, _ = _timeout_into_post(tmp_path)
    starter = s.engine.doc.text
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": 0, "delete_len": 0, "insert_text": "// a\n", "kind": "typed",
                                              "task_id": "post_reverse"}},
            {"type": "CODE_EDIT", "payload": {"offset": 0, "delete_len": 0, "insert_text": "// b\n", "kind": "typed"}}])
    assert s.engine.doc.text == "// b\n// a\n" + starter   # task_id のない記録（古い画面）はこれまでどおり
    cev(s, [{"type": "CODE_SNAPSHOT", "payload": {"text": "int main(void){}", "task_id": "post_reverse"}}])
    assert s.engine.doc.text == "int main(void){}"         # 今の課題のスナップショットの食い違いは従来どおり同期
    assert s.engine.anomalies[-1]["anomaly"] == "snapshot_mismatch"
