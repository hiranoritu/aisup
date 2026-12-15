"""写し入力の検出（v1.5-dev.3、2026-12-14）。

AI の回答のコードを見ながら手で打ち直した文字を、貼り付けと同じく AI 由来として扱うための判定。
サイクルを閉じるときに呼ぶ。LLM・時計・乱数を使わないので、同じログの再生では毎回同じ結果になる。

対象（学習者側）：
  - このサイクルで手入力した文字（由来 typed@<このサイクル>）で、
  - 比べる回答が表示された後に入れたもの（文字ごとの stamp ＝入力時点までに表示された回答の数）
比べる相手：このサイクルと直前 cycles_back サイクルに表示された AI 回答のコードブロック（新しい回答から順）
比べ方：字句解析（engine/clex.py。D・D_adapt・対応付けと同じトークン）の値の列で、学習者のコード全体と
  AI のブロックを並べて照合する。連続して一致する並びのうち、数えてよいトークン（上の対象）が min_run 以上の
  ものを候補とし、1つのブロックで候補の合計が min_total 以上のときだけ写しとする（よく使う書き方だけの一致を
  除くため。2026-12-14 研究者の決定）。初期コードなど前からある文字も照合には使う（写した部分の間に初期コードの
  括弧などが挟まっても連続とみなす）が、数えない。まず値そのもので比べ（exact）、残りを識別子を ID にそろえて
  比べる（normalized：変数名だけ変えた写し）。
除外：#include の行、main の宣言（int main(void) / int main()）、return 0;、課題の初期コードと対応する部分
  （AI のブロックを初期コードと並べて照合し、min_run 以上連続して一致する部分）。
結果：写しとした文字の由来を ai_transcribed@<サイクル>@<回答>:<ブロック> に書き換える（以後は文字の由来として追跡）。
"""
from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from .clex import Token, lex
from .codeblocks import extract_c_blocks
from .document import OriginDoc, origin_cycle, origin_kind


@dataclass
class ShownResponse:
    index: int            # 何番目に表示された回答か（1始まり。文字の stamp と比べる）
    cycle_id: str
    response_id: str
    text: str


@dataclass
class TranscribeResult:
    matches: list[dict] = field(default_factory=list)   # {response_id, block_id, tokens, method}
    tokens: int = 0
    chars: int = 0


def _boilerplate_mask(toks: list[Token]) -> list[bool]:
    """#include の行・main の宣言・return 0; を True にする。"""
    m = [False] * len(toks)
    vals = [t.value for t in toks]
    for i, t in enumerate(toks):
        if t.kind == "preproc" and t.value.lstrip("#").lstrip().startswith("include"):
            m[i] = True
        if t.value == "main" and t.kind == "ident":
            # 直前の型と、( void ) / ( ) まで
            j0 = i - 1 if i > 0 and toks[i - 1].value == "int" else i
            j1 = i + 1
            if vals[j1:j1 + 3] == ["(", "void", ")"]:
                j1 += 3
            elif vals[j1:j1 + 2] == ["(", ")"]:
                j1 += 2
            for k in range(j0, min(j1, len(toks))):
                m[k] = True
        if vals[i:i + 3] == ["return", "0", ";"]:
            m[i] = m[i + 1] = m[i + 2] = True
    return m


def _template_mask(vals: list[str], starter_vals: list[str], n: int) -> list[bool]:
    """AI のコードのうち、課題の初期コードと対応する（並べて照合し、n トークン以上連続して一致する）部分を True にする。
    初期コードの並びを n-gram で探すと、初期コードにない文（例：関数の呼び出し）の前後まで初期コード扱いになるため、
    並べての照合にする。"""
    m = [False] * len(vals)
    sm = difflib.SequenceMatcher(None, vals, starter_vals, autojunk=False)
    for blk in sm.get_matching_blocks():
        if blk.size >= n:
            for k in range(blk.a, blk.a + blk.size):
                m[k] = True
    return m


def _norm(toks: list[Token]) -> list[str]:
    return ["ID" if t.kind == "ident" else t.value for t in toks]


def detect_transcription(doc: OriginDoc, cycle_id: str, shown: list[ShownResponse], starter: str,
                         cfg: dict) -> TranscribeResult:
    """doc の由来を書き換え、結果を返す。"""
    min_run = int(cfg["min_run"])
    min_total = int(cfg["min_total"])
    res = TranscribeResult()
    if not shown:
        return res
    src = doc.text
    toks = lex(src).tokens
    if not toks:
        return res
    # 学習者側の各トークン：このサイクルで手入力した文字だけからなるか、そのうち最も早い入力の stamp
    typed_here: list[bool] = []
    stamp: list[int] = []
    for t in toks:
        labels = doc.origins[t.start:t.end]
        stamps = doc.stamps[t.start:t.end]
        ok = bool(labels) and all(origin_kind(lb) == "typed" and origin_cycle(lb) == cycle_id for lb in labels)
        typed_here.append(ok)
        stamp.append(min(stamps) if ok else 0)
    doc_bp = _boilerplate_mask(toks)
    used = [False] * len(toks)
    s_toks = lex(starter).tokens
    s_vals, s_norm = [t.value for t in s_toks], _norm(s_toks)
    doc_vals, doc_norm = [t.value for t in toks], _norm(toks)

    for r in sorted(shown, key=lambda x: -x.index):          # 新しい回答から
        # 数えてよい学習者側のトークン：この回答が表示された後に、このサイクルで手入力したもの（定型部分を除く）
        countable = [typed_here[j] and stamp[j] >= r.index and not doc_bp[j] for j in range(len(toks))]
        for b in extract_c_blocks(r.response_id, r.text):
            btoks = lex(b.code).tokens
            if not btoks:
                continue
            b_bp = _boilerplate_mask(btoks)
            found: dict[str, list[int]] = {"exact": [], "normalized": []}
            taken = list(used)      # 他のブロック（より新しい回答）ですでに写しとしたもの
            for method, a_vals, d_vals, s_v in (("exact", [t.value for t in btoks], doc_vals, s_vals),
                                                ("normalized", _norm(btoks), doc_norm, s_norm)):
                tm = _template_mask(a_vals, s_v, min_run)
                # 初期コードや前からある文字も並びの照合には使う（写した部分の間に初期コードの括弧などが挟まっても
                # 連続とみなす）。数えるのは countable の学習者側トークンで、AI 側が定型・初期コードでないものだけ
                # 連続の長さは数えてよいトークンで測り、すでに写しとしたトークン（前の比較・他のブロック）は
                # 連続には数えるが二重には付けない（変数名だけ変えた所は、識別子をそろえた比較で間を埋める）
                sm = difflib.SequenceMatcher(None, a_vals, d_vals, autojunk=False)
                for blk in sm.get_matching_blocks():
                    run = [blk.b + k for k in range(blk.size)
                           if countable[blk.b + k] and not b_bp[blk.a + k] and not tm[blk.a + k]]
                    if len(run) >= min_run:
                        for j in run:
                            if not taken[j]:
                                found[method].append(j)
                                taken[j] = True
            total = len(found["exact"]) + len(found["normalized"])
            if total < min_total:
                continue
            label = f"ai_transcribed@{cycle_id}@{r.response_id}:{b.block_id}"
            for j in found["exact"] + found["normalized"]:
                used[j] = True
                t = toks[j]
                for c in range(t.start, t.end):
                    doc.origins[c] = label
                res.chars += t.end - t.start
            res.tokens += total
            res.matches.append({"response_id": r.response_id, "block_id": b.block_id, "tokens": total,
                                "exact": len(found["exact"]), "normalized": len(found["normalized"])})
    return res


def recent_shown(shown: list[ShownResponse], cycle_ids: list[str]) -> list[ShownResponse]:
    keep = set(cycle_ids)
    return [r for r in shown if r.cycle_id in keep]

