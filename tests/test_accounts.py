"""参加者アカウント：登録 → ログイン → 開始画面の開始ボタン（2026-12-08）。"""
import json
import threading

import pytest

from server.accounts import AccountError, hash_password, verify_password
from server.app import make_server
from server_helpers import Script, make_app
from test_server import PC_INFO, _req

CODE = "join-2026"


def _app(tmp_path, alloc=("uniform", "adaptive", "adaptive", "uniform")):
    app = make_app(tmp_path, Script())
    app.sandbox.running = app.sandbox.waiting = 0     # 管理画面の一覧用
    app.registration_code = CODE
    app.allocation = [{"slot": str(i + 1), "block": "1", "group": g} for i, g in enumerate(alloc)]
    return app


def test_password_hash_roundtrip():
    h = hash_password("correct horse")
    assert h.startswith("pbkdf2_sha256$") and "correct horse" not in h
    assert verify_password("correct horse", h) and not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


def test_register_login_start_allocates_on_start(tmp_path):
    app = _app(tmp_path)
    tok = app.register_account("learner_01", "password123", CODE, "1.2.3.4")
    assert app.logins.resolve(tok) == "learner_01"
    # 登録しただけでは参加者にならず、割付表の枠も使わない
    assert app.store.participants() == []
    assert app.account_status("learner_01") == {"login_id": "learner_01", "started": False, "status": None}
    tok2 = app.login_account("learner_01", "password123")
    r = app.account_start(app.logins.resolve(tok2))
    p = app.store.participants()
    assert len(p) == 1 and p[0]["participant_id"] == "learner_01"       # ログイン ID＝参加者 ID
    assert (p[0]["slot"], p[0]["group"], p[0]["note"]) == (1, "uniform", "self_registered")
    assert r["token"] == p[0]["token"] and r["status"] == "not_started"   # 学習画面を開くと active
    start = [e for e in app.store.events("learner_01") if e.type == "SESSION_START"]
    assert start and start[0].payload.get("allocation_slot") == 1
    # もう一度開始を押しても、同じ参加者・同じ参加コード
    assert app.account_start("learner_01")["token"] == r["token"]
    assert len(app.store.participants()) == 1
    # 次の人は割付表の次の枠
    app.register_account("learner_02", "password456", CODE, "1.2.3.4")
    app.account_start("learner_02")
    assert app.store.participants()[1]["group"] == "adaptive"
    # パスワードは平文で保存しない
    assert "password123" not in json.dumps(app.store.account("learner_01"))


def test_registration_requires_code_and_valid_input(tmp_path):
    app = _app(tmp_path)
    with pytest.raises(AccountError, match="参加登録コード"):
        app.register_account("learner_01", "password123", "wrong", "c1")
    with pytest.raises(AccountError, match="ID は"):
        app.register_account("山田", "password123", CODE, "c1")
    with pytest.raises(AccountError, match="パスワード"):
        app.register_account("learner_01", "short", CODE, "c1")
    app.register_account("learner_01", "password123", CODE, "c1")
    with pytest.raises(AccountError, match="使えません"):
        app.register_account("LEARNER_01", "password123", CODE, "c1")   # 大文字小文字だけの違いも重複
    app.registration_code = None
    with pytest.raises(AccountError, match="受け付けていません"):
        app.register_account("learner_02", "password123", None, "c1")


def test_wrong_code_and_password_are_rate_limited(tmp_path):
    app = _app(tmp_path)
    for _ in range(10):
        with pytest.raises(AccountError):
            app.register_account("learner_09", "password123", "wrong", "c9")
    with pytest.raises(AccountError, match="しばらく"):
        app.register_account("learner_09", "password123", CODE, "c9")   # 正しいコードでも一定時間止める
    app.register_account("learner_01", "password123", CODE, "other")
    for _ in range(10):
        with pytest.raises(AccountError, match="正しくありません"):
            app.login_account("learner_01", "nope-nope")
    with pytest.raises(AccountError, match="しばらく"):
        app.login_account("learner_01", "password123")


def test_start_without_allocation_is_refused_and_notified(tmp_path):
    app = _app(tmp_path, alloc=())
    app.register_account("learner_01", "password123", CODE, "c1")
    with pytest.raises(AccountError, match="受け付けていません"):
        app.account_start("learner_01")
    assert app.store.participants() == []
    assert any("learner_01" in a["message"] for a in app.alerts)


def test_admin_ids_do_not_collide_with_accounts(tmp_path):
    app = _app(tmp_path)
    app.register_account("P001", "password123", CODE, "c1")
    p = app.create_participant(None, "adaptive")       # 研究者の発行は登録済みの ID を飛ばす
    assert p["participant_id"] == "P002"
    with pytest.raises(Exception):
        app.create_participant("p001", "adaptive")
    with pytest.raises(AccountError, match="使えません"):
        app.register_account("P002", "password123", CODE, "c1")   # 発行済みの参加者 ID は登録できない


@pytest.fixture
def http_reg(tmp_path):
    app = _app(tmp_path)
    srv = make_server(app, "127.0.0.1", 0)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield app, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_register_login_start_then_learning_api(http_reg):
    app, base = http_reg
    assert json.loads(_req(base + "/api/account/config")[1]) == {"registration_open": True}
    st, body = _req(base + "/api/account/register",
                    {"registration_code": "bad", "login_id": "learner_01", "password": "password123"})
    assert st == 400 and "参加登録コード" in json.loads(body)["message"]
    st, body = _req(base + "/api/account/register",
                    {"registration_code": CODE, "login_id": "learner_01", "password": "password123"})
    assert st == 200
    assert _req(base + "/api/account/me")[0] == 403
    st, body = _req(base + "/api/account/login", {"login_id": "learner_01", "password": "password123"})
    acct = {"X-Account-Token": json.loads(body)["account_token"]}
    assert json.loads(_req(base + "/api/account/me", headers=acct)[1])["started"] is False
    st, body = _req(base + "/api/account/start", {}, acct)
    tok = {"X-Token": json.loads(body)["token"]}
    st, body = _req(base + "/api/hello", {"page_id": "pg", "info": PC_INFO}, tok)
    assert st == 200 and json.loads(body)["state"]["phase"]["id"] == "consent"
    me = json.loads(_req(base + "/api/account/me", headers=acct)[1])
    assert me == {"login_id": "learner_01", "started": True, "status": "active"}
    _req(base + "/api/account/logout", {}, acct)
    assert _req(base + "/api/account/me", headers=acct)[0] == 403
    # 管理画面：登録だけの人の一覧にパスワードのハッシュは出ない
    app.register_account("learner_02", "password456", CODE, "c")
    st, body = _req(base + "/api/admin/overview", headers={"X-Admin-Token": "admintoken"})
    ov = json.loads(body)
    assert [a["login_id"] for a in ov["accounts_not_started"]] == ["learner_02"]
    assert "pbkdf2" not in body.decode()
    st, body = _req(base + "/login.html")
    assert st == 200 and b"register-form" in body
