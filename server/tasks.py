"""課題メタデータ（仕様 §14）。tasks/<task_id>.json を読む。"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Optional

PHASES = ("intro", "main", "post")


@dataclass(frozen=True)
class Task:
    task_id: str
    phase: str                    # intro（導入共通活動）/ main（支援あり）/ post（支援停止後）
    title: str
    description: str
    concepts: list[str]
    target_functions: list[str]
    starter_code: str
    reference_solution: str
    sample_inputs: list[str] = field(default_factory=list)    # 公開する採点用入力（入出力例と同じもの）
    variation_seeds: list[str] = field(default_factory=list)
    placeholder: bool = False
    hidden_inputs: list[str] = field(default_factory=list)    # 公開しない採点用入力（期待出力は参照解の実行結果）
    expected_minutes: Optional[int] = None
    # 2026-12-22：出力のほかに提出で確かめる書き方。{"pointer_arith_in": [関数名...], "message": 不足のときの説明}。
    # pointer_arith_in の関数の中で、ポインタの演算（p++・p + i・*(p + i) など。engine/pointer_ops.py）を使っていること
    requirements: dict = field(default_factory=dict)
    version: str = ""                                            # 課題ファイルの内容のハッシュ（読み込み時に付ける）                      # 想定所要時間（分）。時間配分の見積もり用で、動作には使わない

    def public(self) -> dict:
        """学習者に見せる部分（参照解・変形の種は出さない）。"""
        return {"task_id": self.task_id, "phase": self.phase, "title": self.title,
                "description": self.description, "starter_code": self.starter_code}


def load_task(path: str) -> Task:
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    d = json.loads(raw)
    d.pop("version", None)
    t = Task(**d, version=hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12])
    if t.phase not in PHASES:
        raise ValueError(f"{path}: phase must be one of {PHASES}")
    return t


def task_ids_from_phases(phases: list[dict]) -> list[str]:
    out: list[str] = []
    for ph in phases:
        for tid in ph.get("tasks", []):
            if tid in out:
                raise ValueError(f"task {tid} appears twice in phases")
            out.append(tid)
    return out


def load_tasks(tasks_dir: str, sequence: list[str]) -> list[Task]:
    out = []
    for tid in sequence:
        t = load_task(os.path.join(tasks_dir, f"{tid}.json"))
        if t.task_id != tid:
            raise ValueError(f"task_id mismatch: {tid} vs {t.task_id}")
        out.append(t)
    return out
