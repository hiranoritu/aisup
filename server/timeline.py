"""参加者ごとの時系列（管理画面の閲覧用・読み取り専用。2026-12-01）。

質問・AI 回答・編集・実行・判定・支援を時刻順に並べ、サイクルごとに特徴量・当てはまった規則・保留の理由を付ける。
判定は保存済みイベントの再生で作り（LLM は呼ばない）、保存済みの介入判断（DECISION）と一致するかを確かめて返す。
学習者の書いた文字列はそのまま返す（画面側で textContent として表示する）。
"""
from __future__ import annotations

from typing import Any, Optional

from engine.core import Engine, replay
from engine.events import Event
from engine.hs import HS_RULE_V2

TEXT_MAX = 4000      # 1 項目に載せる文字列の上限（AI 回答・コードなど）


def _clip(s: Any, n: int = TEXT_MAX) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + f"…（残り {len(s) - n} 文字）"


# ======================================================================== 規則の説明
def _k_ge(v, x):
    return None if v is None else v >= x


def _k_lt(v, x):
    return None if v is None else v < x


def _k_eq1(v):
    return None if v is None else v == 1


def _k_and(*xs):
    if any(x is False for x in xs):
        return False
    return None if any(x is None for x in xs) else True


def _k_or(*xs):
    if any(x is True for x in xs):
        return True
    return None if any(x is None for x in xs) else False


def ru_rules(features: dict[str, Any], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """RU の決定規則（仕様 §4。上から順に評価）を、このサイクルの特徴量で評価した表。
    値は True（当てはまる）/ False / None（特徴量が Unknown で決まらない）。実際の判定はエンジンの結果（ru・ru_reason）。"""
    th = cfg["thresholds"]
    d_rule = cfg.get("D_rule", "D")
    t_rule = cfg.get("T_rule", "T")
    f = features
    D, T = f.get(d_rule), f.get(t_rule)
    r1 = _k_and(_k_eq1(f.get("E")), _k_or(_k_ge(T, th["T_min"]), _k_eq1(f.get("I"))))
    r2 = _k_or(_k_ge(D, th["D_active"]), _k_eq1(f.get("S")), _k_eq1(f.get("Q")))
    r3 = _k_or(_k_and(_k_ge(f.get("C"), th["C_passive"]), _k_lt(D, th["D_active"])), (f.get("adopt_unchanged") or 0) > 0)
    return [
        {"rule": "rule1", "result": "Constructive", "holds": r1,
         "text": f"E==1 AND ({t_rule}>={th['T_min']} OR I==1)",
         "values": {"E": f.get("E"), t_rule: T, "I": f.get("I")}},
        {"rule": "rule2", "result": "Active", "holds": r2,
         "text": f"{d_rule}>={th['D_active']} OR S==1 OR Q==1",
         "values": {d_rule: D, "S": f.get("S"), "Q": f.get("Q")}},
        {"rule": "rule3", "result": "Passive", "holds": r3,
         "text": f"(C>={th['C_passive']} AND {d_rule}<{th['D_active']}) OR 無変更採用",
         "values": {"C": f.get("C"), d_rule: D, "adopt_unchanged": f.get("adopt_unchanged")}},
        {"rule": "rule4", "result": "Unknown", "holds": None, "text": "それ以外（証拠が足りない）", "values": {}},
    ]


HS_RULES = [   # v1（v1.5-dev.5 まで）
    {"reason": "h3_or_h4", "result": "Constructive", "text": "h3==1 OR h4==1"},
    {"reason": "h2", "result": "Active", "text": "それ以外で h2==1"},
    {"reason": "none_of_h2_h3_h4", "result": "Passive", "text": "それ以外"},
]
HS_RULES_V2 = [   # v1.5-dev.6（engine/hs.py の HS_RULE_V2。規則1の保留は表に出さない）
    {"reason": reason, "result": label, "text": text} for _, reason, label, text in HS_RULE_V2 if label
]

RU_REASON_TEXT = {
    "rule1": "規則1に当てはまった", "rule1_undetermined": "規則1が特徴量の Unknown で決まらない",
    "rule2": "規則2に当てはまった", "rule2_undetermined": "規則2が特徴量の Unknown で決まらない",
    "rule3": "規則3に当てはまった", "rule4_insufficient_evidence": "どの規則にも当てはまらない（証拠が足りない）",
}


def pending_reasons(c: dict[str, Any]) -> list[str]:
    """状態が Pending（保留）になった理由。HS・RU のどちらが Unknown で、なぜか。"""
    out = []
    if c.get("hs") in (None, "Unknown"):
        out.append(f"HS が Unknown：{c.get('hs_reason')}")
    if c.get("ru") == "Unknown":
        out.append(f"RU が Unknown：{RU_REASON_TEXT.get(c.get('ru_reason'), c.get('ru_reason'))}")
    if out and c.get("unknown_reasons"):
        out.append("Unknown の特徴量：" + "、".join(c["unknown_reasons"]))
    return out


def cycle_view(c: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    f = c.get("features") or {}
    return {
        "cycle_id": c["cycle_id"], "task_id": c["task_id"], "phase": c["phase"], "start_t": c["start_t"],
        "end_t": c["end_t"], "close_reason": c["close_reason"], "state": c["state"],
        "hs": c["hs"], "hs_reason": c["hs_reason"], "hs_conflict": c["hs_conflict"], "hs_features": c["hs_features"],
        "hs_rules": HS_RULES_V2 if cfg.get("hs_rule") == "v2" else HS_RULES,
        "ru": c["ru"], "ru_reason": c["ru_reason"], "ru_reason_text": RU_REASON_TEXT.get(c["ru_reason"], c["ru_reason"]),
        "ru_basis": c["ru_basis"], "ru_rules": ru_rules(f, cfg),
        "features": f, "unknown_reasons": c["unknown_reasons"], "review": c["review"],
        "pending_reasons": pending_reasons(c) if c["state"] == "Pending" else [],
        "intervened": c["intervened"], "support_types": c["support_types"], "off_task": c["off_task"],
        "event_ids": c["event_ids"], "prompt_event_ids": c["prompt_event_ids"],
    }


# ======================================================================== 時系列の項目
def _item(e: Event, kind: str, title: str, detail: str = "", **extra) -> dict[str, Any]:
    return {"t": e.t, "event_id": e.event_id, "type": e.type, "kind": kind, "task_id": e.task_id,
            "in_support": e.in_support, "title": title, "detail": detail, **extra}


def timeline_items(evs: list[Event]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    typing: Optional[dict[str, Any]] = None      # 連続する打鍵をまとめる

    def flush_typing():
        nonlocal typing
        if typing is not None:
            items.append(typing)
            typing = None

    for e in evs:
        p = e.payload
        t = e.type
        if t == "CODE_EDIT" and p.get("kind") in ("typed", "undo", "redo", "other"):
            ins, dl = len(p.get("insert_text") or ""), int(p.get("delete_len") or 0)
            if typing is None or typing["task_id"] != e.task_id or typing["in_support"] != e.in_support:
                flush_typing()
                typing = _item(e, "edit", "", "", event_ids=[], n=0, inserted=0, deleted=0)
            typing["event_ids"].append(e.event_id)
            typing["n"] += 1
            typing["inserted"] += ins
            typing["deleted"] += dl
            typing["t_end"] = e.t
            typing["title"] = f"編集（打鍵など {typing['n']} 回・+{typing['inserted']} / −{typing['deleted']} 文字）"
            continue
        if t in ("CODE_SNAPSHOT", "LLM_CALL", "CLIENT_INFO", "COPY_IN_EDITOR", "TEST_ANSWER", "QUESTIONNAIRE_ANSWER",
                 "PROMPT_FEATURES_SHADOW", "PROMPT_FEATURES_REVISED"):
            continue      # 時系列には出さない（判定の材料にならない、または別の表で見るもの）
        flush_typing()
        if t == "CODE_EDIT":   # 貼り付け
            src = p.get("source") or {}
            where = {"ai": f"AI 回答 {src.get('response_id')} から", "editor": "エディタ内から",
                     "external": "外部から（遮断をすり抜けた）"}.get(src.get("type"), "由来不明")
            items.append(_item(e, "edit", f"貼り付け（{where}・{len(p.get('insert_text') or '')} 文字）",
                               _clip(p.get("insert_text")), event_ids=[e.event_id]))
        elif t == "PROMPT_DRAFT_SUBMIT":
            items.append(_item(e, "question", "質問", _clip(p.get("text"))))
        elif t == "PROMPT_FEATURES":
            f = p.get("features") or {}
            keys = ("h1", "h2", "h3", "h4", "is_followup", "asks_about_answer", "off_task")
            title = "質問の特徴 " + (" ".join(f"{k}={f.get(k)}" for k in keys) if p.get("ok") else f"（抽出失敗：{p.get('error')}）")
            items.append(_item(e, "judge", title, _clip(str(f.get("spans") or ""))))
        elif t == "PROMPT_SENT" and p.get("revised"):
            items.append(_item(e, "support", "書き換えた文面で送信", _clip(p.get("text"))))
        elif t == "AI_RESPONSE":
            items.append(_item(e, "ai", f"AI 回答 {p.get('response_id')}", _clip(p.get("text"))))
        elif t == "AI_ERROR":
            items.append(_item(e, "ai", "AI の応答に失敗", _clip(p.get("error"))))
        elif t == "COPY_FROM_AI":
            items.append(_item(e, "edit", f"AI 回答 {p.get('response_id')} からコピー" + ("（支援中のため遮断）" if p.get("blocked") else ""),
                               _clip(p.get("text"))))
        elif t == "COMPILE":
            if not p.get("ok"):
                items.append(_item(e, "run", "コンパイルエラー", _clip(p.get("diagnostics"))))
        elif t == "RUN":
            status = "時間切れ" if p.get("timed_out") else ("メモリの誤り" if p.get("sanitizer") else f"終了コード {p.get('exit_code')}")
            items.append(_item(e, "run", f"実行（{status}）",
                               "標準入力:\n" + _clip(p.get("stdin"), 500) + "\n出力:\n" + _clip(p.get("stdout"), 1500)
                               + ("\nエラー出力:\n" + _clip(p.get("stderr"), 800) if p.get("stderr") else "")))
        elif t == "TASK_SUBMIT":
            res = p.get("results") or []
            items.append(_item(e, "task", f"提出（{'合格' if p.get('passed') else '不合格'}・{sum(1 for r in res if r.get('pass'))}/{len(res)}）"))
        elif t in ("TASK_START", "TASK_END"):
            items.append(_item(e, "task", ("課題開始 " if t == "TASK_START" else f"課題終了（{p.get('reason')}） ") + e.task_id))
        elif t in ("PHASE_START", "PHASE_END"):
            items.append(_item(e, "phase", ("フェーズ開始 " if t == "PHASE_START" else f"フェーズ終了（{p.get('reason')}） ") + str(p.get("phase"))))
        elif t == "DECISION":
            st = p.get("support_type") or "非介入"
            if p.get("decision_rule") == "same_cycle":
                # v3-same-cycle：判定したサイクルの HS × RU（サイクルが終わるときに一度だけ）
                trig = {"new_question": "新しい質問", "submission": "提出", "task_end": "次の課題へ", "timeout": "時間切れ",
                        "aborted": "中断"}.get(p.get("trigger"), p.get("trigger"))
                detail = (f"判定（{trig}）：サイクル {p.get('cycle_id')} の HS={p.get('hs_cycle')} × RU={p.get('ru_cycle')}"
                          f" → {p.get('decision_cell') or '—'}・理由 {p.get('reason')}・結果 {p.get('outcome')}")
                if p.get("shadow_support_type"):
                    detail += f"・適応群なら {p['shadow_support_type']}"
                if p.get("legacy_shadow"):
                    ls = p["legacy_shadow"]
                    detail += f"・旧方式なら {ls.get('decision_cell')} → {ls.get('support_type') or ls.get('reason')}"
            elif p.get("decision_rule") == "hs_now_ru_prev":
                # v1.5：判定状態＝HS(n)×RU(n−1)。前回のサイクル状態は参考（判定には使わない）
                detail = (f"判定状態 {p.get('decision_cell') or '—'}（HS(n)={p.get('hs_now')} × "
                          f"RU({p.get('prev_cycle_id') or 'なし'}"
                          f"{'・練習から' if p.get('prev_cycle_source') == 'practice_carryover' else ''})"
                          f"={p.get('ru_prev') or '—'}）"
                          f"・前回のサイクル状態 {p.get('prev_cycle_cell') or '—'}・結果 {p.get('outcome')}")
                if p.get("shadow_support_type"):
                    detail += f"・適応群なら {p['shadow_support_type']}"
                if p.get("infeasible_support_type"):
                    detail += f"・{p['infeasible_support_type']} は条件を満たさず実施不能"
            else:
                detail = f"判定窓 {p.get('window_cycle_ids')} → {p.get('window_states')}"
            items.append(_item(e, "judge", f"介入判断：{st}（{p.get('reason')}）", detail, cycle_ref=p.get("cycle_id")))
        elif t == "SUPPORT_SHOWN":
            pub = p.get("public") or {}
            items.append(_item(e, "support", f"支援を提示：{p.get('support_type')}（{p.get('timing')}）",
                               _clip(pub.get("question") or pub.get("original_text") or "")))
        elif t == "SUPPORT_INFEASIBLE":
            items.append(_item(e, "support", f"支援を出せなかった：{p.get('support_type')}（{p.get('reason')}）"))
        elif t == "SUPPORT_ANSWER":
            res = p.get("result") or {}
            mark = "" if res.get("correct") is None else ("・正解" if res.get("correct") else "・不正解")
            items.append(_item(e, "support", f"支援への回答（{p.get('attempt')} 回目{mark}）", _clip(str(p.get("answer")), 1500)))
        elif t == "SUPPORT_HINT":
            items.append(_item(e, "support", "ヒントを見た", _clip(p.get("hint"))))
        elif t == "SUPPORT_RUN":
            items.append(_item(e, "support", "支援の中で実行"))
        elif t == "SUPPORT_RATING":
            items.append(_item(e, "support", f"必要性の評価：{p.get('rating')}（{p.get('rating_label')}）"))
        elif t == "SUPPORT_END":
            items.append(_item(e, "support", f"支援の終了（{p.get('reason')}）"))
        elif t == "FOCUS_CHANGE":
            items.append(_item(e, "away", "タブを離れた" if p.get("away") else "タブに戻った"))
        elif t == "PASTE_BLOCKED":
            items.append(_item(e, "away", f"外部からの貼り付けを遮断（{p.get('length')} 文字）"))
        elif t == "SESSION_RESUME":
            items.append(_item(e, "away", f"再開（中断 {p.get('gap_s')} 秒）"))
        elif t == "PAUSE_START":
            items.append(_item(e, "away", f"一時停止（フェーズの残り {p.get('remaining_s')} 秒）"))
        elif t == "PAUSE_END":
            by = {"participant": "参加者が再開", "limit": "停止の合計が上限に達して自動で再開",
                  "phase_end": "フェーズの終了", "stopped": "参加の停止", "expired": "期限切れ"}.get(p.get("by"), p.get("by"))
            items.append(_item(e, "away", f"一時停止の終了（{p.get('paused_s')} 秒。{by}）"))
        elif t == "CLIENT_GAP":
            items.append(_item(e, "away", f"記録の欠落（連番 {p.get('from_seq')}〜{p.get('to_seq')}）"))
        elif t == "MATERIAL_VIEW":
            items.append(_item(e, "material", f"教材 {p.get('material_id')} を{'開いた' if p.get('action') == 'open' else '閉じた'}"))
        elif t in ("SESSION_START", "SESSION_END", "CONSENT", "ENV_CHECK", "ELIGIBILITY", "FORM_SUBMIT",
                   "LIMIT_REACHED", "PARTICIPANT_STOPPED", "SESSION_EXPIRED", "SANDBOX_ERROR"):
            items.append(_item(e, "phase", t, _clip(str({k: v for k, v in p.items() if k not in ("phases", "timing")}), 600)))
    flush_typing()
    return items


# ======================================================================== まとめ
SERVER_ONLY = ("ru_finalize_ms",)


def compare_decisions(eng: Engine, evs: list[Event]) -> dict[str, Any]:
    """再生した介入判断と、保存済みの DECISION イベントを比べる。"""
    # ru_finalize_ms はサーバが測った時間なので再生では出ない（比較から外す）
    stored = [{k: v for k, v in e.payload.items() if k not in SERVER_ONLY} for e in evs if e.type == "DECISION"]
    replayed = [{k: v for k, v in d.to_dict().items() if k not in SERVER_ONLY} for d in eng.decisions]
    mism = []
    for i in range(max(len(stored), len(replayed))):
        a = stored[i] if i < len(stored) else None
        b = replayed[i] if i < len(replayed) else None
        if a != b:
            keys = sorted(k for k in set(a or {}) | set(b or {}) if (a or {}).get(k) != (b or {}).get(k))
            mism.append({"index": i, "opportunity_id": (a or b or {}).get("opportunity_id"), "fields": keys})
    return {"stored": len(stored), "replayed": len(replayed), "matches": not mism, "mismatches": mism}


def build_timeline(pid: str, group: str, evs: list[Event], engine_cfg: dict[str, Any]) -> dict[str, Any]:
    eng = replay(evs, engine_cfg)
    cycles = [cycle_view(c.to_dict(), engine_cfg) for c in eng.cycles]
    cycle_of: dict[str, str] = {}
    for c in cycles:
        for eid in c["event_ids"]:
            cycle_of.setdefault(eid, c["cycle_id"])
    items = timeline_items(evs)
    for it in items:
        ids = it.get("event_ids") or [it["event_id"]]
        it["cycle_id"] = next((cycle_of[i] for i in ids if i in cycle_of), None) or it.get("cycle_ref")
    # サイクルの判定（閉じた時点）を時系列に差し込む
    for c in cycles:
        items.append({"t": c["end_t"], "event_id": f"close:{c['cycle_id']}", "type": "CYCLE_CLOSE", "kind": "judge",
                      "task_id": c["task_id"], "in_support": False, "cycle_id": c["cycle_id"],
                      "title": f"サイクル {c['cycle_id']} の判定：{c['state']}（HS={c['hs']}・RU={c['ru']}）",
                      "detail": "保留の理由：" + " / ".join(c["pending_reasons"]) if c["pending_reasons"]
                      else f"RU の根拠：{'+'.join(c['ru_basis']) or '-'}（{c['ru_reason_text']}）"})
    order = {e.event_id: i for i, e in enumerate(evs)}
    items.sort(key=lambda it: (it["t"], order.get(it["event_id"], len(order))))
    open_cycle = None
    if eng.open is not None:
        open_cycle = {"cycle_id": eng.open.cycle_id, "intervened": eng.open.intervened}
    return {"participant_id": pid, "group": group, "rule_version": eng.rule_version, "config_hash": eng.cfg_hash,
            "cycles": cycles, "items": items, "open_cycle": open_cycle, "anomalies": eng.anomalies,
            "consistency": compare_decisions(eng, evs)}
