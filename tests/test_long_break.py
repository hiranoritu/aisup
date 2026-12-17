"""長い離席（2026-12-17。研究室メンバーの動作テスト用。session.long_break.enabled のときだけ）。

- 学習画面の「中断してログアウト」で一時停止し、ログインして開き直すと自動で再開する
- 画面からの通信が idle_pause_s 途切れたら自動で一時停止する（再開は開き直すか「再開する」）
- 一時停止の合計の上限はなく、期限は long_break.expiry_s（既定 14 日）
- 支援の表示中に止めたら、支援は打ち切り
- 設定がオフなら今までどおり（ログアウトしても止まらない・30 分・24 時間）
"""
import json
import threading

from server.app import make_server
from server.settings import load_server_config

from server_helpers import PC_INFO, Clock, Script, make_app, start
from test_server import _req

LB = {"session": {"long_break": {"enabled": True}}}
DAY = 86400


def events_of(app, s, typ):
    return [e for e in app.store.events(s.pid) if e.type == typ]


def test_default_is_off_and_server_config_turns_it_on_for_lab_test():
    from server.settings import make_server_config
    assert make_server_config()["session"]["long_break"]["enabled"] is False
    cfg = load_server_config("server_config.json")
    assert cfg["session"]["long_break"] == {"enabled": True, "idle_pause_s": 300, "expiry_s": 14 * DAY}


def test_logout_pauses_across_days_and_reopen_resumes(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s = start(app, "adaptive", phase="main")
    clock.t += 100
    before = s.state()["pause"]["remaining_s"]
    assert s.logout() == {"paused": True}
    st = s.state()
    assert st["pause"]["paused"] and st["pause"]["by"] == "logout" and st["pause"]["unlimited"]
    assert st["settings"]["long_break"] and st["settings"]["expiry_days"] == 14
    assert events_of(app, s, "PAUSE_START")[-1].payload["by"] == "logout"
    clock.t += 3 * DAY                            # 日をまたいでも、時間切れにも期限切れにもならない
    s.tick()
    assert s.status == "active" and s.phase()["id"] == "main"
    st = s.hello("page2", PC_INFO)["state"]       # ログインして開き直す
    assert not st["pause"]["paused"] and abs(st["pause"]["remaining_s"] - before) < 30
    end = events_of(app, s, "PAUSE_END")[-1].payload
    assert end["by"] == "reopen" and end["started_by"] == "logout" and end["paused_s"] >= 3 * DAY


def test_idle_pauses_automatically_and_contact_keeps_it_running(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s = start(app, "adaptive", phase="main")
    for _ in range(3):                            # 通信が続いている間は止めない
        clock.t += 200
        s.touch()
        s.tick()
    assert not s.state()["pause"]["paused"]
    clock.t += 301                                # タブを閉じた・PC がスリープした
    s.tick()
    st = s.state()
    assert st["pause"]["paused"] and st["pause"]["by"] == "idle"
    assert events_of(app, s, "PAUSE_START")[-1].payload["idle_s"] >= 300
    clock.t += 2 * DAY
    s.tick()
    assert s.phase()["id"] == "main"
    s.resume()                                    # 開いたままのタブなら「再開する」
    assert events_of(app, s, "PAUSE_END")[-1].payload["by"] == "participant"


def test_manual_pause_has_no_total_limit_and_is_not_auto_resumed_on_reopen(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s = start(app, "adaptive", phase="intro")
    s.pause()
    assert events_of(app, s, "PAUSE_START")[-1].payload["pause_left_s"] is None
    clock.t += 5000                               # 30 分を超えても自動で再開しない
    s.tick()
    assert s.state()["pause"]["paused"]
    s.hello("page2", PC_INFO)                     # 自分で止めたものは開き直しても止まったまま
    assert s.state()["pause"]["paused"]


def test_logout_during_support_aborts_it(tmp_path):
    app = make_app(tmp_path, Script(), server_overrides=LB)
    s = start(app, "adaptive", phase="main")
    s.support = {"opportunity_id": "o1"}
    assert s.logout()["paused"]
    assert s.support is None
    end = events_of(app, s, "SUPPORT_END")[-1].payload
    assert end["reason"] == "aborted" and end["by"] == "break_logout"


def test_expiry_is_long_but_still_applies(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s = start(app, "adaptive", phase="consent")   # 時間上限のないフェーズは止めない（時間も減らない）
    assert s.logout() == {"paused": False}
    clock.t += 13 * DAY
    s.tick()
    assert s.status == "active"
    clock.t += 1 * DAY
    s.tick()
    assert s.status == "expired"


def test_off_keeps_previous_behaviour(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock)
    s = start(app, "adaptive", phase="main")
    assert s.logout() == {"paused": False}
    clock.t += 400
    s.tick()
    assert not s.state()["pause"]["paused"] and not s.state()["settings"]["long_break"]
    assert s.state()["pause"]["max_total_s"] == 1800
    clock.t += DAY
    s.tick()
    assert s.status == "expired"


def test_break_pause_survives_restart_and_reopen_resumes(tmp_path):
    clock = Clock()
    app = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s = start(app, "adaptive", phase="main")
    s.logout()
    clock.t += DAY
    app2 = make_app(tmp_path, Script(), clock=clock, server_overrides=LB)
    s2 = app2.session(s.pid)
    assert s2.pause_by == "logout"
    s2.tick()                                      # 再起動直後に通信がなくても、二重には止めない
    assert len(events_of(app2, s2, "PAUSE_START")) == 1
    assert not s2.hello("page3", PC_INFO)["state"]["pause"]["paused"]


def test_http_logout_and_admin_overview(tmp_path):
    app = make_app(tmp_path, Script(), server_overrides=LB)
    s = start(app, "adaptive", phase="main")
    app.sandbox.running = app.sandbox.waiting = 0
    tok = next(p["token"] for p in app.store.participants() if p["participant_id"] == s.pid)
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert _req(base + "/api/logout", {})[0] == 403
        st, body = _req(base + "/api/logout", {}, {"X-Token": tok})
        assert st == 200 and json.loads(body)["paused"] is True
        ov = json.loads(_req(base + "/api/admin/overview", headers={"X-Admin-Token": "admintoken"})[1])
        assert ov["long_break"]["enabled"] is True
        row = next(p for p in ov["participants"] if p["participant_id"] == s.pid)
        assert row["paused"] and row["pause_by"] == "logout"
    finally:
        srv.shutdown()
        srv.server_close()


def test_phase_time_extra_for_lab_test(tmp_path):
    """2026-12-17：動作テストの間だけ主課題の時間上限を 30 分延ばす（server_config.json）。既定は延ばさない。"""
    from server.settings import make_server_config
    assert make_server_config()["phase_time_extra_s"] == {}
    cfg = load_server_config("server_config.json")
    assert cfg["phase_time_extra_s"] == {"main": 1800}
    base = {p["id"]: p["time_limit_s"] for p in make_server_config()["phases"]}
    from server.app import App
    from server_helpers import FakeSandbox
    app = App(dict(cfg, llm_provider="fake", allocation_file=None), str(tmp_path), sandbox=FakeSandbox())
    got = {p["id"]: p["time_limit_s"] for p in app.phases}
    assert got["main"] == base["main"] + 1800 == 4800
    assert all(got[k] == v for k, v in base.items() if k != "main")
    clock = Clock()
    app2 = make_app(tmp_path / "b", Script(), clock=clock, server_overrides={"phase_time_extra_s": {"main": 1800}})
    s = start(app2, "adaptive", phase="main")
    assert [e for e in app2.store.events(s.pid) if e.type == "PHASE_START"][-1].payload["time_limit_s"] == \
        next(p for p in app2.phases if p["id"] == "main")["time_limit_s"]
