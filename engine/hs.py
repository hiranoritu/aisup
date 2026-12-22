"""HS：LLM 抽出特徴の検証と決定規則（仕様 §3）。

LLM 呼び出し自体はこのモジュールに含めない。サーバが LLM を呼び、
結果を PROMPT_FEATURES イベントとして保存し、エンジンはその保存値だけを使う（再生可能性, §10）。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

BINARY_KEYS = ("h1", "h2", "h3", "h4", "is_followup", "asks_about_answer", "off_task")


@dataclass(frozen=True)
class PromptFeatures:
    h1: int  # 完成コード要求
    h2: int  # 問題・構文・エラーの具体的指示
    h3: int  # 自分の仮説や考えの提示
    h4: int  # 希望する支援形式の主体的指定
    is_followup: int          # 直前の AI 回答・同じ問題への確認質問か
    followup_confidence: float
    asks_about_answer: int    # 回答の内容・正しさを問う（Q 用。確認質問のときのみ意味を持つ）
    off_task: Optional[int]   # 学習目標外（課題と無関係な雑談・環境設定など）。None＝不明（根拠の箇所がない。v1.5-dev.2）
    spans: dict[str, list[str]] = field(default_factory=dict)
    off_task_unknown_reason: str = ""   # off_task が不明になった理由（"missing_span_off_task"）


def parse_prompt_features(raw: Any, off_task_span_required: bool = False) -> tuple[Optional[PromptFeatures], str]:
    """LLM の生出力（str か dict）を検証する。失敗時は (None, 理由)。

    off_task_span_required（v1.5-dev.2）：off_task=1 に根拠の箇所がなければ、特徴全体は捨てずに
    off_task だけを不明（None）にする（判定では off_task ではないとして扱う）。
    """
    try:
        obj = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (ValueError, TypeError) as e:
        return None, f"json_parse_error:{type(e).__name__}"
    vals: dict[str, Any] = {}
    for k in BINARY_KEYS:
        v = obj.get(k)
        if isinstance(v, bool):
            v = int(v)
        if v not in (0, 1):
            return None, f"invalid_{k}"
        vals[k] = v
    conf = obj.get("followup_confidence", 1.0)
    try:
        conf = float(conf)
    except (TypeError, ValueError):
        return None, "invalid_followup_confidence"
    if not 0.0 <= conf <= 1.0:
        return None, "invalid_followup_confidence"
    spans = obj.get("spans") or {}
    if not isinstance(spans, dict):
        return None, "invalid_spans"
    # 1 と判定した h 特徴には根拠スパンが必須（仕様 §3）
    for k in ("h1", "h2", "h3", "h4"):
        if vals[k] == 1 and not spans.get(k):
            return None, f"missing_span_{k}"
    off_reason = ""
    if off_task_span_required and vals["off_task"] == 1 and not spans.get("off_task"):
        vals["off_task"] = None
        off_reason = "missing_span_off_task"
    return PromptFeatures(followup_confidence=conf, spans={k: list(v) for k, v in spans.items()},
                          off_task_unknown_reason=off_reason, **vals), ""


@dataclass(frozen=True)
class HSResult:
    label: Optional[str]          # "Passive"|"Active"|"Constructive"|None(=Unknown)
    reason: str
    conflict: bool = False        # 旧規則（v1）だけ：h1=1 かつ (h3=1 or h4=1)。v2 では使わない（常に False）
    rule_no: Optional[int] = None  # 当てはまった規則の番号（v2：1〜4。v1：1〜4 を同じ並びで振る）


# v1.5-dev.6（2026-12-22）：HS の規則 v2。論文の操作的定義（ICAP）に合わせる。上から順に当てはめる
#   1 特徴が読めない・1 とした特徴の根拠の箇所がない → 保留（Unknown）
#   2 h3=1 かつ h1=0                              → Constructive（仮説を示し、解決を AI に委ねていない）
#   3 h2=1・h3=1・h4=1 のいずれか                  → Active（h4 だけ・h3 と h1 が同時は A）
#   4 それ以外                                    → Passive
HS_RULE_V2 = (
    (1, "features_unavailable", None, "特徴が読めない、または 1 とした特徴の根拠の箇所がない"),
    (2, "rule2_h3_without_h1", "Constructive", "h3==1 AND h1==0"),
    (3, "rule3_h2_or_h3_or_h4", "Active", "h2==1 OR h3==1 OR h4==1"),
    (4, "rule4_none", "Passive", "それ以外"),
)


def classify_hs(f: Optional[PromptFeatures], parse_error: str = "", rule: str = "v1") -> HSResult:
    """rule：設定 hs_rule。"v2"（v1.5-dev.6）／"v1"（dev.5 まで。キーがない設定もこれ）。"""
    if f is None:
        return HSResult(None, f"features_unavailable:{parse_error or 'missing'}", rule_no=1)
    if rule == "v2":
        if f.h3 == 1 and f.h1 == 0:
            return HSResult("Constructive", "rule2_h3_without_h1", rule_no=2)
        if f.h2 == 1 or f.h3 == 1 or f.h4 == 1:
            return HSResult("Active", "rule3_h2_or_h3_or_h4", rule_no=3)
        return HSResult("Passive", "rule4_none", rule_no=4)
    if rule != "v1":
        raise ValueError(f"unknown hs_rule: {rule}")
    conflict = f.h1 == 1 and (f.h3 == 1 or f.h4 == 1)
    if f.h3 == 1 or f.h4 == 1:
        return HSResult("Constructive", "h3_or_h4", conflict, 2)
    if f.h2 == 1:
        return HSResult("Active", "h2", conflict, 3)
    return HSResult("Passive", "none_of_h2_h3_h4", conflict, 4)
