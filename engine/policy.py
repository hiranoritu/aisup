"""介入ポリシー（仕様 §5, §6, §7）。"""
from __future__ import annotations

from typing import Optional

from .models import CycleResult

SUPPORT_FOR_CELL = {
    "P-P": "decompose",          # 問題の分解
    "P-A": "clarify_question",   # 質問の具体化（送信前）
    "A-P": "self_explain",       # 自己説明
    "C-P": "predict_verify",     # 動作予測・検証
    "C-A": "apply_variation",    # 自力応用
}
UNIFORM_SUPPORT = "trace_predict"   # 一律群の Trace-and-Predict
PRE_SEND = {"clarify_question"}


def candidate_cell(c: CycleResult, history: list[CycleResult], cfg: dict) -> tuple[Optional[str], str]:
    """このサイクルが候補か。(候補セル or None, 理由)。

    history は同じ判定範囲で c より前に完了したサイクル（C-A の判定に使う）。
    """
    pol = cfg["policy"]
    th = cfg["thresholds"]
    if c.state == "Pending":
        return None, "pending"
    if c.off_task:
        return None, "off_task"
    if pol.get("contamination_policy") == "hold" and c.features.get("contamination_suspected"):
        return None, "contamination"   # §13-9 案B：学習目標外とみなして保留
    if c.state in ("P-P", "A-P", "C-P"):
        return c.state, "candidate"
    if c.state == "P-A":
        if not pol["enable_PA"]:
            return None, "PA_disabled"
        f = c.hs_features or {}
        clear_mod = any(b in ("D", "D_adapt", "S") for b in c.ru_basis) and not any(
            r.startswith("active_by_rename_only") for r in c.review)
        if f.get("h2") == 0 and clear_mod:
            return "P-A", "conditional_candidate"
        return None, "PA_condition_unmet"
    if c.state == "C-A":
        if not pol["enable_CA"]:
            return None, "CA_disabled"
        # 暫定述語：AI利用後の編集あり（D/S）、検証的な転移なし（E==0 確定）、
        # 現在の判定範囲で自力適用（I==1）が一度も観察されていない
        edited = any(b in ("D", "D_adapt", "S") for b in c.ru_basis)
        no_verify = c.features.get("E") == 0
        self_applied_seen = any(h.features.get("I") == 1 for h in history + [c])
        if edited and no_verify and not self_applied_seen:
            return "C-A", "conditional_candidate"
        return None, "CA_condition_unmet"
    return None, "non_intervention_cell"


def choose(group: str, window: list[CycleResult], history_before: dict[str, list[CycleResult]],
           cfg: dict) -> tuple[Optional[str], str, list[Optional[str]]]:
    """適格・非クールダウンの機会で、支援の種類を決める。"""
    if group == "uniform":
        return UNIFORM_SUPPORT, "uniform_policy", []
    cells: list[Optional[str]] = []
    reasons: list[str] = []
    for c in window:
        cell, why = candidate_cell(c, history_before[c.cycle_id], cfg)
        cells.append(cell)
        reasons.append(why)
    if any(r == "pending" for r in reasons):
        return None, "hold_pending", cells
    if any(r == "off_task" for r in reasons):
        return None, "hold_off_task", cells
    if any(r == "contamination" for r in reasons):
        return None, "hold_contamination", cells
    if all(cells):
        return SUPPORT_FOR_CELL[cells[-1]], f"two_candidates_latest={cells[-1]}", cells
    return None, "not_two_candidates:" + ",".join(reasons), cells


# ---------------------------------------------------------------- v1.5：判定状態 HS(n)×RU(n−1)
ABBR = {"Passive": "P", "Active": "A", "Constructive": "C"}


def abbr(label: Optional[str]) -> str:
    return ABBR.get(label or "", "Unknown")


def choose_by_decision_state(hs_now: Optional[str], hs_features: Optional[dict], off_task: Optional[bool],
                             prev: CycleResult, history: list[CycleResult],
                             cfg: dict) -> tuple[str, Optional[str], str, Optional[str]]:
    """適応群の支援の選択（仕様 v1.5 §5 手順2〜4）。

    hs_now：質問 n の HS（None＝Unknown）。prev：直前の完了サイクル n−1。
    history：同じフェーズで n−1 以前に完了したサイクル（n−1 を含む。C-A の条件に使う）。
    戻り値：(判定状態, 支援 or None, 理由, 条件を満たさず実施不能にした支援 or None)。
    理由：candidate / pending_hs / pending_ru / off_task / contamination / non_candidate。
    """
    pol = cfg["policy"]
    h, r = abbr(hs_now), abbr(prev.ru)
    cell = "Pending" if "Unknown" in (h, r) else f"{h}-{r}"
    if h == "Unknown":
        return cell, None, "pending_hs", None
    if r == "Unknown":
        return cell, None, "pending_ru", None
    if off_task:
        return cell, None, "off_task", None
    if pol.get("contamination_policy") == "hold" and prev.features.get("contamination_suspected"):
        return cell, None, "contamination", None
    if cell not in SUPPORT_FOR_CELL:
        return cell, None, "non_candidate", None
    support = SUPPORT_FOR_CELL[cell]
    if cell == "P-A":
        if not pol["enable_PA"]:
            return cell, None, "non_candidate", None
        # 条件：n−1 で AI の回答をはっきり手直ししている（D/D_adapt/S による Active。名前の付け替えだけは除く）。
        # 2026-12-22：「質問 n が曖昧（h2=0）」は外した。HS(n)=Passive なら h2=0 は必ず成り立つので（v1・v2 とも）、
        # 判定は変わらない。確認の質問（Q）だけの Active は満たさず condition_unmet
        clear_mod = any(b in ("D", "D_adapt", "S") for b in prev.ru_basis) and not any(
            x.startswith("active_by_rename_only") for x in prev.review)
        if not clear_mod:
            return cell, None, "candidate", support
    elif cell == "C-A":
        if not pol["enable_CA"]:
            return cell, None, "non_candidate", None
        # 暫定述語（v1.4 と同じ）を n−1 に当てはめる：AI利用後の編集あり（D/S）、検証的な転移なし（E==0 確定）、
        # 同じフェーズで自力適用（I==1）が一度も観察されていない
        edited = any(b in ("D", "D_adapt", "S") for b in prev.ru_basis)
        no_verify = prev.features.get("E") == 0
        self_applied_seen = any(c.features.get("I") == 1 for c in history)
        if not (edited and no_verify and not self_applied_seen):
            return cell, None, "candidate", support
    return cell, support, "candidate", None


# ---------------------------------------------------------------- v3-same-cycle（2026-12-24）
CONDITIONAL_CELLS = ("P-A", "C-A")


def eq0(x: Optional[int]) -> Optional[bool]:
    return None if x is None else x == 0


def choose_same_cycle(c: CycleResult, cfg: dict) -> tuple[str, Optional[str], str, Optional[str]]:
    """同じサイクルの HS × RU で支援を選ぶ（適応群）。戻り値：(判定状態, 支援 or None, 理由, 条件で見送った支援 or None)。

    理由：<支援の種類>／hold_hs／hold_ru／contamination／none_by_state／condition_unmet／condition_unknown。
    条件付き支援（P-A・C-A）の条件は同じサイクルの情報だけで判断する：(D_adapt ≥ D_active または S = 1) かつ E = 0 かつ I = 0。
    条件に使う特徴量が不明なら condition_unknown（condition_unmet と区別する）。
    """
    from .ru import ge, k_and, k_or
    pol = cfg["policy"]
    th = cfg["thresholds"]
    h, r = abbr(c.hs_cycle), abbr(c.ru)       # サイクルの HS（質問のうち最も深い段階）× RU
    cell = "Pending" if "Unknown" in (h, r) else f"{h}-{r}"
    if h == "Unknown":
        return cell, None, "hold_hs", None
    if r == "Unknown":
        return cell, None, "hold_ru", None
    if pol.get("contamination_policy") == "hold" and c.features.get("contamination_suspected"):
        return cell, None, "contamination", None
    if cell not in SUPPORT_FOR_CELL:
        return cell, None, "none_by_state", None
    support = SUPPORT_FOR_CELL[cell]
    if cell in CONDITIONAL_CELLS:
        if not pol["enable_PA" if cell == "P-A" else "enable_CA"]:
            return cell, None, "none_by_state", None
        f = c.features
        ds = k_or(ge(f.get("D_adapt"), th["D_active"]), None if f.get("S") is None else f.get("S") == 1)
        if pol.get("conditional_rule") == "DS_and_I0":
            cond = k_and(ds, eq0(f.get("I")))          # v3.1：E は見ない
        else:
            cond = k_and(ds, eq0(f.get("E")), eq0(f.get("I")))
        if cond is None:
            return cell, None, "condition_unknown", support
        if cond is False:
            return cell, None, "condition_unmet", support
    return cell, support, support, None
