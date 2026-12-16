"""参加者アカウント（2026-12-16。12-08 の方式を、学籍番号を使わない形で戻したもの）。

- 入口は 1 つの URL（トップページ → /login.html）。参加者が**自分で決める ID**（学籍番号や名前は使わない）と
  パスワードでアカウントを作り、ログインして開始画面の「開始する」で始める。参加登録コードは求めない（研究者の決定）。
- 学籍番号らしい形の ID は登録で断る（設定 account.reject_id_pattern）。学籍番号との対応は、参加者が登録後に
  募集の Google フォームに ID を書くことで、研究者がサーバの外で取る。
- 記録・書き出しの参加者 ID は、開始したときに割り当てる仮の ID（P001 など）。ログイン ID と仮の ID の対応は
  サーバの accounts / account_participants 表にあり、管理画面の CSV でだけ見られる。
- パスワードは PBKDF2-SHA256（ソルトつき）で保存し、平文は保存しない。
- ログインの状態はサーバのメモリにだけ持つ（再起動したらログインし直す）。学習画面に入った後は、参加者ごとの
  参加コード（token）で通信するので、再起動しても学習は続けられる。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Optional

LOGIN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")
PASSWORD_MIN = 1                   # 文字数の下限は設けない（2026-12-16 研究者の決定。空だけは断る）
PASSWORD_MAX = 128
PBKDF2_ITERATIONS = 200_000

SESSION_TTL_S = 12 * 3600          # ログインの有効時間
LOGIN_FAIL_MAX = 10                # 同じ ID でこの回数続けて失敗したら
LOGIN_LOCK_S = 300                 # この秒数ログインを止める
REGISTER_MAX = 5                   # 同じ接続元からこの数を登録したら（参加登録コードがないので、大量の登録を防ぐ）
REGISTER_WINDOW_S = 3600           # この秒数のあいだ、それ以上は受け付けない


class AccountError(Exception):
    """利用者に見せる理由つきの失敗。"""


def hash_password(password: str, salt: Optional[bytes] = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt_hex, dk_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(it))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


def validate_new_account(login_id: str, password: str, reject_id_pattern: str = "") -> None:
    if not LOGIN_ID_RE.match(login_id or ""):
        raise AccountError("ID は半角の英数字で入力してください（- と _ も使えます。3〜32 文字）。")
    if reject_id_pattern and re.search(reject_id_pattern, login_id):
        raise AccountError("学籍番号は ID に使わないでください。自分で決めた別の ID にしてください。")
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise AccountError("パスワードを入力してください。")
    if password == login_id:
        raise AccountError("パスワードは ID と別のものにしてください。")


class LoginSessions:
    """ログイン後の一時的な鍵（メモリのみ）と、失敗・登録の回数の制限。"""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[str, float]] = {}
        self._login_fail: dict[str, tuple[int, float]] = {}
        self._registered: dict[str, list[float]] = {}

    def issue(self, login_id: str) -> str:
        tok = secrets.token_urlsafe(24)
        with self._lock:
            self._sessions[tok] = (login_id, self.clock() + SESSION_TTL_S)
        return tok

    def resolve(self, tok: str) -> Optional[str]:
        if not tok:
            return None
        with self._lock:
            v = self._sessions.get(tok)
            if v is None:
                return None
            if v[1] < self.clock():
                self._sessions.pop(tok, None)
                return None
            return v[0]

    def revoke(self, tok: str) -> None:
        with self._lock:
            self._sessions.pop(tok, None)

    def revoke_login(self, login_id: str) -> None:
        """その ID のログインをすべて切る（アカウントを消したとき）。"""
        with self._lock:
            for tok in [k for k, (lid, _) in self._sessions.items() if lid.lower() == login_id.lower()]:
                del self._sessions[tok]

    # ログインの失敗回数 ----------------------------------------------------
    def login_locked(self, login_id: str) -> bool:
        with self._lock:
            _, until = self._login_fail.get(login_id.lower(), (0, 0.0))
            return until > self.clock()

    def login_failed(self, login_id: str) -> None:
        with self._lock:
            n, until = self._login_fail.get(login_id.lower(), (0, 0.0))
            if until and until <= self.clock():
                n = 0
            n += 1
            self._login_fail[login_id.lower()] = (0, self.clock() + LOGIN_LOCK_S) if n >= LOGIN_FAIL_MAX else (n, 0.0)

    def login_ok(self, login_id: str) -> None:
        with self._lock:
            self._login_fail.pop(login_id.lower(), None)

    # 同じ接続元からの登録の数 ----------------------------------------------
    def register_allowed(self, client: str) -> bool:
        now = self.clock()
        with self._lock:
            xs = [t for t in self._registered.get(client, []) if t > now - REGISTER_WINDOW_S]
            self._registered[client] = xs
            return len(xs) < REGISTER_MAX

    def registered(self, client: str) -> None:
        with self._lock:
            self._registered.setdefault(client, []).append(self.clock())
