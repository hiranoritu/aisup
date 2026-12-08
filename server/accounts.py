"""参加者アカウント（自分で登録してログインし、開始画面から始める。2026-12-08）。

- 登録には参加登録コード（環境変数 REGISTRATION_CODE。研究者が募集時に伝える）が必要。
- ログイン ID には学籍番号を使う（2026-12-08 研究者の決定）。そのまま参加者 ID になる（記録・書き出しにも出る）。
  英数字・-・_ の 3〜32 文字。
- パスワードは PBKDF2-SHA256（ソルトつき）で保存し、平文は保存しない。
- ログインの状態はサーバのメモリにだけ持つ（再起動したらログインし直す）。学習画面に入った後は、
  これまでどおり参加者ごとの参加コード（token）で通信するので、再起動しても学習は続けられる。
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
PASSWORD_MIN = 8
PASSWORD_MAX = 128
PBKDF2_ITERATIONS = 200_000

SESSION_TTL_S = 12 * 3600          # ログインの有効時間
LOGIN_FAIL_MAX = 10                # 同じ ID でこの回数続けて失敗したら
LOGIN_LOCK_S = 300                 # この秒数ログインを止める
CODE_FAIL_MAX = 10                 # 同じ接続元で参加登録コードをこの回数間違えたら
CODE_LOCK_S = 600                  # この秒数登録を止める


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


def validate_new_account(login_id: str, password: str) -> None:
    if not LOGIN_ID_RE.match(login_id or ""):
        raise AccountError("ID（学籍番号）は半角英数字で入力してください（- と _ も使えます。3〜32 文字）。")
    if not isinstance(password, str) or not PASSWORD_MIN <= len(password) <= PASSWORD_MAX:
        raise AccountError(f"パスワードは {PASSWORD_MIN} 文字以上にしてください。")
    if password == login_id:
        raise AccountError("パスワードは ID と別のものにしてください。")


class LoginSessions:
    """ログイン後の一時的な鍵（メモリのみ）と、失敗回数の制限。"""

    def __init__(self, clock=time.time) -> None:
        self.clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, tuple[str, float]] = {}
        self._login_fail: dict[str, tuple[int, float]] = {}
        self._code_fail: dict[str, tuple[int, float]] = {}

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

    # 失敗回数の制限 ------------------------------------------------------
    def _locked(self, table: dict, key: str) -> bool:
        with self._lock:
            n, until = table.get(key, (0, 0.0))
            return until > self.clock()

    def _fail(self, table: dict, key: str, max_n: int, lock_s: float) -> None:
        with self._lock:
            n, until = table.get(key, (0, 0.0))
            if until and until <= self.clock():
                n = 0
            n += 1
            table[key] = (0, self.clock() + lock_s) if n >= max_n else (n, 0.0)

    def login_locked(self, login_id: str) -> bool:
        return self._locked(self._login_fail, login_id.lower())

    def login_failed(self, login_id: str) -> None:
        self._fail(self._login_fail, login_id.lower(), LOGIN_FAIL_MAX, LOGIN_LOCK_S)

    def login_ok(self, login_id: str) -> None:
        with self._lock:
            self._login_fail.pop(login_id.lower(), None)

    def code_locked(self, client: str) -> bool:
        return self._locked(self._code_fail, client)

    def code_failed(self, client: str) -> None:
        self._fail(self._code_fail, client, CODE_FAIL_MAX, CODE_LOCK_S)
