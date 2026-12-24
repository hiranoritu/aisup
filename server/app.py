"""HTTP サーバ（標準ライブラリのみ）。仕様 v1.2：遠隔・完全非同期。

    python -m server [--config server_config.json] [--data data/] [--port 8000] [--host 127.0.0.1]

学習者画面: /?t=<参加コード>（コードがなければ何も見えない）   管理画面: /admin（X-Admin-Token = 環境変数 ADMIN_TOKEN）
死活監視: /healthz
API キーはサーバの環境変数だけに置き、ブラウザには渡さない（仕様 §10）。
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import io
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from engine.config import config_hash, load_config, make_config
from engine.structure import get_analyzer
from engine.core import replay
from engine.events import dump_jsonl
from engine.export import export

from .accounts import AccountError, LoginSessions, hash_password, validate_new_account, verify_password
from .version import app_version
from .analysis import (PRETEST_SUMMARY_COLS, admin_results, SUPPORT_SUMMARY_COLS, build_tables, summarize_pretest,
                       summarize_responses, summarize_supports)
from .timeline import build_timeline
from .fake_llm import make_fake_llm
from .llm import LLMClient, OpenAIClient
from .prompts import load_prompt
from .sandbox import DockerSandbox, SandboxConfig, verify_program
from .session import BadRequest, Busy, NotSynced, OtherPage, ParticipantSession
from .settings import abspath, load_server_config, server_config_hash, validate_server_config
from .store import EventStore
from .support import LLM_SUPPORT_TYPES, SupportGenerator
from .support_bank import load_bank, material_refs_in
from .support_explain import check_material_refs
from .preflight import check as preflight_check
from .support_build import RuleSupportBuilder
from .tasks import load_tasks, task_ids_from_phases

WEB = abspath("web")
MATERIALS = abspath("materials")
PHASE_TITLES = {"consent": "研究参加への同意", "envcheck": "環境の確認", "intro": "練習（AIの使い方）",
                "pretest": "事前テスト", "main": "課題", "post": "課題（後半）", "posttest": "事後テスト",
                "questionnaire": "アンケート"}
PHASE_KINDS = {"consent", "envcheck", "tasks", "test", "questionnaire"}


def normalize_usage(usage: Any) -> dict[str, Optional[int]]:
    """プロバイダの usage を {input, output, cached_input, reasoning, total} にそろえる（ないものは None）。"""
    u = usage if isinstance(usage, dict) else {}

    def num(*path):
        cur: Any = u
        for k in path:
            if not isinstance(cur, dict) or k not in cur:
                return None
            cur = cur[k]
        return int(cur) if isinstance(cur, (int, float)) and not isinstance(cur, bool) else None

    inp = num("prompt_tokens") if num("prompt_tokens") is not None else num("input_tokens")
    out = num("completion_tokens") if num("completion_tokens") is not None else num("output_tokens")
    cached = num("prompt_tokens_details", "cached_tokens")
    if cached is None:
        cached = num("input_tokens_details", "cached_tokens")
    reasoning = num("completion_tokens_details", "reasoning_tokens")
    if reasoning is None:
        reasoning = num("output_tokens_details", "reasoning_tokens")
    total = num("total_tokens")
    if total is None and inp is not None and out is not None:
        total = inp + out
    return {"input": inp, "output": out, "cached_input": cached, "reasoning": reasoning, "total": total}


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


class NoAllocation(Exception):
    """参加トークンで初めてアクセスしたが、割付表がない・使い切った。"""


_TOKEN_IN_PATH = re.compile(r"(/s/)[A-Za-z0-9_-]+|([?&]t=)[^&\s]+")


def redact_tokens(text: str) -> str:
    """アクセスログに参加トークン（/s/<トークン>・?t=）を残さない。"""
    return _TOKEN_IN_PATH.sub(lambda m: (m.group(1) or m.group(2)) + "***", text)


class App:
    def __init__(self, server_cfg: dict, data_dir: str, engine_cfg: Optional[dict] = None,
                 llm: Optional[LLMClient] = None, sandbox: Optional[DockerSandbox] = None,
                 admin_token: Optional[str] = None, clock=time.time) -> None:
        self.server_cfg = server_cfg
        self.server_cfg_hash = server_config_hash(server_cfg)
        self.engine_cfg = engine_cfg or make_config()
        self._unpriced_models: set[str] = set()
        # 構文解析器の版が設定と違えばここで止める（参加者を受け付けてから失敗しない）
        get_analyzer(self.engine_cfg["structure_analyzer"], self.engine_cfg.get("structure_analyzer_versions"))
        self.clock = clock
        os.makedirs(data_dir, exist_ok=True)
        self.data_dir = data_dir
        self.store = EventStore(os.path.join(data_dir, "events.sqlite3"))
        # 実験の流れ・課題・同意書・テスト・質問紙
        # phase_time_extra_s：フェーズの時間上限に足す秒数（2026-12-17。研究室メンバーの動作テストの間だけ主課題を 30 分延ばす。
        # 本番では空にする）。phases の一覧そのものは変えずに足すので、本番の値は settings.py のまま残る
        extra = server_cfg.get("phase_time_extra_s") or {}
        unknown = set(extra) - {p["id"] for p in server_cfg["phases"]}
        if unknown:
            raise ValueError(f"phase_time_extra_s: unknown phase {sorted(unknown)}")
        self.phases: list[dict] = [dict(p, time_limit_s=p["time_limit_s"] + int(extra[p["id"]]))
                                   if p["id"] in extra and p.get("time_limit_s") else p
                                   for p in server_cfg["phases"]]
        self.phase_index = {p["id"]: i for i, p in enumerate(self.phases)}
        self.docs: dict[str, dict] = {}
        self.instruments: dict[str, dict] = {}
        # 研究者の連絡先（2026-12-16）。公開のリポジトリに載せないよう、環境変数（deploy/.env）から読む。
        # 同意書の {{CONTACT_EMAIL}} と、入口の画面（login.html）に出す
        self.contact_email = os.environ.get("CONTACT_EMAIL", "").strip()
        for ph in self.phases:
            if ph["kind"] not in PHASE_KINDS:
                raise ValueError(f"phase {ph['id']}: unknown kind {ph['kind']}")
            if ph.get("doc"):
                with open(abspath(ph["doc"]), encoding="utf-8") as f:
                    text = f.read().replace("{{CONTACT_EMAIL}}", self.contact_email or "＿＿＿＿")
                self.docs[ph["doc"]] = {"text": text, "version": _sha(text)}
            if ph.get("instrument"):
                with open(abspath(ph["instrument"]), encoding="utf-8") as f:
                    raw = f.read()
                inst = json.loads(raw)
                ids = [it["id"] for it in inst["items"]]
                if len(set(ids)) != len(ids):
                    raise ValueError(f"{ph['instrument']}: duplicate item id")
                inst["version"] = _sha(raw)
                self.instruments[ph["instrument"]] = inst
        self.tasks = load_tasks(abspath(server_cfg["tasks_dir"]), task_ids_from_phases(self.phases))
        self.task_ids = [t.task_id for t in self.tasks]
        self.task_by_id = {t.task_id: t for t in self.tasks}
        pc = server_cfg["prompts"]
        self.prompts = {"learner_system": load_prompt(abspath(pc["learner_system"])),
                        "features": load_prompt(abspath(pc["features"])),
                        "grade": load_prompt(abspath(pc["grade"]))}
        for st in LLM_SUPPORT_TYPES:
            self.prompts[st] = load_prompt(os.path.join(abspath(pc["support_dir"]), f"{st}.md"))
        if llm is None:
            if server_cfg["llm_provider"] == "fake":
                llm = make_fake_llm(self.tasks)
            else:
                llm = OpenAIClient(os.environ["OPENAI_API_KEY"], server_cfg["llm"], server_cfg["openai_base_url"])
        self.llm = llm
        self.sandbox = sandbox or DockerSandbox(SandboxConfig(**server_cfg["sandbox"]))
        self.generator = SupportGenerator(self.llm, self.prompts, self.sandbox, server_cfg)
        # sp-2：問題バンク（支援を出す main の課題だけ）。形式の誤りは起動時に例外。足りない問題は警告
        sc = server_cfg["support"]
        self.bank = None
        self.bank_warnings: list[str] = []
        self.rule_builder = None
        if sc["support_generation"] == "rule":
            self.bank = load_bank(abspath(sc["supports_dir"]), [t.task_id for t in self.tasks if t.phase == "main"],
                                  sc["support_bank_status"])
            self.bank_warnings = list(self.bank.warnings)
            if sc["support_bank_status"] == "main":
                for w in self.bank_warnings:
                    print(f"警告：支援問題バンク：{w}", file=sys.stderr)
            if self.bank.lock.get("problem"):
                print(f"警告：{self.bank.lock['problem']}", file=sys.stderr)
            self.rule_builder = RuleSupportBuilder(self.sandbox, server_cfg, self.bank)
        self.admin_token = admin_token
        self.logins = LoginSessions(clock)
        self._create_lock = threading.RLock()
        # 教材（内容のハッシュを版として閲覧イベントとエクスポートに記録する）
        self.materials = []
        for m in server_cfg.get("materials", []):
            with open(abspath(m["file"]), encoding="utf-8") as f:
                text = f.read()
            self.materials.append({**m, "content": text, "version": _sha(text)})
        self.material_by_id = {m["id"]: m for m in self.materials}
        # 2026-12-17：支援問題の解説に出す教材の箇所が、教材と見出しに実在するか
        if self.bank is not None:
            errs = check_material_refs(material_refs_in(self.bank), self.material_by_id)
            if errs:
                raise ValueError("支援問題バンクの教材の箇所：" + "／".join(errs))
        # ブロック無作為化の割付表（§15.5）
        self.allocation: list[dict] = []
        self.allocation_hash: Optional[str] = None
        alloc_path = abspath(server_cfg["allocation_file"]) if server_cfg.get("allocation_file") else None
        if alloc_path and os.path.exists(alloc_path):
            with open(alloc_path, encoding="utf-8") as f:
                raw = f.read()
            self.allocation = [r for r in csv.DictReader(io.StringIO(raw))]
            self.allocation_hash = _sha(raw)
        self._judge: dict[str, list[dict]] = {}
        self._judge_lock = threading.Lock()
        self._sessions: dict[str, ParticipantSession] = {}
        self._slock = threading.Lock()
        self._stop = threading.Event()
        self.alerts: list[dict] = []
        # 再起動時：保存済みイベントを再生して全参加者の状態を復元する
        for p in self.store.participants():
            self.session(p["participant_id"])

    def session(self, pid: str) -> ParticipantSession:
        with self._slock:
            s = self._sessions.get(pid)
            if s is None:
                info = next((p for p in self.store.participants() if p["participant_id"] == pid), None)
                if info is None:
                    raise KeyError(pid)
                s = ParticipantSession(self, info, self.clock)
                s.restore(self.store.events(pid))
                self._sessions[pid] = s
            return s

    def phase_title(self, ph: dict) -> str:
        return ph.get("title") or PHASE_TITLES.get(ph["id"], ph["id"])

    # ---------------------------------------------------------------- 採点・費用・通知
    def judge_inputs(self, task) -> list[dict]:
        """採点用の入力と期待出力。期待出力は参照解をサンドボックスで実行した結果（初回に作って保持）。"""
        with self._judge_lock:
            if task.task_id not in self._judge:
                pub = list(dict.fromkeys(task.sample_inputs))
                hid = [x for x in dict.fromkeys(task.hidden_inputs) if x not in pub]
                v = verify_program(self.sandbox, task.reference_solution, pub + hid,
                                   int(self.server_cfg["support"]["verify_repeats"]))
                if not v.ok:
                    raise RuntimeError(f"reference solution of {task.task_id} failed: {v.reason}")
                self._judge[task.task_id] = ([{"stdin": s, "expected": v.outputs[s], "public": True} for s in pub]
                                             + [{"stdin": s, "expected": v.outputs[s], "public": False} for s in hid])
            return self._judge[task.task_id]

    def background(self, fn) -> None:
        """応答を待たせない裏の処理（比較用の特徴抽出など）。テストでは同期実行に差し替える。"""
        threading.Thread(target=fn, daemon=True).start()

    def llm_cost(self, model: str, usage: dict) -> float:
        return self.llm_cost_detail(model, usage)["cost_usd"]

    def llm_cost_detail(self, model: str, usage: dict) -> dict[str, Any]:
        """呼び出し 1 回の費用の見積もりと、使った料金・正規化したトークン数（LLM_CALL に記録する）。"""
        tokens = normalize_usage(usage)
        prices = self.server_cfg.get("llm_prices", {})
        price = next((v for k, v in prices.items() if model == k or model.startswith(k + "-")), None)
        source = "table"
        if price is None:
            if model in ("", "fake", "scripted") or not prices:
                return {"cost_usd": 0.0, "price_usd_per_mtok": None, "price_source": "none", "tokens": tokens}
            # 料金表にないモデル：費用の上限が効かなくならないよう、表で最も高い料金で見積もり、一度だけ通知する
            price = [max(v[0] for v in prices.values()), max(v[1] for v in prices.values())]
            source = "max_fallback"
            if model not in self._unpriced_models:
                self._unpriced_models.add(model)
                self.notify(f"料金表（llm_prices）にないモデル {model} が応答しました。最も高い料金で見積もっています")
        # キャッシュされた入力・推論トークンの割引・内訳は料金表にないため、入力・出力の通常料金で見積もる
        cost = ((tokens["input"] or 0) * price[0] + (tokens["output"] or 0) * price[1]) / 1_000_000
        return {"cost_usd": round(cost, 8), "price_usd_per_mtok": list(price), "price_source": source, "tokens": tokens}

    def notify(self, message: str) -> None:
        """実験者への通知。管理画面に出し、ALERT_WEBHOOK_URL があれば送る（Slack 等の互換 JSON）。"""
        self.alerts.append({"t": self.clock(), "message": message})
        del self.alerts[:-200]
        sys.stderr.write(f"[ALERT] {message}\n")
        url = os.environ.get("ALERT_WEBHOOK_URL")
        if url:
            def send():
                try:
                    # Slack は text、Discord は content を読む
                    req = urllib.request.Request(url, data=json.dumps({"text": message, "content": message}).encode("utf-8"),
                                                 headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=10).close()
                except OSError as e:
                    sys.stderr.write(f"[ALERT] webhook failed: {e}\n")
            threading.Thread(target=send, daemon=True).start()

    def system_usage(self) -> dict[str, Any]:
        """CPU の使用率（前回の呼び出しからの平均）とメモリの使用率。/proc がない環境では None。"""
        out: dict[str, Any] = {"cpu_percent": None, "mem_used_percent": None, "mem_total_mb": None, "load1": None}
        try:
            with open("/proc/stat", encoding="ascii") as f:
                vals = [int(x) for x in f.readline().split()[1:]]
            idle, total = vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)
            prev = getattr(self, "_cpu_prev", None)
            self._cpu_prev = (idle, total)
            if prev and total > prev[1]:
                out["cpu_percent"] = round(100.0 * (1 - (idle - prev[0]) / (total - prev[1])), 1)
            mem = {}
            with open("/proc/meminfo", encoding="ascii") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    mem[k] = int(v.split()[0])
            if mem.get("MemTotal"):
                out["mem_total_mb"] = round(mem["MemTotal"] / 1024)
                out["mem_used_percent"] = round(100.0 * (1 - mem.get("MemAvailable", 0) / mem["MemTotal"]), 1)
            out["load1"] = os.getloadavg()[0]
        except (OSError, ValueError, IndexError):
            pass
        return out

    def sandbox_toolchain(self) -> dict[str, Any]:
        f = getattr(self.sandbox, "toolchain", None)
        try:
            return f() if callable(f) else {"image": self.server_cfg["sandbox"]["image"], "image_id": None, "gcc": None}
        except Exception:     # 記録のための情報なので、取れなくても止めない
            return {"image": self.server_cfg["sandbox"]["image"], "image_id": None, "gcc": None}

    def support_bank_record(self) -> dict[str, Any]:
        """問題バンクの版と内容のハッシュ（2026-12-24）。記録と食い違えば support_bank_lock_ok=False。"""
        if self.bank is None:
            return {"support_bank_version": None, "support_bank_hash": None, "support_bank_lock_ok": None}
        lk = self.bank.lock
        return {"support_bank_version": lk.get("bank_version"), "support_bank_hash": lk.get("content_hash"),
                "support_bank_lock_ok": lk.get("problem") is None}

    def record_server_run(self) -> dict[str, Any]:
        """サーバの起動を記録する（コミット・タグ・規則の版・設定のハッシュ。論文に載せる版と一致させるため）。"""
        info = {"app_version": app_version(), "rule_version": self.engine_cfg["rule_version"],
                "config_hash": config_hash(self.engine_cfg), "server_config_hash": self.server_cfg_hash,
                "llm_provider": self.server_cfg["llm_provider"],
                "support_generation": self.server_cfg["support"]["support_generation"],
                "support_bank_status": self.server_cfg["support"]["support_bank_status"],
                **self.support_bank_record(),
                # 2026-12-24：実行イメージの ID と gcc の版（実験中に変わっていないかを確かめる）
                "sandbox_toolchain": self.sandbox_toolchain()}
        self.store.add_server_run(self.clock(), info)
        return info

    def delete_participant(self, pid: str) -> dict[str, Any]:
        """テスト用の参加者を消す（2026-12-16。管理画面から）。記録・参加者表・アカウント（あれば）を消し、
        割付表の枠は空く（次の参加者が使う）。消す前にバックアップを取る（誤って消したときに戻せるように）。
        質問の処理中など、その参加者の処理が動いているときは断る。"""
        if not any(p["participant_id"] == pid for p in self.store.participants()):
            raise BadRequest("participant not found")
        s = self.session(pid)
        if not s.flow.acquire(blocking=False):
            raise Busy("その参加者の処理が動いています。少し待ってからもう一度押してください。")
        try:
            with self._create_lock, s.lock:
                self.backup(f"before_delete_{pid}")
                login = next((a["login_id"] for a in self.store.accounts() if a["participant_id"] == pid), None)
                info = self.store.delete_participant(pid, self.clock())
                s.deleted = True
                with self._slock:
                    self._sessions.pop(pid, None)
                if login:
                    self.logins.revoke_login(login)
        finally:
            s.flow.release()
        self.notify(f"{pid}: テスト用の参加者として削除しました（記録 {info['events']} 件）")
        return {"participant_id": pid, **info}

    def on_session_end(self, s: ParticipantSession) -> None:
        self.backup(f"end_{s.pid}")
        self.notify(f"{s.pid}: すべてのフェーズに到達しました")

    def backup(self, tag: str) -> Optional[str]:
        """SQLite のオンラインバックアップ（追記中でも一貫した複製）。サーバ外への複製は deploy/ のスクリプト。"""
        d = os.path.join(self.data_dir, "backups")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"events_{time.strftime('%Y%m%d_%H%M%S')}_{tag}.sqlite3")
        try:
            src = sqlite3.connect(os.path.join(self.data_dir, "events.sqlite3"))
            dst = sqlite3.connect(path)
            with dst:
                src.backup(dst)
            dst.close()
            src.close()
            return path
        except sqlite3.Error as e:
            self.notify(f"バックアップに失敗しました: {e}")
            return None

    # ---------------------------------------------------------------- 定期処理
    def start_ticker(self) -> threading.Thread:
        def loop():
            while not self._stop.wait(float(self.server_cfg["session"]["tick_s"])):
                for s in list(self._sessions.values()):
                    try:
                        s.tick()
                    except Exception as e:  # noqa: BLE001  1人の不具合で全体を止めない
                        self.notify(f"{s.pid}: 定期処理でエラー {type(e).__name__}: {e}")
        th = threading.Thread(target=loop, daemon=True, name="ticker")
        th.start()
        return th

    def stop(self) -> None:
        self._stop.set()

    # ---------------------------------------------------------------- 管理
    def create_participant(self, pid: Optional[str], group: str = "auto", note: str = "",
                           token: Optional[str] = None) -> dict[str, Any]:
        """参加者を作る。group="auto" は割付表の次の枠（ブロック無作為化）を使う。
        token を渡すと（参加トークン）それを参加コードにする。参加者 ID は仮の ID（P001 など）だけを使う。"""
        with self._create_lock:            # 同時に開始しても同じ枠を2人に割り付けない
            return self._create_participant(pid, group, note, token)

    def _next_pid(self) -> str:
        taken = {p["participant_id"].lower() for p in self.store.participants()} | \
            {i["participant_id"].lower() for i in self.store.invites()} | \
            {d["participant_id"].lower() for d in self.store.deleted_participants()}   # 消した ID も使い回さない
        k = len(taken) + 1
        while f"P{k:03d}".lower() in taken:
            k += 1
        return f"P{k:03d}"

    def _create_participant(self, pid: Optional[str], group: str, note: str, token: Optional[str]) -> dict[str, Any]:
        existing = self.store.participants()
        slot = None
        if group == "auto":
            used = {p["slot"] for p in existing if p.get("slot") is not None}
            free = [r for r in self.allocation if int(r["slot"]) not in used]
            if not free:
                raise BadRequest("割付表がない、または使い切った（python -m server.allocation で作る）")
            slot = int(free[0]["slot"])
            group = free[0]["group"]
            assignment = "block_randomized"
        else:
            assignment = "manual"
        if group not in ("adaptive", "uniform"):
            raise BadRequest("group must be auto|adaptive|uniform")
        ids = {p["participant_id"].lower() for p in existing}
        if not pid:
            pid = self._next_pid()
        # 参加トークンの仮の ID は、その参加トークンでだけ使える
        inv_ids = {i["participant_id"].lower(): i["invite_token"] for i in self.store.invites()}
        if pid.lower() in ids or (pid.lower() in inv_ids and inv_ids[pid.lower()] != token):
            raise BadRequest("participant exists")
        if not all(c.isalnum() or c in "-_" for c in pid):
            raise BadRequest("participant_id: alnum, - and _ only")
        token = token or secrets.token_urlsafe(24)
        self.store.add_participant(pid, token, group, self.clock(), note, slot)
        s = self.session(pid)
        s.start_session(assignment, slot)
        return {"participant_id": pid, "group": group, "token": token, "assignment": assignment, "slot": slot}

    # ---------------------------------------------------------------- 参加者アカウント（2026-12-16）
    def register_account(self, login_id: str, password: str, client: str) -> str:
        """アカウントを作り、ログインの鍵を返す。群の割付はまだしない（開始ボタンで行う）。参加登録コードは求めない。"""
        ac = self.server_cfg["account"]
        if not ac["self_registration"]:
            raise AccountError("現在、参加の登録を受け付けていません。")
        if not self.logins.register_allowed(client):
            raise AccountError("この接続元からの登録が続いたため、しばらく登録できません。時間をおいて試してください。")
        login_id = str(login_id or "").strip()
        validate_new_account(login_id, password, ac.get("reject_id_pattern", ""))
        if not self.store.add_account(login_id, hash_password(password), self.clock()):
            raise AccountError("この学籍番号はすでに登録されています。ログインしてください。")
        self.logins.registered(client)
        return self.logins.issue(login_id)

    def login_account(self, login_id: str, password: str) -> str:
        login_id = str(login_id or "").strip()
        if self.logins.login_locked(login_id):
            raise AccountError("ログインの失敗が続いたため、しばらくログインできません。5 分ほど待ってから試してください。")
        acc = self.store.account(login_id) if login_id else None
        if acc is None or not verify_password(str(password or ""), acc["password_hash"]):
            if login_id:
                self.logins.login_failed(login_id)
            raise AccountError("学籍番号またはパスワードが正しくありません。")
        self.logins.login_ok(login_id)
        return self.logins.issue(acc["login_id"])

    def _participant_of_account(self, login_id: str) -> Optional[dict[str, Any]]:
        pid = self.store.account_participant(login_id)
        return next((p for p in self.store.participants() if p["participant_id"] == pid), None) if pid else None

    def account_status(self, login_id: str) -> dict[str, Any]:
        p = self._participant_of_account(login_id)
        status = None
        if p is not None:
            s = self.session(p["participant_id"])
            with s.lock:
                status = s.status
        return {"login_id": login_id, "started": p is not None, "status": status}

    def account_start(self, login_id: str) -> dict[str, Any]:
        """開始ボタン。初回はここで仮の参加者 ID を割り当て、群を割り付ける（割付表の次の枠）。2 回目以降は同じ参加コードを返す。"""
        with self._create_lock:            # 開始ボタンの二度押しでも参加者は 1 人
            p = self._participant_of_account(login_id)
            if p is None:
                try:
                    r = self.create_participant(None, "auto", note="account")
                except BadRequest as e:
                    if "割付表" in str(e):
                        self.notify("アカウントの参加者が開始できない（割付表がない、または使い切った）")
                        raise AccountError("現在、参加を受け付けていません。研究の担当者に連絡してください。")
                    raise
                self.store.add_account_participant(login_id, r["participant_id"], self.clock())
                p = self._participant_of_account(login_id)
        return {"token": p["token"], "status": self.account_status(login_id)["status"]}

    def account_rows(self) -> list[dict[str, Any]]:
        """管理画面・CSV 用：ログイン ID と仮の参加者 ID の対応、開始したか、今の状態（パスワードは出さない）。"""
        rows = []
        for a in self.store.accounts():
            status = None
            if a["participant_id"]:
                s = self.session(a["participant_id"])
                with s.lock:
                    status = s.status
            rows.append({**a, "started": a["participant_id"] is not None, "status": status})
        return rows

    # ---------------------------------------------------------------- 参加トークン（2026-12-15）
    def issue_invites(self, count: int, note: str = "") -> list[dict[str, Any]]:
        """1 人 1 つの参加トークン付き URL を発行する。仮の参加者 ID（P001 など）は発行時に決める。
        URL の参加者の学籍番号はサーバに保存しない（対応表は研究者がサーバの外で管理する）。"""
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 500:
            raise BadRequest("count: 1〜500")
        out = []
        with self._create_lock:
            for _ in range(count):
                pid = self._next_pid()
                tok = secrets.token_urlsafe(24)          # 192 ビット（URL に使える 32 文字）
                self.store.add_invite(tok, pid, self.clock(), str(note)[:100])
                out.append({"participant_id": pid, "invite_token": tok})
        return out

    def invite_rows(self) -> list[dict[str, Any]]:
        """管理画面・CSV 用：参加トークンごとの状態（開始したか、今の状態）。"""
        started = {p["participant_id"]: p for p in self.store.participants()}
        rows = []
        for i in self.store.invites():
            p = started.get(i["participant_id"])
            status = None
            if p is not None:
                s = self.session(p["participant_id"])
                with s.lock:
                    status = s.status
            rows.append({"participant_id": i["participant_id"], "invite_token": i["invite_token"],
                         "created_t": i["created_t"], "note": i["note"], "started": p is not None,
                         "group": p["group"] if p else None, "status": status})
        return rows

    def participant_for_token(self, tok: str) -> Optional[dict[str, Any]]:
        """参加コードから参加者。参加トークンで初めてアクセスしたときは、ここで割付表から群を割り付けて参加者を作る。
        同じ参加トークンで再びアクセスすると同じ参加者になる（中断からの再開）。"""
        if not tok:
            return None
        p = self.store.participant_by_token(tok)
        if p is not None:
            return p
        inv = self.store.invite(tok)
        if inv is None:
            return None
        with self._create_lock:            # 同じ URL を同時に開いても参加者は 1 人
            p = self.store.participant_by_token(tok)
            if p is None:
                try:
                    self.create_participant(inv["participant_id"], "auto", note="invite", token=tok)
                except BadRequest as e:
                    if "割付表" in str(e):
                        self.notify(f"{inv['participant_id']}: 開始できない（割付表がない、または使い切った）")
                        raise NoAllocation()
                    raise
                p = self.store.participant_by_token(tok)
        return p

    def _posttest_score(self, s: ParticipantSession) -> Optional[dict[str, Any]]:
        """管理画面の一覧用：事後テストの選択問題の正解数（分析用の表の posttest_score と同じ数え方。lock を持って呼ぶ）。"""
        ph = next((p for p in self.phases if p["id"] == "posttest" and p.get("instrument")), None)
        if ph is None or "posttest" not in s.phases_reached:
            return None
        items = [it for it in self.instruments[ph["instrument"]]["items"] if it.get("type") == "choice" and "answer" in it]
        got = s.answers.get("posttest", {})
        return {"score": sum(1 for it in items if got.get(it["id"]) == it["answer"]), "n": len(items)}

    def overview(self) -> list[dict[str, Any]]:
        out = []
        now = self.clock()
        # 管理画面にだけログイン ID（学籍番号、またはテスト用の ID）を出す（2026-12-16。テスト用の参加者を見分けて削除するため）
        logins = {a["participant_id"]: a["login_id"] for a in self.store.accounts() if a["participant_id"]}
        for p in self.store.participants():
            s = self.session(p["participant_id"])
            with s.lock:
                ph = s.phase()
                dl = s.deadline()
                out.append({
                    "participant_id": p["participant_id"], "login_id": logins.get(p["participant_id"]),
                    "group": p["group"], "token": p["token"],
                    "slot": p.get("slot"), "note": p["note"], "status": s.status,
                    "paused": s.paused_t is not None, "pause_by": s.pause_by, "pause_used_s": int(s.pause_used_s),
                    "phase": ph["id"] if ph else None, "task_id": s.task.task_id if s.task else None,
                    "remaining_s": None if dl is None or s.status != "active" else max(0, int(dl - now)),
                    "last_t": s.last_t, "idle_s": int(now - s.last_t) if s.last_t else None,
                    "cycles": len(s.engine.cycles), "decisions": len(s.engine.decisions),
                    "interventions": sum(1 for c in s.engine.cycles if c.intervened)
                                     + (1 if s.engine.open is not None and s.engine.open.intervened else 0),
                    "support_active": s.support["support_type"] if s.support else None,
                    "busy": s.flow.locked(), "anomalies": len(s.engine.anomalies), "errors": s.errors,
                    "questions": s.questions, "cost_usd": round(s.cost_usd, 3),
                    "shadow_cost_usd": round(s.shadow_cost_usd, 3), "limits": sorted(s.limits_hit),
                    "contaminated_cycles": sum(1 for c in s.engine.cycles if c.features.get("contamination_suspected")),
                    "states": [c.state for c in s.engine.cycles],
                    "posttest": self._posttest_score(s),
                    "bulk_inserts": s.bulk_inserts, "bulk_chars": s.bulk_chars,   # rec-2：まとめた入力（判定には使わない）
                })
        return out

    def analysis_tables(self, include_loadtest: bool = False) -> dict[str, tuple[list[str], list[dict]]]:
        """分析用の 6 つの表（server/analysis.py。列は docs/data_dictionary.md）。判定はログの再生で作る。"""
        def cost_of(c: dict) -> float:
            v = c.get("cost_usd")
            return float(v) if isinstance(v, (int, float)) else self.llm_cost(c.get("model", ""), c.get("usage") or {})
        return build_tables(self.store.participants(), self.store.events, self.engine_cfg, self.instruments,
                            self.phases, cost_of, include_loadtest)

    def analysis_zip(self) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            self._write_analysis(z)
        return buf.getvalue()

    def _write_analysis(self, z: zipfile.ZipFile) -> None:
        tables = self.analysis_tables()
        for name, (cols, rows) in tables.items():
            z.writestr(f"analysis/{name}.csv", _csv_text(cols, rows))
        # 2026-12-14：質問の HS ごとの、完成コードを含んだ AI 回答の割合（learner-v2 の方針の確認）
        summ = summarize_responses(tables["responses"][1])
        z.writestr("analysis/responses_summary.csv",
                   _csv_text(["hs_now", "followup", "responses", "full_program", "full_program_ratio"], summ))
        # sp-2（2026-12-15）：支援の種類ごとのスキップ・形だけの解答・問題の出どころ（参加者ごとと群ごと）
        z.writestr("analysis/supports_summary.csv",
                   _csv_text(SUPPORT_SUMMARY_COLS, summarize_supports(tables["supports"][1])))
        # pre-2（2026-12-15）：群ごとの前提知識得点の平均と分布、ポインタ既習の疑いの人数（除いた集計も）
        z.writestr("analysis/pretest_summary.csv",
                   _csv_text(PRETEST_SUMMARY_COLS, summarize_pretest(tables["participants"][1])))
        z.writestr("analysis/README.txt",
                   "分析用の表。1 行の単位と列の意味は docs/data_dictionary.md の「分析用の表」。\n"
                   f"rule_version={self.engine_cfg['rule_version']}  判定はログの再生で作成。負荷試験の参加者（note=loadtest）は除く。\n")

    def export_zip(self) -> bytes:
        """全参加者のイベントログ（JSONL）と、ログ再生による判定結果（CSV/JSON）を zip で返す。

        判定結果は保存済みイベントの再生から作る（仕様 §10：本番と同じ規則・LLM を呼ばない）。
        """
        buf = io.BytesIO()
        tmp = os.path.join(self.data_dir, "export_tmp", str(int(self.clock() * 1000)))
        os.makedirs(tmp, exist_ok=True)
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps({
                "exported_t": self.clock(), "rule_version": self.engine_cfg["rule_version"],
                "app_version": app_version(), "server_runs": self.store.server_runs(),
                "server_config": self.server_cfg, "server_config_hash": self.server_cfg_hash,
                "prompts": {k: {"path": os.path.relpath(p.path, abspath(".")), "version": p.version}
                            for k, p in self.prompts.items()},
                "materials": [{"id": m["id"], "file": m["file"], "version": m["version"]} for m in self.materials],
                "documents": {k: v["version"] for k, v in self.docs.items()},
                "instruments": {k: v["version"] for k, v in self.instruments.items()},
                "allocation_file_hash": self.allocation_hash,
                "participants": [{k: v for k, v in p.items() if k != "token"} for p in self.store.participants()],
                "deleted_participants": self.store.deleted_participants(),
            }, ensure_ascii=False, indent=2))
            feat_rows: list[dict] = []
            sup_counts: Counter = Counter()
            inf_counts: Counter = Counter()
            for p in self.store.participants():
                pid = p["participant_id"]
                evs = self.store.events(pid)
                path = os.path.join(tmp, f"{pid}_events.jsonl")
                dump_jsonl(evs, path)
                z.write(path, f"events/{pid}_events.jsonl")
                feat_rows.extend(features_rows(pid, evs))
                if p.get("note") != "loadtest":
                    count_support(p["group"], evs, sup_counts, inf_counts)
                eng = replay(evs, self.engine_cfg)
                for _k, fp in export(eng, os.path.join(tmp, "judgments"), pid).items():
                    z.write(fp, f"judgments/{os.path.basename(fp)}")
            z.writestr("summary/features_compare.csv", _csv_text(FEATURE_COLS, feat_rows))
            # 群別の支援の結果と、実施不能の理由ごとの件数（負荷試験の参加者は除く）
            rows = []
            for (g, st) in sorted({k[:2] for k in sup_counts}):
                dec, shown, inf = (sup_counts[(g, st, o)] for o in ("decided", "shown", "infeasible"))
                rows.append({"group": g, "support_type": st, "decided": dec, "shown": shown, "infeasible": inf,
                             "infeasible_rate": round(inf / dec, 3) if dec else ""})
            z.writestr("summary/support_by_group.csv",
                       _csv_text(["group", "support_type", "decided", "shown", "infeasible", "infeasible_rate"], rows))
            self._write_analysis(z)
            z.writestr("summary/support_infeasible_by_group.csv", _csv_text(
                ["group", "reason", "support_type", "count"],
                [{"group": g, "reason": r, "support_type": st, "count": n}
                 for (g, r, st), n in sorted(inf_counts.items())]))
        return buf.getvalue()


FEATURE_COLS = ["participant_id", "prompt_event_id", "task_id", "text"] + [
    f"{side}_{k}" for side in ("main", "shadow") for k in
    ("model", "prompt_version", "ok", "h1", "h2", "h3", "h4", "is_followup", "followup_confidence",
     "asks_about_answer", "off_task", "latency_ms")]


def features_rows(pid: str, evs) -> list[dict]:
    """質問ごとに、判定に使ったモデルと比較用モデル（features_shadow）の特徴を並べる（人手ラベルとの比較用）。"""
    calls = {e.event_id: e.payload for e in evs if e.type == "LLM_CALL"}
    rows: dict[str, dict] = {}
    for e in evs:
        if e.type == "PROMPT_DRAFT_SUBMIT":
            rows[e.event_id] = {"participant_id": pid, "prompt_event_id": e.event_id, "task_id": e.task_id,
                                "text": e.payload.get("text", "")}
        elif e.type in ("PROMPT_FEATURES", "PROMPT_FEATURES_SHADOW"):
            r = rows.get(e.payload.get("prompt_event_id"))
            if r is None:
                continue
            side = "main" if e.type == "PROMPT_FEATURES" else "shadow"
            f = e.payload.get("features") or {}
            call = calls.get(e.payload.get("llm_call_id"), {})
            r.update({f"{side}_model": e.payload.get("model"), f"{side}_prompt_version": e.payload.get("prompt_version"),
                      f"{side}_ok": e.payload.get("ok"), f"{side}_latency_ms": call.get("latency_ms"),
                      **{f"{side}_{k}": f.get(k) for k in ("h1", "h2", "h3", "h4", "is_followup",
                                                           "followup_confidence", "asks_about_answer", "off_task")}})
    return list(rows.values())


def count_support(group: str, evs, sup: Counter, inf: Counter) -> None:
    """介入判断で支援が選ばれた回数・提示できた回数・実施不能の回数（理由別）を群ごとに数える。"""
    for e in evs:
        p = e.payload
        if e.type == "DECISION" and p.get("support_type"):
            sup[(group, p["support_type"], "decided")] += 1
        elif e.type == "SUPPORT_SHOWN":
            sup[(group, p.get("support_type"), "shown")] += 1
        elif e.type == "SUPPORT_INFEASIBLE":
            sup[(group, p.get("support_type"), "infeasible")] += 1
            inf[(group, p.get("reason") or "unknown", p.get("support_type"))] += 1


def _csv_text(cols: list[str], rows: list[dict]) -> str:
    sio = io.StringIO()
    w = csv.DictWriter(sio, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return "\ufeff" + sio.getvalue()


# ==================================================================== HTTP
class Handler(BaseHTTPRequestHandler):
    app: App = None  # type: ignore[assignment]
    server_version = "aisup/1"

    def log_message(self, fmt, *args):  # アクセスログは標準エラーへ（本文と参加トークンは出さない）
        sys.stderr.write("%s %s\n" % (self.log_date_time_string(), redact_tokens(fmt % args)))

    # -------------------------------------------------------------- 共通
    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[dict] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")     # 参加コード入り URL を外部に漏らさない
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 2_000_000:
            raise BadRequest("body too large")
        if n == 0:
            return {}
        try:
            obj = json.loads(self.rfile.read(n).decode("utf-8"))
        except ValueError:
            raise BadRequest("invalid json")
        if not isinstance(obj, dict):
            raise BadRequest("body must be an object")
        return obj

    def _participant(self) -> ParticipantSession:
        tok = self.headers.get("X-Token", "")
        p = self.app.participant_for_token(tok) if tok else None
        if p is None:
            raise PermissionError("invalid token")
        s = self.app.session(p["participant_id"])
        s.touch()                      # 長い離席の自動停止のため、最後に通信があった時刻を覚える（2026-12-17）
        return s

    def _synced(self, b: dict) -> ParticipantSession:
        """操作の前に、それまでの画面のイベントがすべて適用済みかを確かめる。"""
        s = self._participant()
        s.check_synced(b.get("after_seq"), b.get("page_id"))
        return s

    def _admin(self) -> None:
        want = self.app.admin_token
        got = self.headers.get("X-Admin-Token", "")
        if not want or not secrets.compare_digest(want, got):
            raise PermissionError("admin token required")

    def _dispatch(self, method: str) -> None:
        url = urlparse(self.path)
        path = url.path
        try:
            if method == "GET" and not path.startswith("/api/") and path != "/healthz":
                return self._static(path)
            route = ROUTES.get((method, path))
            if route is None:
                return self._json(404, {"error": "not found"})
            route(self, parse_qs(url.query))
        except PermissionError as e:
            self._json(403, {"error": str(e)})
        except NoAllocation:
            self._json(503, {"error": "not_accepting",
                             "message": "現在、参加を受け付けていません。研究の担当者に連絡してください。"})
        except NotSynced as e:
            self._json(409, {"error": "not_synced", "acked": e.acked})
        except OtherPage:
            self._json(409, {"error": "other_page"})
        except Busy as e:
            self._json(409, {"error": "busy", "detail": str(e)})
        except BadRequest as e:
            self._json(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001  画面を止めないため 500 を返す
            import traceback
            traceback.print_exc()
            self.app.notify(f"サーバ内部エラー {method} {path}: {type(e).__name__}")
            self._json(500, {"error": f"internal: {type(e).__name__}"})

    def do_GET(self):  # noqa: N802
        self._dispatch("GET")

    def do_POST(self):  # noqa: N802
        self._dispatch("POST")

    def _static(self, path: str) -> None:
        root = WEB
        if path in ("/", "/index.html") or (path.startswith("/s/") and path.count("/") == 2):
            path = "/index.html"            # 参加トークン付き URL（/s/<トークン>）も学習画面。トークンは画面が読む
        elif path in ("/admin", "/admin/"):
            path = "/admin.html"
        elif path.startswith("/materials/"):   # 教材内の画像など
            root, path = MATERIALS, path[len("/materials"):]
        full = os.path.normpath(os.path.join(root, path.lstrip("/")))
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return self._json(404, {"error": "not found"})
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    # -------------------------------------------------------------- 公開
    def api_healthz(self, _q):
        """死活監視用。参加者情報は返さない。"""
        self._json(200, {"ok": True, "sandbox_running": self.app.sandbox.running,
                         "sandbox_waiting": self.app.sandbox.waiting})

    # -------------------------------------------------------------- 参加者アカウント（2026-12-08）
    # -------------------------------------------------------------- 参加者アカウント（2026-12-16）
    def _account(self) -> str:
        login_id = self.app.logins.resolve(self.headers.get("X-Account-Token", ""))
        if login_id is None:
            raise PermissionError("login required")
        return login_id

    def _account_call(self, fn) -> None:
        try:
            self._json(200, fn())
        except AccountError as e:
            self._json(400, {"error": "account", "message": str(e)})

    def api_account_config(self, _q):
        """入口の画面の表示用（登録を受け付けているか、登録後の案内）。"""
        ac = self.app.server_cfg["account"]
        self._json(200, {"registration_open": bool(ac["self_registration"]), "mapping_form_url": ac.get("mapping_form_url", ""),
                         "mapping_message": ac.get("mapping_message", ""), "contact_email": self.app.contact_email})

    def api_account_register(self, _q):
        b = self._body()
        client = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        self._account_call(lambda: {"account_token": self.app.register_account(b.get("login_id"), b.get("password"), client)})

    def api_account_login(self, _q):
        b = self._body()
        self._account_call(lambda: {"account_token": self.app.login_account(b.get("login_id"), b.get("password"))})

    def api_account_me(self, _q):
        self._json(200, self.app.account_status(self._account()))

    def api_account_start(self, _q):
        login_id = self._account()
        self._account_call(lambda: self.app.account_start(login_id))

    def api_account_logout(self, _q):
        self.app.logins.revoke(self.headers.get("X-Account-Token", ""))
        self._json(200, {"ok": True})

    # -------------------------------------------------------------- 学習者 API
    def api_state(self, _q):
        self._json(200, self._participant().state())

    def api_hello(self, _q):
        b = self._body()
        self._json(200, self._participant().hello(str(b.get("page_id") or ""), b.get("info") or {}))

    def api_events(self, _q):
        b = self._body()
        items = b.get("events")
        if not isinstance(items, list):
            raise BadRequest("events must be a list")
        self._json(200, self._participant().client_events(items, b.get("page_id")))

    def api_consent(self, _q):
        b = self._body()
        self._json(200, self._participant().consent(bool(b.get("agree"))))

    def api_envcheck(self, _q):
        b = self._body()
        self._json(200, self._participant().env_check(b.get("info") or {}))

    def api_envcheck_blob(self, _q):
        """通信速度の確認用（256KB）。"""
        self._participant()
        self._send(200, b"0" * 262144, "application/octet-stream")

    def api_answers(self, _q):
        b = self._body()
        ans = b.get("answers") or {}
        if not isinstance(ans, dict):
            raise BadRequest("answers")
        timing = b.get("timing") if isinstance(b.get("timing"), dict) else {}
        self._json(200, self._participant().save_answers(ans, bool(b.get("final")), timing,
                                                         b.get("shown_client_t"), b.get("page_id")))

    def api_task_submit(self, _q):
        b = self._body()
        self._json(200, self._synced(b).task_submit(b.get("code")))

    def api_task_next(self, _q):
        b = self._body()
        self._json(200, self._synced(b).task_next())

    def api_pause(self, _q):
        b = self._body()
        self._json(200, self._synced(b).pause())

    def api_logout(self, _q):
        """学習画面の「中断してログアウト」（2026-12-17）。長い離席を許す設定なら一時停止する。"""
        self._body()
        self._json(200, self._participant().logout())

    def api_resume(self, _q):
        self._body()
        self._json(200, self._participant().resume())

    def api_material(self, q):
        self._participant()
        mid = (q.get("id") or [""])[0]
        m = self.app.material_by_id.get(mid)
        if m is None:
            raise BadRequest("unknown material")
        self._json(200, {"id": m["id"], "title": m["title"], "content": m["content"], "version": m["version"]})

    def api_run(self, _q):
        b = self._body()
        code, stdin = b.get("code"), b.get("stdin", "")
        if not isinstance(code, str) or not isinstance(stdin, str):
            raise BadRequest("code/stdin")
        self._json(200, self._synced(b).run_code(code, stdin))

    def api_prompt(self, _q):
        b = self._body()
        if not isinstance(b.get("text"), str):
            raise BadRequest("text")
        self._json(200, self._synced(b).submit_prompt(b["text"]))

    def api_clarify(self, _q):
        b = self._body()
        ch = b.get("choice")
        self._json(200, self._synced(b).clarify_submit(
            str(b.get("opportunity_id", "")), ch if isinstance(ch, int) else None,
            str(b.get("sentence", "")), str(b.get("mode", ""))))

    def api_support_answer(self, _q):
        b = self._body()
        self._json(200, self._synced(b).support_answer(str(b.get("opportunity_id", "")), b.get("answer")))

    def api_support_self_assess(self, _q):
        b = self._body()
        r = b.get("ratings")
        if not isinstance(r, list) or not all(x in (0, 1) for x in r):
            raise BadRequest("ratings")
        self._json(200, self._synced(b).support_self_assess(str(b.get("opportunity_id", "")), r))

    def api_support_hint(self, _q):
        b = self._body()
        self._json(200, self._synced(b).support_hint(str(b.get("opportunity_id", ""))))

    def api_support_run(self, _q):
        b = self._body()
        code, stdin = b.get("code"), b.get("stdin", "")
        if not isinstance(code, str) or not isinstance(stdin, str):
            raise BadRequest("code/stdin")
        self._json(200, self._synced(b).support_run(str(b.get("opportunity_id", "")), code, stdin))

    def api_support_end(self, _q):
        b = self._body()
        self._json(200, self._synced(b).support_end(str(b.get("opportunity_id", "")), str(b.get("reason", "")),
                                                    b.get("necessity"), b.get("rating_ms"), b.get("skip_reason")))

    def api_support_skip_dialog(self, _q):
        b = self._body()
        self._json(200, self._synced(b).support_skip_dialog(str(b.get("opportunity_id", "")), str(b.get("action", ""))))

    # -------------------------------------------------------------- 管理 API
    def api_admin_overview(self, _q):
        self._admin()
        used = {p.get("slot") for p in self.app.store.participants()}
        self._json(200, {"participants": self.app.overview(),
                         "phases": [{"id": p["id"], "kind": p["kind"], "time_limit_s": p.get("time_limit_s")}
                                    for p in self.app.phases],
                         "allocation": {"total": len(self.app.allocation),
                                        "remaining": sum(1 for r in self.app.allocation if int(r["slot"]) not in used),
                                        "hash": self.app.allocation_hash},
                         "alerts": self.app.alerts[-20:],
                         # 参加トークン：発行数と、まだ開いていない数
                         "invites": {"issued": len(self.app.store.invites()),
                                     "not_started": sum(1 for r in self.app.invite_rows() if not r["started"])},
                         "app_version": app_version(),
                         "accounts": {"registered": len(self.app.store.accounts()),
                                      "not_started": sum(1 for a in self.app.store.accounts() if not a["participant_id"])},
                         "sandbox": {"running": self.app.sandbox.running, "waiting": self.app.sandbox.waiting},
                         "rule_version": self.app.engine_cfg["rule_version"],
                         "server_config_hash": self.app.server_cfg_hash,
                         "llm_provider": self.app.server_cfg["llm_provider"],
                         # 2026-12-24：本検証の前に戻すべきテスト用の設定と、各段階の制限時間（server/preflight.py）
                         "preflight": preflight_check(self.app.server_cfg, self.app.engine_cfg),
                         "long_break": dict((self.app.server_cfg["session"].get("long_break") or {}),
                                            enabled=bool((self.app.server_cfg["session"].get("long_break") or {}).get("enabled")))})

    def api_admin_invites(self, _q):
        """参加トークン付き URL をまとめて発行する（ADMIN_TOKEN が必要）。"""
        self._admin()
        b = self._body()
        rows = self.app.issue_invites(b.get("count"), str(b.get("note", "")))
        base = self._public_base()
        self._json(200, {"invites": [{**r, "url": f"{base}/s/{r['invite_token']}"} for r in rows]})

    def api_admin_accounts_csv(self, _q):
        """ログイン ID（学籍番号。2026-12-16）と仮の参加者 ID の対応（CSV）。研究用の書き出しには含めない。"""
        self._admin()
        rows = [{"login_id": r["login_id"], "participant_id": r["participant_id"] or "",
                 "registered": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_t"])),
                 "started": r["started"], "status": r["status"] or ""} for r in self.app.account_rows()]
        body = _csv_text(["login_id", "participant_id", "registered", "started", "status"], rows).encode("utf-8")
        self._send(200, body, "text/csv; charset=utf-8", {"Content-Disposition": 'attachment; filename="accounts.csv"'})

    def api_admin_invites_csv(self, _q):
        """発行した参加トークンの一覧（CSV）。学籍番号との対応は研究者がサーバの外で管理する。"""
        self._admin()
        base = self._public_base()
        rows = [{"participant_id": r["participant_id"], "url": f"{base}/s/{r['invite_token']}", "note": r["note"],
                 "created": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["created_t"])),
                 "started": r["started"], "status": r["status"] or ""} for r in self.app.invite_rows()]
        body = _csv_text(["participant_id", "url", "note", "created", "started", "status"], rows).encode("utf-8")
        self._send(200, body, "text/csv; charset=utf-8",
                   {"Content-Disposition": 'attachment; filename="invites.csv"'})

    def _public_base(self) -> str:
        """参加者に渡す URL の先頭。環境変数 PUBLIC_BASE_URL（例 https://xxx.japaneast.cloudapp.azure.com）、なければ要求の Host。"""
        base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
        if base:
            return base
        host = self.headers.get("Host", "localhost")
        return f"{'https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http'}://{host}"

    def api_admin_system(self, _q):
        """サーバ全体の CPU・メモリの使用率（負荷試験で記録する。Linux の /proc から読む）。"""
        self._admin()
        self._json(200, self.app.system_usage())

    def api_admin_create(self, _q):
        self._admin()
        b = self._body()
        self._json(200, self.app.create_participant(b.get("participant_id") or None, str(b.get("group") or "auto"),
                                                    str(b.get("note", ""))))

    def _admin_session(self, b: dict) -> ParticipantSession:
        try:
            return self.app.session(str(b.get("participant_id")))
        except KeyError:
            raise BadRequest("unknown participant")

    def api_admin_stop(self, _q):
        self._admin()
        b = self._body()
        self._admin_session(b).stop(str(b.get("reason") or "admin"))
        self._json(200, {"ok": True})

    def api_admin_delete(self, _q):
        self._admin()
        b = self._body()
        pid = str(b.get("participant_id") or "")
        if not pid or b.get("confirm") != pid:      # 打ち間違いで別の人を消さないよう、ID をもう一度送らせる
            raise BadRequest("confirm must equal participant_id")
        self._json(200, self.app.delete_participant(pid))

    def api_admin_force_next(self, _q):
        self._admin()
        b = self._body()
        self._json(200, {"phase": self._admin_session(b).force_next_phase()})

    def api_admin_participant(self, q):
        self._admin()
        pid = (q.get("id") or [""])[0]
        try:
            s = self.app.session(pid)
        except KeyError:
            raise BadRequest("unknown participant")
        with s.lock:
            eng = s.engine
            self._json(200, {"cycles": [c.to_dict() for c in eng.cycles],
                             "decisions": [d.to_dict() for d in eng.decisions],
                             "anomalies": eng.anomalies,
                             "open_cycle": None if eng.open is None else {
                                 "cycle_id": eng.open.cycle_id, "intervened": eng.open.intervened}})

    def api_admin_export(self, _q):
        self._admin()
        data = self.app.export_zip()
        self._send(200, data, "application/zip",
                   {"Content-Disposition": f'attachment; filename="aisup_export_{int(time.time())}.zip"'})

    def api_admin_timeline(self, q):
        """参加者ごとの時系列（読み取り専用）。判定は保存済みイベントの再生で作り、保存済みの判定との一致も返す。"""
        self._admin()
        pid = (q.get("id") or [""])[0]
        p = next((x for x in self.app.store.participants() if x["participant_id"] == pid), None)
        if p is None:
            raise BadRequest("unknown participant")
        self._json(200, build_timeline(pid, p["group"], self.app.store.events(pid), self.app.engine_cfg))

    def api_admin_results(self, q):
        """参加者ごとのテスト（事前・事後）と支援問題の回答と結果（2026-12-17。読み取り専用）。"""
        self._admin()
        pid = (q.get("id") or [""])[0]
        p = next((x for x in self.app.store.participants() if x["participant_id"] == pid), None)
        if p is None:
            raise BadRequest("unknown participant")
        self._json(200, admin_results(pid, p["group"], self.app.store.events(pid), self.app.instruments,
                                      self.app.phases))

    def api_admin_analysis(self, _q):
        self._admin()
        data = self.app.analysis_zip()
        self._send(200, data, "application/zip",
                   {"Content-Disposition": f'attachment; filename="aisup_analysis_{int(time.time())}.zip"'})

    def api_admin_backup(self, _q):
        self._admin()
        path = self.app.backup("manual")
        self._json(200 if path else 500, {"path": path})


ROUTES = {
    ("GET", "/healthz"): Handler.api_healthz,
    ("GET", "/api/state"): Handler.api_state,
    ("POST", "/api/hello"): Handler.api_hello,
    ("POST", "/api/events"): Handler.api_events,
    ("POST", "/api/consent"): Handler.api_consent,
    ("POST", "/api/envcheck"): Handler.api_envcheck,
    ("GET", "/api/envcheck/blob"): Handler.api_envcheck_blob,
    ("POST", "/api/answers"): Handler.api_answers,
    ("POST", "/api/task/submit"): Handler.api_task_submit,
    ("POST", "/api/task/next"): Handler.api_task_next,
    ("POST", "/api/pause"): Handler.api_pause,
    ("POST", "/api/resume"): Handler.api_resume,
    ("POST", "/api/logout"): Handler.api_logout,
    ("GET", "/api/material"): Handler.api_material,
    ("POST", "/api/run"): Handler.api_run,
    ("POST", "/api/prompt"): Handler.api_prompt,
    ("POST", "/api/clarify"): Handler.api_clarify,
    ("POST", "/api/support/answer"): Handler.api_support_answer,
    ("POST", "/api/support/self_assess"): Handler.api_support_self_assess,
    ("POST", "/api/support/hint"): Handler.api_support_hint,
    ("POST", "/api/support/run"): Handler.api_support_run,
    ("POST", "/api/support/end"): Handler.api_support_end,
    ("POST", "/api/support/skip_dialog"): Handler.api_support_skip_dialog,
    ("GET", "/api/admin/overview"): Handler.api_admin_overview,
    ("POST", "/api/admin/participants"): Handler.api_admin_create,
    ("POST", "/api/admin/stop"): Handler.api_admin_stop,
    ("POST", "/api/admin/delete"): Handler.api_admin_delete,
    ("POST", "/api/admin/force_next"): Handler.api_admin_force_next,
    ("GET", "/api/admin/participant"): Handler.api_admin_participant,
    ("GET", "/api/admin/export"): Handler.api_admin_export,
    ("GET", "/api/admin/analysis"): Handler.api_admin_analysis,
    ("GET", "/api/admin/timeline"): Handler.api_admin_timeline,
    ("GET", "/api/admin/results"): Handler.api_admin_results,
    ("POST", "/api/admin/backup"): Handler.api_admin_backup,
    ("POST", "/api/admin/invites"): Handler.api_admin_invites,
    ("GET", "/api/admin/accounts.csv"): Handler.api_admin_accounts_csv,
    ("GET", "/api/account/config"): Handler.api_account_config,
    ("POST", "/api/account/register"): Handler.api_account_register,
    ("POST", "/api/account/login"): Handler.api_account_login,
    ("GET", "/api/account/me"): Handler.api_account_me,
    ("POST", "/api/account/start"): Handler.api_account_start,
    ("POST", "/api/account/logout"): Handler.api_account_logout,
    ("GET", "/api/admin/invites.csv"): Handler.api_admin_invites_csv,
    ("GET", "/api/admin/system"): Handler.api_admin_system,
}


def make_server(app: App, host: str, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"app": app})
    srv = ThreadingHTTPServer((host, port), handler)
    srv.daemon_threads = True
    return srv


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description="学習支援システムのサーバ")
    ap.add_argument("--config", help="サーバ設定 JSON（server/settings.py の既定値を上書き）")
    ap.add_argument("--engine-config", help="判定規則の設定 JSON（engine/config.py の既定値を上書き）")
    ap.add_argument("--data", default="data")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args(argv)
    cfg = load_server_config(a.config)
    errs = validate_server_config(cfg)
    if errs:
        sys.exit("設定エラー:\n  " + "\n  ".join(errs))
    admin = os.environ.get("ADMIN_TOKEN")
    if not admin or len(admin) < 8:
        sys.exit("環境変数 ADMIN_TOKEN を設定してください（管理画面の認証。8文字以上）")
    ecfg = load_config(a.engine_config) if a.engine_config else make_config()
    app = App(cfg, a.data, ecfg, admin_token=admin)
    if not app.sandbox.available():
        sys.exit(f"サンドボックスのイメージ {cfg['sandbox']['image']} がない。"
                 f" `docker build -t {cfg['sandbox']['image']} sandbox/` を実行してください。")
    for t in app.tasks:            # 参照解を起動時に検証（採点の期待出力を用意）
        app.judge_inputs(t)
    if not app.allocation:
        print("注意: 割付表がありません（python -m server.allocation で作成。手動割付のみ可能。"
              "参加トークンの URL を開いても開始できません）", file=sys.stderr)
    info = app.record_server_run()
    app.start_ticker()
    srv = make_server(app, a.host, a.port)
    v = info["app_version"]
    print(f"commit={v['commit']} tag={v['tag'] or '-'} dirty={v['dirty']} llm={cfg['llm_provider']} "
          f"rule_version={ecfg['rule_version']} server_config={app.server_cfg_hash}")
    print(f"参加者の入口（登録・ログイン）: http://{a.host}:{a.port}/   管理画面: http://{a.host}:{a.port}/admin")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()
        srv.server_close()
        app.store.close()
