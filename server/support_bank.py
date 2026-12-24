"""支援問題バンク（sp-2、2026-12-15）。supports/ 以下の JSON を読み、形式を検証する。

ファイル：
  supports/misconceptions.json  よくある誤解の一覧（ID・説明文・変換規則）
  supports/rubrics.json         自己説明の採点の観点（概念ごとに 2〜3 項目）
  supports/<task_id>.json       課題ごとの問題バンク（問題の分解・自力応用・動作予測の予備問題・自己説明の予備問題・
                                動作予測の入力と枠のプログラム）

すべての項目に status（draft / reviewed）を付ける。設定 support.support_bank_status が
  "pilot"：draft と reviewed の両方を使う
  "main" ：reviewed だけを使う（評価実験）
形式の誤りは起動時に例外にする（テストでも同じ関数で検証する）。足りない項目は警告として返す。

版と内容のハッシュ（2026-12-24）：supports/bank_lock.json に、研究者が確認した時点の版（bank_version）と内容のハッシュを
記録する。内容のハッシュは supports/*.json（bank_lock.json を除く）を正規化した JSON（キーの順・空白に依らない）の
sha256。起動の記録（server_runs）と各参加者の SESSION_START に版とハッシュを残し、記録と今の中身が違えば
起動時と preflight で警告する。中身を確かめ直したら `python -m server.support_review lock --version <版>` で記録し直す。
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
from dataclasses import dataclass, field
from typing import Any, Optional

STATUSES = ("draft", "reviewed")
BANK_MODES = {"pilot": ("draft", "reviewed"), "main": ("reviewed",)}
# 課題ごとに用意する数（2026-12-15 研究者の指示）。main の設定でこれより少なければ警告する
REQUIRED_COUNTS = {"decompose": 2, "apply_variation": 1, "predict_fallback": 4, "self_explain_fallback": 3}
# 変換規則（engine ではなく server/support_rules.py が実装する名前）
TRANSFORMS = ("remove_pointer_calls", "remove_array_calls", "swap_without_temp", "loop_skip_first",
              "loop_skip_last")
SELF_EXPLAIN_CATEGORIES = ("deref_assign", "ptr_param_def", "ptr_call", "loop_index")
HARNESS_PLACEHOLDER = "/*@AI_FUNCTIONS@*/"
LOCK_FILE = "bank_lock.json"


def bank_fingerprint(supports_dir: str) -> dict[str, Any]:
    """問題バンクの内容のハッシュ（ファイルごとと全体）。正規化した JSON で取るので、書式だけの違いでは変わらない。"""
    files = {}
    for path in sorted(glob.glob(os.path.join(supports_dir, "*.json"))):
        name = os.path.basename(path)
        if name == LOCK_FILE:
            continue
        with open(path, encoding="utf-8") as f:
            canon = json.dumps(json.load(f), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        files[name] = hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]
    whole = hashlib.sha256(json.dumps(files, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    return {"content_hash": whole, "files": files}


def read_lock(supports_dir: str) -> Optional[dict[str, Any]]:
    path = os.path.join(supports_dir, LOCK_FILE)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def lock_status(supports_dir: str) -> dict[str, Any]:
    """記録した版・ハッシュと今の中身を比べる。problem が None なら一致。"""
    fp, lock = bank_fingerprint(supports_dir), read_lock(supports_dir)
    out = {"bank_version": (lock or {}).get("bank_version"), "content_hash": fp["content_hash"],
           "locked_hash": (lock or {}).get("content_hash"), "changed_files": [], "problem": None}
    if lock is None:
        out["problem"] = f"支援問題バンクの版の記録（{LOCK_FILE}）がありません"
    elif lock.get("content_hash") != fp["content_hash"]:
        old = lock.get("files") or {}
        out["changed_files"] = sorted(n for n in set(old) | set(fp["files"]) if old.get(n) != fp["files"].get(n))
        out["problem"] = (f"支援問題バンクの中身が、記録した版 {lock.get('bank_version')}（{lock.get('content_hash')}）から"
                          f"変わっています（今 {fp['content_hash']}。変わったファイル：{', '.join(out['changed_files'])}）")
    return out


def write_lock(supports_dir: str, version: str, note: str = "") -> dict[str, Any]:
    fp = bank_fingerprint(supports_dir)
    data = {"_comment": "支援問題バンクの版と内容のハッシュ（研究者が確認した時点）。中身を変えたら preflight が警告する。"
                        "確かめ直したら python -m server.support_review lock --version <版> で記録し直す。",
            "bank_version": version, "content_hash": fp["content_hash"], "files": fp["files"], "note": note}
    with open(os.path.join(supports_dir, LOCK_FILE), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return data


class BankError(ValueError):
    pass


@dataclass
class Bank:
    misconceptions: dict[str, dict[str, Any]]
    rubrics: dict[str, dict[str, Any]]                 # 概念 → {title, criteria: [{id, text}]}
    tasks: dict[str, dict[str, Any]]                   # task_id → 課題のバンク
    mode: str = "pilot"
    warnings: list[str] = field(default_factory=list)
    lock: dict[str, Any] = field(default_factory=dict)   # lock_status の結果（版・今のハッシュ・食い違い）

    def usable(self, item: Optional[dict[str, Any]]) -> bool:
        return item is not None and item.get("status") in BANK_MODES[self.mode]

    def items(self, task_id: str, kind: str) -> list[dict[str, Any]]:
        """使える問題（設定の status に合うもの）。ファイルの順。"""
        t = self.tasks.get(task_id) or {}
        return [x for x in t.get(kind, []) if self.usable(x)]

    def task_part(self, task_id: str, key: str) -> Optional[dict[str, Any]]:
        """predict_inputs・predict_harness（status 付きの1項目）。使えなければ None。"""
        x = (self.tasks.get(task_id) or {}).get(key)
        return x if self.usable(x) else None

    def misconception(self, mid: str) -> Optional[dict[str, Any]]:
        m = self.misconceptions.get(mid)
        return m if self.usable(m) else None

    def task_materials(self, task_id: str) -> list[dict[str, str]]:
        """課題に対応する教材の箇所（2026-12-17。解説に出す）。"""
        return list((self.tasks.get(task_id) or {}).get("materials") or [])

    def rubric_criteria(self, ids: list[str]) -> list[dict[str, str]]:
        by_id = {c["id"]: c for r in self.rubrics.values() for c in r["criteria"]}
        return [by_id[i] for i in ids]


# ---------------------------------------------------------------------- 検証
def _req(d: Any, key: str, typ, where: str, nonempty: bool = True) -> Any:
    if not isinstance(d, dict) or key not in d:
        raise BankError(f"{where}: {key} がない")
    v = d[key]
    if not isinstance(v, typ):
        raise BankError(f"{where}.{key}: 型が違う（{typ}）")
    if nonempty and isinstance(v, (str, list, dict)) and not v:
        raise BankError(f"{where}.{key}: 空")
    return v


def _status(d: dict, where: str) -> None:
    if d.get("status") not in STATUSES:
        raise BankError(f"{where}.status は draft か reviewed")


def _str_list(v: Any, where: str, lo: int, hi: int) -> None:
    if not isinstance(v, list) or not lo <= len(v) <= hi or not all(isinstance(x, str) and x.strip() for x in v):
        raise BankError(f"{where}: {lo}〜{hi} 個の文字列")


def _material_ref(v: Any, where: str) -> None:
    """教材の箇所（2026-12-17）：{"id": 教材の ID, "section": 見出しの先頭（例 "4. 値渡しと参照渡し"）}。任意。
    教材の ID と見出しがあるかは、教材を読み込んだ後にサーバが確かめる（check_material_refs）。"""
    if v is None:
        return
    if not isinstance(v, dict) or not isinstance(v.get("id"), str) or not v["id"] \
            or not isinstance(v.get("section"), str) or not v["section"].strip():
        raise BankError(f"{where}: 教材の箇所は {{id, section}}")


def material_refs_in(bank: "Bank") -> list[tuple[str, dict[str, str]]]:
    """バンクにあるすべての教材の箇所（場所の説明, 箇所）。"""
    out = [(f"misconceptions.{k}", m["material"]) for k, m in bank.misconceptions.items() if m.get("material")]
    out += [(f"rubrics.{k}", r["material"]) for k, r in bank.rubrics.items() if r.get("material")]
    for tid, t in bank.tasks.items():
        out += [(f"supports/{tid}.materials[{i}]", r) for i, r in enumerate(t.get("materials") or [])]
    return out


def validate_misconceptions(d: Any) -> dict[str, dict[str, Any]]:
    items = _req(d, "items", list, "misconceptions")
    out: dict[str, dict[str, Any]] = {}
    for i, m in enumerate(items):
        w = f"misconceptions.items[{i}]"
        mid = _req(m, "id", str, w)
        _req(m, "text", str, w)
        _req(m, "explanation", str, w)
        _status(m, w)
        tr = m.get("transforms", [])
        if not isinstance(tr, list) or any(t not in TRANSFORMS for t in tr):
            raise BankError(f"{w}.transforms: {TRANSFORMS} のどれか")
        _material_ref(m.get("material"), f"{w}.material")
        if mid in out:
            raise BankError(f"{w}: id {mid} が重複")
        out[mid] = m
    return out


def validate_rubrics(d: Any) -> dict[str, dict[str, Any]]:
    concepts = _req(d, "concepts", dict, "rubrics")
    seen: set[str] = set()
    for cid, r in concepts.items():
        w = f"rubrics.concepts.{cid}"
        if cid not in SELF_EXPLAIN_CATEGORIES:
            raise BankError(f"{w}: 概念は {SELF_EXPLAIN_CATEGORIES} のどれか")
        _req(r, "title", str, w)
        _req(r, "hint", str, w)
        _status(r, w)
        _material_ref(r.get("material"), f"{w}.material")
        crit = _req(r, "criteria", list, w)
        if not 2 <= len(crit) <= 3:
            raise BankError(f"{w}.criteria: 2〜3 項目")
        for j, c in enumerate(crit):
            _req(c, "id", str, f"{w}.criteria[{j}]")
            _req(c, "text", str, f"{w}.criteria[{j}]")
            if c["id"] in seen:
                raise BankError(f"{w}: 観点の id {c['id']} が重複")
            seen.add(c["id"])
    missing = [c for c in SELF_EXPLAIN_CATEGORIES if c not in concepts]
    if missing:
        raise BankError(f"rubrics: 概念 {missing} の観点がない")
    return concepts


def validate_task_bank(d: Any, task_id: str, misconceptions: dict, rubrics: dict) -> dict[str, Any]:
    w0 = f"supports/{task_id}"
    if _req(d, "task_id", str, w0) != task_id:
        raise BankError(f"{w0}: task_id が違う")
    ids: set[str] = set()
    mats = d.get("materials", [])
    if not isinstance(mats, list):
        raise BankError(f"{w0}.materials: 教材の箇所のリスト")
    for i, r in enumerate(mats):
        _material_ref(r, f"{w0}.materials[{i}]")
        if r is None:
            raise BankError(f"{w0}.materials[{i}]: 空")

    def item_id(x: dict, w: str) -> None:
        i = _req(x, "id", str, w)
        if i in ids:
            raise BankError(f"{w}: id {i} が重複")
        ids.add(i)
        _status(x, w)

    def mis(mid: Any, w: str) -> None:
        if mid is not None and mid not in misconceptions:
            raise BankError(f"{w}: 誤解の ID {mid} が misconceptions にない")

    for k, x in enumerate(_req(d, "decompose", list, w0)):
        w = f"{w0}.decompose[{k}]"
        item_id(x, w)
        _req(x, "question", str, w)
        _str_list(x.get("steps"), f"{w}.steps", 2, 3)
        ds = _req(x, "distractors", list, w)
        if not 2 <= len(ds) <= 3:
            raise BankError(f"{w}.distractors: 2〜3 個")
        for j, dd in enumerate(ds):
            _str_list(dd.get("steps") if isinstance(dd, dict) else None, f"{w}.distractors[{j}].steps", 1, 4)
            if "misconception" not in dd:
                raise BankError(f"{w}.distractors[{j}]: misconception がない")
            mis(dd["misconception"], f"{w}.distractors[{j}]")
        _req(x, "hint", str, w)
    for k, x in enumerate(_req(d, "apply_variation", list, w0)):
        w = f"{w0}.apply_variation[{k}]"
        item_id(x, w)
        for key in ("question", "starter_code", "reference_solution", "hint"):
            _req(x, key, str, w)
        tests = _req(x, "tests", list, w)
        for j, t in enumerate(tests):
            _req(t, "stdin", str, f"{w}.tests[{j}]", nonempty=False)
            _req(t, "expected", str, f"{w}.tests[{j}]")
    for k, x in enumerate(_req(d, "predict_fallback", list, w0)):
        w = f"{w0}.predict_fallback[{k}]"
        item_id(x, w)
        _req(x, "program", str, w)
        _req(x, "stdin", str, w, nonempty=False)
        _req(x, "answer", str, w)
        _req(x, "hint", str, w)
        ds = _req(x, "distractors", list, w)
        if not 2 <= len(ds) <= 3:
            raise BankError(f"{w}.distractors: 2〜3 個")
        for j, dd in enumerate(ds):
            _req(dd, "output", str, f"{w}.distractors[{j}]")
            if "misconception" not in dd:
                raise BankError(f"{w}.distractors[{j}]: misconception がない")
            mis(dd["misconception"], f"{w}.distractors[{j}]")
    crit_ids = {c["id"] for r in rubrics.values() for c in r["criteria"]}
    for k, x in enumerate(_req(d, "self_explain_fallback", list, w0)):
        w = f"{w0}.self_explain_fallback[{k}]"
        item_id(x, w)
        code = _req(x, "code", str, w)
        lines = _req(x, "lines", list, w)
        n = len(code.splitlines())
        if not 1 <= len(lines) <= 3 or not all(isinstance(i, int) and 1 <= i <= n for i in lines):
            raise BankError(f"{w}.lines: 1〜3 個の行番号（1〜{n}）")
        cat = _req(x, "concept", str, w)
        if cat not in rubrics:
            raise BankError(f"{w}.concept: rubrics にない")
        rids = _req(x, "rubric_ids", list, w)
        if any(r not in crit_ids for r in rids):
            raise BankError(f"{w}.rubric_ids: rubrics にない ID")
        _req(x, "hint", str, w)
    pi = _req(d, "predict_inputs", dict, w0)
    _status(pi, f"{w0}.predict_inputs")
    _str_list(pi.get("inputs"), f"{w0}.predict_inputs.inputs", 1, 20)
    ph = _req(d, "predict_harness", dict, w0)
    _status(ph, f"{w0}.predict_harness")
    if HARNESS_PLACEHOLDER not in _req(ph, "program", str, f"{w0}.predict_harness"):
        raise BankError(f"{w0}.predict_harness.program: {HARNESS_PLACEHOLDER} がない")
    return d


def bank_warnings(bank: Bank) -> list[str]:
    """設定の status で使える問題が、決めた数より少ない課題・種類。"""
    out = []
    for tid in sorted(bank.tasks):
        for kind, need in REQUIRED_COUNTS.items():
            have = len(bank.items(tid, kind))
            if have < need:
                out.append(f"{tid}: {kind} が {have} 問（{bank.mode} の設定で使えるもの。{need} 問必要）")
        for key in ("predict_inputs", "predict_harness"):
            if bank.task_part(tid, key) is None:
                out.append(f"{tid}: {key} が使えない（{bank.mode} の設定）")
    for cid, r in bank.rubrics.items():
        if not bank.usable(r):
            out.append(f"rubrics.{cid}: {bank.mode} の設定で使えない")
    return out


def _load_json(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_bank(supports_dir: str, task_ids: list[str], mode: str = "pilot") -> Bank:
    if mode not in BANK_MODES:
        raise BankError(f"support_bank_status は {tuple(BANK_MODES)} のどれか: {mode}")
    mis = validate_misconceptions(_load_json(os.path.join(supports_dir, "misconceptions.json")))
    rub = validate_rubrics(_load_json(os.path.join(supports_dir, "rubrics.json")))
    tasks = {}
    for tid in task_ids:
        path = os.path.join(supports_dir, f"{tid}.json")
        if not os.path.exists(path):
            raise BankError(f"{path} がない")
        tasks[tid] = validate_task_bank(_load_json(path), tid, mis, rub)
    bank = Bank(mis, rub, tasks, mode)
    bank.warnings = bank_warnings(bank)
    bank.lock = lock_status(supports_dir)
    return bank
