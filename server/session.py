"""参加者ごとのセッション：イベントの保存 → エンジンへの投入 → 画面用の状態（仕様 v1.2）。

- すべての状態変化はイベントとして保存してから _apply() で反映する。再起動時は同じ _apply() で
  保存済みイベントを先頭から再生して復元する（本番と再生が同じ経路を通る）。
- 外部呼び出し（LLM・サンドボックス）の結果はイベントとして保存してから使う。
- ブラウザのイベントには連番 client_seq が付く。サーバは連番の順にだけ適用し（到着順が入れ替わっても同じ）、
  重複は捨て、欠落が gap_timeout_s 埋まらなければ CLIENT_GAP を記録して先へ進む（§2）。
  ブラウザは適用済み（acked）でないイベントを端末に保持して再送する。
- 画面からの操作（実行・質問など）は after_seq（その時点までに付けた連番）を伴い、それまでのイベントが
  すべて適用済みでなければ受け付けない（NotSynced）。これで操作の結果と編集の順序が常に一致する。
- 時刻はサーバ時刻。同一参加者内で狭義単調増加にする。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import TYPE_CHECKING, Any, Callable, Optional

from engine import pointer_ops
from engine.clex import lex
from engine.core import Engine
from engine.document import origin_cycle, origin_kind
from engine.events import Event

from .features import extract_features
from .instruments import choice_text, is_shuffled, pretest_scores, result_of, shown_choices, to_choice
from .render import segments
from .response_check import check_response
from .support import (LLM_SUPPORT_TYPES, build_clarify, grade_choice, grade_code, grade_text_llm, norm_output)
from .support_build import SUPPORT_SPEC_VERSION, RuleContext
from .support_explain import build_review, chosen_misconception, material_refs
from .version import RECORD_VERSION, app_version
from .tasks import Task

if TYPE_CHECKING:
    from .app import App

CLIENT_EVENT_TYPES = {"CODE_EDIT", "COPY_FROM_AI", "COPY_IN_EDITOR", "CODE_SNAPSHOT", "CLIENT_INFO",
                      "MATERIAL_VIEW", "FOCUS_CHANGE", "PASTE_BLOCKED"}
# 課題フェーズ以外でも受け付けるもの（テスト中の離脱記録など）
# 研究用の比較・参考値の LLM 呼び出し（学習者の利用上限には数えない）
RESEARCH_PURPOSES = {"features_shadow", "features_revised"}
ANY_PHASE_TYPES = {"FOCUS_CHANGE", "CLIENT_INFO", "PASTE_BLOCKED"}
# エディタ・AI 回答に結びつく記録。画面は task_id（その時に表示していた課題）を付けて送る（2026-12-13）。
# 課題が切り替わった後に届いた前の課題の記録は、エディタの内容に反映せず CLIENT_INFO（stale_task）として残す
TASK_BOUND_TYPES = {"CODE_EDIT", "CODE_SNAPSHOT", "COPY_IN_EDITOR", "COPY_FROM_AI"}
EDIT_KINDS = {"typed", "paste", "undo", "redo", "other", "bulk"}
ACTIVE = "active"


class Busy(Exception):
    pass


class BadRequest(Exception):
    pass


class NotSynced(Exception):
    def __init__(self, acked: int) -> None:
        super().__init__("not_synced")
        self.acked = acked


class OtherPage(Exception):
    pass


def check_requirements(task: Task, pops: dict[str, Any]) -> Optional[dict[str, Any]]:
    """課題が求める書き方を使っているか（2026-12-22）。要件がなければ None。
    ok：True／False／None（構文木を作れず確かめられない）。unmet：満たしていない関数。"""
    req = task.requirements or {}
    fns = list(req.get("pointer_arith_in") or [])
    if not fns:
        return None
    if not pops.get("ok"):
        return {"ok": None, "kind": "pointer_arith_in", "functions": fns, "unmet": [],
                "reason": pops.get("error", "unknown"), "message": ""}
    by = pops.get("by_function") or {}
    unmet = [f for f in fns if not (by.get(f) or {}).get("uses_pointer_arith")]
    return {"ok": not unmet, "kind": "pointer_arith_in", "functions": fns, "unmet": unmet,
            "message": str(req.get("message") or "") if unmet else ""}


def _norm_clip(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n").rstrip()


class ParticipantSession:
    def __init__(self, app: "App", pinfo: dict[str, Any], clock: Callable[[], float] = time.time) -> None:
        self.app = app
        self.pid: str = pinfo["participant_id"]
        self.group: str = pinfo["group"]
        self.clock = clock
        self.lock = threading.RLock()          # イベント追記と状態更新
        self.flow = threading.Lock()           # 質問・採点・フェーズ移行（同時に1つ）
        self.engine = Engine(app.engine_cfg)
        self.n = 0                             # サーバ発のイベント番号（e{n}）
        self.last_t = 0.0
        # 連番の受信
        self.next_seq = 1
        self.gap_since: Optional[float] = None
        self.page_id: Optional[str] = None
        self.deleted = False                   # 管理画面で削除した（テスト用。2026-12-16）。以後は記録しない
        # 実験の進行
        self.started = False
        self.status = "not_started"            # not_started/active/done/withdrawn/stopped/expired
        self.opened_t: Optional[float] = None  # 最初に開いた時刻（期限の起点）
        self.phase_idx = -1
        self.phase_t0 = 0.0
        self.task_pos = -1
        self.task_passed = False
        self.last_submit: Optional[dict] = None
        self.answers: dict[str, dict[str, Any]] = {}
        self.env_ok = False
        self.phases_reached: list[str] = []
        # 一時停止（2026-12-13）
        self.paused_t: Optional[float] = None  # 停止を始めた時刻（停止中でなければ None）
        self.pause_used_s = 0.0                # 終わった停止の合計（参加全体。上限 session.pause.max_total_s）
        self.phase_pause_s = 0.0               # 今のフェーズで終わった停止の合計（時間上限を延ばす分）
        self.pause_by: Optional[str] = None    # 停止のきっかけ（participant / logout / idle。2026-12-17）
        # 画面から最後に通信があった時刻（メモリだけ。長い離席の自動停止に使う。記録には残さない）
        self.last_contact: float = clock()
        # 課題・チャット・支援
        self.task: Optional[Task] = None
        self.chat: dict[str, list[dict[str, Any]]] = {}
        self.last_copy: Optional[dict[str, Any]] = None
        self.last_compile: Optional[dict] = None
        self.last_run: Optional[dict] = None
        self.support: Optional[dict[str, Any]] = None
        # sp-2：問題バンクから出した問題の ID（(課題, 種類) → ID の列。同じ学習者にまだ出していないものを選ぶため）
        self.bank_shown: dict[tuple[str, str], list[str]] = {}
        self.pending: dict[str, dict[str, Any]] = {}
        self.last_decision: Optional[dict] = None
        # v3-same-cycle（2026-12-24）：エンジンが返した判定を DECISION として記録する待ち行列と、直前の支援
        self._dec_queue: list[dict[str, Any]] = []
        self._flushing = False
        self.after_support: Optional[str] = None   # 課題の中で直前に終わった支援（その後の編集・実行に付ける）
        self.bulk_inserts = 0                      # rec-2：まとめた入力の回数と文字数（判定には使わない）
        self.bulk_chars = 0
        # LLM の利用量
        self.questions = 0
        self.shadow_cost_usd = 0.0
        self.cost_usd = 0.0
        self.limits_hit: set[str] = set()
        self.version = 0                       # 画面の作り直しが必要な変化で増える
        self.errors = 0

    # ================================================================ イベント
    def restore(self, events: list[Event]) -> None:
        with self.lock:
            for ev in events:
                if ev.event_id.startswith("e"):
                    self.n = max(self.n, int(ev.event_id[1:] or 0))
                self.last_t = max(self.last_t, ev.t)
                self._apply(ev)
            self._dec_queue.clear()   # 再起動時の再生では DECISION を記録し直さない（保存済み）

    def _new_event(self, event_id: str, typ: str, payload: dict[str, Any], task_id: Optional[str]) -> Event:
        if self.deleted:
            raise PermissionError("participant deleted")
        t = max(self.clock(), self.last_t + 0.001)
        self.last_t = t
        in_support = self.support is not None and typ != "SUPPORT_SHOWN"
        ev = Event(event_id, typ, round(t, 3), self.pid,
                   task_id if task_id is not None else (self.task.task_id if self.task else ""),
                   payload, in_support)
        self.app.store.append(ev)
        self._apply(ev)
        if self._dec_queue and not self._flushing:
            self._flush_decisions()
        return ev

    def _flush_decisions(self) -> None:
        """v3-same-cycle：サイクルを閉じたときの判定を DECISION として記録する（条件付き支援を見送ったら SUPPORT_INFEASIBLE も）。"""
        self._flushing = True
        try:
            while self._dec_queue:
                d = self._dec_queue.pop(0)
                self.n += 1
                self._new_event(f"e{self.n}", "DECISION", d, d.get("task_id") or "")
                if d.get("outcome") == "infeasible" and d.get("infeasible_support_type"):
                    self.n += 1
                    self._new_event(f"e{self.n}", "SUPPORT_INFEASIBLE", {
                        "opportunity_id": d["opportunity_id"], "support_type": d["infeasible_support_type"],
                        "reason": d.get("infeasible_reason") or "condition_unmet", "attempts": [],
                        "cycle_id": d.get("cycle_id")}, d.get("task_id") or "")
        finally:
            self._flushing = False

    def emit(self, typ: str, payload: Optional[dict[str, Any]] = None, task_id: Optional[str] = None) -> Event:
        """サーバ発のイベント。"""
        with self.lock:
            self.n += 1
            return self._new_event(f"e{self.n}", typ, payload or {}, task_id)

    def _apply(self, ev: Event) -> None:
        dec = self.engine.ingest(ev)
        p = ev.payload
        typ = ev.type
        if ev.event_id.startswith("c"):
            self.next_seq = max(self.next_seq, int(p.get("client_seq", 0)) + 1)
        if typ == "SESSION_START":
            self.started = True
        elif typ == "PHASE_START":
            if self.opened_t is None:
                self.opened_t = ev.t
            self.status = ACTIVE
            self.phase_idx = self.app.phase_index[p["phase"]]
            self.phase_t0 = ev.t
            self.phase_pause_s = 0.0
            self.paused_t = None
            self.pause_by = None
            self.task_pos = -1
            self.task = None
            self.phases_reached.append(p["phase"])
            self.version += 1
        elif typ == "CONSENT" and p.get("agree"):
            pass
        elif typ == "ENV_CHECK":
            self.env_ok = bool(p.get("ok"))
        elif typ == "TASK_START":
            self.task = self.app.task_by_id[ev.task_id]
            ph = self.phase()
            self.task_pos = ph["tasks"].index(ev.task_id) if ph and ev.task_id in ph.get("tasks", []) else 0
            self.task_passed = False
            self.last_submit = None
            self.chat.setdefault(ev.task_id, [])
            self.last_copy = None
            self.last_compile = self.last_run = None
            self.pending.clear()
            self.version += 1
        elif typ == "TASK_END":
            self.task = None
            self.version += 1
        elif typ == "TASK_SUBMIT":
            self.last_submit = p
            if p.get("passed"):
                self.task_passed = True
        elif typ in ("TEST_ANSWER", "QUESTIONNAIRE_ANSWER"):
            self.answers.setdefault(p["phase"], {})[p["item_id"]] = p.get("answer")
        elif typ == "SESSION_END":
            self.status = "withdrawn" if p.get("reason") == "declined" else "done"
            self.task = None
            self.version += 1
        elif typ == "PARTICIPANT_STOPPED":
            self.status = "stopped"
            self.task = None
            self.version += 1
        elif typ == "SESSION_EXPIRED":
            self.status = "expired"
            self.task = None
            self.version += 1
        elif typ == "PAUSE_START":
            # version は増やさない（画面の作り直しで入力途中のテスト・質問紙の回答時間の記録を消さないため。
            # 停止・再開は 5 秒ごとの状態の取得で画面に反映される）
            self.paused_t = ev.t
            self.pause_by = p.get("by") or "participant"
        elif typ == "PAUSE_END":
            d = float(p.get("paused_s") or 0.0)
            self.pause_used_s += d
            self.phase_pause_s += d
            self.paused_t = None
            self.pause_by = None
        elif typ == "CLIENT_INFO" and p.get("event") == "page_open":
            self.page_id = p.get("page_id")
        elif typ == "SESSION_RESUME":
            self.page_id = p.get("page_id")
        elif typ == "CLIENT_GAP":
            self.next_seq = max(self.next_seq, int(p.get("to_seq", 0)) + 1)
        elif typ == "PROMPT_DRAFT_SUBMIT":
            self.questions += 1
        elif typ == "LLM_CALL":
            # 記録時の見積もりを使う（料金表を後で直しても、その時点の値で数える）。古い記録は今の料金表で見積もる
            c = p["cost_usd"] if isinstance(p.get("cost_usd"), (int, float)) else \
                self.app.llm_cost(p.get("model", ""), p.get("usage") or {})
            if p.get("purpose") in RESEARCH_PURPOSES:
                self.shadow_cost_usd += c      # 研究用の比較なので学習者の利用上限には数えない
            else:
                self.cost_usd += c
        elif typ == "LIMIT_REACHED":
            self.limits_hit.add(f'{p.get("action", "notify")}:{p.get("limit", "")}')
        elif typ in ("SANDBOX_ERROR", "AI_ERROR"):
            self.errors += 1
        elif typ == "PROMPT_SENT":
            self._chat().append({"role": "user", "content": p["text"], "prompt_event_id": p["prompt_event_id"]})
            self.pending.pop(p["prompt_event_id"], None)
        elif typ == "AI_RESPONSE":
            self._chat().append({"role": "assistant", "content": p["text"], "response_id": p["response_id"]})
        elif typ == "AI_ERROR":
            self._chat().append({"role": "error", "content": "AIの応答を取得できませんでした。もう一度送ってください。"})
        elif typ == "COPY_FROM_AI" and not p.get("blocked"):
            self.last_copy = p
        elif typ == "CODE_EDIT" and p.get("kind") == "bulk":
            self.bulk_inserts += 1
            self.bulk_chars += int(p.get("bulk_len") or 0)
        elif typ == "COMPILE":
            self.last_compile = p
            if not p.get("ok"):
                self.last_run = None
        elif typ == "RUN":
            self.last_run = p
        elif typ == "SUPPORT_SHOWN":
            # window_t：いま表示している問題（初回・再挑戦）を見せ始めた時刻。focus：支援中のタブの非表示と復帰
            self.support = {"shown_t": ev.t, "attempts": 0, "hint_used": False, "done": False,
                            "results": [], "window_t": ev.t, "focus": [], **p}
            if p.get("bank_kind") and p.get("bank_item_id"):
                self.bank_shown.setdefault((ev.task_id, p["bank_kind"]), []).append(p["bank_item_id"])
            if p.get("support_type") == "clarify_question":
                self.pending[p["prompt_event_id"]] = {"text": p["public"]["original_text"]}
        elif typ == "SUPPORT_ANSWER" and self.support:
            self.support["attempts"] = p.get("attempt", self.support["attempts"] + 1)
            self.support["results"].append(p.get("result"))
            self.support["window_t"] = ev.t              # 結果を見せた時点から再挑戦の問題を見ている
            self.support["done"] = bool(p.get("done"))
        elif typ == "SUPPORT_HINT" and self.support:
            self.support["hint_used"] = True
            self.support["window_t"] = ev.t              # 再挑戦はヒントを見せた時点から
        elif typ == "FOCUS_CHANGE" and self.support:
            self.support["focus"].append((ev.t, bool(p.get("away"))))
        elif typ == "SUPPORT_END":
            self.support = None
        # v3-same-cycle：判定を DECISION として記録する待ち行列に入れる。直前の支援をその後の編集・実行に付ける
        if dec is not None:
            self.last_decision = dec.to_dict()
            if self.engine.same_cycle:
                self._dec_queue.append(self.last_decision)
        if typ == "TASK_START":
            self.after_support = None
        elif typ == "SUPPORT_END" and self.engine.same_cycle:
            self.after_support = p.get("opportunity_id")

    def _ai_code_spans(self, ins: str) -> list[list]:
        """貼り付けた文字列のうち、この課題で表示済みの AI の回答のコードブロックと一致する部分
        （空白を除いて provenance.paste_ai_match_min_chars 文字以上の一致）。[[開始, 終了, 回答, ブロック], ...]。"""
        import difflib
        min_chars = int((self.app.server_cfg.get("provenance") or {}).get("paste_ai_match_min_chars", 20))
        covered = [False] * len(ins)
        spans: list[list] = []
        for m in reversed(self._chat()):                  # 新しい回答から
            if m.get("role") != "assistant":
                continue
            for seg in segments(m.get("content", "")):
                if seg.get("type") != "code" or not seg.get("code"):
                    continue
                sm = difflib.SequenceMatcher(None, ins, seg["code"], autojunk=False)
                for blk in sm.get_matching_blocks():
                    s, e = blk.a, blk.a + blk.size
                    if len("".join(ins[s:e].split())) < min_chars or any(covered[s:e]):
                        continue
                    for i in range(s, e):
                        covered[i] = True
                    spans.append([s, e, m.get("response_id"), seg.get("block_id")])
        return sorted(spans)

    def _chat(self) -> list[dict[str, Any]]:
        return self.chat.setdefault(self.task.task_id if self.task else "", [])

    def _llm_call(self, purpose: str, prompt_version: str, res) -> str:
        payload = res.to_payload(purpose, prompt_version)
        payload.update(self.app.llm_cost_detail(payload.get("model", ""), payload.get("usage") or {}))
        return self.emit("LLM_CALL", payload).event_id

    # ================================================================ 進行
    def phase(self) -> Optional[dict[str, Any]]:
        return self.app.phases[self.phase_idx] if 0 <= self.phase_idx < len(self.app.phases) else None

    def deadline(self, now: Optional[float] = None) -> Optional[float]:
        """フェーズの時間上限の時刻。一時停止した時間の分だけ後ろへずらす（停止中は今の時刻まで停止したものとする）。"""
        ph = self.phase()
        if ph is None or not ph.get("time_limit_s"):
            return None
        extra = self.phase_pause_s
        if self.paused_t is not None:
            extra += max(0.0, (self.clock() if now is None else now) - self.paused_t)
        return self.phase_t0 + float(ph["time_limit_s"]) + extra

    # ---------------------------------------------------------------- 一時停止（2026-12-13）
    def _pause_cfg(self) -> dict[str, Any]:
        return self.app.server_cfg["session"].get("pause") or {"enabled": False, "max_total_s": 0}

    def _pause_phase_ok(self) -> bool:
        ph = self.phase()
        return (bool(self._pause_cfg().get("enabled")) and self.status == ACTIVE and ph is not None
                and ph["kind"] in ("tasks", "test", "questionnaire") and bool(ph.get("time_limit_s")))

    def _long_break(self) -> dict[str, Any]:
        lb = self.app.server_cfg["session"].get("long_break") or {}
        return lb if lb.get("enabled") else {}

    def expiry_s(self) -> float:
        lb = self._long_break()
        return float(lb.get("expiry_s") or 0) if lb else float(self.app.server_cfg["session"]["expiry_s"])

    def touch(self) -> None:
        """画面からの通信があった（長い離席の自動停止用）。"""
        self.last_contact = self.clock()

    def pause_left_s(self, now: Optional[float] = None) -> float:
        if self._long_break():
            return float("inf")              # 長い離席を許す間は、一時停止の合計に上限なし
        used = self.pause_used_s
        if self.paused_t is not None:
            used += max(0.0, (self.clock() if now is None else now) - self.paused_t)
        return max(0.0, float(self._pause_cfg().get("max_total_s") or 0) - used)

    def _end_pause(self, by: str) -> None:
        """停止を終える（lock を持って呼ぶ）。"""
        if self.paused_t is None:
            return
        ph = self.phase()
        self.emit("PAUSE_END", {"phase": ph["id"] if ph else None, "by": by, "started_by": self.pause_by,
                                "paused_s": round(max(0.0, self.clock() - self.paused_t), 3)})

    def pause(self) -> dict[str, Any]:
        if not self.flow.acquire(blocking=False):       # AI の回答待ち・採点・実行の途中は止めない
            raise Busy("busy")
        try:
            with self.lock:
                self.require_active(allow_paused=True)
                if self.paused_t is None:
                    if not self._pause_phase_ok():
                        raise BadRequest("pause_not_allowed")
                    if self.support is not None:
                        raise BadRequest("pause_during_support")
                    now = self.clock()
                    left = self.pause_left_s(now)
                    if left <= 0:
                        raise BadRequest("pause_limit")
                    dl = self.deadline(now)
                    self.emit("PAUSE_START", {"phase": self.phase()["id"],
                                              "remaining_s": None if dl is None else round(max(0.0, dl - now), 1),
                                              "pause_used_s": round(self.pause_used_s, 1),
                                              "pause_left_s": None if left == float("inf") else round(left, 1)})
        finally:
            self.flow.release()
        return {"state": self.state()}

    def break_pause(self, by: str) -> bool:
        """長い離席の自動停止（ログアウト・通信の途絶。2026-12-17）。flow と lock を持って呼ぶ。止めたら True。
        支援の表示中なら支援は打ち切る（途中の状態は戻さず、再開後は課題の画面から）。"""
        if not self._long_break() or self.paused_t is not None or not self._pause_phase_ok():
            return False
        if self.support is not None:
            self.emit("SUPPORT_END", {"opportunity_id": self.support["opportunity_id"], "reason": "aborted",
                                      "by": "break_" + by})
        now = self.clock()
        dl = self.deadline(now)
        self.emit("PAUSE_START", {"phase": self.phase()["id"], "by": by,
                                  "remaining_s": None if dl is None else round(max(0.0, dl - now), 1),
                                  "pause_used_s": round(self.pause_used_s, 1), "pause_left_s": None,
                                  "idle_s": round(max(0.0, now - self.last_contact), 1)})
        return True

    def logout(self) -> dict[str, Any]:
        """画面の「中断してログアウト」。長い離席を許す設定なら一時停止する（処理中なら少し待つ。
        待っても終わらなければ止めずに返し、通信の途絶による自動停止に任せる）。"""
        if not self.flow.acquire(timeout=15):
            return {"paused": False}
        try:
            with self.lock:
                if self.status != ACTIVE:
                    return {"paused": False}
                paused = self.break_pause("logout")
                return {"paused": paused or self.paused_t is not None}
        finally:
            self.flow.release()

    def resume(self) -> dict[str, Any]:
        with self.flow, self.lock:
            self.require_active(allow_paused=True)
            self._end_pause("participant")
        return {"state": self.state()}

    def _start_phase(self, idx: int) -> None:
        ph = self.app.phases[idx]
        p = {"phase": ph["id"], "kind": ph["kind"], "time_limit_s": ph.get("time_limit_s"), "tasks": ph.get("tasks", [])}
        if ph.get("instrument"):
            p["instrument"] = ph["instrument"]
            p["instrument_version"] = self.app.instruments[ph["instrument"]]["version"]
            if self.app.instruments[ph["instrument"]].get("pretest_version"):
                p["pretest_version"] = self.app.instruments[ph["instrument"]]["pretest_version"]
        if ph.get("doc"):
            p["doc"] = ph["doc"]
            p["doc_version"] = self.app.docs[ph["doc"]]["version"]
        if ph.get("tasks"):
            p["task_versions"] = {tid: self.app.task_by_id[tid].version for tid in ph["tasks"]}
        self.emit("PHASE_START", p, task_id="")
        if ph["kind"] == "tasks":
            self._start_task(ph["tasks"][0])

    def _start_task(self, task_id: str) -> None:
        t = self.app.task_by_id[task_id]
        self.emit("TASK_START", {"phase": t.phase, "starter_code": t.starter_code, "title": t.title,
                                 "task_version": t.version}, task_id=t.task_id)

    def _emit_task_end(self, reason: str, passed: bool) -> None:
        """TASK_END。課題終了時のコード（判定エンジンが再構成した全文）と、そのポインタ演算の有無を残す（分析用）。"""
        code = self.engine.doc.text
        self.emit("TASK_END", {"reason": reason, "passed": passed, "final_code": code, "final_code_hash": _h(code),
                               "final_pointer_ops": pointer_ops.analyze(code)})

    def _end_phase(self, reason: str) -> None:
        """現在のフェーズを閉じて次へ（lock を持って呼ぶ）。最後なら SESSION_END。"""
        ph = self.phase()
        if ph is None:
            return
        self._end_pause("phase_end")
        if self.support is not None:
            self.emit("SUPPORT_END", {"opportunity_id": self.support["opportunity_id"], "reason": "aborted",
                                      "by": "phase_" + reason})
        if self.task is not None:
            self._emit_task_end(reason, self.task_passed)
        inst = self.app.instruments.get(ph.get("instrument", ""))
        if inst and inst.get("eligibility"):
            self.emit("ELIGIBILITY", eligibility(inst["eligibility"], self.answers.get(ph["id"], {})), task_id="")
        self.emit("PHASE_END", {"phase": ph["id"], "reason": reason}, task_id="")
        nxt = self.phase_idx + 1
        if nxt >= len(self.app.phases):
            self.emit("SESSION_END", {"reason": "completed", "phases_reached": list(self.phases_reached)}, task_id="")
            self.app.on_session_end(self)
        else:
            self._start_phase(nxt)

    def tick(self) -> None:
        """時間上限・期限の確認（サーバの定期処理から呼ぶ）。質問処理中なら次回に回す。"""
        if self.deleted or self.status != ACTIVE or not self.flow.acquire(blocking=False):
            return
        try:
            with self.lock:
                now = self.clock()
                if self.opened_t is not None and now - self.opened_t >= self.expiry_s():
                    self._end_pause("expired")
                    ph = self.phase()
                    if self.support is not None:
                        self.emit("SUPPORT_END", {"opportunity_id": self.support["opportunity_id"], "reason": "aborted",
                                                  "by": "expired"})
                    if self.task is not None:
                        self._emit_task_end("expired", self.task_passed)
                    if ph is not None:
                        self.emit("PHASE_END", {"phase": ph["id"], "reason": "expired"}, task_id="")
                    self.emit("SESSION_EXPIRED", {"opened_t": self.opened_t}, task_id="")
                    self.app.notify(f"{self.pid}: 開始から期限を過ぎたため無効になりました")
                    return
                lb = self._long_break()
                if lb and self.paused_t is None and now - self.last_contact >= float(lb.get("idle_pause_s") or 300):
                    if self.break_pause("idle"):
                        return
                if self.paused_t is not None:
                    # 停止中は時間上限を進めない。停止の合計が上限に達したら自動で再開する
                    if self.pause_left_s(now) <= 0:
                        self._end_pause("limit")
                        self.app.notify(f"{self.pid}: 一時停止の合計が上限に達したため自動で再開しました")
                    return
                dl = self.deadline(now)
                if dl is not None and now >= dl:
                    self._end_phase("timeout")
        finally:
            self.flow.release()

    def require_active(self, allow_paused: bool = False) -> None:
        if self.status != ACTIVE:
            raise BadRequest(f"session {self.status}")
        if self.paused_t is not None and not allow_paused:
            raise BadRequest("paused")

    def _require_kind(self, kind: str) -> dict[str, Any]:
        self.require_active()
        ph = self.phase()
        if ph is None or ph["kind"] != kind:
            raise BadRequest(f"not in {kind} phase")
        return ph

    # ================================================================ 画面状態
    def state(self) -> dict[str, Any]:
        with self.lock:
            sc = self.app.server_cfg
            ph = self.phase()
            st: dict[str, Any] = {
                "participant_id": self.pid, "status": self.status, "version": self.version,
                "next_seq": self.next_seq, "now_t": self.clock(),
                "phase": None if ph is None else {
                    "id": ph["id"], "kind": ph["kind"], "index": self.phase_idx, "count": len(self.app.phases),
                    "deadline_t": self.deadline(), "title": self.app.phase_title(ph)},
                "pause": self._pause_public(),
                "busy": self.flow.locked(),
                "completion_message": sc["completion_message"] if self.status == "done" else None,
                "settings": {"allow_skip": sc["support"]["allow_skip"],
                             "block_copy_during_support": sc["support"]["block_copy_during_support"],
                             "bulk_min_chars": int((sc.get("provenance") or {}).get("bulk_min_chars", 20)),
                             "max_duration_s": sc["support"]["max_duration_s"],
                             "snapshot_interval_s": sc["snapshot_interval_s"],
                             "freeform_feedback": sc["support"]["freeform_feedback"],
                             "necessity_rating": sc["support"].get("necessity_rating"),
                             "skip_min_seconds": sc["support"]["skip_min_seconds"],
                             "skip_reasons": sc["support"].get("skip_reasons") or [],
                             "long_break": bool(self._long_break()),
                             "expiry_days": round(self.expiry_s() / 86400, 1)},
            }
            if ph is None or self.status != ACTIVE:
                return st
            kind = ph["kind"]
            if kind == "consent":
                st["consent"] = {"text": self.app.docs[ph["doc"]]["text"], "version": self.app.docs[ph["doc"]]["version"]}
            elif kind in ("test", "questionnaire"):
                inst = self.app.instruments[ph["instrument"]]
                st["instrument"] = {"title": inst.get("title", ""), "intro": inst.get("intro", ""),
                                    "items": [self._public_item(it) for it in inst["items"]],
                                    "answers": self.answers.get(ph["id"], {})}
            elif kind == "tasks":
                chat = []
                for m in self.chat.get(self.task.task_id, []) if self.task else []:
                    item = {"role": m["role"], "content": m["content"]}
                    if m["role"] == "assistant":
                        item["response_id"] = m["response_id"]
                        item["segments"] = segments(m["content"])
                    chat.append(item)
                st.update({
                    "task": self.task.public() if self.task else None,
                    "task_pos": self.task_pos, "task_count": len(ph["tasks"]),
                    "task_passed": self.task_passed, "last_submit": self._submit_public(),
                    "materials": [{"id": m["id"], "title": m["title"], "highlight": bool(m.get("highlight"))}
                                  for m in self.app.materials
                                  if not m.get("phases") or (self.task and self.task.phase in m["phases"])],
                    "code": self.engine.doc.text if self.task else "",
                    "chat": chat, "support": self._support_public(),
                    "ai_blocked": self.ai_blocked(),
                    "ai_blocked_message": sc["llm_limits"]["block_message"] if self.ai_blocked() else "",
                })
            return st

    def _pause_public(self) -> dict[str, Any]:
        now = self.clock()
        dl = self.deadline(now)
        lb = bool(self._long_break())
        return {"allowed": self._pause_phase_ok(), "paused": self.paused_t is not None,
                "by": self.pause_by, "unlimited": lb,
                "left_s": None if lb else round(self.pause_left_s(now), 1),
                "max_total_s": None if lb else self._pause_cfg().get("max_total_s"),
                "remaining_s": None if dl is None else round(max(0.0, dl - now), 1)}

    def _submit_public(self) -> Optional[dict[str, Any]]:
        s = self.last_submit
        if s is None:
            return None
        return {"passed": s.get("passed"), "compile": s.get("compile"), "requirement": s.get("requirement"),
                "results": [r if r.get("public") else {"public": False, "pass": r.get("pass")}
                            for r in s.get("results", [])]}

    def _public_item(self, it: dict[str, Any]) -> dict[str, Any]:
        """画面に送る設問（正答・誤りの理由・区分は送らない）。pre-2 の選択肢は参加者ごとの並び＋「分からない」。"""
        out = {k: v for k, v in it.items()
               if k not in ("answer", "points", "topic", "attention_check", "category", "distractor_reasons",
                            "dont_know", "shuffle")}
        if is_shuffled(it):
            out["choices"] = shown_choices(it, self.pid)[0]
        return out

    def _support_public(self) -> Optional[dict[str, Any]]:
        s = self.support
        if s is None:
            return None
        key = s.get("key") or {}
        return {"opportunity_id": s["opportunity_id"], "support_type": s["support_type"],
                "timing": s.get("timing"), "public": s["public"], "attempts": s["attempts"],
                "hint_used": s["hint_used"], "hint": key.get("hint") if s["hint_used"] else None,
                "done": s["done"], "results": [public_result(s["public"]["kind"], r) for r in s["results"]],
                "deadline_t": s["shown_t"] + self.app.server_cfg["support"]["max_duration_s"],
                "skip_after_t": s["shown_t"] + float(self.app.server_cfg["support"]["skip_min_seconds"]),
                "now_t": self.clock(), "response_id": s.get("response_id"), "trigger": s.get("trigger")}

    # ================================================================ 参加の開始・再開・管理
    def start_session(self, assignment: str, slot: Optional[int] = None) -> None:
        with self.lock:
            if self.started:
                return
            self.emit("SESSION_START", {
                "group": self.group, "assignment": assignment, "allocation_slot": slot,
                "allocation_file_hash": self.app.allocation_hash,
                "rule_version": self.engine.rule_version, "config_hash": self.engine.cfg_hash,
                "server_config_hash": self.app.server_cfg_hash,
                "app_version": app_version(), "record_version": RECORD_VERSION,
                "structure_analyzer": getattr(self.engine.analyzer, "version_label", self.engine.analyzer.name),
                "phases": [p["id"] for p in self.app.phases],
                "sandbox_image": self.app.server_cfg["sandbox"]["image"],
                "sandbox_toolchain": self.app.sandbox_toolchain(),
                "support_bank_status": self.app.server_cfg["support"]["support_bank_status"],
                **self.app.support_bank_record()}, task_id="")

    def hello(self, page_id: str, info: dict[str, Any]) -> dict[str, Any]:
        """ページを開いたとき。初回は同意フェーズを始め、2回目以降は SESSION_RESUME を記録する。"""
        if not isinstance(page_id, str) or not page_id:
            raise BadRequest("page_id")
        with self.flow:
            with self.lock:
                if self.status in ("done", "withdrawn", "stopped", "expired"):
                    # 終わった参加者は記録を足さないが、開き直した画面を今の画面にする（2026-12-16）。
                    # しないと、前の画面の名前のままなので、新しい画面の送信が「別のタブ」として断られ続けていた
                    self.page_id = page_id
                    return {"state": self.state()}
                if self.status == "not_started":
                    self.emit("CLIENT_INFO", {"event": "page_open", "page_id": page_id, **_clean_info(info)},
                              task_id="")
                    self._start_phase(0)
                else:
                    gap = max(0.0, self.clock() - self.last_t)
                    self.emit("SESSION_RESUME", {
                        "page_id": page_id, "gap_s": round(gap, 1),
                        "over_limit": gap > self.app.server_cfg["session"]["resume_notice_s"],
                        "phase": self.phase()["id"] if self.phase() else None,
                        "text": self.engine.doc.text if self.task else None, **_clean_info(info)})
                    if self.paused_t is not None and self.pause_by in ("logout", "idle"):
                        self._end_pause("reopen")      # 長い離席の後、開き直したら自動で再開する（2026-12-17）
                self.touch()
        self.tick()
        return {"state": self.state()}

    def stop(self, reason: str) -> None:
        with self.lock:
            if self.status in ("done", "withdrawn", "stopped", "expired"):
                return
            self._end_pause("stopped")
            if self.support is not None:
                self.emit("SUPPORT_END", {"opportunity_id": self.support["opportunity_id"], "reason": "aborted",
                                          "by": "admin_stop"})
            if self.task is not None:
                self._emit_task_end("stopped", self.task_passed)
            self.emit("PARTICIPANT_STOPPED", {"reason": reason}, task_id="")

    def force_next_phase(self) -> str:
        """管理画面からの強制移行（予備実験・緊急用）。"""
        if not self.flow.acquire(timeout=30):
            raise Busy("busy")
        try:
            with self.lock:
                self.require_active(allow_paused=True)
                self._end_phase("admin")
                return self.phase()["id"] if self.status == ACTIVE else self.status
        finally:
            self.flow.release()

    # ================================================================ 同意・環境確認
    def consent(self, agree: bool) -> dict[str, Any]:
        with self.flow, self.lock:
            ph = self._require_kind("consent")
            self.emit("CONSENT", {"agree": bool(agree), "doc_version": self.app.docs[ph["doc"]]["version"]}, task_id="")
            if agree:
                self._end_phase("completed")
            else:
                self.emit("PHASE_END", {"phase": ph["id"], "reason": "declined"}, task_id="")
                self.emit("SESSION_END", {"reason": "declined"}, task_id="")
        return {"state": self.state()}

    def env_check(self, info: dict[str, Any]) -> dict[str, Any]:
        """環境確認（§15.1）。スマートフォン・タブレットは止める。サンドボックスで試し実行する。"""
        with self.flow:
            with self.lock:
                self._require_kind("envcheck")
            out = self.app.sandbox.run('#include <stdio.h>\nint main(void){printf("ok\\n");return 0;}\n', [""])
            sandbox_ok = bool(out.ok and out.compile.get("ok") and out.runs and out.runs[0].get("stdout") == "ok\n")
            info = _clean_info(info)
            blocking, warnings = [], []
            if info.get("mobile"):
                blocking.append("mobile")
            if not sandbox_ok:
                blocking.append("sandbox")
            if (info.get("viewport_w") or 0) < 1000:
                warnings.append("narrow_screen")
            if (info.get("net_ms") or 0) > 3000:
                warnings.append("slow_network")
            if not info.get("supported_browser", True):
                warnings.append("browser")
            ok = not blocking
            with self.lock:
                self.emit("ENV_CHECK", {**info, "sandbox_ok": sandbox_ok, "sandbox_ms": out.run_ms,
                                        "blocking": blocking, "warnings": warnings, "ok": ok}, task_id="")
                if ok:
                    self._end_phase("completed")
        return {"ok": ok, "blocking": blocking, "warnings": warnings, "state": self.state()}

    # ================================================================ テスト・質問紙
    def save_answers(self, answers: dict[str, Any], final: bool, timing: Optional[dict[str, Any]] = None,
                     shown_client_t: Any = None, page_id: Any = None) -> dict[str, Any]:
        with self.flow, self.lock:
            self.require_active()
            ph = self.phase()
            if ph is None or ph["kind"] not in ("test", "questionnaire"):
                raise BadRequest("not in test/questionnaire phase")
            inst = self.app.instruments[ph["instrument"]]
            items = {it["id"]: it for it in inst["items"]}
            typ = "TEST_ANSWER" if ph["kind"] == "test" else "QUESTIONNAIRE_ANSWER"
            saved = self.answers.get(ph["id"], {})
            tm = _clean_timing(timing, items)
            for item_id, ans in (answers or {}).items():
                if item_id not in items:
                    raise BadRequest(f"unknown item {item_id}")
                it = items[item_id]
                _validate_answer({**it, "choices": shown_choices(it, self.pid)[0]} if is_shuffled(it) else it, ans)
                if saved.get(item_id) != ans:
                    p = {"phase": ph["id"], "item_id": item_id, "answer": ans}
                    if is_shuffled(it):
                        # pre-2：answer は表示した並びの番号。choice は instrument の並びの番号か dont_know
                        ch = to_choice(it, self.pid, ans)
                        p.update({"choice": ch, "choice_text": choice_text(it, ch), "result": result_of(it, ch),
                                  "category": it.get("category")})
                        if inst.get("pretest_version"):
                            p["pretest_version"] = inst["pretest_version"]
                    if item_id in tm:
                        p["timing"] = tm[item_id]
                    self.emit(typ, p, task_id="")
            if final:
                missing = [i for i, it in items.items() if it.get("required") and self.answers.get(ph["id"], {}).get(i) in (None, "")]
                if missing:
                    raise BadRequest("required: " + ",".join(missing))
                extra: dict[str, Any] = {}
                if inst.get("pretest_version"):
                    got = self.answers.get(ph["id"], {})
                    extra = pretest_scores(inst, {i: result_of(it, to_choice(it, self.pid, got.get(i)))
                                                  for i, it in items.items() if is_shuffled(it)})
                self.emit("FORM_SUBMIT", {"phase": ph["id"], "timing": tm,
                                          "shown_client_t": _int_or_none(shown_client_t),
                                          "page_id": str(page_id)[:64] if page_id else None, **extra}, task_id="")
                self._end_phase("completed")
        return {"state": self.state()}

    # ================================================================ 課題の提出と移動
    def task_submit(self, code: str) -> dict[str, Any]:
        if not isinstance(code, str):
            raise BadRequest("code")
        if not self.flow.acquire(blocking=False):
            raise Busy("busy")
        try:
            r = self._task_submit(code)
        finally:
            self.flow.release()
        r["state"] = self.state()   # 処理後の状態（busy=false）を返す
        return r

    def _task_submit(self, code: str) -> dict[str, Any]:
        with self.lock:
            self._require_kind("tasks")
            if self.task is None or self.support is not None:
                raise BadRequest("cannot submit now")
            task = self.task
            self.emit("CODE_SNAPSHOT", {"text": code, "reason": "submit"})
            cdec = None
            if self.engine.same_cycle and self.engine.open is not None and self.engine.open.task_id == task.task_id:
                # v3-same-cycle：採点・正誤の表示の前に、開いているサイクルを閉じて判定する
                ev = self.emit("TASK_SUBMIT_REQUEST", {"code_hash": _h(code)})
                cdec = self._decision_for(ev.event_id)
        if cdec is not None and cdec.get("support_type"):
            built = self._build_cycle_support(cdec)
            with self.lock:
                if self._emit_cycle_support(cdec, built):
                    # 支援の後は同じ課題のエディタに戻る。採点は、学習者がもう一度提出したとき（編集は強制しない）
                    return {"ok": True, "passed": None, "held_for_support": True}
        judge = self.app.judge_inputs(task)
        out = self.app.sandbox.run(code, [j["stdin"] for j in judge])
        with self.lock:
            if not out.ok:
                self.emit("SANDBOX_ERROR", {"error": out.error, "image": out.image, "during": "submit"})
                return {"ok": False, "error": "採点環境でエラーが起きました。もう一度提出してください。"}
            results = []
            if out.compile.get("ok"):
                for j, r in zip(judge, out.runs):
                    ok = (not r.get("sanitizer") and not r.get("timed_out") and r.get("exit_code") == 0
                          and norm_output(r.get("stdout", "")) == norm_output(j["expected"]))
                    results.append({"stdin": j["stdin"] if j["public"] else None,
                                    "expected": j["expected"] if j["public"] else None,
                                    "actual": r.get("stdout", "") if j["public"] else None,
                                    "public": j["public"], "pass": ok,
                                    "sanitizer": r.get("sanitizer"), "timed_out": r.get("timed_out")})
            outputs_passed = bool(out.compile.get("ok")) and bool(results) and all(x["pass"] for x in results)
            pops = pointer_ops.analyze(code)
            requirement = check_requirements(task, pops) if outputs_passed else None
            # 2026-12-22：出力が合っていても、課題が求める書き方（ポインタでたどる など）を使っていなければ不合格。
            # 書き方を確かめられないとき（構文木を作れない）は ok=None で、不合格にはしない（記録だけ）
            passed = outputs_passed and (requirement is None or requirement["ok"] is not False)
            # 判定用の完全な記録（非公開入力の出力も含む）はイベントに保存する
            self.emit("TASK_SUBMIT", {"code": code, "code_hash": _h(code), "passed": passed,
                                      "outputs_passed": outputs_passed,
                                      **({"requirement": requirement} if requirement else {}),
                                      "pointer_ops": pops,
                                      "wait_ms": out.wait_ms, "run_ms": out.run_ms,
                                      "compile": out.compile, "results": results,
                                      "full": [{"stdin": j["stdin"], "stdout": r.get("stdout"), "exit_code": r.get("exit_code")}
                                               for j, r in zip(judge, out.runs)]})
            return {"ok": True, "passed": passed}

    def task_next(self) -> dict[str, Any]:
        with self.flow:
            cdec = None
            with self.lock:
                self._require_kind("tasks")
                if not self.task_passed:
                    raise BadRequest("task not passed")
                if self.support is not None:
                    raise BadRequest("support active")
                if self.engine.same_cycle and self.task and self.engine.open is not None \
                        and self.engine.open.task_id == self.task.task_id:
                    # v3-same-cycle：次の課題へ進む前に、開いているサイクル（合格の後の質問など）を閉じて判定する
                    ev = self.emit("TASK_NEXT_REQUEST", {})
                    cdec = self._decision_for(ev.event_id)
            if cdec is not None and cdec.get("support_type"):
                built = self._build_cycle_support(cdec)
                with self.lock:
                    if self._emit_cycle_support(cdec, built):
                        return {"state": self.state(), "held_for_support": True}
            return self._task_next_advance()

    def _task_next_advance(self) -> dict[str, Any]:
        with self.lock:
            ph = self._require_kind("tasks")
            if self.task_pos + 1 < len(ph["tasks"]):
                self._emit_task_end("completed", True)
                self._start_task(ph["tasks"][self.task_pos + 1])
            else:
                self._end_phase("completed")
        return {"state": self.state()}

    # ================================================================ 画面からのイベント（連番つき）
    def check_synced(self, after_seq: Any, page_id: Any = None) -> None:
        if page_id is not None and self.page_id is not None and page_id != self.page_id:
            raise OtherPage()
        if after_seq is None:
            return
        try:
            a = int(after_seq)
        except (TypeError, ValueError):
            raise BadRequest("after_seq")
        if a >= self.next_seq:
            raise NotSynced(self.next_seq - 1)

    def client_events(self, items: list[dict[str, Any]], page_id: Optional[str] = None) -> dict[str, Any]:
        with self.lock:
            if page_id is not None and self.page_id is not None and page_id != self.page_id:
                raise OtherPage()
            parsed = []
            for it in items:
                try:
                    seq = int(it["client_seq"])
                except (KeyError, TypeError, ValueError):
                    raise BadRequest("client_seq")
                if it.get("type") not in CLIENT_EVENT_TYPES:
                    raise BadRequest(f"type not allowed: {it.get('type')}")
                parsed.append((seq, it))
            parsed.sort(key=lambda x: x[0])
            now = self.clock()
            for seq, it in parsed:
                if seq < self.next_seq:
                    continue                                  # 重複（再送）は捨てる
                if seq > self.next_seq:
                    if self.gap_since is None:
                        self.gap_since = now
                    waited = now - self.gap_since
                    if waited < self.app.server_cfg["session"]["gap_timeout_s"]:
                        break                                 # 欠落が埋まるのを待つ（再送を期待）
                    self.emit("CLIENT_GAP", {"from_seq": self.next_seq, "to_seq": seq - 1,
                                             "waited_s": round(waited, 1)})
                self.gap_since = None
                self._apply_client(seq, it)
            if not any(seq > self.next_seq - 1 for seq, _ in parsed):
                self.gap_since = None
            return {"ok": True, "acked": self.next_seq - 1, "version": self.version, "status": self.status}

    def _apply_client(self, seq: int, it: dict[str, Any]) -> None:
        typ = it["type"]
        p = dict(it.get("payload") or {})
        p.update({"client_seq": seq, "client_t": it.get("client_t"), "page_id": it.get("page_id"),
                  "server_recv_t": round(self.clock(), 3)})
        in_task = self.status == ACTIVE and self.task is not None
        if typ not in ANY_PHASE_TYPES and not in_task:
            p = {"client_seq": seq, "ignored_type": typ, "reason": "not_in_task", "page_id": p.get("page_id")}
            typ = "CLIENT_INFO"
        elif typ in TASK_BOUND_TYPES and isinstance(p.get("task_id"), str) and p["task_id"] != self.task.task_id:
            # 例：フェーズの時間切れで次の課題に移った直後に、前の課題の定期スナップショットが届いた
            orig = {k: v for k, v in p.items() if k not in ("client_seq", "client_t", "page_id", "server_recv_t")}
            p = {"client_seq": seq, "ignored_type": typ, "reason": "stale_task", "client_task_id": p["task_id"],
                 "current_task_id": self.task.task_id, "client_t": p.get("client_t"), "page_id": p.get("page_id"),
                 "server_recv_t": p.get("server_recv_t"), "payload": orig}
            typ = "CLIENT_INFO"
        elif typ == "CODE_EDIT":
            p = self._normalize_edit(p)
            if self.after_support:
                p["after_support"] = self.after_support      # v3-same-cycle：直前の支援の後の編集
        elif typ == "COPY_FROM_AI":
            if self.support is not None and self.app.server_cfg["support"]["block_copy_during_support"]:
                p["blocked"] = True   # §13-4：支援中のコピーは禁止（試みのみ記録）
        elif typ == "CODE_SNAPSHOT":
            if not isinstance(p.get("text"), str):
                p = {"client_seq": seq, "ignored_type": typ, "reason": "bad_payload"}
                typ = "CLIENT_INFO"
        elif typ == "MATERIAL_VIEW":
            m = self.app.material_by_id.get(p.get("material_id"))
            if m is None or p.get("action") not in ("open", "close"):
                p = {"client_seq": seq, "ignored_type": typ, "reason": "bad_payload"}
                typ = "CLIENT_INFO"
            else:
                p["material_version"] = m["version"]
                # 支援の表示中に開閉したか（教材は支援中も開ける。2026-11-24 決定）
                p["during_support"] = self.support is not None
                if self.support is not None:
                    p["opportunity_id"] = self.support.get("opportunity_id")
        elif typ == "PASTE_BLOCKED":
            p = {k: p.get(k) for k in ("client_seq", "client_t", "page_id", "server_recv_t", "length", "via")}
            p["via"] = str(p.get("via") or "")[:40]     # 欄の種類（editor / chat / support_text / test_text など）:paste|drop
        self._new_event(f"c{seq}", typ, p, None)

    def _normalize_edit(self, p: dict[str, Any]) -> dict[str, Any]:
        try:
            p["offset"] = int(p["offset"])
            p["delete_len"] = int(p.get("delete_len", 0))
        except (KeyError, TypeError, ValueError):
            p["offset"], p["delete_len"] = -1, 0      # 適用に失敗させて欠落として扱う（画面は止めない）
        if not isinstance(p.get("insert_text", ""), str):
            p["insert_text"] = ""
        p.setdefault("insert_text", "")
        if p.get("kind") not in EDIT_KINDS:
            p["kind"] = "other"
        if p["kind"] == "bulk":
            # rec-2：1 回の insertText で空白を除いて 20 文字以上入った（実際に入った文字数 bulk_len を残す）
            try:
                p["bulk_len"] = int(p.get("bulk_len"))
            except (TypeError, ValueError):
                p["bulk_len"] = None
        claimed = (p.pop("source", None) or {}).get("type")
        if p["kind"] == "paste":
            # 仕様 §2：直前の COPY_FROM_AI と文字列が一致すれば source=ai と由来を付ける
            c = self.last_copy
            clip = self.engine.clipboard_text
            ins = p["insert_text"]
            if c is not None and _norm_clip(c.get("text", "")) == _norm_clip(ins) and ins.strip():
                p["source"] = {"type": "ai", "response_id": c.get("response_id"), "block_id": c.get("block_id")}
            elif clip is not None and clip == ins:
                p["source"] = {"type": "editor"}       # エディタ内のコピー（由来を引き継ぐ）
            elif (spans := self._ai_code_spans(ins)):
                # rec-2：選択の始まりの位置によらず、表示済みの AI の回答のコードブロックと一致した部分だけ AI 由来
                # （質問文・表示名などの残りは外部扱い）
                p["source"] = {"type": "ai_partial", "spans": spans,
                               "ai_chars": sum(e - s for s, e, _r, _b in spans)}
            else:
                # 画面で遮断されるはずの外部貼り付けが届いた（記録して印を付ける）
                p["source"] = {"type": "external"}
                p["unblocked_external"] = True
                p["claimed_source"] = claimed
        return p

    # ================================================================ 実行
    def run_code(self, code: str, stdin: str) -> dict[str, Any]:
        with self.lock:
            self.require_active()
            if self.task is None:
                raise BadRequest("no active task")
            if self.support is not None:
                raise BadRequest("support active")
            self.emit("CODE_SNAPSHOT", {"text": code, "reason": "run"})
        out = self.app.sandbox.run(code, [stdin])
        with self.lock:
            if not out.ok:
                self.emit("SANDBOX_ERROR", {"error": out.error, "image": out.image})
                return {"ok": False, "error": "実行環境でエラーが起きました。もう一度実行してください。"}
            timing = {"wait_ms": out.wait_ms, "run_ms": out.run_ms}    # サンドボックスの待ち時間と実行時間（コンパイル込み）
            aft = {"after_support": self.after_support} if self.after_support else {}
            self.emit("COMPILE", {**out.compile, "code_hash": _h(code), **timing, **aft})
            result: dict[str, Any] = {"ok": True, "compile": out.compile}
            if out.compile.get("ok"):
                r = out.runs[0]
                self.emit("RUN", {**r, "code_hash": _h(code), "image": out.image, **timing, **aft})
                result["run"] = r
            return result

    # ================================================================ 質問
    def submit_prompt(self, text: str) -> dict[str, Any]:
        text = (text or "").strip()
        if not text:
            raise BadRequest("empty prompt")
        if not self.flow.acquire(blocking=False):
            raise Busy("prompt in flight")
        try:
            r = self._submit_prompt(text)
        finally:
            self.flow.release()
        with self.lock:
            self._check_limits()
        r["state"] = self.state()   # フロー終了後の状態（busy=false）を返す
        return r

    def _submit_prompt(self, text: str) -> dict[str, Any]:
        with self.lock:
            self.require_active()
            if self.task is None:
                raise BadRequest("no active task")       # テスト・質問紙中は AI チャットを使えない（§10）
            if self.support is not None:
                raise BadRequest("support active")
            if self.ai_blocked():
                raise BadRequest("llm limit reached")
            task = self.task
            draft = self.emit("PROMPT_DRAFT_SUBMIT", {"text": text})
            prev = next((m["content"] for m in reversed(self._chat()) if m["role"] == "assistant"), "")
        a = self.app
        res, fpayload = extract_features(a.llm, a.prompts["features"], task, prev, text,
                                         float(a.server_cfg["llm"]["features"]["timeout_s"]))
        if "features_shadow" in a.server_cfg["llm"]:
            a.background(lambda: self._side_features("features_shadow", "PROMPT_FEATURES_SHADOW", "features_shadow",
                                                     task, prev, text, draft.event_id))
        with self.lock:
            call_id = self._llm_call("features", a.prompts["features"].version, res)
            t0 = time.perf_counter()
            # ここでエンジンが直前のサイクル n−1 を閉じて RU(n−1) を確定し、判定する（v1.5）。
            # Q の材料（追加の質問の特徴）は各質問の送信時に保存済みなので、ここで LLM を待つことはない
            self.emit("PROMPT_FEATURES", {"prompt_event_id": draft.event_id, "llm_call_id": call_id,
                                               **fpayload})
            fin_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            if self.engine.same_cycle:
                # v3-same-cycle：新しい質問なら、エンジンが前のサイクルを閉じて判定済み（DECISION は記録済み）
                cdec = self._decision_for(draft.event_id)
        if self.engine.same_cycle:
            if cdec is not None and cdec.get("support_type"):
                built = self._build_cycle_support(cdec)
                with self.lock:
                    if self._emit_cycle_support(cdec, built, hold_prompt=draft.event_id):
                        return {"stage": "held_for_support"}
            return self._send_to_ai(draft.event_id, text, text, None)
        with self.lock:
            dec = self.last_decision if self.last_decision and self.last_decision["prompt_event_id"] == draft.event_id else None
            if dec is not None:
                dec = dict(dec)
                if dec.get("decision_rule") == "hs_now_ru_prev":
                    dec["ru_finalize_ms"] = fin_ms       # サーバの計測値（再生では None。比較から外す）
                self.emit("DECISION", dec)
                if dec.get("outcome") == "infeasible" and dec.get("infeasible_support_type"):
                    # 条件付き支援（P-A・C-A）の条件を満たさない：実施不能として記録（介入したサイクルには含めない）
                    self.emit("SUPPORT_INFEASIBLE", {"opportunity_id": dec["opportunity_id"],
                                                     "support_type": dec["infeasible_support_type"],
                                                     "reason": dec.get("infeasible_reason") or "condition_unmet",
                                                     "attempts": []})
            if dec and dec["support_type"] and dec["timing"] == "pre_send":
                public, key = build_clarify(text, self.last_compile, self.last_run)
                self.emit("SUPPORT_SHOWN", {"opportunity_id": dec["opportunity_id"],
                                            "support_type": dec["support_type"], "timing": "pre_send",
                                            "phase": task.phase, "prompt_event_id": draft.event_id,
                                            "public": public, "key": key,
                                            "support_spec_version": SUPPORT_SPEC_VERSION, "generation": "fixed"})
                return {"stage": "pre_send_support"}
        return self._send_to_ai(draft.event_id, text, text, dec)

    # ================================================================ v3-same-cycle：サイクルの終わりの支援
    def _decision_for(self, trigger_event_id: str) -> Optional[dict[str, Any]]:
        d = self.last_decision
        return dict(d) if d and d.get("decision_rule") == "same_cycle" and d.get("trigger_event_id") == trigger_event_id \
            else None

    def _cycle_material(self, cycle_id: str) -> tuple[Optional[str], str, Optional[set[int]], str]:
        """判定したサイクルの支援の材料：(回答の ID, 回答の文, 学習者のコードのうちこのサイクルの AI 由来の行, 最初の質問)。
        回答は、このサイクルの回答のうちコードを含む最後のもの（なければ最後の回答）。"""
        c = self.engine._judged.get(cycle_id)
        rids = list(c.response_ids) if c else []
        texts = {m.get("response_id"): m["content"] for m in self._chat() if m["role"] == "assistant"}
        rid, text = None, ""
        for r in reversed(rids):
            if r in texts and "```" in texts[r]:
                rid, text = r, texts[r]
                break
        if rid is None and rids and rids[-1] in texts:
            rid, text = rids[-1], texts[rids[-1]]
        doc = self.engine.doc
        lines: set[int] = set()
        ln = 1
        for ch, o in zip(doc.text, doc.origins):
            if not ch.isspace() and origin_kind(o) in ("ai", "ai_transcribed") and origin_cycle(o) == cycle_id:
                lines.add(ln)
            if ch == "\n":
                ln += 1
        first = ""
        if c and c.prompt_event_ids:
            first = next((e.payload.get("text", "") for e in reversed(self.app.store.events(self.pid))
                          if e.event_id == c.prompt_event_ids[0]), "")
        return rid, text, lines or None, first

    def _build_cycle_support(self, dec: dict[str, Any]) -> dict[str, Any]:
        """判定したサイクルの質問・回答・コードを対象に支援問題を作る（ロックの外で呼ぶ）。"""
        a = self.app
        st = dec["support_type"]
        with self.lock:
            task = self.task
            rid, text, lines, first = self._cycle_material(dec["cycle_id"])
            shown = {k: list(v) for (tid, k), v in self.bank_shown.items() if task and tid == task.task_id}
            src = self.engine.doc.text
        if task is None:
            return {"ok": False, "reason": "no_task", "meta": {}, "attempts": []}
        sc = a.server_cfg["support"]
        if st == "clarify_question":
            # 質問の具体化（振り返り）：このサイクルで最初に送った質問を書き直してもらう（AI には送らない。正誤なし）
            return {"ok": True, "public": {"kind": "reflect", "question": sc["reflect_question"],
                                           "original_text": first, "support_type": st},
                    "key": {}, "meta": {"support_spec_version": SUPPORT_SPEC_VERSION, "generation": "fixed",
                                         "source": "cycle_question"},
                    "attempts": [], "source_block": None, "response_id": rid}
        if sc["support_generation"] == "rule":
            gen = a.rule_builder.generate(st, dec["opportunity_id"], RuleContext(self.pid, task, rid, text, src, lines, shown))
        else:
            gen = a.generator.generate(st, dec["opportunity_id"], task, rid or "", text)
        meta = {"support_spec_version": SUPPORT_SPEC_VERSION, **gen.meta}
        if gen.ok and st == "decompose" and sc.get("decompose_intro"):
            meta["bank_question"] = gen.public.get("question")
            gen.public["question"] = sc["decompose_intro"] + "\n" + (gen.public.get("question") or "")
        return {"ok": gen.ok, "reason": gen.reason, "public": gen.public, "key": gen.key, "meta": meta,
                "attempts": gen.attempts, "source_block": gen.source_block, "response_id": rid}

    def _emit_cycle_support(self, dec: dict[str, Any], built: dict[str, Any], hold_prompt: Optional[str] = None) -> bool:
        """支援を出す（ロックの中で呼ぶ）。組み立てられなければ SUPPORT_INFEASIBLE を記録して False。
        hold_prompt：新しい質問で判定したとき、その質問を AI に送らずに保留する（下書きは画面の入力欄に残る）。"""
        a = self.app
        attempts = []
        for at in built.get("attempts", []):
            cid = self._llm_call("support:" + dec["support_type"], a.prompts[dec["support_type"]].version,
                                 at.llm) if getattr(at, "llm", None) else None
            attempts.append({"llm_call_id": cid, "reason": at.reason, "verification": at.verification,
                             "elapsed_ms": at.elapsed_ms})
        if not built["ok"]:
            self.emit("SUPPORT_INFEASIBLE", {"opportunity_id": dec["opportunity_id"], "support_type": dec["support_type"],
                                             "reason": built.get("reason"), "attempts": attempts,
                                             "cycle_id": dec["cycle_id"], **built.get("meta", {})})
            return False
        public = dict(built["public"])
        public["trigger"] = dec.get("trigger")
        mine = self.engine.doc.text if self.task else ""
        if public.get("kind") != "reflect" and mine.strip() and public.get("code") != mine:
            public["context_code"] = mine
        if hold_prompt is not None:
            self.emit("PROMPT_HELD", {"prompt_event_id": hold_prompt, "opportunity_id": dec["opportunity_id"]})
        meta = built.get("meta", {})
        self.emit("SUPPORT_SHOWN", {"opportunity_id": dec["opportunity_id"], "support_type": dec["support_type"],
                                    "timing": "cycle_end", "trigger": dec.get("trigger"), "cycle_id": dec["cycle_id"],
                                    "phase": self.task.phase if self.task else "",
                                    "prompt_event_id": dec.get("prompt_event_id"),
                                    "response_id": built.get("response_id"), "source_block": built.get("source_block"),
                                    "fallback": meta.get("source") in ("fallback",),
                                    "public": public, "key": built.get("key") or {}, "generation_attempts": attempts,
                                    **meta})
        return True

    def _side_features(self, purpose: str, event_type: str, role: str, task, prev: str, text: str,
                       prompt_event_id: str) -> None:
        """判定に使わない質問特徴を裏で抽出して記録する（エンジンはこれらのイベントを無視する）。
        features_shadow：比較用のモデルで原文を抽出。features_revised：判定と同じモデルで、P-A で書き換えた文面を抽出。"""
        a = self.app
        try:
            res, payload = extract_features(a.llm, a.prompts["features"], task, prev, text,
                                            float(a.server_cfg["llm"][role]["timeout_s"]), role=role)
        except Exception as e:      # 裏の処理なので学習者の操作には影響させない
            with self.lock:
                self.emit(event_type, {"prompt_event_id": prompt_event_id, "ok": False,
                                       "error": f"exception:{type(e).__name__}"})
            return
        with self.lock:
            call_id = self._llm_call(purpose, a.prompts["features"].version, res)
            self.emit(event_type, {"prompt_event_id": prompt_event_id, "llm_call_id": call_id, **payload})

    def ai_blocked(self) -> bool:
        return any(k.startswith("block:") for k in self.limits_hit)

    def _check_limits(self) -> None:
        """参加者ごとの質問回数・費用の上限（§15.6）。上限ごとに一度だけ記録して実験者に通知する。
        notify は通知のみ、block は以後の学習者用 AI への質問を止める（画面に理由を表示）。"""
        lim = self.app.server_cfg["llm_limits"]
        for action in ("notify", "block"):
            t = lim[action]
            for name, over in (("questions", self.questions >= t["max_questions"]),
                               ("cost", self.cost_usd >= t["max_cost_usd"])):
                if over and f"{action}:{name}" not in self.limits_hit:
                    self.emit("LIMIT_REACHED", {"limit": name, "action": action, "questions": self.questions,
                                                "cost_usd": round(self.cost_usd, 4),
                                                "threshold": t["max_questions"] if name == "questions" else t["max_cost_usd"]})
                    what = "通知" if action == "notify" else "停止（以後 AI に質問できません）"
                    self.app.notify(f"{self.pid}: LLM の利用上限（{name}・{what}）に達しました"
                                    f"（質問 {self.questions} 回・約 ${self.cost_usd:.2f}）")

    def clarify_submit(self, opportunity_id: str, choice: Optional[int], sentence: str, mode: str) -> dict[str, Any]:
        """P-A：選択・一文の記録 → 支援終了 → 「原文＋一文」か「原文のまま」で送信。"""
        if mode not in ("appended", "original", "skipped", "timeout"):
            raise BadRequest("mode")
        if not self.flow.acquire(blocking=False):
            raise Busy("prompt in flight")
        try:
            r = self._clarify_submit(opportunity_id, choice, sentence, mode)
        finally:
            self.flow.release()
        r["state"] = self.state()
        return r

    def _clarify_submit(self, opportunity_id: str, choice: Optional[int], sentence: str, mode: str) -> dict[str, Any]:
        with self.lock:
            s = self.support
            if s is None or s["opportunity_id"] != opportunity_id or s["support_type"] != "clarify_question":
                raise BadRequest("no clarify support")
            if mode == "skipped" and not self.app.server_cfg["support"]["allow_skip"]:
                raise BadRequest("skip not allowed")
            sentence = (sentence or "").strip()
            if mode == "appended" and not sentence:
                raise BadRequest("sentence required")
            pid = s["prompt_event_id"]
            original = s["public"]["original_text"]
            if mode in ("appended", "original"):
                self.emit("SUPPORT_ANSWER", {"opportunity_id": opportunity_id, "attempt": 1,
                                             "answer": {"choice": choice, "sentence": sentence, "mode": mode},
                                             "result": None, "done": True})
            reason = {"skipped": "skipped", "timeout": "timeout"}.get(mode, "completed")
            self.emit("SUPPORT_END", {"opportunity_id": opportunity_id, "reason": reason,
                                      "send_mode": "original" if mode in ("skipped", "timeout") else mode})
            text = original + "\n" + sentence if mode == "appended" else original
        return self._send_to_ai(pid, original, text, None)

    def _send_to_ai(self, prompt_event_id: str, original: str, text: str, dec: Optional[dict]) -> dict[str, Any]:
        a = self.app
        with self.lock:
            task = self.task
            assert task is not None
            revised = text != original
            payload = {"prompt_event_id": prompt_event_id, "text": text, "revised": revised}
            if revised:
                payload["original_text"] = original
                payload["appended_text"] = text[len(original):].lstrip("\n")
            history = [{"role": m["role"], "content": m["content"]} for m in self._chat()
                       if m["role"] in ("user", "assistant")][-int(a.server_cfg["chat"]["max_history_messages"]):]
            self.emit("PROMPT_SENT", payload)
            prev = next((m["content"] for m in reversed(self._chat()) if m["role"] == "assistant"), "")
            sys_prompt = a.prompts["learner_system"]
            msgs = sys_prompt.messages(task_title=task.title, task_description=task.description,
                                       snippet_max_lines=str(a.server_cfg["chat"].get("snippet_max_lines", 5)))
            msgs = [m for m in msgs if m["role"] == "system"] + history + [{"role": "user", "content": text}]
        if revised:
            # 仕様 §3：書き換えた文面の HS も参考値として別に保存する（判定には使わない）。学習者を待たせない
            a.background(lambda: self._side_features("features_revised", "PROMPT_FEATURES_REVISED", "features",
                                                     task, prev, text, prompt_event_id))
        res = a.llm.complete("chat", msgs, timeout_s=float(a.server_cfg["llm"]["chat"]["timeout_s"]))
        with self.lock:
            call_id = self._llm_call("chat", sys_prompt.version, res)
            if not res.ok:
                self.emit("AI_ERROR", {"prompt_event_id": prompt_event_id, "llm_call_id": call_id, "error": res.error})
                return {"stage": "ai_error"}
            rid = f"r{self.n + 1}"
            # 2026-12-14：プロンプトの版と、回答に完成コードが含まれたか（監視のみ。回答は差し替えない）
            self.emit("AI_RESPONSE", {"response_id": rid, "prompt_event_id": prompt_event_id, "text": res.text,
                                      "model": res.model, "llm_call_id": call_id,
                                      "learner_ai_prompt_version": sys_prompt.version,
                                      **check_response(rid, res.text, list(task.target_functions))})
        if not (dec and dec["support_type"] and dec["timing"] == "post_response"):
            return {"stage": "done"}
        # 回答後型：AI 回答は読み取り専用で表示しつつ、支援問題を作る。
        # sp-2（既定 "rule"）：問題バンクとルールで組み立てる。"llm"：従来どおり LLM が作る
        if a.server_cfg["support"]["support_generation"] == "rule":
            with self.lock:
                # v1.5-dev.5：練習から引き継いだ n−1 のコードは主課題のエディタにないので、学習者のプログラムは使わない
                # （今回の AI 回答 → 予備問題の順に進む）
                prev_id = None if dec.get("prev_cycle_source") == "practice_carryover" else dec.get("prev_cycle_id")
                ctx = self._rule_context(task, rid, res.text, prev_id)
            gen = a.rule_builder.generate(dec["support_type"], dec["opportunity_id"], ctx)
        else:
            gen = a.generator.generate(dec["support_type"], dec["opportunity_id"], task, rid, res.text)
        meta = {"support_spec_version": SUPPORT_SPEC_VERSION, **gen.meta}
        with self.lock:
            attempts = []
            for at in gen.attempts:
                cid = self._llm_call("support:" + dec["support_type"],
                                     a.prompts[dec["support_type"]].version, at.llm) if at.llm else None
                attempts.append({"llm_call_id": cid, "reason": at.reason, "verification": at.verification,
                                 "elapsed_ms": at.elapsed_ms})
            if not gen.ok:
                self.emit("SUPPORT_INFEASIBLE", {"opportunity_id": dec["opportunity_id"],
                                                 "support_type": dec["support_type"], "reason": gen.reason,
                                                 "attempts": attempts, **meta})
                return {"stage": "done", "infeasible": gen.reason}
            # sp-3（2026-12-15）：支援の画面はコード欄を覆うので、学習者の今のコード（エディタの内容）を一緒に見せる。
            # 問題のコードが学習者のプログラムそのもの（source=learner_program）のときは重ねて出さない
            mine = self.engine.doc.text if self.task else ""
            if mine.strip() and gen.public.get("code") != mine:
                gen.public["context_code"] = mine
            self.emit("SUPPORT_SHOWN", {"opportunity_id": dec["opportunity_id"], "support_type": dec["support_type"],
                                        "timing": "post_response", "phase": task.phase, "prompt_event_id": prompt_event_id,
                                        "response_id": rid, "source_block": gen.source_block,
                                        "public": gen.public, "key": gen.key, "generation_attempts": attempts,
                                        **meta})
            return {"stage": "post_response_support"}

    def _rule_context(self, task: Task, rid: str, text: str, prev_cycle_id: Optional[str]) -> RuleContext:
        """組み立ての材料。直前のサイクル（RU(n−1) を判定したサイクル）で AI 由来（貼り付け・写し）と判定された
        文字が今もエディタにあれば、その文字を含む行（1 始まり）を渡す。"""
        doc = self.engine.doc
        src = doc.text
        lines: set[int] = set()
        if prev_cycle_id:
            ln = 1
            for ch, o in zip(src, doc.origins):
                if not ch.isspace() and origin_kind(o) in ("ai", "ai_transcribed") and origin_cycle(o) == prev_cycle_id:
                    lines.add(ln)
                if ch == "\n":
                    ln += 1
        shown = {k: list(v) for (tid, k), v in self.bank_shown.items() if tid == task.task_id}
        return RuleContext(self.pid, task, rid, text, src, lines or None, shown)

    # ================================================================ 支援UI
    def _require_support(self, opportunity_id: str) -> dict[str, Any]:
        s = self.support
        if s is None or s["opportunity_id"] != opportunity_id:
            raise BadRequest("no such support")
        if self.clock() > s["shown_t"] + self.app.server_cfg["support"]["max_duration_s"]:
            self.emit("SUPPORT_END", {"opportunity_id": opportunity_id, "reason": "timeout"})
            raise BadRequest("support timed out")
        return s

    def support_answer(self, opportunity_id: str, answer: Any) -> dict[str, Any]:
        if not self.flow.acquire(blocking=False):   # 採点中の二重送信を防ぐ
            raise Busy("grading in progress")
        try:
            r = self._support_answer(opportunity_id, answer)
        finally:
            self.flow.release()
        r["state"] = self.state()
        return r

    def _support_answer(self, opportunity_id: str, answer: Any) -> dict[str, Any]:
        with self.lock:
            s = self._require_support(opportunity_id)
            if s["done"] or (s["support_type"] == "clarify_question" and s["public"].get("kind") != "reflect"):
                raise BadRequest("not answerable")
            kind = s["public"]["kind"]
            attempt = s["attempts"] + 1
            # sp-2：形だけの解答の判定に使う時間（サーバの受信時刻。採点の待ち時間は含めない）
            received_t = self.clock()
            window_t = s.get("window_t", s["shown_t"])
            hidden_s = _hidden_seconds(s.get("focus", []), window_t, received_t)
        a = self.app
        extra: dict[str, Any] = {}
        if kind == "choice":
            if not isinstance(answer, int):
                raise BadRequest("answer must be choice index")
            result = grade_choice(s["key"], answer)
            # sp-2：選んだ誤りの選択肢がどの誤解にもとづくか（説明文をフィードバックに使う）
            mids = s["key"].get("choice_misconceptions") or []
            if not result["correct"] and 0 <= answer < len(mids) and mids[answer]:
                result["misconception"] = mids[answer]
                result["misconception_feedback"] = (s["key"].get("misconception_feedback") or {}).get(mids[answer])
        elif kind == "code":
            if not isinstance(answer, str):
                raise BadRequest("answer must be code")
            result = grade_code(a.sandbox, s["key"], answer)
        elif kind == "reflect":
            # v3-same-cycle：質問の具体化（振り返り）。書き直した質問を記録するだけ（AI には送らない。正誤・再挑戦なし）
            if not isinstance(answer, str) or not answer.strip():
                raise BadRequest("answer must be text")
            result = {"correct": None, "reflect": True}
        elif kind == "text":
            if not isinstance(answer, str) or not answer.strip():
                raise BadRequest("answer must be text")
            if a.server_cfg["support"]["freeform_feedback"] == "rubric_llm":
                res, result = grade_text_llm(a.llm, a.prompts["grade"], s["public"], s["key"], answer,
                                             float(a.server_cfg["llm"]["grade"]["timeout_s"]))
                with self.lock:
                    extra["llm_call_id"] = self._llm_call("grade", a.prompts["grade"].version, res)
            else:
                # §13-3 案B：正誤判定はせず、観点と模範解答を見せて自己評価させる
                result = {"correct": None, "self_assess": True, "rubric": s["key"]["rubric"],
                          "model_answer": s["key"]["model_answer"]}
        else:
            raise BadRequest("unknown kind")
        max_attempts = 2   # 1問＋再挑戦1回
        done = bool(result.get("correct")) or attempt >= max_attempts or result.get("self_assess", False) \
            or result.get("reflect", False)
        if done:
            result = self._final_feedback(s, result, answer)
        elif kind == "choice" and result.get("correct") is False:
            # 2026-12-17：再挑戦の前に、選んだ誤りに対応する教材の箇所を示す（正答は見せない）
            result["materials"] = self._material_refs(s, [chosen_misconception(s["key"], answer)])
        engagement = low_engagement("text" if kind == "reflect" else kind, answer, round(received_t - window_t - hidden_s, 3), hidden_s,
                                    s["public"].get("starter_code", ""), a.server_cfg["support"]["low_engagement"])
        with self.lock:
            s = self._require_support(opportunity_id)
            self.emit("SUPPORT_ANSWER", {"opportunity_id": opportunity_id, "attempt": attempt, "answer": answer,
                                         "result": result, "done": done, **engagement, **extra})
            return {"result": public_result(kind, result), "done": done}

    def _material_refs(self, s: dict[str, Any], mids: list[Optional[str]]) -> list[dict[str, str]]:
        return material_refs(self.app.bank, self.app.material_by_id, self.task.task_id if self.task else "",
                             mids, s.get("line_reason"))

    def _review(self, s: dict[str, Any], chosen: Any = None, ended: str = "answered") -> dict[str, Any]:
        """解説（2026-12-17）：正しい答え・考え方・選んだ誤りの説明・教材の対応する箇所。"""
        return build_review(s, self.task.task_id if self.task else "", self.app.bank, self.app.material_by_id,
                            chosen, ended)

    def _final_feedback(self, s: dict[str, Any], result: dict[str, Any], answer: Any = None) -> dict[str, Any]:
        """終了時に見せる情報（正誤フィードバックの後に終了）。2026-12-17：解説（review）を付ける。"""
        r = dict(result)
        r["review"] = self._review(s, answer if s["public"]["kind"] == "choice" else None)
        key = s["key"]
        st = s["support_type"]
        if st in ("predict_verify", "trace_predict"):
            r["actual_output"] = key["actual_output"]   # 実行結果と対比
            r["answer_index"] = key["answer_index"]
        elif st == "decompose":
            r["answer_index"] = key["answer_index"]
            r["explanation"] = key.get("explanation", "")
        return r

    def support_self_assess(self, opportunity_id: str, ratings: list[int]) -> dict[str, Any]:
        with self.lock:
            s = self._require_support(opportunity_id)
            self.emit("SUPPORT_ANSWER", {"opportunity_id": opportunity_id, "attempt": s["attempts"],
                                         "self_assessment": ratings, "result": None, "done": True})
            return {"state": self.state()}

    def support_hint(self, opportunity_id: str) -> dict[str, Any]:
        with self.lock:
            s = self._require_support(opportunity_id)
            if s["hint_used"] or s["attempts"] < 1 or s["done"]:
                raise BadRequest("hint not available")
            self.emit("SUPPORT_HINT", {"opportunity_id": opportunity_id, "hint": s["key"].get("hint", "")})
            return {"hint": s["key"].get("hint", ""), "state": self.state()}

    def support_run(self, opportunity_id: str, code: str, stdin: str) -> dict[str, Any]:
        if not self.flow.acquire(blocking=False):
            raise Busy("run in progress")
        try:
            return self._support_run(opportunity_id, code, stdin)
        finally:
            self.flow.release()

    def _support_run(self, opportunity_id: str, code: str, stdin: str) -> dict[str, Any]:
        with self.lock:
            s = self._require_support(opportunity_id)
            if s["public"]["kind"] != "code":
                raise BadRequest("not a code support")
        out = self.app.sandbox.run(code, [stdin])
        with self.lock:
            run = out.runs[0] if out.ok and out.runs else None
            self.emit("SUPPORT_RUN", {"opportunity_id": opportunity_id, "code": code, "code_hash": _h(code),
                                      "stdin": stdin, "ok": out.ok, "compile": out.compile, "run": run,
                                      "error": out.error, "wait_ms": out.wait_ms, "run_ms": out.run_ms})
            return {"ok": out.ok, "compile": out.compile, "run": run}

    def support_end(self, opportunity_id: str, reason: str, necessity: Any = None,
                    rating_ms: Any = None, skip_reason: Any = None) -> dict[str, Any]:
        if reason not in ("completed", "skipped", "aborted", "timeout"):
            raise BadRequest("reason")
        rating_cfg = self.app.server_cfg["support"].get("necessity_rating")
        with self.lock:
            s = self.support
            if s is None or s["opportunity_id"] != opportunity_id:
                raise BadRequest("no such support")
            if s["support_type"] == "clarify_question" and s["public"].get("kind") != "reflect":
                raise BadRequest("use clarify_submit")
            sc = self.app.server_cfg["support"]
            skip_extra: dict[str, Any] = {}
            if reason == "skipped" and not sc["allow_skip"]:
                raise BadRequest("skip not allowed")
            if reason == "skipped":
                # sp-2：支援を表示してから skip_min_seconds たつまでスキップを受け付けない（サーバの記録時刻で判定）
                elapsed = self.clock() - s["shown_t"]
                if float(sc["skip_min_seconds"]) > 0 and elapsed < float(sc["skip_min_seconds"]):
                    self.emit("SUPPORT_SKIP_REJECTED", {"opportunity_id": opportunity_id,
                                                        "support_type": s["support_type"],
                                                        "reason": "skip_rejected_early",
                                                        "elapsed_s": round(elapsed, 3),
                                                        "required_s": sc["skip_min_seconds"]})
                    raise BadRequest("skip_rejected_early")
                reasons = sc.get("skip_reasons") or []
                if reasons:
                    if not isinstance(skip_reason, int) or isinstance(skip_reason, bool) or \
                            not 0 <= skip_reason < len(reasons):
                        raise BadRequest("skip_reason required")
                    skip_extra = {"skip_reason": reasons[skip_reason], "skip_reason_index": skip_reason}
            if reason == "completed" and not s["done"]:
                raise BadRequest("not completed")
            if reason == "completed" and rating_cfg:
                # 支援のフィードバックの後に必要性を 1 問だけ尋ねる（両群同じ文面・必須。2026-12-01 決定）
                choices = rating_cfg["choices"]
                if not isinstance(necessity, int) or isinstance(necessity, bool) or not 0 <= necessity < len(choices):
                    raise BadRequest("necessity required")
                self.emit("SUPPORT_RATING", {"opportunity_id": opportunity_id, "support_type": s["support_type"],
                                             "rating": necessity + 1, "rating_label": choices[necessity],
                                             "scale_max": len(choices), "rating_ms": _int_or_none(rating_ms),
                                             "question_version": hashlib.sha256(json.dumps(
                                                 rating_cfg, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]})
            # 2026-12-17：スキップ・時間切れでも解説を見せる（画面に返し、記録にも残す）
            review = self._review(s, None, reason) if reason in ("skipped", "timeout") and not s["done"] \
                and s["public"].get("kind") != "reflect" else None
            self.emit("SUPPORT_END", {"opportunity_id": opportunity_id, "reason": reason, **skip_extra,
                                      **({"review": review} if review else {})})
            out: dict[str, Any] = {"state": self.state()}
            if review:
                out["review"] = review
            return out

    def support_skip_dialog(self, opportunity_id: str, action: str) -> dict[str, Any]:
        """スキップの理由を選ぶ画面を開いた（open）・支援に戻った（back）の記録。"""
        if action not in ("open", "back"):
            raise BadRequest("action")
        with self.lock:
            s = self._require_support(opportunity_id)
            if s["support_type"] == "clarify_question" and s["public"].get("kind") != "reflect":
                raise BadRequest("use clarify_submit")
            self.emit("SUPPORT_SKIP_DIALOG", {"opportunity_id": opportunity_id, "action": action,
                                              "elapsed_s": round(self.clock() - s["shown_t"], 3)})
            return {"state": self.state()}


def _hidden_seconds(focus: list[tuple[float, bool]], t0: float, t1: float) -> float:
    """[t0, t1] のうちタブが非表示（フォーカスを失っていた）だった秒数。"""
    total, since = 0.0, None
    for t, away in focus:
        if away and since is None:
            since = t
        elif not away and since is not None:
            total += max(0.0, min(t, t1) - max(since, t0))
            since = None
    if since is not None:
        total += max(0.0, t1 - max(since, t0))
    return round(total, 3)


def _changed_tokens(a: str, b: str) -> int:
    import difflib
    av = [t.value for t in lex(a).tokens if t.kind != "comment"]
    bv = [t.value for t in lex(b).tokens if t.kind != "comment"]
    sm = difflib.SequenceMatcher(None, av, bv, autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")


def low_engagement(kind: str, answer: Any, response_s: float, hidden_s: float, starter: str,
                   cfg: dict[str, Any]) -> dict[str, Any]:
    """形だけの解答の印（sp-2。記録だけで、判定や支援の選択には使わない）。
    response_s は問題（再挑戦ではヒント・結果）を表示してから解答を受けるまでの秒数から、タブの非表示の秒数を引いた値。"""
    conds: list[str] = []
    out: dict[str, Any] = {"response_s": response_s, "hidden_s": hidden_s}
    if kind == "choice":
        if response_s < float(cfg["choice_min_s"]):
            conds.append("choice_fast")
    elif kind == "text":
        chars = len(str(answer).strip())
        out["answer_chars"] = chars
        if chars < int(cfg["text_min_chars"]):
            conds.append("text_short")
        if response_s < float(cfg["text_min_s"]):
            conds.append("text_fast")
    elif kind == "code":
        ch = _changed_tokens(starter, str(answer))
        out["changed_tokens"] = ch
        if ch < int(cfg["code_min_changed_tokens"]):
            conds.append("code_few_changes")
    out["low_engagement"] = 1 if conds else 0
    out["low_engagement_conditions"] = conds
    return out


def _int_or_none(v: Any) -> Optional[int]:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or abs(v) > 1e12:
        return None
    return int(v)


_TIMING_KEYS = ("first_input_client_t", "last_input_client_t", "changes", "focus_ms")


def _clean_timing(timing: Any, items: dict[str, Any]) -> dict[str, dict[str, Optional[int]]]:
    """画面が測った設問ごとの回答時間（client_t はページを読み込んでからのミリ秒）。知らない設問・型の違う値は捨てる。"""
    out: dict[str, dict[str, Optional[int]]] = {}
    if not isinstance(timing, dict):
        return out
    for item_id, v in timing.items():
        if item_id in items and isinstance(v, dict):
            out[item_id] = {k: _int_or_none(v.get(k)) for k in _TIMING_KEYS}
    return out


def eligibility(rule: dict[str, Any], answers: dict[str, Any]) -> dict[str, Any]:
    """対象条件の判定。rule = {"all": [{"item": id, "in": [選択肢の番号...]}, ...]}。
    未回答の設問があれば eligible=None（不明。条件に合わないとはしない）。"""
    conds = rule.get("all", [])
    ans = {c["item"]: answers.get(c["item"]) for c in conds}
    if any(a is None or a == "" for a in ans.values()):
        eligible: Optional[bool] = None
    else:
        eligible = all(ans[c["item"]] in c["in"] for c in conds)
    return {"eligible": eligible, "rule": rule, "answers": ans}


def _h(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()[:12]


_INFO_KEYS = {"user_agent": str, "platform": str, "mobile": bool, "touch": bool, "viewport_w": int,
              "viewport_h": int, "screen_w": int, "screen_h": int, "net_ms": int, "supported_browser": bool,
              "language": str, "timezone": str}


def _clean_info(info: Any) -> dict[str, Any]:
    """画面から来た環境情報のうち、決めた項目・型だけを残す。"""
    out: dict[str, Any] = {}
    if not isinstance(info, dict):
        return out
    for k, typ in _INFO_KEYS.items():
        v = info.get(k)
        if typ is int and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = int(v)
        elif typ is bool and isinstance(v, bool):
            out[k] = v
        elif typ is str and isinstance(v, str):
            out[k] = v[:300]
    return out


def _validate_answer(item: dict[str, Any], ans: Any) -> None:
    t = item.get("type")
    if ans is None or ans == "":
        return
    if t == "choice":
        if not isinstance(ans, int) or not 0 <= ans < len(item.get("choices", [])):
            raise BadRequest(f"{item['id']}: choice index")
    elif t == "multi":
        if not isinstance(ans, list) or not all(isinstance(a, int) and 0 <= a < len(item.get("choices", [])) for a in ans):
            raise BadRequest(f"{item['id']}: choices")
    elif t == "scale":
        lo, hi = item.get("min", 1), item.get("max", 7)
        na = (item.get("na") or {}).get("value")
        if na is not None and ans == na:
            return                     # 2026-12-24：「表示されなかった」など、数値とは別の値
        if not isinstance(ans, int) or isinstance(ans, bool) or not lo <= ans <= hi:
            raise BadRequest(f"{item['id']}: scale")
    elif t in ("text", "code"):
        if not isinstance(ans, str) or len(ans) > 5000:
            raise BadRequest(f"{item['id']}: text")
    elif t == "note":
        raise BadRequest(f"{item['id']}: note has no answer")
    else:
        raise BadRequest(f"{item['id']}: unknown item type")


__all__ = ["ParticipantSession", "Busy", "BadRequest", "NotSynced", "OtherPage", "LLM_SUPPORT_TYPES"]


def public_result(kind: str, r: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """学習者に返す採点結果。記述式（LLM 採点）は正誤を出さず、満たせた観点とまだ触れていない観点だけを返す。"""
    if r is None or kind != "text" or r.get("self_assess"):
        return r
    return {k: r.get(k) for k in ("met", "unmet", "feedback", "met_count", "rubric_n", "review") if k in r} | (
        {"graded": False} if r.get("error") else {"graded": True})
