"""RU：同じサイクルの判定（rule_version v3-same-cycle。2026-12-24）の特徴量と規則。

v1.5 までの `engine/ru.py` の `compute_ru` との違い（それ以外の特徴量・閾値・規則の順は同じ）：
- 使った AI のコードブロック：由来の記録（貼り付けの source・写しの検出）で特定できたブロックと、
  閉じた時点のコードとのトークンの重なりが map_min_overlap 以上のブロックの両方を候補にする（研究者の決定）。
  候補ごとに D_adapt・S・I を計算し、D_adapt は最大値、S と I は一度でも 1 なら 1（深い関与の証拠を採る）。
  どのブロックとも対応付けられない部分は D_adapt・S の計算に使わない。
- C（C_copy）：コード全体のうち、このサイクルで入力・変更され、閉じた時点で残っているトークン（初期コードや前の
  サイクルから変わらない部分は除く）に占める AI 由来（貼り付け・写し）の割合。AI 由来のトークン数も記録する。
- 規則3（P）は C_copy ≥ C_passive かつ D_adapt < D_active かつ AI 由来トークン ≥ c_min_ai_tokens だけ
  （「そのまま採用」の記録 adopt_unchanged による P は外した。研究者の決定）。
必要な記録が欠けている特徴量は 0 にせず None（不明）とし、理由を unknown_reasons に残す。
"""
from __future__ import annotations

import difflib
from typing import Any, Optional

from .clex import find_functions, lex, normalize_identifiers
from .codeblocks import extract_c_blocks
from .document import OriginDoc, origin_cycle, origin_kind
from .models import OpenCycle
from .ru import (Mapping, RUOutput, Tri, _compute_E, compute_D, compute_D_adapt, eq1, ge, hand_edit_times, k_and,
                 k_or, lt, map_block, token_origins)

AI_KINDS = ("ai", "ai_transcribed")


def compute_D_adapt_v32(ai_toks, tg_toks, tg_excl: list[bool], start_idents: set[str]) -> tuple[float, float, int, int]:
    """v3.2：D と D_adapt。v1.4 の D_adapt（サイクルより前の由来の挿入・名前の付け替えを除く）に加え、学習者側のトークンが
    貼り付け・写しで入った AI 由来のもの（tg_excl）による置換と挿入も変更に数えない。D は v1.4 と同じ値。"""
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
            n_ex = sum(tg_excl[j1:j2])
            if n_ex == j2 - j1:
                ex_rep += i2 - i1           # 置き換え先がすべて AI 由来（またはサイクルより前）の置換は数えない
                ex_ins += extra
            elif (i2 - i1 == 1 and j2 - j1 == 1 and ai_toks[i1].kind == "ident" and tg_toks[j1].kind == "ident"
                  and tg_vals[j1] in start_idents):
                ex_rep += 1
            elif extra:
                ex_ins += min(extra, n_ex)
        elif tag == "insert":
            ins += j2 - j1
            ex_ins += sum(tg_excl[j1:j2])
    denom = len(ai_vals) + ins
    D = (dele + rep + ins) / denom if denom else 0.0
    denom_a = denom - ex_ins
    D_adapt = (dele + rep + ins - ex_rep - ex_ins) / denom_a if denom_a else 0.0
    return D, D_adapt, ex_rep, ex_ins
from .structure import StructureAnalyzer


def _block_metrics(m: Mapping, oc: OpenCycle, end_doc: OriginDoc, cfg: dict, analyzer: StructureAnalyzer
                   ) -> dict[str, Any]:
    """1 つの AI のコードブロックとの対応から D・D_adapt・S・I を計算する。"""
    th = cfg["thresholds"]
    out: dict[str, Any] = {"block": f"{m.block.response_id}:{m.block.block_id}", "mapping_kind": m.kind,
                           "mapping_overlap": round(m.overlap, 4), "unknown": [], "review": []}
    tg_origins = token_origins(end_doc, m.tgt_tokens)
    tg_prior = [origin_kind(o) != "unknown" and origin_cycle(o) != oc.cycle_id for o in tg_origins]
    start_idents = {t.value for t in lex(oc.start_doc.text).tokens if t.kind == "ident"}
    if cfg.get("D_S_rule") == "hand_changes_only":
        tg_excl = [pr or origin_kind(o) in AI_KINDS for pr, o in zip(tg_prior, tg_origins)]
        D, D_adapt, ex_rep, ex_ins = compute_D_adapt_v32(m.ai_tokens, m.tgt_tokens, tg_excl, start_idents)
    else:
        D, D_adapt, ex_rep, ex_ins = compute_D_adapt(m.ai_tokens, m.tgt_tokens, tg_prior, start_idents)
    D_norm = compute_D(normalize_identifiers(m.ai_tokens), normalize_identifiers(m.tgt_tokens))
    out.update(D=D, D_adapt=D_adapt, D_norm=D_norm, D_integration_tokens=ex_rep + ex_ins,
               text_similarity=difflib.SequenceMatcher(None, normalize_identifiers(m.ai_tokens),
                                                       normalize_identifiers(m.tgt_tokens),
                                                       autojunk=False).ratio())
    if D >= th["D_active"] and D_norm < th["D_active"]:
        out["review"].append("rename_only_suspected")
    S: Optional[int] = None
    struct_dist = None
    sres = analyzer.compare(m.ai_src, m.tgt_src)
    if sres is None and cfg.get("structure_wrap_fragments"):
        # v3.1：構文解析に失敗した断片（文だけの断片など）は、両方を仮の関数で囲んで再解析する
        wrap = lambda s: "void __fragment__(void) {\n" + s + "\n}\n"
        sres = analyzer.compare(wrap(m.ai_src), wrap(m.tgt_src))
        if sres is not None:
            out["S_wrapped"] = True
    if sres is None:
        out["unknown"].append("S:not_comparable")
    else:
        struct_dist = sres.distance
        S = 1 if (sres.distance >= th["S_dist"] and sres.structural_change) else 0
        out["S_dist"] = round(sres.distance, 4)
    out["S"] = S
    # I：新規作成・手入力 80% 以上・構造類似度 0.70 未満・実行 1 回以上（v1.5 と同じ条件。対象はこのブロックの対応範囲）
    origins = token_origins(end_doc, m.tgt_tokens)
    n = len(origins)
    kinds = [origin_kind(o) for o in origins]
    n_unknown = sum(k in ("unknown", "other") for k in kinds)
    origin_ok = n > 0 and not oc.gap and n_unknown / n <= th["max_unknown_origin_ratio"]
    handtyped = sum(k == "typed" for k in kinds) / n if origin_ok else None
    if m.kind == "function":
        start_funcs = find_functions(lex(oc.start_doc.text).tokens)
        new_creation: Tri = all(name not in start_funcs for name in m.tgt_func_names)
    elif origin_ok:
        new_creation = sum(origin_cycle(o) == oc.cycle_id for o in origins) / n >= th.get("I_new_creation_min", 0.8)
    else:
        new_creation = None
    i_val = k_and(new_creation, ge(handtyped, th["I_handtyped"]),
                  None if struct_dist is None else (1.0 - struct_dist) < th["I_struct_sim_max"],
                  len(oc.runs) >= 1)
    out["I"] = None if i_val is None or oc.gap else int(i_val)
    out["handtyped_ratio"] = None if handtyped is None else round(handtyped, 4)
    return out


def hand_typed_remains(kinds: list[str], ratio_max: float) -> bool:
    """手で打ったトークン（typed）が残り、そのうち写し（ai_transcribed）の割合が ratio_max 未満か（v3.1 の E の仮説型）。"""
    n_typed = sum(k == "typed" for k in kinds)
    n_tr = sum(k == "ai_transcribed" for k in kinds)
    return n_typed > 0 and n_tr / (n_typed + n_tr) < ratio_max


def typing_counts_as_hand(kinds: list[str], ratio_max: float, v32: bool) -> bool:
    """打鍵を手入力の編集として数えるか。v3.1：手で打ったトークンが残り、写しの割合が ratio_max 未満のとき。
    v3.2：写しと判定されたトークンの割合が ratio_max 以上のときだけ写しとみなす（手で打った文字が後の貼り付けで消えて
    何も残っていないときは、写しの証拠がないので手入力に数える）。"""
    if not v32:
        return hand_typed_remains(kinds, ratio_max)
    n_typed = sum(k == "typed" for k in kinds)
    n_tr = sum(k == "ai_transcribed" for k in kinds)
    return not (n_typed + n_tr > 0 and n_tr / (n_typed + n_tr) >= ratio_max)


def _any1(vals: list[Optional[int]]) -> Optional[int]:
    """一度でも 1 なら 1。1 がなく不明があれば None。すべて 0 なら 0。空なら None。"""
    if any(v == 1 for v in vals):
        return 1
    if not vals or any(v is None for v in vals):
        return None
    return 0


def compute_ru_cycle(oc: OpenCycle, end_doc: OriginDoc, cfg: dict, analyzer: StructureAnalyzer,
                     used_blocks: set[tuple[str, str]]) -> RUOutput:
    th = cfg["thresholds"]
    unk: list[str] = []
    review: list[str] = []
    feats: dict[str, Any] = {}

    # --- T（v1.4 の T_test を使う）---
    feats["T_runs"] = len(oc.runs)
    feats["T"] = len({(r.code_hash, r.stdin) for r in oc.runs})
    feats["T_distinct_inputs"] = len({r.stdin for r in oc.runs})
    feats["T_test"] = len({(r.code_hash, r.stdin) for r in oc.runs if r.executed})
    feats["T_fix"] = oc.compile_failures
    # --- Q ---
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
    # --- E ---
    end_lex0 = lex(end_doc.text)
    end_origins0 = token_origins(end_doc, end_lex0.tokens)
    here_kinds = [origin_kind(o) for o in end_origins0 if origin_cycle(o) == oc.cycle_id]
    typed_remains = typing_counts_as_hand(here_kinds, th.get("E_transcribed_ratio_max", 0.8),
                                          cfg.get("D_S_rule") == "hand_changes_only")
    E = _compute_E(oc, unk, cfg.get("E_edit_rule", "content_changed"), cfg.get("E_run_rule", "executed"),
                   cfg.get("E_hyp_rule"), typed_remains, cfg.get("E_retest_rule"))
    v32 = cfg.get("D_S_rule") == "hand_changes_only"
    # v3.2：手入力の変更（削除だけの打鍵を含む。貼り付け・写し・bulk は除く）と、AI のコードを取り込んだか
    hand_change = bool(hand_edit_times([e for e in oc.edits if e.changed], typed_remains))
    ai_imported = bool(used_blocks) or any(k in AI_KINDS for k in here_kinds)
    feats["hand_change"] = hand_change
    feats["E"] = E
    feats["typed_tokens_remain"] = hand_typed_remains(here_kinds, th.get("E_transcribed_ratio_max", 0.8))
    feats["typing_counts_as_hand"] = typed_remains

    # --- 使った AI のコードブロック ---
    blocks = [b for rid, text in oc.responses for b in extract_c_blocks(rid, text)]
    feats["n_code_blocks"] = len(blocks)
    end_src = end_doc.text
    end_lex = lex(end_src)
    no_edit = not oc.edits
    cands: list[Mapping] = []
    feats["used_blocks_by_origin"] = sorted(f"{r}:{b}" for r, b in used_blocks)
    if not blocks:
        unk.append("code:no_code_in_response")
    elif no_edit:
        # dev.8 と同じ：編集が 1 つもなければ、説明の例のコードとの違いを D・S の根拠にしない
        unk += ["D:no_edit_in_cycle", "S:no_edit_in_cycle"]
    else:
        for b in blocks:
            if v32 and (b.response_id, b.block_id) in used_blocks and not any(
                    lb.endswith(f"@{b.response_id}:{b.block_id}") for lb in end_doc.origins):
                # v3.2：貼り付け・写しで入れたが、サイクルの終わりのコードに残っていないブロックは対象外
                feats.setdefault("blocks_not_in_final_code", []).append(f"{b.response_id}:{b.block_id}")
                continue
            m = map_block(b, end_src, end_lex.tokens, th["map_min_overlap"])
            # v3.1：関数単位の対応付けにも重なりの下限を当てる（貼り付け・写しの記録で特定したブロックは除く）
            if m is not None and m.kind == "function" and cfg.get("map_overlap_function") \
                    and (b.response_id, b.block_id) not in used_blocks and m.overlap < th["map_min_overlap"]:
                unk.append(f"D:function_overlap_below_min:{b.response_id}:{b.block_id}")
                m = None
            if m is not None:
                cands.append(m)
            elif (b.response_id, b.block_id) in used_blocks:
                unk.append(f"D:used_block_unmappable:{b.response_id}:{b.block_id}")
        if not cands:
            unk.append("code:unmappable")
    per = [_block_metrics(m, oc, end_doc, cfg, analyzer) for m in cands]
    feats["blocks"] = [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in p.items()
                        if k not in ("unknown", "review")} for p in per]
    D_adapt = D = D_norm = None
    S: Optional[int] = None
    I: Optional[int] = None
    if per:
        best = max(per, key=lambda p: (p["D_adapt"], p["mapping_overlap"]))
        D_adapt, D, D_norm = best["D_adapt"], best["D"], best["D_norm"]
        feats["D_block"] = best["block"]                 # D_adapt を採ったブロック
        feats["D_integration_tokens"] = best["D_integration_tokens"]
        feats["text_similarity"] = round(best["text_similarity"], 4)
        review += best["review"]
        S = _any1([p["S"] for p in per])
        if S is None:
            unk += sorted({u for p in per for u in p["unknown"] if u.startswith("S:")})
        I = _any1([p["I"] for p in per])
        if I is None:
            unk.append("I:edit_log_gap" if oc.gap else "I:undetermined")
        feats["S_blocks"] = [p["block"] for p in per if p["S"] == 1]
    else:
        # どのブロックとも対応付けられない：I は「実行0回」なら確定で 0（記録の欠落があれば不明）
        I = 0 if len(oc.runs) == 0 and not oc.gap else None
        if I is None:
            unk.append("I:edit_log_gap" if oc.gap else "I:no_mapped_block")

    if v32 and not no_edit:
        if not hand_change:
            S = 0                    # 手入力の変更がなければ構造の変更はない
            unk = [u for u in unk if not u.startswith("S:")]
        if ai_imported and not hand_change:
            # AI のコードを取り込み、手入力の変更が一つもない：貼り付けで上書きされて消えた分を変更に数えない
            D_adapt = D = 0.0
            unk = [u for u in unk if not (u.startswith("D:") or u == "code:unmappable")]
            feats["D_S_zero_no_hand_change"] = True

    # --- C_copy（コード全体のうち、このサイクルで入力・変更され、残っているトークン）---
    toks = end_lex.tokens
    here = [any(origin_cycle(lb) == oc.cycle_id for lb in end_doc.origins_for(t.start, t.end)) for t in toks]
    kinds = [origin_kind(o) for o in token_origins(end_doc, toks)]
    c_den = sum(here)
    c_paste = sum(h and k == "ai" for h, k in zip(here, kinds))
    c_tr = sum(h and k == "ai_transcribed" for h, k in zip(here, kinds))
    c_unknown = sum(h and k in ("unknown", "other") for h, k in zip(here, kinds))
    c_num = c_paste + c_tr
    feats.update(c_den=c_den, c_num=c_num, ai_tokens=c_num)
    C: Optional[float] = None
    if oc.gap:
        unk.append("C:edit_log_gap")
    elif no_edit:
        unk.append("C:no_edit_events")
    elif c_den == 0:
        unk.append("C:no_tokens_changed_in_cycle")
    elif c_unknown / c_den > th["max_unknown_origin_ratio"]:
        unk.append("C:too_many_unknown")
    else:
        C = c_num / c_den
        feats["C_paste"] = round(c_paste / c_den, 4)
        feats["C_transcribed"] = round(c_tr / c_den, 4)

    feats.update({"D": None if D is None else round(D, 4), "D_norm": None if D_norm is None else round(D_norm, 4),
                  "D_adapt": None if D_adapt is None else round(D_adapt, 4), "S": S,
                  "C": None if C is None else round(C, 4), "I": I, "adopt_unchanged": oc.adopt_unchanged})

    # --- 規則（上から順。閾値は v1.5 と同じ）---
    T_test = feats["T_test"]
    if cfg.get("ru_rule1") == "E_only":
        r1 = eq1(E)          # v3.1：E=1 → Constructive。E が不明なら保留
    else:
        r1 = k_and(eq1(E), k_or(ge(T_test, th["T_min"]), eq1(I)))
    if r1 is True:
        basis = ["E"] if cfg.get("ru_rule1") == "E_only" else \
            ["E"] + (["T_test"] if T_test >= th["T_min"] else []) + (["I"] if I == 1 else [])
        return RUOutput("Constructive", "rule1", basis, feats, unk, review)
    if r1 is None:
        return RUOutput("Unknown", "rule1_undetermined", [], feats, unk, review)
    d_hit, s_hit, q_hit = ge(D_adapt, th["D_active"]), eq1(S), eq1(Q)
    r2 = k_or(d_hit, s_hit, q_hit)
    if r2 is True:
        basis = [k for k, v in (("D_adapt", d_hit), ("S", s_hit), ("Q", q_hit)) if v is True]
        if basis == ["D_adapt"] and "rename_only_suspected" in review:
            review.append("active_by_rename_only")
        return RUOutput("Active", "rule2", basis, feats, unk, review)
    if r2 is None:
        return RUOutput("Unknown", "rule2_undetermined", [], feats, unk, review)
    c_min = int(cfg.get("c_min_ai_tokens") or 0)
    r3 = k_and(ge(C, th["C_passive"]), lt(D_adapt, th["D_active"]), None if C is None else c_num >= c_min)
    if r3 is True:
        return RUOutput("Passive", "rule3", ["C"], feats, unk, review)
    if ge(C, th["C_passive"]) is True and lt(D_adapt, th["D_active"]) is True and c_num < c_min:
        unk.append("C:ai_tokens_below_min")
        return RUOutput("Unknown", "ai_tokens_below_min", [], feats, unk, review)
    return RUOutput("Unknown", "rule4_insufficient_evidence", [], feats, unk, review)
