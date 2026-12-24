"""判定エンジン本体。

イベントを1件ずつ ingest() に渡すと、サイクル分割・特徴量計算・状態判定・介入判断を行う。
本番（サーバが受信したイベントを順に渡す）と再生（ログを先頭から渡す）は同じコードを通る（仕様 §10）。
エンジンは LLM・サンドボックス・時計に触れない。入力はイベントだけ。

介入判断は PROMPT_FEATURES（送信された質問の LLM 特徴）を受けた時点で行う。
v1.5 の規則（decision_rule="hs_now_ru_prev"）では、まず直前のサイクル n−1 を閉じて RU(n−1) を確定し、
判定状態＝HS(n)×RU(n−1) で支援を選ぶ。v1.4 までの規則（"window2_cooldown"）は再生比較用に残す。
サーバ側の流れ：
  PROMPT_DRAFT_SUBMIT を保存 → LLM で特徴抽出 → PROMPT_FEATURES を保存して ingest
  → 返った Decision に従い、pre_send なら AI 送信前に支援、post_response なら AI 回答表示後に支援。
"""
from __future__ import annotations

from typing import Iterable, Optional

from .config import config_hash, make_config
from .transcribe import ShownResponse, TranscribeResult, detect_transcription, recent_shown
from .document import OriginDoc, edit_origin, origin_kind
from .events import Event, ordered
from .hs import classify_hs, parse_prompt_features
from .models import CycleResult, Decision, EditRec, OpenCycle, PromptRec, RunRec
from .policy import PRE_SEND, UNIFORM_SUPPORT, abbr, choose, choose_by_decision_state, choose_same_cycle
from .ru import _compute_E, code_hash, compute_ru
from .ru_cycle import compute_ru_cycle

HS_RANK = {"Passive": 1, "Active": 2, "Constructive": 3}
from .structure import get_analyzer


class Engine:
    def __init__(self, cfg: Optional[dict] = None, analyzer=None) -> None:
        self.cfg = cfg or make_config()
        self.cfg_hash = config_hash(self.cfg)
        self.rule_version = self.cfg["rule_version"]
        self.analyzer = analyzer or get_analyzer(self.cfg["structure_analyzer"],
                                                 self.cfg.get("structure_analyzer_versions"))

        self.participant_id: Optional[str] = None
        self.group: Optional[str] = None
        self.task_id: Optional[str] = None
        self.phase: Optional[str] = None
        self.doc = OriginDoc()

        self.cycles: list[CycleResult] = []
        self.open: Optional[OpenCycle] = None
        self.decisions: list[Decision] = []
        self.anomalies: list[dict] = []

        self._drafts: dict[str, Event] = {}
        self._cycle_seq = 0
        self._opp_seq = 0
        self._support_active = False
        self._cooldown_pending = False   # 旧規則（window2_cooldown）だけが使う
        self._shown_by_task: dict[str, int] = {}   # v1.5：課題ごとの支援の提示回数（max_supports_per_task）
        self.decision_rule = self.cfg["policy"].get("decision_rule", "window2_cooldown")
        self.hs_rule = self.cfg.get("hs_rule", "v1")     # v1.5-dev.6：HS の規則 v2（キーがない設定は v1）
        if self.decision_rule not in ("same_cycle", "hs_now_ru_prev", "window2_cooldown"):
            raise ValueError(f"unknown decision_rule: {self.decision_rule}")
        self._last_intervened_idx = -1   # self.cycles 内の添字（§13-2 案B 用）
        # v1.2：離脱・復帰直後の打鍵・エディタ内コピー
        self._away: Optional[tuple[str, float]] = None      # (page_id, 離脱開始の client_t[ms])
        self._paused = False                                # 参加者の一時停止中（2026-12-13）
        self._burst: Optional[dict] = None                  # 復帰直後の打鍵の集計中
        self._clip: Optional[tuple[str, list[str], list[int]]] = None  # エディタ内でコピーした (文字列, 由来ラベル列, stamp 列)
        # v1.5-dev.3：写し入力の検出。表示した AI 回答（表示順）と、その数（文字の stamp）
        self._shown: list[ShownResponse] = []
        self._starter = ""
        self._last_compile: Optional[tuple[str, bool]] = None  # v1.4：(コードのハッシュ, 成功したか)
        # v3-same-cycle（2026-12-24）
        self.same_cycle = self.decision_rule == "same_cycle"
        self._used_blocks: set[tuple[str, str]] = set()   # 開いているサイクルで貼り付けの記録から特定した AI のブロック
        self._off_task_prompts: set[str] = set()           # サイクルを始めも終えもしない off_task の質問
        self._task_trace: Optional[OpenCycle] = None       # 課題ごとの操作（E を課題単位で計算する。サイクルの有無によらない）
        self.task_E: dict[str, dict] = {}                  # 課題 → {E, unknown_reasons, runs, edits}
        self._judged: dict[str, CycleResult] = {}           # 判定したサイクル（支援の提示を記録する）
        self._last_judged: Optional[str] = None

    # ------------------------------------------------------------ 公開API
    def ingest(self, ev: Event) -> Optional[Decision]:
        if self.participant_id is None:
            self.participant_id = ev.participant_id
        h = getattr(self, "_on_" + ev.type.lower(), None)
        in_support = ev.in_support or self._support_active
        if self.open is not None and ev.type not in ("SESSION_START", "PROMPT_DRAFT_SUBMIT", "PROMPT_FEATURES"):
            self.open.event_ids.append(ev.event_id)
            if not in_support and ev.type in ("CODE_EDIT", "RUN", "COMPILE", "PROMPT_DRAFT_SUBMIT"):
                if self.open.last_activity_t and ev.t - self.open.last_activity_t >= self.cfg["thresholds"]["idle_seconds"]:
                    self.open.idle_gaps += 1   # 暫定クローズ候補として記録のみ（Passive の根拠にしない）
                self.open.last_activity_t = ev.t
        if h is None:
            return None
        return h(ev, in_support)

    @property
    def clipboard_text(self) -> Optional[str]:
        """エディタ内で最後にコピーされた文字列（サーバが貼り付けの由来を決めるのに使う）。"""
        return None if self._clip is None else self._clip[0]

    def finish(self, t: Optional[float] = None) -> None:
        """ログ末尾で開いているサイクルを閉じる（再生時）。"""
        if self.open is not None:
            self._close(t if t is not None else self.open.last_activity_t or self.open.start_t, "log_end")
        self._finish_task_trace()

    # ------------------------------------------------------------ ハンドラ
    def _on_session_start(self, ev: Event, _s: bool):
        self.group = ev.payload.get("group")
        if self.group not in ("adaptive", "uniform"):
            self._anomaly(ev, "invalid_group")
        return None

    def _on_task_start(self, ev: Event, _s: bool):
        d = None
        if self.open is not None:
            res = self._close(ev.t, "task_start")
            if self.same_cycle:
                d = self._judge(res, "timeout", ev.event_id)
        self._finish_task_trace()
        self.task_id = ev.task_id
        self.phase = ev.payload.get("phase", "main")
        self.doc = OriginDoc(ev.payload.get("starter_code", ""), "starter")
        self._starter = ev.payload.get("starter_code", "")
        self._task_trace = OpenCycle(cycle_id="task", task_id=ev.task_id, phase=self.phase or "", start_t=ev.t,
                                     start_doc=self.doc.copy())
        return d

    def _on_task_end(self, ev: Event, _s: bool):
        d = None
        if self.open is not None:
            res = self._close(ev.t, "task_end")
            if self.same_cycle:
                reason = ev.payload.get("reason", "")
                trig = "task_end" if reason == "completed" else ("timeout" if reason in ("timeout", "expired")
                                                                  else "aborted")
                d = self._judge(res, trig, ev.event_id)
        self._finish_task_trace()
        return d

    # v3-same-cycle：提出・次の課題へ（サーバが採点・移動の前に記録する）でサイクルを閉じて判定する
    def _on_task_submit_request(self, ev: Event, _s: bool):
        return self._close_and_judge(ev, "submission")

    def _on_task_next_request(self, ev: Event, _s: bool):
        return self._close_and_judge(ev, "task_end")

    def _close_and_judge(self, ev: Event, trigger: str) -> Optional[Decision]:
        if not self.same_cycle or self.open is None or self.open.task_id != ev.task_id:
            return None
        res = self._close(ev.t, "submission" if trigger == "submission" else "task_end")
        return self._judge(res, trigger, ev.event_id)

    def _on_prompt_held(self, ev: Event, _s: bool):
        """v3-same-cycle：前のサイクルの支援を先に出すため、送った質問を AI に送らずに保留した。
        その質問だけで始めたサイクル（回答なし）は捨てる。支援の後、学習者が送り直すと新しいサイクルになる。"""
        pid = ev.payload.get("prompt_event_id")
        oc = self.open
        if oc is not None and oc.prompts and oc.prompts[0].event_id == pid and not oc.responses:
            self.open = None
            self._used_blocks = set()
        return None

    def _finish_task_trace(self) -> None:
        """課題ごとの E（8：後続課題の評価の主要指標）。サイクルの有無によらず、課題の操作の記録から計算する。"""
        tr = self._task_trace
        if tr is None:
            return
        unk: list[str] = []
        # 課題ごとの E も同じ定義（v3.1）。手で打った文字（写しと判定されなかったもの）が残っているか
        from .clex import lex
        from .ru import token_origins
        from .ru_cycle import typing_counts_as_hand
        kinds = [origin_kind(o) for o in token_origins(self.doc, lex(self.doc.text).tokens)]
        typed_remains = typing_counts_as_hand(kinds, self.cfg["thresholds"].get("E_transcribed_ratio_max", 0.8),
                                              self.cfg.get("D_S_rule") == "hand_changes_only")
        E = _compute_E(tr, unk, self.cfg.get("E_edit_rule", "any"), self.cfg.get("E_run_rule", "any"),
                       self.cfg.get("E_hyp_rule"), typed_remains, self.cfg.get("E_retest_rule"))
        self.task_E[tr.task_id] = {"E": E, "unknown_reasons": unk, "runs": len(tr.runs), "edits": len(tr.edits),
                                   "phase": tr.phase}
        self._task_trace = None

    def _on_prompt_draft_submit(self, ev: Event, _s: bool):
        self._drafts[ev.event_id] = ev
        return None

    def _on_prompt_features(self, ev: Event, _s: bool) -> Optional[Decision]:
        pid = ev.payload.get("prompt_event_id")
        draft = self._drafts.pop(pid, None)
        if draft is None:
            self._anomaly(ev, "features_without_draft")
            return None
        if ev.payload.get("ok", False):
            feats, err = parse_prompt_features(ev.payload.get("features"),
                                               bool(self.cfg.get("off_task_span_required", False)))
        else:
            feats, err = None, ev.payload.get("error", "llm_failed")
        th = self.cfg["thresholds"]
        review: list[str] = []
        # 新規質問か確認質問か（§13-1 案A）
        if self.open is None or self.open.task_id != draft.task_id:
            is_new = True
        elif feats is None:
            is_new = False
            review.append("followup_undetermined:features_unavailable")
        elif feats.is_followup == 1:
            is_new = False
        elif feats.followup_confidence < th["followup_confidence_min"]:
            is_new = False
            review.append("followup_low_confidence")
        else:
            is_new = True
        rec = PromptRec(draft.event_id, draft.t, draft.payload.get("text", ""), feats, err, is_new, review)
        if self._task_trace is not None:
            self._task_trace.prompts.append(rec)

        if self.same_cycle:
            return self._prompt_same_cycle(draft, ev, rec, feats, is_new)

        if not is_new:
            assert self.open is not None
            self.open.prompts.append(rec)
            self.open.review.extend(review)
            self.open.event_ids.extend([draft.event_id, ev.event_id])
            if self.decision_rule == "hs_now_ru_prev":
                return self._decide_hs_ru(draft, ev.t, rec, followup=True)   # 判定機会なし（followup）として記録
            return None

        if self.open is not None:
            self._close(ev.t, "next_question")
        self._open_cycle(draft, rec)
        assert self.open is not None
        self.open.event_ids.append(ev.event_id)
        if self.decision_rule == "hs_now_ru_prev":
            return self._decide_hs_ru(draft, ev.t, rec, followup=False)
        return self._decide(draft, ev.t)

    def _prompt_same_cycle(self, draft: Event, ev: Event, rec: PromptRec, feats, is_new: bool) -> Optional[Decision]:
        """v3-same-cycle：新しい質問なら、開いているサイクルを閉じて判定してから、新しいサイクルを始める。
        追加の質問はサイクルに加えるだけ。off_task の質問はサイクルを始めも終えもしない。"""
        off_rule = self.cfg["policy"].get("off_task_rule", "hold_adaptive") == "not_eligible"
        if off_rule and feats is not None and feats.off_task == 1:
            self._off_task_prompts.add(draft.event_id)
            return None
        if not is_new:
            assert self.open is not None
            self.open.prompts.append(rec)
            self.open.review.extend(rec.review)
            self.open.event_ids.extend([draft.event_id, ev.event_id])
            return None
        d = None
        if self.open is not None:
            res = self._close(ev.t, "next_question")
            d = self._judge(res, "new_question", draft.event_id, new_rec=rec)
        self._open_cycle(draft, rec)
        assert self.open is not None
        self.open.event_ids.append(ev.event_id)
        return d

    def _judge(self, res: CycleResult, trigger: str, trigger_event_id: str,
               new_rec: Optional[PromptRec] = None) -> Decision:
        """v3-same-cycle：判定したサイクルの HS × RU（サイクルが終わるときに一度だけ）。"""
        self._opp_seq += 1
        group = self.group or "unknown"
        pol = self.cfg["policy"]
        cell, adaptive, why, held = choose_same_cycle(res, self.cfg)
        cap = pol.get("max_supports_per_task")
        if res.phase not in pol["support_enabled_phases"]:
            not_eligible = "support_disabled_phase"
        elif trigger in ("timeout", "aborted"):
            not_eligible = trigger
        elif group not in ("adaptive", "uniform"):
            not_eligible = "group_unset"
        elif cap is not None and self._shown_by_task.get(res.task_id, 0) >= cap:
            not_eligible = "cap_reached"
        else:
            not_eligible = None
        legacy = None
        if new_rec is not None:
            # 旧方式（HS(新しい質問)×RU(このサイクル)）ならどうしたか（比較用。判定には使わない）
            hs_n = classify_hs(new_rec.features, new_rec.parse_error, self.hs_rule)
            hf = None if new_rec.features is None else {k: getattr(new_rec.features, k) for k in ("h1", "h2", "h3", "h4")}
            scoped = [c for c in self.cycles if c.phase == res.phase]
            lc, ls, lw, li = choose_by_decision_state(hs_n.label, hf, None, res, scoped, self.cfg)
            legacy = {"decision_cell": lc, "support_type": ls, "reason": lw, "infeasible_support_type": li}
        else:
            # 提出・課題の移動・時間切れがきっかけの判定：旧方式には判定の機会がなかった
            legacy = {"decision_cell": None, "support_type": None, "reason": "no_opportunity",
                      "infeasible_support_type": None}
        base = dict(
            opportunity_id=f"o{self._opp_seq}", prompt_event_id=res.prompt_event_ids[0] if res.prompt_event_ids else "",
            cycle_id=res.cycle_id, t=res.end_t, group=group, phase_name=res.phase, cooldown=False,
            window_cycle_ids=[], window_states=[], candidate_cells=[], rule_version=self.rule_version,
            config_hash=self.cfg_hash, decision_rule="same_cycle", task_id=res.task_id,
            decision_cell=cell, hs_cycle=abbr(res.hs_cycle), ru_cycle=abbr(res.ru),
            hs_reason=res.hs_cycle_reason, trigger=trigger, trigger_event_id=trigger_event_id, legacy_shadow=legacy,
        )
        if not_eligible is not None:
            d = Decision(eligible=False, support_type=None, timing=None, reason=not_eligible, outcome="not_eligible",
                         **base)
        elif group == "uniform":
            # 判定状態によらず（保留でも）動作予測・検証（Trace-and-Predict）。適応群なら選んだ支援は shadow に残す
            d = Decision(eligible=True, support_type=UNIFORM_SUPPORT, timing="cycle_end", reason=UNIFORM_SUPPORT,
                         outcome="support", shadow_support_type=adaptive, **base)
        elif adaptive is not None:
            d = Decision(eligible=True, support_type=adaptive, timing="cycle_end", reason=why, outcome="support", **base)
        elif held is not None:
            d = Decision(eligible=True, support_type=None, timing=None, reason=why, outcome="infeasible",
                         infeasible_support_type=held, infeasible_reason=why, **base)
        else:
            d = Decision(eligible=True, support_type=None, timing=None, reason=why, outcome="no_intervention", **base)
        self.decisions.append(d)
        self._judged[res.cycle_id] = res
        self._last_judged = res.cycle_id
        return d

    def _on_prompt_sent(self, ev: Event, _s: bool):
        if self.open is not None and ev.payload.get("revised"):
            self.open.revised_prompt = ev.payload.get("text")
        return None

    def _on_ai_response(self, ev: Event, in_support: bool):
        if self.open is None:
            self._anomaly(ev, "response_without_cycle")
            return None
        if self.same_cycle and ev.payload.get("prompt_event_id") in self._off_task_prompts:
            return None          # off_task の質問への回答はサイクルに入れない
        if not in_support:
            text = ev.payload.get("text", "")
            self.open.responses.append((str(ev.payload.get("response_id", ev.event_id)), text))
            self._shown.append(ShownResponse(len(self._shown) + 1, self.open.cycle_id,
                                             str(ev.payload.get("response_id", ev.event_id)), text))
            oc = self.open
            if oc.lat_start_t is None and not oc.lat_wait_support and oc.response_latency_reason == "no_response":
                # v1.4：回答を読んだ時間の計測を始める（最初の回答。回答後型の支援があれば SUPPORT_END から測り直す）
                oc.lat_start_t = ev.t
                oc.lat_response_chars = len(text)
                oc.response_latency_reason = "no_action"
        return None

    def _lat_action(self, ev: Event) -> None:
        """v1.4：回答が編集可能になってから最初の操作（コピー・貼り付け・編集・実行）までの秒数。"""
        oc = self.open
        if oc is None or oc.lat_start_t is None:
            return
        if oc.lat_away_unknown:
            oc.response_latency, oc.response_latency_reason = None, "away_length_unknown"
        else:
            oc.response_latency = max(0.0, ev.t - oc.lat_start_t - oc.lat_away_s)
            oc.response_latency_reason = ""
        oc.lat_start_t = None

    def _lat_away(self, ev: Event, dur: Optional[float]) -> None:
        oc = self.open
        if oc is None or oc.lat_start_t is None:
            return
        if dur is None:
            oc.lat_away_unknown = True
        else:
            oc.lat_away_s += min(dur, max(0.0, ev.t - oc.lat_start_t))

    def _on_code_edit(self, ev: Event, in_support: bool):
        if not in_support:
            self._lat_action(ev)
        cid = self.open.cycle_id if self.open else ""
        origin: "str | list[str]" = edit_origin(ev.payload, cid)
        src = ev.payload.get("source") or {}
        ins = ev.payload.get("insert_text", "")
        if ev.payload.get("kind") == "paste" and src.get("type") == "editor":
            # エディタ内の貼り付け：コピー元の文字の由来を引き継ぐ（v1.2）
            origin = list(self._clip[1]) if self._clip is not None and self._clip[0] == ins else f"other@{cid or 'none'}"
        stamp: "int | list[int]" = len(self._shown)
        if ev.payload.get("kind") == "paste" and src.get("type") == "editor" and isinstance(origin, list) \
                and self._clip is not None:
            stamp = list(self._clip[2])
        if ev.payload.get("kind") == "typed" and ins:
            self._count_burst(ev, len(ins))
        off, dl = int(ev.payload.get("offset", -1)), int(ev.payload.get("delete_len", 0))
        changed = self.doc.text[off:off + dl] != ins if off >= 0 else True   # 中身の変わらない貼り直しは False
        res = self.doc.apply(off, dl, ins, origin, stamp)
        if not res.ok:
            self._anomaly(ev, "edit_failed:" + res.reason)
            if self.open:
                self.open.gap = True
                self.open.gap_reasons.append("edit_failed")
            return None
        if self.open is not None:
            if in_support:
                self.open.review.append("edit_during_support")
            else:
                self.open.edits.append(EditRec(ev.t, ev.payload.get("kind", "other"), origin, changed, len(ins)))
                if src.get("type") == "ai" and src.get("response_id") is not None:
                    self._used_blocks.add((str(src.get("response_id")), str(src.get("block_id", "0"))))
                elif src.get("type") == "ai_partial":
                    for _s, _e, rid, bid in src.get("spans") or []:
                        self._used_blocks.add((str(rid), str(bid)))
        if self._task_trace is not None and not in_support:
            self._task_trace.edits.append(EditRec(ev.t, ev.payload.get("kind", "other"), origin, changed, len(ins)))
        return None

    def _on_code_snapshot(self, ev: Event, _s: bool):
        text = ev.payload.get("text")
        if text is None:
            return None
        if text != self.doc.text:
            self._anomaly(ev, "snapshot_mismatch")
            self.doc.resync(text)
            if self.open is not None:
                self.open.gap = True
                self.open.gap_reasons.append("snapshot_mismatch")
        return None

    # ------------------------------------------------------------ v1.2 のイベント
    def _on_copy_in_editor(self, ev: Event, _s: bool):
        try:
            off, n = int(ev.payload["offset"]), int(ev.payload["length"])
        except (KeyError, TypeError, ValueError):
            return None
        if 0 <= off and off + n <= len(self.doc.chars):
            self._clip = (self.doc.text[off:off + n], self.doc.origins_for(off, off + n), self.doc.stamps[off:off + n])
        return None

    def _on_paste_blocked(self, ev: Event, _s: bool):
        if self.open is not None:
            self.open.blocked_pastes += 1
        return None

    def _on_focus_change(self, ev: Event, _s: bool):
        """離脱（タブ非表示またはフォーカス喪失）と復帰。長さは端末の単調時刻 client_t[ms] で測る。"""
        p = ev.payload
        page, ct = p.get("page_id"), p.get("client_t")
        if not isinstance(ct, (int, float)):
            return None
        if p.get("away"):
            if self._away is None:
                self._away = (page, float(ct))
            return None
        if self._away is None:
            return None
        start_page, start_ct = self._away
        self._away = None
        if self.open is None:
            return None
        self.open.away_count += 1
        if start_page != page:
            self.open.away_unknown += 1
            self._lat_away(ev, None)
            return None
        dur = max(0.0, (float(ct) - start_ct) / 1000.0)
        self.open.away_s += dur
        if not self._paused:      # 一時停止中の離脱は PAUSE_END の停止時間に含まれるので、二重に引かない
            self._lat_away(ev, dur)
        if dur >= self.cfg["thresholds"]["contam_min_away_s"]:
            self._burst = {"page": page, "start": float(ct), "chars": 0}
        return None

    def _count_burst(self, ev: Event, n: int) -> None:
        b = self._burst
        ct = ev.payload.get("client_t")
        if b is None or not isinstance(ct, (int, float)) or ev.payload.get("page_id") != b["page"]:
            return
        if float(ct) - b["start"] > self.cfg["thresholds"]["contam_burst_window_s"] * 1000.0:
            self._burst = None
            return
        b["chars"] += n
        if self.open is not None:
            self.open.burst_typed_max = max(self.open.burst_typed_max, b["chars"])

    def _on_client_gap(self, ev: Event, _s: bool):
        """連番の欠落（v1.2 §2）。そのサイクルの由来系特徴（C・I・E）は Unknown にする。"""
        if self.open is not None:
            self.open.gap = True
            self.open.gap_reasons.append("client_gap")
        if self._task_trace is not None:
            self._task_trace.gap = True
        self._anomaly(ev, "client_gap")
        return None

    def _on_session_resume(self, ev: Event, _s: bool):
        if self.open is not None:
            self.open.interruptions += 1
            try:
                gap = float(ev.payload.get("gap_s") or 0.0)
                self.open.interruption_s += gap
                self._lat_away(ev, gap)
            except (TypeError, ValueError):
                self._lat_away(ev, None)
        self._away = None
        self._burst = None
        text = ev.payload.get("text")
        if isinstance(text, str) and text != self.doc.text:
            self._anomaly(ev, "resume_text_mismatch")
            self.doc.resync(text)
            if self.open is not None:
                self.open.gap = True
                self.open.gap_reasons.append("resume_text_mismatch")
        return None

    def _on_pause_start(self, ev: Event, _s: bool):
        self._paused = True
        return None

    def _on_pause_end(self, ev: Event, _s: bool):
        """参加者の一時停止（2026-12-13）。中断と同じく interruptions・interruption_s に数え、
        回答後の最初の操作までの時間（response_latency）から停止時間を除く。判定規則には使わない。"""
        self._paused = False
        if self.open is not None:
            self.open.interruptions += 1
            try:
                dur = max(0.0, float(ev.payload.get("paused_s") or 0.0))
                self.open.interruption_s += dur
                self._lat_away(ev, dur)
            except (TypeError, ValueError):
                self._lat_away(ev, None)
        return None

    def _on_phase_end(self, ev: Event, _s: bool):
        d = None
        if self.open is not None:
            res = self._close(ev.t, "phase_end")
            if self.same_cycle:
                d = self._judge(res, "timeout" if ev.payload.get("reason") in ("timeout", "expired") else "aborted",
                                ev.event_id)
        return d

    def _on_compile(self, ev: Event, in_support: bool):
        if in_support:
            return None
        ok = bool(ev.payload.get("ok"))
        self._last_compile = (code_hash(self.doc.text), ok)
        if self.open is None:
            return None
        self._lat_action(ev)   # 実行ボタン（コンパイルに失敗すると RUN は記録されない）
        if not ok:
            self.open.compile_failures += 1   # v1.4：T_fix
        return None

    def _on_run(self, ev: Event, in_support: bool):
        if in_support:
            return None
        h = code_hash(self.doc.text)
        # v1.4：コンパイルに成功して実際に動いた実行か（サーバはコンパイル成功時だけ RUN を記録する）
        executed = ev.payload.get("compile_ok", True) is not False and self._last_compile != (h, False)
        rr = RunRec(ev.t, str(ev.payload.get("stdin", "")), h, ev.payload.get("exit_code"), executed)
        if self._task_trace is not None:
            self._task_trace.runs.append(rr)
        if self.open is None:
            return None
        self._lat_action(ev)
        self.open.runs.append(rr)
        return None

    def _on_copy_from_ai(self, ev: Event, in_support: bool):
        if not in_support and not ev.payload.get("blocked"):
            self._lat_action(ev)
        return None

    def _on_adopt_unchanged(self, ev: Event, in_support: bool):
        if self.open is not None and not in_support:
            self.open.adopt_unchanged += 1
        return None

    def _on_support_shown(self, ev: Event, _s: bool):
        self._support_active = True
        self._cooldown_pending = True
        key = ev.task_id or self.task_id or ""
        self._shown_by_task[key] = self._shown_by_task.get(key, 0) + 1
        if self.same_cycle:
            # 支援は判定したサイクルに対して出す（開いているサイクルには付けない）
            c = self._judged.get(ev.payload.get("cycle_id") or self._last_judged or "")
            if c is not None:
                c.intervened = True
                c.support_types.append(ev.payload.get("support_type", ""))
            return None
        if self.open is not None:
            self.open.intervened = True
            self.open.support_types.append(ev.payload.get("support_type", ""))
            oc = self.open
            if oc.lat_start_t is not None:   # 回答後型：支援の終了から測り直す
                oc.lat_start_t, oc.lat_wait_support, oc.lat_away_s, oc.lat_away_unknown = None, True, 0.0, False
        return None

    def _on_support_end(self, ev: Event, _s: bool):
        self._support_active = False
        if self.open is not None and self.open.lat_wait_support:
            self.open.lat_wait_support = False
            self.open.lat_start_t = ev.t
        return None

    # SUPPORT_RUN / SUPPORT_ANSWER / SUPPORT_HINT / SUPPORT_INFEASIBLE は状態に影響しない（ログとして保存されるのみ）。
    # COMPILE・COPY_FROM_AI は T_fix と response_latency（v1.4。どちらも判定規則には使わない）にだけ使う。

    # ------------------------------------------------------------ サイクル
    def _open_cycle(self, draft: Event, rec: PromptRec) -> None:
        self._cycle_seq += 1
        self._used_blocks = set()
        self.open = OpenCycle(
            cycle_id=f"c{self._cycle_seq}", task_id=draft.task_id, phase=self.phase or "",
            start_t=draft.t, start_doc=self.doc.copy(), prompts=[rec], last_activity_t=draft.t,
            review=list(rec.review),
        )
        self.open.event_ids.append(draft.event_id)

    def _close(self, t: float, reason: str) -> CycleResult:
        oc = self.open
        assert oc is not None
        first = oc.prompts[0]
        hs = classify_hs(first.features, first.parse_error, self.hs_rule)
        hs_first = hs.label
        tr = self._transcribe(oc)
        detail = []
        hs_cycle = None
        if self.same_cycle:
            # サイクルの HS：すべての質問（新しい質問・追加の質問）のうち最も深い段階（C > A > P）。保留は除く
            best = None
            for p in oc.prompts:
                ph = classify_hs(p.features, p.parse_error, self.hs_rule)
                f = p.features
                detail.append({"prompt_event_id": p.event_id, "role": "new" if p.is_new else "followup",
                               "hs": ph.label, "hs_reason": ph.reason, "hs_rule_no": ph.rule_no,
                               "h": None if f is None else {k: getattr(f, k) for k in ("h1", "h2", "h3", "h4")},
                               "is_followup": None if f is None else f.is_followup,
                               "followup_confidence": None if f is None else f.followup_confidence,
                               "asks_about_answer": None if f is None else f.asks_about_answer,
                               "spans": {} if f is None else f.spans, "review": list(p.review)})
                if ph.label is not None and (best is None or HS_RANK[ph.label] > HS_RANK[best.label]):
                    best = ph
            hs_cycle = best          # None＝すべての質問が保留
            used = set(self._used_blocks)
            if tr is not None:
                used |= {(str(m["response_id"]), str(m["block_id"])) for m in tr.matches}
            ru = compute_ru_cycle(oc, self.doc, self.cfg, self.analyzer, used)
        else:
            ru = compute_ru(oc, self.doc, self.cfg, self.analyzer)
        if tr is not None:
            ru.features["transcribed_tokens"] = tr.tokens
            ru.features["transcribed_chars"] = tr.chars
            ru.features["transcribe_matches"] = tr.matches
        if hs.label is None or ru.label == "Unknown":
            state = "Pending"
        else:
            state = f"{hs.label[0]}-{ru.label[0]}"
        review = list(oc.review) + list(ru.review)
        if hs.conflict:
            review.append("hs_conflict_h1_with_h3h4")
        # off_task：None＝不明（特徴抽出の失敗、または v1.5-dev.2 で根拠の箇所がない）。0 にしない
        off_task = None if first.features is None or first.features.off_task is None else bool(first.features.off_task)
        if first.features is not None and first.features.off_task_unknown_reason:
            review.append("off_task_" + first.features.off_task_unknown_reason.replace("_off_task", ""))
        unknown = list(ru.unknown_reasons)
        if hs.label is None:
            unknown.insert(0, "HS:" + hs.reason)
        th = self.cfg["thresholds"]
        aux = {
            "blocked_pastes": oc.blocked_pastes, "away_count": oc.away_count, "away_s": round(oc.away_s, 1),
            "away_unknown": oc.away_unknown, "burst_typed_max": oc.burst_typed_max,
            "interruptions": oc.interruptions, "interruption_s": round(oc.interruption_s, 1),
            "gap_reasons": list(oc.gap_reasons),
        }
        # v1.4：回答を読んだ時間（補助特徴。判定規則には使わない）
        lat = oc.response_latency
        aux["response_latency"] = None if lat is None else round(lat, 1)
        aux["response_latency_per_100chars"] = (None if lat is None or oc.lat_response_chars == 0
                                                else round(lat / (oc.lat_response_chars / 100.0), 2))
        aux["response_latency_reason"] = oc.response_latency_reason
        aux["contamination_suspected"] = (oc.blocked_pastes >= th["contam_blocked_pastes_min"]
                                          or oc.burst_typed_max >= th["contam_burst_chars"])
        ru.features.update(aux)
        res = CycleResult(
            cycle_id=oc.cycle_id, task_id=oc.task_id, phase=oc.phase, start_t=oc.start_t, end_t=t,
            close_reason=reason, prompt_event_ids=[p.event_id for p in oc.prompts],
            hs=hs.label, hs_reason=hs.reason, hs_conflict=hs.conflict,
            hs_features=None if first.features is None else {
                k: getattr(first.features, k) for k in ("h1", "h2", "h3", "h4", "off_task")},
            ru=ru.label, ru_reason=ru.reason, ru_basis=ru.basis, features=ru.features,
            unknown_reasons=unknown, state=state, intervened=oc.intervened,
            support_types=oc.support_types, off_task=off_task, idle_gaps=oc.idle_gaps,
            review=review, event_ids=oc.event_ids, rule_version=self.rule_version, config_hash=self.cfg_hash,
            prompts_detail=detail, response_ids=[rid for rid, _ in oc.responses], hs_first=hs_first,
            hs_cycle=None if hs_cycle is None else hs_cycle.label,
            hs_cycle_reason="" if hs_cycle is None else hs_cycle.reason,
        )
        self.cycles.append(res)
        if oc.intervened:
            self._last_intervened_idx = len(self.cycles) - 1
        self.open = None
        self._used_blocks = set()
        return res

    def _transcribe(self, oc: OpenCycle) -> Optional[TranscribeResult]:
        """v1.5-dev.3：写し入力の検出（設定 transcribe がない版では行わない）。"""
        tcfg = self.cfg.get("transcribe")
        if not tcfg or not tcfg.get("enabled"):
            return None
        back = int(tcfg["cycles_back"])
        ids = [c.cycle_id for c in self.cycles[-back:]] if back > 0 else []
        ids.append(oc.cycle_id)
        return detect_transcription(self.doc, oc.cycle_id, recent_shown(self._shown, ids), self._starter, tcfg)

    # ------------------------------------------------------------ 介入判断
    def _scope_cycles(self) -> list[CycleResult]:
        scope = self.cfg["policy"]["window_scope"]
        key = (lambda c: c.phase == self.phase) if scope == "phase" else (lambda c: c.task_id == self.task_id)
        return [c for c in self.cycles if key(c)]

    def _window(self) -> tuple[list[CycleResult], dict[str, list[CycleResult]]]:
        scoped = self._scope_cycles()
        if self.cfg["policy"]["window_rule"] == "after_last_intervention" and self._last_intervened_idx >= 0:
            last = self.cycles[self._last_intervened_idx]
            if last in scoped:
                scoped = scoped[scoped.index(last) + 1:]
        usable = [c for c in scoped if not c.intervened]
        history = {c.cycle_id: [h for h in scoped if h.end_t <= c.start_t] for c in usable}
        return usable[-2:], history

    def _decide_hs_ru(self, draft: Event, t: float, rec: PromptRec, followup: bool) -> Decision:
        """v1.5：判定状態＝HS(n)×RU(n−1)（仕様 v1.5 §5）。前回のサイクル状態が候補かどうかは使わない。"""
        self._opp_seq += 1
        oc = self.open
        assert oc is not None
        group = self.group or "unknown"
        pol = self.cfg["policy"]
        scoped = [c for c in self.cycles if c.phase == self.phase]     # 同じフェーズ（課題はまたいでよい）
        prev = scoped[-1] if scoped else None
        prev_source = None if prev is None else "same_phase"
        # v1.5-dev.5・dev.6：同じフェーズに完了サイクルがなければ、設定した前のフェーズ（練習 intro → 主課題 main）の
        # 最後のサイクルを n−1 として使う。v1.5-dev.7 では設定が空なので行わない（dev.5・dev.6 の記録の再生用に残す）
        src_phase = (pol.get("prev_cycle_carryover") or {}).get(self.phase or "")
        if prev is None and src_phase and not followup:
            scoped = [c for c in self.cycles if c.phase == src_phase]
            prev = scoped[-1] if scoped else None
            prev_source = None if prev is None else "practice_carryover"
        hs = classify_hs(rec.features, rec.parse_error, self.hs_rule)
        base = dict(
            opportunity_id=f"o{self._opp_seq}", prompt_event_id=draft.event_id, cycle_id=oc.cycle_id, t=t,
            group=group, phase_name=self.phase or "", cooldown=False, window_cycle_ids=[], window_states=[],
            candidate_cells=[], rule_version=self.rule_version, config_hash=self.cfg_hash,
            decision_rule=self.decision_rule, task_id=draft.task_id,
            prev_cycle_id=None if prev is None else prev.cycle_id,
            hs_now=abbr(hs.label), ru_prev=None if prev is None else abbr(prev.ru),
            prev_cycle_cell=None if prev is None else prev.state,
            prev_cycle_source=prev_source,
            prev_supported=None if prev is None else int(prev.intervened),
            hs_reason=hs.reason, hs_rule_no=hs.rule_no,
            hs_features=None if rec.features is None else {k: getattr(rec.features, k) for k in ("h1", "h2", "h3", "h4")},
        )
        cap = pol.get("max_supports_per_task")
        # v1.5-dev.5：n−1 で支援を出しても除外しない（キーがない設定＝dev.4 までは除外する）
        skip_prev = pol.get("exclude_prev_intervened", True)
        # off_task：不明（None）は off_task ではないとして扱う（v1.5-dev.2）
        off = None if rec.features is None or rec.features.off_task is None else bool(rec.features.off_task)
        # v1.5-dev.2："not_eligible" は off_task を手順1で扱う（両群）。キーがない設定（dev.1）は手順2で適応群だけ
        off_not_eligible = pol.get("off_task_rule", "hold_adaptive") == "not_eligible"
        # 手順1：判定機会があるか（両群で同じ）
        if followup:
            not_eligible = "followup"
        elif self.phase not in pol["support_enabled_phases"]:
            not_eligible = "support_disabled_phase"
        elif group not in ("adaptive", "uniform"):
            not_eligible = "group_unset"
        elif off_not_eligible and off:
            not_eligible = "off_task"
        elif prev is None:
            not_eligible = "first_in_phase"
        elif skip_prev and prev.intervened:
            not_eligible = "prev_intervened"
        elif cap is not None and self._shown_by_task.get(draft.task_id, 0) >= cap:
            not_eligible = "cap_reached"
        else:
            not_eligible = None
        if prev is not None and not followup:
            hs_feats = None if rec.features is None else {k: getattr(rec.features, k) for k in ("h1", "h2", "h3", "h4")}
            cell, adaptive, why, infeasible = choose_by_decision_state(
                hs.label, hs_feats, None if off_not_eligible else off, prev, scoped, self.cfg)
            base["decision_cell"] = cell
        else:
            adaptive, why, infeasible = None, "", None
        if not_eligible is not None:
            d = Decision(eligible=False, support_type=None, timing=None, reason=not_eligible,
                         outcome="not_eligible", **base)
        elif group == "uniform":
            # 状態に関係なく毎回 Trace-and-Predict（回答後）。適応群なら選ばれた支援は shadow として記録だけする
            d = Decision(eligible=True, support_type=UNIFORM_SUPPORT, timing="post_response", reason="uniform",
                         outcome="support", shadow_support_type=adaptive, **base)
        elif infeasible is not None:
            d = Decision(eligible=True, support_type=None, timing=None, reason=why, outcome="infeasible",
                         infeasible_support_type=infeasible, infeasible_reason="condition_unmet", **base)
        elif adaptive is not None:
            d = Decision(eligible=True, support_type=adaptive,
                         timing="pre_send" if adaptive in PRE_SEND else "post_response",
                         reason=why, outcome="support", **base)
        else:
            d = Decision(eligible=True, support_type=None, timing=None, reason=why, outcome="no_intervention", **base)
        self.decisions.append(d)
        return d

    def _decide(self, draft: Event, t: float) -> Decision:
        """v1.4 までの規則（window2_cooldown）：介入していない直近2サイクルの窓＋クールダウン。再生比較用。"""
        self._opp_seq += 1
        oc = self.open
        assert oc is not None
        group = self.group or "unknown"
        enabled = self.phase in self.cfg["policy"]["support_enabled_phases"]
        window, history = self._window()
        base = dict(
            opportunity_id=f"o{self._opp_seq}", prompt_event_id=draft.event_id, cycle_id=oc.cycle_id, t=t,
            group=group, phase_name=self.phase or "", window_cycle_ids=[c.cycle_id for c in window],
            window_states=[c.state for c in window], rule_version=self.rule_version, config_hash=self.cfg_hash,
            task_id=draft.task_id,
        )
        if not enabled:
            d = Decision(eligible=False, cooldown=False, support_type=None, timing=None,
                         reason="support_disabled_phase", candidate_cells=[], **base)
        elif group not in ("adaptive", "uniform"):
            d = Decision(eligible=False, cooldown=False, support_type=None, timing=None,
                         reason="group_unset", candidate_cells=[], **base)
        elif len(window) < 2:
            d = Decision(eligible=False, cooldown=False, support_type=None, timing=None,
                         reason=f"insufficient_cycles({len(window)})", candidate_cells=[], **base)
        elif self._cooldown_pending:
            self._cooldown_pending = False
            d = Decision(eligible=True, cooldown=True, support_type=None, timing=None,
                         reason="cooldown", candidate_cells=[], **base)
        else:
            support, why, cells = choose(group, window, history, self.cfg)
            timing = None if support is None else ("pre_send" if support in PRE_SEND else "post_response")
            d = Decision(eligible=True, cooldown=False, support_type=support, timing=timing,
                         reason=why, candidate_cells=cells, **base)
        d.outcome = "support" if d.support_type else ("no_intervention" if d.eligible else "not_eligible")
        self.decisions.append(d)
        return d

    def _anomaly(self, ev: Event, kind: str) -> None:
        self.anomalies.append({"event_id": ev.event_id, "type": ev.type, "t": ev.t, "anomaly": kind})


def replay(events: Iterable[Event], cfg: Optional[dict] = None, analyzer=None) -> Engine:
    eng = Engine(cfg, analyzer)
    last_t = None
    for ev in ordered(events):
        eng.ingest(ev)
        last_t = ev.t
    eng.finish(last_t)
    return eng
