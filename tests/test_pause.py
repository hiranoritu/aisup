"""参加者の一時停止（2026-12-13）。

- 時間上限のあるフェーズ（課題・テスト・質問紙）でだけ止められる。支援の表示中・処理中は止められない
- 停止中はフェーズの残り時間が減らず、操作（質問・実行・提出・回答の保存）はできない
- 停止の合計が上限に達したら自動で再開する。開始から 24 時間の期限は停止中も進む
- 再起動しても停止中の状態と残り時間を引き継ぐ。判定エンジンでは中断として数え、回答後の最初の操作までの時間から除く
"""
import pytest

from server.session import BadRequest, Busy

from server_helpers import F, Clock, Script, cev, make_app, start, to_phase


def events_of(app, s, typ):
    return [e for e in app.store.events(s.pid) if e.type == typ]


def test_pause_stops_phase_timer_and_blocks_actions(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock)
    s = start(app, "adaptive", phase="intro")
    st = s.state()
    assert st["pause"]["allowed"] and not st["pause"]["paused"]
    clock.t += 100
    st = s.pause()["state"]
    assert st["pause"]["paused"]
    before = st["pause"]["remaining_s"]
    assert 480 < before < 500
    clock.t += 1000                               # 時間上限（600 秒）を超えて止めても
    s.tick()
    assert s.phase()["id"] == "intro" and s.state()["pause"]["remaining_s"] == before
    with pytest.raises(BadRequest, match="paused"):
        s.submit_prompt("q1")
    with pytest.raises(BadRequest, match="paused"):
        s.run_code("int main(void){return 0;}", "")
    with pytest.raises(BadRequest, match="paused"):
        s.task_submit(s.engine.doc.text)
    st = s.resume()["state"]
    assert not st["pause"]["paused"] and abs(st["pause"]["remaining_s"] - before) < 5
    end = events_of(app, s, "PAUSE_END")[-1].payload
    assert end["by"] == "participant" and 1000 <= end["paused_s"] < 1010
    s.tick()
    assert s.phase()["id"] == "intro"
    clock.t += before + 5
    s.tick()
    assert s.phase()["id"] == "pretest"           # 再開後は残り時間が進む


def test_pause_total_is_capped_and_auto_resumes(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides={"session": {"pause": {"max_total_s": 300}}})
    s = start(app, "adaptive", phase="pretest")   # テストでも止められる
    s.pause()
    clock.t += 200
    s.resume()
    left = s.state()["pause"]["left_s"]
    assert 90 < left < 100
    s.pause()
    clock.t += 150                                # 残りの 100 秒を超える
    s.tick()
    assert not s.state()["pause"]["paused"]
    assert events_of(app, s, "PAUSE_END")[-1].payload["by"] == "limit"
    assert any("自動で再開" in a["message"] for a in app.alerts)
    with pytest.raises(BadRequest, match="pause_limit"):
        s.pause()
    s.save_answers({}, final=True)                # 再開後は操作できる
    assert s.phase()["id"] == "main"


def test_pause_not_allowed_without_time_limit_during_support_or_busy(tmp_path):
    app = make_app(tmp_path, Script())
    p = app.create_participant(None, "adaptive")
    s = app.session(p["participant_id"])
    s.hello("page1", {"user_agent": "test", "mobile": False, "viewport_w": 1400, "net_ms": 50,
                      "supported_browser": True})
    assert not s.state()["pause"]["allowed"]      # 同意（時間上限なし）では止められない
    with pytest.raises(BadRequest, match="pause_not_allowed"):
        s.pause()
    to_phase(s, "main")
    s.flow.acquire()                              # AI の回答待ちなどの処理中
    try:
        with pytest.raises(Busy):
            s.pause()
    finally:
        s.flow.release()
    s.support = {"opportunity_id": "o1"}          # 支援の表示中
    with pytest.raises(BadRequest, match="pause_during_support"):
        s.pause()
    s.support = None
    app.server_cfg["session"]["pause"]["enabled"] = False
    assert not s.state()["pause"]["allowed"]
    with pytest.raises(BadRequest, match="pause_not_allowed"):
        s.pause()


def test_phase_end_stop_and_expiry_close_the_pause(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock)
    s = start(app, "adaptive", phase="intro")
    s.pause()
    s.force_next_phase()                          # 管理画面からの強制移行
    assert s.phase()["id"] == "pretest" and not s.state()["pause"]["paused"]
    assert events_of(app, s, "PAUSE_END")[-1].payload["by"] == "phase_end"
    s.pause()
    clock.t += 86400                              # 24 時間の期限は停止中も進む
    s.tick()
    assert s.status == "expired"
    assert events_of(app, s, "PAUSE_END")[-1].payload["by"] == "expired"
    s2 = start(app, "uniform", phase="intro")
    s2.pause()
    s2.stop("test")                               # 管理画面からの参加の停止
    assert s2.status == "stopped" and events_of(app, s2, "PAUSE_END")[-1].payload["by"] == "stopped"


def test_pause_survives_restart(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock)
    s = start(app, "adaptive", phase="intro")
    clock.t += 50
    s.pause()
    remaining = s.state()["pause"]["remaining_s"]
    clock.t += 500
    app2 = make_app(tmp_path, Script(), clock=clock)
    s2 = app2.session(s.pid)
    st = s2.hello("page2", {"user_agent": "test", "mobile": False, "viewport_w": 1400, "net_ms": 50,
                            "supported_browser": True})["state"]
    assert st["pause"]["paused"] and st["pause"]["remaining_s"] == remaining
    s2.resume()
    assert s2.pause_used_s >= 500 and abs(s2.state()["pause"]["remaining_s"] - remaining) < 10


def test_engine_counts_pause_as_interruption_and_excludes_it_from_latency(tmp_path):
    clock = Clock()
    script = Script()
    script.features = {"q1": F(h2=1), "q2": F(h2=1)}
    app = make_app(tmp_path, script, clock=clock)
    s = start(app, "adaptive")
    s.submit_prompt("q1")                         # 回答が出た時点から最初の操作までを測る
    clock.t += 5
    s.pause()
    clock.t += 300
    s.resume()
    clock.t += 5
    text = s.engine.doc.text
    cev(s, [{"type": "CODE_EDIT", "payload": {"offset": len(text), "delete_len": 0, "insert_text": "\n",
                                              "kind": "typed"}}])
    s.submit_prompt("q2")                         # サイクル1を閉じる
    c = s.engine.cycles[0]
    assert c.features["interruptions"] == 1 and c.features["interruption_s"] >= 300
    assert c.features["response_latency"] is not None and c.features["response_latency"] < 30
