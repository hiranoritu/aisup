"""支援問題の解説（2026-12-17 研究者の決定）。

最後まで正解できなかったとき・スキップしたとき・時間切れのときに、学習者に解説を見せる。
  - 正しい答え（選択式：正しい選択肢と、動作予測なら実際の出力／コード：解答例／記述式：観点と解答例）
  - 考え方（問題の解説。なければヒント）
  - 選んだ誤りの選択肢が基づく誤解の説明（選択式で誤りを選んだとき）
  - 教材の対応する箇所（誤解 → 記述式の概念 → 課題 の順。教材の ID と見出しの先頭）
判定・支援の選択には使わない（表示と記録だけ）。
"""
from __future__ import annotations

import re
from typing import Any, Optional

MAX_MATERIAL_REFS = 3


def _heading_texts(md: str) -> list[str]:
    """教材の見出し（### 以下）の表示上の文字列（インラインコードの ` を外す）。"""
    out = []
    for line in md.splitlines():
        m = re.match(r"^#{1,4}\s+(.*)$", line)
        if m:
            out.append(m.group(1).replace("`", "").strip())
    return out


def find_section(md: str, section: str) -> Optional[str]:
    """見出しの先頭が section に一致する最初の見出し（表示上の文字列）。"""
    sec = section.replace("`", "").strip()
    return next((h for h in _heading_texts(md) if h.startswith(sec)), None)


def check_material_refs(refs: list[tuple[str, dict[str, str]]], material_by_id: dict[str, dict]) -> list[str]:
    """教材の箇所が、設定した教材と見出しに実在するか。問題があれば説明の一覧。"""
    errs = []
    for where, r in refs:
        m = material_by_id.get(r["id"])
        if m is None:
            errs.append(f"{where}: 教材 {r['id']} が設定にない")
        elif find_section(m["content"], r["section"]) is None:
            errs.append(f"{where}: 教材 {r['id']} に見出し「{r['section']}」がない")
    return errs


def material_refs(bank: Any, material_by_id: dict[str, dict], task_id: str, mids: list[Optional[str]],
                  concept: Optional[str]) -> list[dict[str, str]]:
    """解説に出す教材の箇所（重複を除いて最大 3 つ）。"""
    if bank is None:
        return []
    cands: list[dict[str, str]] = []
    for mid in mids:
        m = bank.misconceptions.get(mid) if mid else None
        if m and m.get("material"):
            cands.append(m["material"])
    if concept and (bank.rubrics.get(concept) or {}).get("material"):
        cands.append(bank.rubrics[concept]["material"])
    cands += bank.task_materials(task_id)
    out, seen = [], set()
    for r in cands:
        m = material_by_id.get(r["id"])
        heading = find_section(m["content"], r["section"]) if m else None
        k = (r["id"], heading)
        if heading is None or k in seen:
            continue
        seen.add(k)
        out.append({"id": r["id"], "title": m["title"], "section": heading})
        if len(out) >= MAX_MATERIAL_REFS:
            break
    return out


def chosen_misconception(key: dict[str, Any], chosen: Any) -> Optional[str]:
    mids = key.get("choice_misconceptions") or []
    if isinstance(chosen, int) and not isinstance(chosen, bool) and 0 <= chosen < len(mids) \
            and chosen != key.get("answer_index"):
        return mids[chosen]
    return None


def build_review(s: dict[str, Any], task_id: str, bank: Any, material_by_id: dict[str, dict],
                 chosen: Any = None, ended: str = "answered") -> dict[str, Any]:
    """解説（ended：answered＝最後まで解いた／skipped／timeout）。"""
    key = s.get("key") or {}
    pub = s.get("public") or {}
    kind = pub.get("kind")
    r: dict[str, Any] = {"ended": ended}
    mid = None
    if kind == "choice":
        ai = key.get("answer_index")
        if isinstance(ai, int) and 0 <= ai < len(pub.get("choices") or []):
            r["correct_index"] = ai
            r["correct_choice"] = pub["choices"][ai]
        if key.get("actual_output") is not None:
            r["actual_output"] = key["actual_output"]
        mid = chosen_misconception(key, chosen)
        if mid:
            fb = (key.get("misconception_feedback") or {}).get(mid)
            if fb:
                r["your_mistake"] = fb
    elif kind == "code":
        if key.get("reference_solution"):
            r["reference_solution"] = key["reference_solution"]
    elif kind == "text":
        r["rubric"] = list(key.get("rubric") or [])
        if key.get("model_answer"):
            r["model_answer"] = key["model_answer"]
    r["explanation"] = key.get("explanation") or key.get("hint") or ""
    r["materials"] = material_refs(bank, material_by_id, task_id, [mid] if mid else [], s.get("line_reason"))
    return r
