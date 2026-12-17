"""参加者アカウント（2026-12-16）：入口は 1 つの URL。学籍番号（ログイン ID）とパスワードで登録 →
ログイン → 開始画面の開始ボタン。参加登録コードは求めない。記録の参加者 ID は開始時の仮の ID（P001 など）で、
学籍番号は記録・書き出しに含めない。テストの学籍番号は架空のもの。"""
import csv
import io
import json
import threading

import pytest

from server.accounts import REGISTER_MAX, AccountError, hash_password, validate_new_account, verify_password
from server.app import make_server
from server_helpers import PC_INFO, Script, make_app
from test_server import _req

ADMIN = {"X-Admin-Token": "admintoken"}
PATTERN = "^[A-Za-z]{0,2}[0-9]{5,}[A-Za-z]{0,2}$"


def _app(tmp_path, alloc=("uniform", "adaptive", "adaptive", "uniform")):
    app = make_app(tmp_path, Script())
    app.sandbox.running = app.sandbox.waiting = 0
    app.allocation = [{"slot": str(i + 1), "block": "1", "group": g} for i, g in enumerate(alloc)]
    return app


def test_password_hash_roundtrip():
    h = hash_password("correct horse")
    assert h.startswith("pbkdf2_sha256$") and "correct horse" not in h
    assert verify_password("correct horse", h) and not verify_password("wrong", h)
    assert not verify_password("x", "garbage")


@pytest.mark.parametrize("login_id", ["b000001x", "000001", "ab12345", "B1234567X"])
def test_reject_pattern_still_works_when_configured(login_id):
    with pytest.raises(AccountError, match="使えません"):
        validate_new_account(login_id, "password123", PATTERN)


@pytest.mark.parametrize("login_id", ["b000001x", "B000002Y", "000003", "abc"])
def test_student_numbers_are_accepted_by_default(login_id, tmp_path):
    """2026-12-16：ログイン ID は学籍番号。既定の設定では断らない。"""
    app = _app(tmp_path)
    assert app.server_cfg["account"]["reject_id_pattern"] == ""
    app.register_account(login_id, "password123", "c")


def test_register_without_code_login_start_allocates_pseudonymous_id(tmp_path):
    app = _app(tmp_path)
    tok = app.register_account("neko_2025", "password123", "1.2.3.4")
    assert app.logins.resolve(tok) == "neko_2025"
    assert app.store.participants() == []                         # 登録だけでは割り付けない
    st = app.account_status("neko_2025")
    assert st == {"login_id": "neko_2025", "started": False, "status": None}
    r = app.account_start("neko_2025")
    parts = app.store.participants()
    assert len(parts) == 1 and parts[0]["participant_id"] == "P001" and parts[0]["note"] == "account"
    assert parts[0]["group"] == "uniform" and parts[0]["slot"] == 1 and r["token"] == parts[0]["token"]
    # 二度押し・再ログインでも同じ参加者
    assert app.account_start("neko_2025")["token"] == r["token"] and len(app.store.participants()) == 1
    tok2 = app.login_account("NEKO_2025", "password123")           # 大文字小文字は区別しない
    assert app.logins.resolve(tok2) == "neko_2025"
    # 記録（イベント）にはログイン ID が出ない
    s = app.session("P001")
    s.hello("p", PC_INFO)
    blob = json.dumps([e.payload for e in app.store.events("P001")], ensure_ascii=False)
    assert "neko_2025" not in blob


def test_registration_validation_and_duplicates(tmp_path):
    app = _app(tmp_path)
    with pytest.raises(AccountError, match="半角の英数字"):
        app.register_account("学籍番号", "password123", "c")
    with pytest.raises(AccountError, match="パスワードを入力"):
        app.register_account("kumo12", "", "c")
    app.register_account("short1", "abc", "c")                      # パスワードの文字数の下限はない
    app.register_account("kumo1234", "kumo1234", "c")                # 学籍番号と同じパスワードでもよい（2026-12-16）
    assert app.logins.resolve(app.login_account("kumo1234", "kumo1234")) == "kumo1234"
    app.register_account("kumo12", "password123", "c")
    with pytest.raises(AccountError, match="すでに登録されています"):
        app.register_account("KUMO12", "password456", "c")


def test_registration_and_login_are_rate_limited(tmp_path):
    app = _app(tmp_path)
    assert REGISTER_MAX >= 60                     # 大学の Wi-Fi（同じ接続元）からでも登録できる数（2026-12-17）
    for k in range(REGISTER_MAX):
        app.register_account(f"user{k}x", "password123", "9.9.9.9")
    with pytest.raises(AccountError, match="しばらく登録できません"):
        app.register_account("userzzx", "password123", "9.9.9.9")
    app.register_account("userzzx", "password123", "8.8.8.8")        # 別の接続元は登録できる
    for _ in range(10):
        with pytest.raises(AccountError):
            app.login_account("user0x", "wrong-password")
    with pytest.raises(AccountError, match="しばらくログインできません"):
        app.login_account("user0x", "password123")


def test_start_without_allocation_is_refused_and_notified(tmp_path):
    app = _app(tmp_path, alloc=())
    app.register_account("kumo12", "password123", "c")
    with pytest.raises(AccountError, match="受け付けていません"):
        app.account_start("kumo12")
    assert app.alerts and app.store.participants() == []


def test_registration_can_be_closed(tmp_path):
    app = _app(tmp_path)
    app.server_cfg["account"]["self_registration"] = False
    with pytest.raises(AccountError, match="受け付けていません"):
        app.register_account("kumo12", "password123", "c")


@pytest.fixture
def http(tmp_path):
    app = _app(tmp_path)
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_http_one_url_register_login_start_learn_and_admin_csv(http):
    app, base = http
    st, page = _req(base + "/login.html")
    assert st == 200 and b"reg-code" not in page and "学籍番号".encode() in page
    st, body = _req(base + "/api/account/config")
    assert json.loads(body)["registration_open"] is True
    st, body = _req(base + "/api/account/register", {"login_id": "sora_77", "password": "password123"})
    acct = {"X-Account-Token": json.loads(body)["account_token"]}
    assert json.loads(_req(base + "/api/account/me", headers=acct)[1])["started"] is False
    st, body = _req(base + "/api/account/start", {}, acct)
    tok = json.loads(body)["token"]
    st, body = _req(base + "/api/hello", {"page_id": "pg", "info": PC_INFO}, {"X-Token": tok})
    assert st == 200 and json.loads(body)["state"]["phase"]["id"] == "consent"
    assert _req(base + "/api/account/me")[0] == 403
    st, body = _req(base + "/api/admin/accounts.csv", headers=ADMIN)
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    assert rows == [{"login_id": "sora_77", "participant_id": "P001", "registered": rows[0]["registered"],
                     "started": "True", "status": "active"}]
    assert _req(base + "/api/admin/accounts.csv")[0] == 403
    ov = json.loads(_req(base + "/api/admin/overview", headers=ADMIN)[1])
    assert ov["accounts"] == {"registered": 1, "not_started": 0}
    assert ov["participants"][0]["login_id"] == "sora_77"             # 管理画面にだけログイン ID を出す（2026-12-16）
    # 書き出し（研究用）にはログイン ID が出ない
    import zipfile
    with zipfile.ZipFile(io.BytesIO(app.export_zip())) as z:
        assert not any(b"sora_77" in z.read(n) for n in z.namelist())


def test_ended_participant_reopening_page_is_not_blocked_as_other_tab(tmp_path):
    """終わった参加者（同意しない・最後まで終えた・止めた）が開き直しても「別のタブ」で断られ続けない（2026-12-16）。"""
    from server.session import OtherPage
    app = _app(tmp_path)
    app.register_account("kumo12", "password123", "c")
    app.account_start("kumo12")
    s = app.session("P001")
    s.hello("page-a", PC_INFO)
    s.stop("test")
    with pytest.raises(OtherPage):                     # 本当に別のページ（開き直していない）なら断る
        s.client_events([], "page-b")
    s.hello("page-b", PC_INFO)                         # 開き直した（「このタブで続ける」）
    assert s.client_events([], "page-b")["ok"] is True
    with pytest.raises(OtherPage):                     # 前の画面は止まる
        s.client_events([], "page-a")


def test_admin_deletes_test_participant_and_its_account(tmp_path):
    """管理画面のテスト用の参加者の削除（2026-12-16）：記録・アカウントが消え、枠は空き、ID は使い回さない。"""
    app = _app(tmp_path)
    app.register_account("test01", "pw", "c")
    app.account_start("test01")
    app.register_account("real01", "pw", "c")
    app.account_start("real01")
    app.session("P001").hello("pg", PC_INFO)
    n_before = len(app.store.events("P002"))
    r = app.delete_participant("P001")
    assert r["events"] > 0 and r["had_account"] is True
    assert [p["participant_id"] for p in app.store.participants()] == ["P002"]
    assert app.store.events("P001") == [] and len(app.store.events("P002")) == n_before   # 他の人は消えない
    assert app.store.account("test01") is None and app.store.account("real01") is not None
    with pytest.raises(AccountError):
        app.login_account("test01", "pw")
    assert [d["participant_id"] for d in app.store.deleted_participants()] == ["P001"]
    # 追記のみの守りは元に戻っている
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        app.store._db.execute("DELETE FROM events WHERE participant_id='P002'")
    # 空いた枠（slot 1）を次の参加者が使い、仮の ID は P001 を使い回さない
    app.register_account("test02", "pw", "c")
    app.account_start("test02")
    newp = [p for p in app.store.participants() if p["participant_id"] not in ("P002",)][0]
    assert newp["slot"] == 1 and newp["participant_id"] == "P003"


def test_http_admin_delete_requires_admin_and_confirmation(http):
    app, base = http
    app.register_account("test01", "pw", "c")
    app.account_start("test01")
    assert _req(base + "/api/admin/delete", {"participant_id": "P001", "confirm": "P001"})[0] == 403
    st, _ = _req(base + "/api/admin/delete", {"participant_id": "P001", "confirm": "P00"}, ADMIN)
    assert st == 400 and len(app.store.participants()) == 1
    st, body = _req(base + "/api/admin/delete", {"participant_id": "P001", "confirm": "P001"}, ADMIN)
    assert st == 200 and app.store.participants() == []
    z = json.loads(_req(base + "/api/admin/overview", headers=ADMIN)[1])
    assert z["participants"] == []
    import zipfile
    with zipfile.ZipFile(io.BytesIO(app.export_zip())) as zf:
        assert json.loads(zf.read("manifest.json"))["deleted_participants"][0]["participant_id"] == "P001"


def test_contact_email_comes_from_env_into_consent_and_login_config(tmp_path, monkeypatch):
    """研究者の連絡先（2026-12-16）：リポジトリには書かず、環境変数 CONTACT_EMAIL から同意書と入口の画面に出す。"""
    monkeypatch.setenv("CONTACT_EMAIL", "contact@example.org")
    app = _app(tmp_path)
    text = next(d["text"] for k, d in app.docs.items() if "consent" in k)
    assert "（contact@example.org）" in text and "{{CONTACT_EMAIL}}" not in text
    monkeypatch.delenv("CONTACT_EMAIL")
    app2 = make_app(tmp_path / "b", Script())
    text2 = next(d["text"] for k, d in app2.docs.items() if "consent" in k)
    assert "（＿＿＿＿）" in text2


def test_http_account_config_has_contact(http, monkeypatch):
    app, base = http
    app.contact_email = "contact@example.org"
    assert json.loads(_req(base + "/api/account/config")[1])["contact_email"] == "contact@example.org"
    st, page = _req(base + "/login.html")
    assert b'id="contact"' in page


def test_extending_allocation_with_same_seed_keeps_existing_slots():
    """2026-12-17：同じ種でブロック数を増やして作り直しても、前の枠の割付は変わらない（後ろに足されるだけ）。"""
    from server.allocation import make_table
    old, new = make_table(10, 20041207), make_table(25, 20041207)
    assert new[:40] == old and len(new) == 100
    assert sum(g == "adaptive" for _, _, g in new) == 50
