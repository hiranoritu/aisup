"""テストの選択肢の並べ替えと採点（事前テスト pre-2、2026-12-15）。

shuffle=true の選択式の設問は、参加者と設問ごとのハッシュで選択肢を並べ替えて画面に出し（支援問題と同じ
stable_order）、「分からない」（dont_know）は常に最後に置く。画面から届く回答は表示した並びでの番号なので、
choice（instrument に書いた並びの番号、または "dont_know"）に戻して採点する。
"""
from __future__ import annotations

from typing import Any, Optional, Union

from .support import stable_order

DONT_KNOW = "dont_know"
Choice = Union[int, str]


def is_shuffled(item: dict[str, Any]) -> bool:
    return item.get("type") == "choice" and bool(item.get("shuffle"))


def shown_choices(item: dict[str, Any], participant_id: str) -> tuple[list[str], list[Choice]]:
    """(画面に出す選択肢, 表示の番号 → choice)。並べ替えない設問はそのまま。"""
    choices = list(item.get("choices", []))
    if not is_shuffled(item):
        return choices, list(range(len(choices)))
    order = stable_order(f"{participant_id}:{item['id']}", choices)
    texts = [choices[i] for i in order]
    mapping: list[Choice] = list(order)
    if item.get("dont_know"):
        texts.append(item["dont_know"])
        mapping.append(DONT_KNOW)
    return texts, mapping


def to_choice(item: dict[str, Any], participant_id: str, shown_index: Any) -> Optional[Choice]:
    if not isinstance(shown_index, int) or isinstance(shown_index, bool):
        return None
    _, mapping = shown_choices(item, participant_id)
    return mapping[shown_index] if 0 <= shown_index < len(mapping) else None


def result_of(item: dict[str, Any], choice: Optional[Choice]) -> Optional[str]:
    """correct / wrong / dont_know（未回答は None）。"""
    if choice is None:
        return None
    if choice == DONT_KNOW:
        return DONT_KNOW
    return "correct" if choice == item.get("answer") else "wrong"


def choice_text(item: dict[str, Any], choice: Optional[Choice]) -> Optional[str]:
    if choice is None:
        return None
    if choice == DONT_KNOW:
        return item.get("dont_know")
    return item["choices"][choice]


def pretest_scores(inst: dict[str, Any], results: dict[str, Optional[str]]) -> dict[str, Any]:
    """results：設問 ID → correct / wrong / dont_know / None。pre-2 の得点。"""
    prereq = [it["id"] for it in inst.get("items", []) if it.get("category") == "prereq"]
    check = [it["id"] for it in inst.get("items", []) if it.get("category") == "pointer_check"]
    ps = sum(1 for i in prereq if results.get(i) == "correct")
    pc = sum(1 for i in check if results.get(i) == "correct")
    return {"pretest_version": inst.get("pretest_version"), "prereq_score": ps, "prereq_items": len(prereq),
            "pointer_check_score": pc, "pointer_check_items": len(check),
            # 確認の 2 問とも正解した参加者は「ポインタ既習の疑い」（除いた分析と除かない分析の両方を行う）
            "pointer_prior_flag": 1 if check and pc == len(check) else 0,
            "dont_know_count": sum(1 for i in prereq + check if results.get(i) == DONT_KNOW)}
