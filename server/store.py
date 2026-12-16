"""追記専用イベントストア（SQLite）。仕様 §2：ログは追記のみ（上書き・削除しない）。

UPDATE / DELETE はトリガで拒否する。参加者表も追記のみ。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Optional

from engine.events import Event

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    participant_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    type TEXT NOT NULL,
    t REAL NOT NULL,
    task_id TEXT NOT NULL,
    in_support INTEGER NOT NULL,
    payload TEXT NOT NULL,
    UNIQUE (participant_id, event_id)
);
CREATE INDEX IF NOT EXISTS events_pid ON events (participant_id, seq);
CREATE TABLE IF NOT EXISTS participants (
    participant_id TEXT PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    grp TEXT NOT NULL,
    created_t REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    slot INTEGER
);
-- 参加トークン（2026-12-15）。1 人 1 つの URL（/s/<invite_token>）。仮の参加者 ID は発行時に決め、
-- 群の割り付けはそのトークンで初めてアクセスしたときに行う（participants に行ができる。token は同じ値）
CREATE TABLE IF NOT EXISTS invites (
    invite_token TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL UNIQUE,
    created_t REAL NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER IF NOT EXISTS invites_no_update BEFORE UPDATE ON invites
    BEGIN SELECT RAISE(ABORT, 'invites is append-only'); END;
CREATE TRIGGER IF NOT EXISTS invites_no_delete BEFORE DELETE ON invites
    BEGIN SELECT RAISE(ABORT, 'invites is append-only'); END;
-- 参加者アカウント（2026-12-16）。ログイン ID は参加者が自分で決めるもの（学籍番号は使わない）。追記のみ
CREATE TABLE IF NOT EXISTS accounts (
    login_id TEXT PRIMARY KEY,
    login_id_lower TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_t REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS accounts_no_update BEFORE UPDATE ON accounts
    BEGIN SELECT RAISE(ABORT, 'accounts is append-only'); END;
CREATE TRIGGER IF NOT EXISTS accounts_no_delete BEFORE DELETE ON accounts
    BEGIN SELECT RAISE(ABORT, 'accounts is append-only'); END;
-- アカウントで開始したときに割り当てた仮の参加者 ID（記録・書き出しはこちら）。追記のみ
CREATE TABLE IF NOT EXISTS account_participants (
    login_id_lower TEXT PRIMARY KEY,
    participant_id TEXT NOT NULL UNIQUE,
    created_t REAL NOT NULL
);
CREATE TRIGGER IF NOT EXISTS account_participants_no_update BEFORE UPDATE ON account_participants
    BEGIN SELECT RAISE(ABORT, 'account_participants is append-only'); END;
CREATE TRIGGER IF NOT EXISTS account_participants_no_delete BEFORE DELETE ON account_participants
    BEGIN SELECT RAISE(ABORT, 'account_participants is append-only'); END;
-- サーバの起動の記録（2026-12-15）：論文に載せる版と一致させるため、コミット・タグ・規則の版などを残す
CREATE TABLE IF NOT EXISTS server_runs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    t REAL NOT NULL,
    info TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS server_runs_no_update BEFORE UPDATE ON server_runs
    BEGIN SELECT RAISE(ABORT, 'server_runs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS server_runs_no_delete BEFORE DELETE ON server_runs
    BEGIN SELECT RAISE(ABORT, 'server_runs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
    BEGIN SELECT RAISE(ABORT, 'events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS participants_no_update BEFORE UPDATE ON participants
    BEGIN SELECT RAISE(ABORT, 'participants is append-only'); END;
CREATE TRIGGER IF NOT EXISTS participants_no_delete BEFORE DELETE ON participants
    BEGIN SELECT RAISE(ABORT, 'participants is append-only'); END;
"""


class EventStore:
    def __init__(self, path: str) -> None:
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(_SCHEMA)
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(participants)")}
        if "slot" not in cols:   # 古い開発用データベースに列を足す（既存行は変更しない）
            self._db.execute("ALTER TABLE participants ADD COLUMN slot INTEGER")

    def append(self, ev: Event) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO events (participant_id, event_id, type, t, task_id, in_support, payload)"
                " VALUES (?,?,?,?,?,?,?)",
                (ev.participant_id, ev.event_id, ev.type, ev.t, ev.task_id, int(ev.in_support),
                 json.dumps(ev.payload, ensure_ascii=False)))

    def events(self, participant_id: str) -> list[Event]:
        with self._lock:
            rows = self._db.execute(
                "SELECT event_id, type, t, participant_id, task_id, payload, in_support FROM events"
                " WHERE participant_id=? ORDER BY seq", (participant_id,)).fetchall()
        return [Event(r[0], r[1], r[2], r[3], r[4], json.loads(r[5]), bool(r[6])) for r in rows]

    def add_participant(self, participant_id: str, token: str, group: str, t: float, note: str = "",
                        slot: Optional[int] = None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO participants (participant_id, token, grp, created_t, note, slot)"
                             " VALUES (?,?,?,?,?,?)", (participant_id, token, group, t, note, slot))

    def participants(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT participant_id, token, grp, created_t, note, slot FROM participants ORDER BY created_t").fetchall()
        return [dict(participant_id=r[0], token=r[1], group=r[2], created_t=r[3], note=r[4], slot=r[5]) for r in rows]

    # 参加トークン（2026-12-15）。追記のみ
    def add_invite(self, invite_token: str, participant_id: str, t: float, note: str = "") -> None:
        with self._lock:
            self._db.execute("INSERT INTO invites (invite_token, participant_id, created_t, note) VALUES (?,?,?,?)",
                             (invite_token, participant_id, t, note))

    def invites(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT invite_token, participant_id, created_t, note FROM invites"
                                    " ORDER BY created_t, participant_id").fetchall()
        return [dict(invite_token=r[0], participant_id=r[1], created_t=r[2], note=r[3]) for r in rows]

    def invite(self, invite_token: str) -> Optional[dict[str, Any]]:
        with self._lock:
            r = self._db.execute("SELECT invite_token, participant_id, created_t, note FROM invites WHERE invite_token=?",
                                 (invite_token,)).fetchone()
        return None if r is None else dict(invite_token=r[0], participant_id=r[1], created_t=r[2], note=r[3])

    # 参加者アカウント（2026-12-16）。追記のみ
    def add_account(self, login_id: str, password_hash: str, t: float) -> bool:
        """登録できたら True。同じ ID（大文字小文字を区別しない）があれば False。"""
        with self._lock:
            try:
                self._db.execute("INSERT INTO accounts (login_id, login_id_lower, password_hash, created_t)"
                                 " VALUES (?,?,?,?)", (login_id, login_id.lower(), password_hash, t))
            except sqlite3.IntegrityError:
                return False
        return True

    def account(self, login_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            r = self._db.execute("SELECT login_id, password_hash, created_t FROM accounts WHERE login_id_lower=?",
                                 (login_id.lower(),)).fetchone()
        return None if r is None else dict(login_id=r[0], password_hash=r[1], created_t=r[2])

    def accounts(self) -> list[dict[str, Any]]:
        """パスワードのハッシュは返さない。開始していれば participant_id も付ける。"""
        with self._lock:
            rows = self._db.execute(
                "SELECT a.login_id, a.created_t, ap.participant_id FROM accounts a"
                " LEFT JOIN account_participants ap ON ap.login_id_lower = a.login_id_lower"
                " ORDER BY a.created_t").fetchall()
        return [dict(login_id=r[0], created_t=r[1], participant_id=r[2]) for r in rows]

    def account_participant(self, login_id: str) -> Optional[str]:
        with self._lock:
            r = self._db.execute("SELECT participant_id FROM account_participants WHERE login_id_lower=?",
                                 (login_id.lower(),)).fetchone()
        return None if r is None else r[0]

    def add_account_participant(self, login_id: str, participant_id: str, t: float) -> None:
        with self._lock:
            self._db.execute("INSERT INTO account_participants (login_id_lower, participant_id, created_t) VALUES (?,?,?)",
                             (login_id.lower(), participant_id, t))

    # サーバの起動の記録（2026-12-15）
    def add_server_run(self, t: float, info: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute("INSERT INTO server_runs (t, info) VALUES (?,?)", (t, json.dumps(info, ensure_ascii=False)))

    def server_runs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute("SELECT t, info FROM server_runs ORDER BY seq").fetchall()
        return [dict(t=r[0], **json.loads(r[1])) for r in rows]

    def participant_by_token(self, token: str) -> Optional[dict[str, Any]]:
        return next((p for p in self.participants() if p["token"] == token), None)

    def close(self) -> None:
        self._db.close()
