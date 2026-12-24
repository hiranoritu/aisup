"""RU：特徴量計算と決定規則（仕様 §4）。

未知値は None で表し、規則は Kleene の三値論理で評価する。
上位の規則が「真の可能性がある（None）」場合は下位の規則に進まず Unknown とする
（例：E が不明なら、Constructive の可能性を否定できないので Active とは判定しない）。
"""
from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass, field
from typing import Any, Optional

from .clex import Token, find_functions, lex, normalize_identifiers
from .codeblocks import CodeBlock, extract_c_blocks
from .document import OriginDoc, origin_cycle, origin_kind
from .models import OpenCycle
from .structure import StructureAnalyzer

Tri = Optional[bool]


# ---------- 三値論理 ----------
def k_and(*xs: Tri) -> Tri:
    if any(x is False for x in xs):
        return False
    if any(x is None for x in xs):
        return None
    return True


def k_or(*xs: Tri) -> Tri:
    if any(x is True for x in xs):
        return True
    if any(x is None for x in xs):
        return None
    return False


def ge(x: Optional[float], th: float) -> Tri:
    return None if x is None else x >= th


def lt(x: Optional[float], th: float) -> Tri:
    return None if x is None else x < th


def eq1(x: Optional[int]) -> Tri:
    return None if x is None else x == 1


def code_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


# ---------- AI コードと学習者コードの対応付け ----------
@dataclass
class Mapping:
    block: CodeBlock
    kind: str                 # "function" | "region"
    ai_tokens: list[Token]
    tgt_tokens: list[Token]
    ai_src: str
    tgt_src: str
    tgt_func_names: list[str] = field(default_factory=list)
    overlap: float = 0.0


def _span_src(src: str, toks: list[Token]) -> str:
    return src[toks[0].start:toks[-1].end] if toks else ""


def map_block(block: CodeBlock, file_src: str, file_toks: list[Token], min_overlap: float) -> Optional[Mapping]:
    blex = lex(block.code)
    btoks = blex.tokens
    if not btoks:
        return None
    bfuncs = find_functions(btoks)
    ffuncs = find_functions(file_toks)
    common = [name for name in bfuncs if name in ffuncs]
    if common:
        ai_t: list[Token] = []
        tg_t: list[Token] = []
        ai_srcs, tg_srcs = [], []
        for name in common:
            a0, a1 = bfuncs[name]
            f0, f1 = ffuncs[name]
            ai_t += btoks[a0:a1]
            tg_t += file_toks[f0:f1]
            ai_srcs.append(_span_src(block.code, btoks[a0:a1]))
            tg_srcs.append(_span_src(file_src, file_toks[f0:f1]))
        sm = difflib.SequenceMatcher(None, [t.value for t in ai_t], [t.value for t in tg_t], autojunk=False)
        overlap = sum(b.size for b in sm.get_matching_blocks()) / max(1, len(ai_t))
        return Mapping(block, "function", ai_t, tg_t, "\n".join(ai_srcs), "\n".join(tg_srcs), common, overlap)
    # 関数単位で対応しない断片：トークン一致で学習者コード内の範囲を探す
    sm = difflib.SequenceMatcher(None, [t.value for t in btoks], [t.value for t in file_toks], autojunk=False)
    mbs = [b for b in sm.get_matching_blocks() if b.size > 0]
    matched = sum(b.size for b in mbs)
    overlap = matched / len(btoks)
    if overlap < min_overlap or not mbs:
        return None
    j0 = mbs[0].b
    j1 = mbs[-1].b + mbs[-1].size
    tg_t = file_toks[j0:j1]
    return Mapping(block, "region", btoks, tg_t, block.code, _span_src(file_src, tg_t), [], overlap)


# ---------- 特徴量 ----------
def compute_D(ai_vals: list[str], tg_vals: list[str]) -> float:
    sm = difflib.SequenceMatcher(None, ai_vals, tg_vals, autojunk=False)
    dele = rep = ins = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            dele += i2 - i1
        elif tag == "replace":
            rep += i2 - i1
            # 置換で増えた分は挿入として数える
            ins += max(0, (j2 - j1) - (i2 - i1))
        elif tag == "insert":
            ins += j2 - j1
    denom = len(ai_vals) + ins
    return (dele + rep + ins) / denom if denom else 0.0


def compute_D_adapt(ai_toks: list[Token], tg_toks: list[Token], tg_prior: list[bool],
                    start_idents: set[str]) -> tuple[float, float, int, int]:
    """v1.4 §4：D と、組み込みのための変更を除いた D_adapt。

    tg_prior[j]：学習者側の j 番目のトークンの由来がこのサイクルより前（初期コード・前のサイクル）か。
    除外するもの：
      - 挿入トークンのうち由来がこのサイクルより前のもの（置換で増えた分は、その置換の学習者側の
        「前の由来」のトークン数を上限に除く）
      - 識別子1個を識別子1個に置き換えた置換のうち、置き換え後の名前がサイクル開始時のコードにあるもの
    戻り値：(D, D_adapt, 除外した置換, 除外した挿入)。D は compute_D と同じ値。
    """
    ai_vals = [t.value for t in ai_toks]
    tg_vals = [t.value for t in tg_toks]
    sm = difflib.SequenceMatcher(None, ai_vals, tg_vals, autojunk=False)
    dele = rep = ins = ex_rep = ex_ins = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "delete":
            dele += i2 - i1
        elif tag == "replace":
            rep += i2 - i1
            extra = max(0, (j2 - j1) - (i2 - i1))
            ins += extra
            if (i2 - i1 == 1 and j2 - j1 == 1 and ai_toks[i1].kind == "ident" and tg_toks[j1].kind == "ident"
                    and tg_vals[j1] in start_idents):
                ex_rep += 1
            elif extra:
                ex_ins += min(extra, sum(tg_prior[j1:j2]))
        elif tag == "insert":
            ins += j2 - j1
            ex_ins += sum(tg_prior[j1:j2])
    denom = len(ai_vals) + ins
    D = (dele + rep + ins) / denom if denom else 0.0
    denom_a = denom - ex_ins
    D_adapt = (dele + rep + ins - ex_rep - ex_ins) / denom_a if denom_a else 0.0
    return D, D_adapt, ex_rep, ex_ins


def token_origins(doc: OriginDoc, toks: list[Token]) -> list[str]:
    """各トークンの由来（文字の多数決）。"""
    out = []
    for t in toks:
        labels = doc.origins_for(t.start, t.end)
        if not labels:
            out.append("unknown")
            continue
        counts: dict[str, int] = {}
        for lb in labels:
            counts[lb] = counts.get(lb, 0) + 1
        out.append(max(sorted(counts), key=lambda k: counts[k]))
    return out


@dataclass
class RUOutput:
    label: str
    reason: str
    basis: list[str]
    features: dict[str, Any]
    unknown_reasons: list[str]
    review: list[str]


def compute_ru(oc: OpenCycle, end_doc: OriginDoc, cfg: dict, analyzer: StructureAnalyzer) -> RUOutput:
    th = cfg["thresholds"]
    unk: list[str] = []
    review: list[str] = []
    feats: dict[str, Any] = {}

    # --- T ---
    feats["T_runs"] = len(oc.runs)
    feats["T"] = len({(r.code_hash, r.stdin) for r in oc.runs})  # 同一コード・同一入力の反復は1回
    feats["T_distinct_inputs"] = len({r.stdin for r in oc.runs})
    # v1.4：T_test＝コンパイルに成功して実際に動いた実行の（コード, 入力）の種類数（実行時エラーも含む）
    #       T_fix ＝コンパイルに失敗した回数（記録のみ）
    feats["T_test"] = len({(r.code_hash, r.stdin) for r in oc.runs if r.executed})
    feats["T_fix"] = oc.compile_failures
    t_rule = cfg.get("T_rule", "T")
    if t_rule not in ("T", "T_test"):
        raise ValueError(f"unknown T_rule: {t_rule}")

    # --- Q（確認質問）---
    followups = [p for p in oc.prompts if not p.is_new]
    if not followups:
        Q: Optional[int] = 0
    elif any(p.features is not None and p.features.asks_about_answer == 1 for p in followups):
        Q = 1
    elif any(p.features is None for p in followups):
        Q = None
        unk.append("Q:followup_features_unavailable")
    else:
        Q = 0
    feats["Q"] = Q

    # --- E（観察可能な検証系列）---
    E = _compute_E(oc, unk, cfg.get("E_edit_rule", "any"), cfg.get("E_run_rule", "any"))
    feats["E"] = E

    # --- コード対応付け ---
    blocks: list[CodeBlock] = []
    for rid, text in oc.responses:
        blocks.extend(extract_c_blocks(rid, text))
    feats["n_code_blocks"] = len(blocks)
    D = D_norm = text_sim = C = None
    D_adapt: Optional[float] = None
    d_excluded: Optional[int] = None
    S: Optional[int] = None
    I: Optional[int] = None
    struct_dist = None
    mapping: Optional[Mapping] = None
    end_src = end_doc.text
    end_lex = lex(end_src)
    if not blocks:
        unk.append("code:no_code_in_response")
    else:
        cands = [m for b in blocks
                 if (m := map_block(b, end_src, end_lex.tokens, th["map_min_overlap"])) is not None]
        if not cands:
            unk.append("code:unmappable")
        else:
            mapping = max(cands, key=lambda m: (m.overlap, len(m.ai_tokens)))
    # v1.5-dev.8（2026-12-22）：このサイクルで編集が 1 つもなければ、D・S（AI のコードからどれだけ
    # 手直ししたか）は根拠にならない（AI のコードを使っていない。説明の例のコードと、もとからある自分のコードが
    # 違うだけ）。D・D_adapt・S を Unknown（None）にする。設定 D_requires_edit がない版（dev.7 まで）は従来どおり
    # 編集の記録（貼り付け・打鍵など。中身が変わらない貼り直しも含む）が 1 つもないときだけ。C の no_edit_events と同じ条件
    no_edit = bool(cfg.get("D_requires_edit")) and not oc.edits
    if mapping is not None and no_edit:
        feats["mapped_block"] = f"{mapping.block.response_id}:{mapping.block.block_id}"
        feats["mapping_overlap"] = round(mapping.overlap, 4)
        unk.append("D:no_edit_in_cycle")
        unk.append("S:no_edit_in_cycle")
        unk.append("C:no_edit_events")
        mapping = None
    if mapping is not None:
        feats["mapped_block"] = f"{mapping.block.response_id}:{mapping.block.block_id}"
        feats["mapping_kind"] = mapping.kind
        feats["mapping_overlap"] = round(mapping.overlap, 4)
        # v1.4：由来がこのサイクルより前のトークン（由来不明は「前」とみなさず、D と同じく数える）
        tg_prior = [origin_kind(o) != "unknown" and origin_cycle(o) != oc.cycle_id
                    for o in token_origins(end_doc, mapping.tgt_tokens)]
        start_idents = {t.value for t in lex(oc.start_doc.text).tokens if t.kind == "ident"}
        D, D_adapt, ex_rep, ex_ins = compute_D_adapt(mapping.ai_tokens, mapping.tgt_tokens, tg_prior, start_idents)
        d_excluded = ex_rep + ex_ins
        feats["D_integration_replaced"] = ex_rep
        feats["D_integration_inserted"] = ex_ins
        D_norm = compute_D(normalize_identifiers(mapping.ai_tokens), normalize_identifiers(mapping.tgt_tokens))
        text_sim = difflib.SequenceMatcher(
            None, normalize_identifiers(mapping.ai_tokens), normalize_identifiers(mapping.tgt_tokens),
            autojunk=False).ratio()
        if D >= th["D_active"] and D_norm < th["D_active"]:
            review.append("rename_only_suspected")

        sres = analyzer.compare(mapping.ai_src, mapping.tgt_src)
        if sres is None:
            unk.append("S:not_comparable")
        else:
            struct_dist = sres.distance
            S = 1 if (sres.distance >= th["S_dist"] and sres.structural_change) else 0
            feats["S_dist"] = round(sres.distance, 4)
            feats["S_structural_change"] = sres.structural_change
            feats["S_analyzer"] = sres.analyzer

        # 由来（C と I）
        origins = token_origins(end_doc, mapping.tgt_tokens)
        n = len(origins)
        kinds = [origin_kind(o) for o in origins]
        n_paste = sum(k == "ai" for k in kinds)
        n_tr = sum(k == "ai_transcribed" for k in kinds)   # v1.5-dev.3：写し（設定 transcribe がない版では 0）
        n_ai = n_paste + n_tr
        n_typed = sum(k == "typed" for k in kinds)
        n_unknown = sum(k in ("unknown", "other") for k in kinds)
        feats["tgt_tokens"] = n
        feats["origin_counts"] = {k: kinds.count(k) for k in sorted(set(kinds))}
        origin_ok = True
        if n == 0:
            origin_ok = False
            unk.append("origin:empty_target")
        elif oc.gap:
            origin_ok = False
            unk.append("origin:edit_log_gap")
        elif n_unknown / n > th["max_unknown_origin_ratio"]:
            origin_ok = False
            unk.append("origin:too_many_unknown")
        # v1.5-dev.4：C の分母＝対象範囲のうち、このサイクルで入力・変更され、サイクルの終了時点で残っている
        # トークン（文字のどれかの由来がこのサイクル）。サイクル中に入れて消したものは終了時点のコードにないので
        # 数えない。初期コードや前のサイクルから変わらずに残っている部分は含めない。D_adapt で「組み込みのための
        # 変更」（前からある部分）を除くのと同じ考え方で、初期コードの空欄を埋める課題でも、このサイクルで入れた
        # 部分がどれだけ AI 由来かを見る。分子＝そのうち由来が AI（貼り付け ai・写し ai_transcribed）のもの。
        # 旧定義（対象範囲全体を分母とする値）は C_range として記録だけ残す。
        c_rule = cfg.get("C_rule", "range")
        if c_rule not in ("range", "changed_this_cycle"):
            raise ValueError(f"unknown C_rule: {c_rule}")
        here = [any(origin_cycle(lb) == oc.cycle_id for lb in end_doc.origins_for(t.start, t.end))
                for t in mapping.tgt_tokens]
        c_den = sum(here)
        c_paste = sum(h and k == "ai" for h, k in zip(here, kinds))
        c_tr = sum(h and k == "ai_transcribed" for h, k in zip(here, kinds))
        c_num = c_paste + c_tr
        if origin_ok and not oc.edits:
            unk.append("C:no_edit_events")
            C = None
        elif origin_ok and c_rule == "range":
            C = n_ai / n
            feats["C_paste"] = round(n_paste / n, 4)
            feats["C_transcribed"] = round(n_tr / n, 4)
        elif origin_ok:
            feats["C_range"] = round(n_ai / n, 4)
            feats["c_den"], feats["c_num"] = c_den, c_num
            if c_den == 0:
                unk.append("C:no_tokens_changed_in_cycle")
                C = None
            else:
                C = c_num / c_den
                feats["C_paste"] = round(c_paste / c_den, 4)
                feats["C_transcribed"] = round(c_tr / c_den, 4)
        handtyped = (n_typed / n) if origin_ok else None   # 写した文字は typed でないので手入力に数えない

        # I：新規作成・手入力80%以上・構造類似度0.70未満・実行1回以上
        if mapping.kind == "function":
            start_funcs = find_functions(lex(oc.start_doc.text).tokens)
            new_creation: Tri = all(name not in start_funcs for name in mapping.tgt_func_names)
        elif origin_ok:
            this_cycle = sum(origin_cycle(o) == oc.cycle_id for o in origins)
            new_creation = this_cycle / n >= 0.8
        else:
            new_creation = None
        i_val = k_and(
            new_creation,
            ge(handtyped, th["I_handtyped"]),
            None if struct_dist is None else (1.0 - struct_dist) < th["I_struct_sim_max"],
            len(oc.runs) >= 1,
        )
        I = None if i_val is None else int(i_val)
        if oc.gap and I is not None:
            I = None   # v1.2 §2：記録の欠落があるサイクルの由来系特徴（C・I・E）は Unknown
            unk.append("I:edit_log_gap")
        elif I is None:
            unk.append("I:undetermined")
        feats["handtyped_ratio"] = None if handtyped is None else round(handtyped, 4)
    else:
        # 対応付けできない場合、I は「実行0回」なら確定で0（記録の欠落があれば Unknown）
        I = 0 if len(oc.runs) == 0 and not oc.gap else None
        if oc.gap:
            unk.append("I:edit_log_gap")

    feats.update({
        "D": None if D is None else round(D, 4),
        "D_norm": None if D_norm is None else round(D_norm, 4),
        "D_adapt": None if D_adapt is None else round(D_adapt, 4),
        "D_integration_tokens": d_excluded,
        "S": S,
        "C": None if C is None else round(C, 4),
        "I": I,
        "text_similarity": None if text_sim is None else round(text_sim, 4),
        "adopt_unchanged": oc.adopt_unchanged,
    })

    # --- 決定規則（上から順） ---
    # v1.4：規則 1 は T_test、規則 2・3 は D_adapt（v1.3 の規則では T と D）
    T_rule_val = feats[t_rule]
    d_rule = cfg.get("D_rule", "D")
    if d_rule not in ("D", "D_adapt"):
        raise ValueError(f"unknown D_rule: {d_rule}")
    D_rule_val = D if d_rule == "D" else D_adapt
    r1 = k_and(eq1(E), k_or(ge(T_rule_val, th["T_min"]), eq1(I)))
    if r1 is True:
        return RUOutput("Constructive", "rule1",
                        ["E"] + ([t_rule] if T_rule_val >= th["T_min"] else []) + (["I"] if I == 1 else []),
                        feats, unk, review)
    if r1 is None:
        return RUOutput("Unknown", "rule1_undetermined", [], feats, unk, review)

    d_hit = ge(D_rule_val, th["D_active"])
    s_hit = eq1(S)
    q_hit = eq1(Q)
    r2 = k_or(d_hit, s_hit, q_hit)
    if r2 is True:
        basis = [k for k, v in ((d_rule, d_hit), ("S", s_hit), ("Q", q_hit)) if v is True]
        if basis == [d_rule] and "rename_only_suspected" in review:
            review.append("active_by_rename_only")
        return RUOutput("Active", "rule2", basis, feats, unk, review)
    if r2 is None:
        return RUOutput("Unknown", "rule2_undetermined", [], feats, unk, review)

    c_hit = k_and(ge(C, th["C_passive"]), lt(D_rule_val, th["D_active"]))
    # v1.5-dev.4：AI 由来のトークン数（c_num）が c_min_ai_tokens 未満なら、C による規則3を当てはめない
    # （数行の修正例を貼っただけで Passive にしない。写しの判定の合計基準 transcribe.min_total と同じ量）。
    # adopt_unchanged（AI のコードをそのまま採用した記録）による規則3はこの条件の対象外
    c_min = cfg.get("c_min_ai_tokens")
    if c_min is not None and c_hit is True and oc.adopt_unchanged == 0 and feats.get("c_num", 0) < c_min:
        unk.append("C:ai_tokens_below_min")
        return RUOutput("Unknown", "ai_tokens_below_min", [], feats, unk, review)
    r3 = k_or(c_hit, oc.adopt_unchanged > 0)
    if r3 is True:
        return RUOutput("Passive", "rule3", ["C"] if oc.adopt_unchanged == 0 else ["adopt_unchanged"],
                        feats, unk, review)
    return RUOutput("Unknown", "rule4_insufficient_evidence", [], feats, unk, review)


def hand_edit_times(edits, typed_remains: bool) -> list[float]:
    """手入力の編集の時刻（v3.1・v3.2）：打鍵（kind=typed、由来 typed）のうち、削除だけのもの、またはこのサイクルで手で打った
    文字（写しと判定されなかったもの）が残っているときの打鍵。貼り付け・写し・まとめた入力（bulk）は含まない。"""
    return [e.t for e in edits if e.kind == "typed" and isinstance(e.origin, str)
            and origin_kind(e.origin) == "typed" and (e.ins_len == 0 or typed_remains)]


def _compute_E(oc: OpenCycle, unk: list[str], edit_rule: str = "any", run_rule: str = "any",
               hyp_rule: Optional[str] = None, typed_remains: bool = True,
               retest_rule: Optional[str] = None) -> Optional[int]:
    """E（観察可能な検証系列）。hyp_rule="typed_edit_then_2_inputs"（v3.1）のとき、① 仮説型は
    「h3=1 の質問 → 手入力の編集（貼り付け・写しは除く）→ その後、異なる入力 2 種類以上で実行」。
    手入力の編集：打鍵（kind=typed、由来 typed）の編集のうち、削除だけのもの、またはこのサイクルで手で打った文字
    （写しと判定されなかったもの）が残っているときの打鍵（typed_remains）。② 再テスト型は変えない。"""
    # v1.4：「テスト」「再実行」「実行・確認」は実際に動いた実行（T_test に数えるもの）に限る
    if run_rule == "executed":
        runs = [r for r in oc.runs if r.executed]
    elif run_rule == "any":
        runs = oc.runs
    else:
        raise ValueError(f"unknown E_run_rule: {run_rule}")
    if edit_rule == "content_changed":
        edit_recs = [e for e in oc.edits if e.changed]
    elif edit_rule == "any":
        edit_recs = list(oc.edits)
    else:
        raise ValueError(f"unknown E_edit_rule: {edit_rule}")
    edits_t = [e.t for e in edit_recs]
    if hyp_rule not in (None, "typed_edit_then_2_inputs"):
        raise ValueError(f"unknown E_hyp_rule: {hyp_rule}")
    if retest_rule not in (None, "hand_edit"):
        raise ValueError(f"unknown E_retest_rule: {retest_rule}")
    # v3.2：再テスト型の「間の編集」を手入力に限る（入力の条件は変えない）
    retest_t = hand_edit_times(edit_recs, typed_remains) if retest_rule == "hand_edit" else edits_t
    # ② 異なる入力2種類以上でテスト → 修正 → 以前のテストの再実行
    for k, r in enumerate(runs):
        before = runs[:k]
        if len({b.stdin for b in before}) < 2:
            continue
        # before の最後の実行以降、r より前に編集がある
        last_before_t = max(b.t for b in before)
        if not any(last_before_t < t < r.t for t in retest_t):
            continue
        if r.stdin in {b.stdin for b in before}:
            return 1
    # ① 言語化された仮説（h3=1 のプロンプト）→ 対応する変更 → 実行・確認
    hyp_missing = False
    for p in oc.prompts:
        if p.features is None:
            hyp_missing = True
            continue
        if p.features.h3 != 1:
            continue
        if hyp_rule == "typed_edit_then_2_inputs":
            hand = [t for t in hand_edit_times(edit_recs, typed_remains) if t > p.t]
            if hand and len({r.stdin for r in runs if r.t > min(hand)}) >= 2:
                return 1
            continue
        later_edits = [t for t in edits_t if t > p.t]
        if later_edits and any(r.t > min(later_edits) for r in runs):
            return 1
    if oc.gap:
        unk.append("E:edit_log_gap")
        return None
    if hyp_missing:
        unk.append("E:prompt_features_unavailable")
        return None
    return 0
