"""1 人 1 つの参加トークン付き URL（2026-12-15）。学籍番号・氏名・メールアドレスはサーバに保存しない。"""
import csv
import io
import json
import sqlite3
import threading

import pytest

from server.app import NoAllocation, make_server, redact_tokens
from server_helpers import PC_INFO, Script, make_app
from test_server import _req, events_of

ADMIN = {"X-Admin-Token": "admintoken"}


def _app(tmp_path, alloc=("uniform", "adaptive", "adaptive", "uniform")):
    app = make_app(tmp_path, Script())
    app.sandbox.running = app.sandbox.waiting = 0      # 管理画面の一覧用
    app.allocation = [{"slot": str(i + 1), "block": "1", "group": g} for i, g in enumerate(alloc)]
    return app


def test_issue_invites_with_pseudonymous_ids_and_long_tokens(tmp_path):
    app = _app(tmp_path)
    rows = app.issue_invites(3, "第1回")
    assert [r["participant_id"] for r in rows] == ["P001", "P002", "P003"]
    toks = [r["invite_token"] for r in rows]
    assert len(set(toks)) == 3 and all(len(t) >= 32 for t in toks)
    assert app.issue_invites(1)[0]["participant_id"] == "P004"
    with pytest.raises(Exception):
        app.issue_invites(0)
    assert app.store.participants() == []                         # 開くまで参加者も割り付けもない


def test_first_access_allocates_and_same_url_resumes(tmp_path):
    app = _app(tmp_path)
    a, b = app.issue_invites(2)
    # 発行の順ではなく、初めて開いた順に割付表の枠を使う
    pb = app.participant_for_token(b["invite_token"])
    pa = app.participant_for_token(a["invite_token"])
    assert (pb["participant_id"], pb["group"], pb["slot"]) == ("P002", "uniform", 1)
    assert (pa["participant_id"], pa["group"], pa["slot"]) == ("P001", "adaptive", 2)
    # 同じ URL でもう一度開くと同じ参加者（新しい枠は使わない）
    again = app.participant_for_token(b["invite_token"])
    assert again["participant_id"] == "P002" and len(app.store.participants()) == 2
    s = app.session("P002")
    s.hello("page1", PC_INFO)
    s.hello("page2", PC_INFO)
    assert events_of(app, s, "SESSION_RESUME")
    assert app.participant_for_token("not-a-token") is None


def test_manual_ids_do_not_take_invite_ids(tmp_path):
    app = _app(tmp_path)
    app.issue_invites(1)
    assert app.create_participant(None, "adaptive")["participant_id"] == "P002"
    with pytest.raises(Exception):
        app.create_participant("P001", "adaptive")


def test_no_allocation_is_refused_and_notified(tmp_path):
    app = _app(tmp_path, alloc=())
    inv = app.issue_invites(1)[0]
    with pytest.raises(NoAllocation):
        app.participant_for_token(inv["invite_token"])
    assert any("P001" in a["message"] for a in app.alerts)


def test_no_account_table_and_no_personal_fields(tmp_path):
    app = _app(tmp_path)
    inv = app.issue_invites(1)[0]
    app.participant_for_token(inv["invite_token"])
    db = sqlite3.connect(str(tmp_path / "events.sqlite3"))
    tables = {r[0] for r in db.execute("select name from sqlite_master where type='table'")}
    assert "invites" in tables
    cols = {r[1] for r in db.execute("pragma table_info(invites)")}
    assert cols == {"invite_token", "participant_id", "created_t", "note"}
    # 2026-12-16 にアカウント（自分で決める ID）を戻したが、学籍番号・氏名・メールの列はない
    acols = {r[1] for r in db.execute("pragma table_info(accounts)")}
    assert acols == {"login_id", "login_id_lower", "password_hash", "created_t"}


def test_server_run_and_session_start_record_app_version(tmp_path):
    app = _app(tmp_path)
    info = app.record_server_run()
    runs = app.store.server_runs()
    assert runs[-1]["app_version"] == info["app_version"] and runs[-1]["rule_version"] == app.engine_cfg["rule_version"]
    assert info["app_version"]["commit"]
    inv = app.issue_invites(1)[0]
    app.participant_for_token(inv["invite_token"])
    s = app.session("P001")
    assert events_of(app, s, "SESSION_START")[0].payload["app_version"] == info["app_version"]


def test_app_version_from_environment(monkeypatch):
    from server import version
    version.app_version.cache_clear()
    monkeypatch.setenv("APP_COMMIT", "abc123")
    monkeypatch.setenv("APP_TAG", "v1.5.0")
    monkeypatch.setenv("APP_DIRTY", "0")
    try:
        assert version.app_version() == {"commit": "abc123", "tag": "v1.5.0", "dirty": False, "source": "env"}
    finally:
        version.app_version.cache_clear()


def test_redact_tokens_in_logs():
    assert redact_tokens('"GET /s/AbC_12-x HTTP/1.1" 200') == '"GET /s/*** HTTP/1.1" 200'
    assert redact_tokens('"GET /?t=secret&x=1 HTTP/1.1"') == '"GET /?t=***&x=1 HTTP/1.1"'


@pytest.fixture
def http(tmp_path):
    app = _app(tmp_path)
    srv = make_server(app, "127.0.0.1", 0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield app, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_issue_csv_open_url_and_learn(http, monkeypatch):
    app, base = http
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://example.duckdns.org")
    assert _req(base + "/api/admin/invites", {"count": 2})[0] == 403
    st, body = _req(base + "/api/admin/invites", {"count": 2, "note": "第1回"}, ADMIN)
    assert st == 200
    invs = json.loads(body)["invites"]
    assert invs[0]["url"] == f"https://example.duckdns.org/s/{invs[0]['invite_token']}"
    assert _req(base + "/api/admin/invites.csv")[0] == 403
    st, body = _req(base + "/api/admin/invites.csv", headers=ADMIN)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    assert [r["participant_id"] for r in rows] == ["P001", "P002"] and rows[0]["started"] == "False"
    tok = invs[0]["invite_token"]
    st, page = _req(base + f"/s/{tok}")
    assert st == 200 and b"<html" in page.lower()                 # 学習画面（トークンは画面が URL から読む）
    st, body = _req(base + "/api/hello", {"page_id": "pg1", "info": PC_INFO}, {"X-Token": tok})
    assert st == 200 and json.loads(body)["state"]["phase"]["id"] == "consent"
    assert _req(base + "/api/state", headers={"X-Token": "wrong"})[0] == 403
    st, body = _req(base + "/api/admin/overview", headers=ADMIN)
    ov = json.loads(body)
    assert ov["invites"] == {"issued": 2, "not_started": 1} and ov["app_version"]["commit"]
    assert "accounts_not_started" not in ov
    # 2026-12-16：入口の URL からの登録も使える（個別の URL と両立する）
    assert _req(base + "/api/account/config")[0] == 200


def test_http_no_allocation_returns_503(tmp_path):
    app = _app(tmp_path, alloc=())
    srv = make_server(app, "127.0.0.1", 0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        tok = app.issue_invites(1)[0]["invite_token"]
        st, body = _req(f"http://127.0.0.1:{srv.server_address[1]}/api/hello", {"page_id": "p", "info": PC_INFO},
                        {"X-Token": tok})
        assert st == 503 and json.loads(body)["error"] == "not_accepting"
    finally:
        srv.shutdown()
        srv.server_close()
