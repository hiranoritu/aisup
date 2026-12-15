"""支援問題の作り方 sp-2（2026-12-15）：問題バンクとルールによる組み立て。LLM で問題を作らない。

  問題の分解（P-P）・自力応用（C-A）  ：問題バンクから出す
  動作予測・検証（C-P）・Trace-and-Predict（一律群）：ルールで組み立てる（作れなければ予備問題）
  自己説明（A-P）                    ：ルールで組み立てる（作れなければ予備問題）

組み立てに使うコードの出どころ（優先順。2026-12-15 研究者の決定）：
  (1) learner_program：直前のサイクル（RU(n−1) の判定に使ったサイクル）で AI 由来（貼り付け・写し）と判定された
      コードが今もエディタに残っていれば、学習者の現在のプログラム全体
  (2) ai_response    ：今回の AI 回答のコード（完成プログラム、または関数だけなら課題の枠 predict_harness に組み込む）
  (3) fallback       ：問題バンクの予備問題
バンクの問題は、同じ学習者にまだ出していないものを、ハッシュで決まった順に出す。一巡したら最初に戻り
repeat_shown=1 を記録する。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional

from .sandbox import DockerSandbox, output_has_address, src_prints_address, verify_program
from .support import Attempt, GenResult, norm_output, pick_ai_code, stable_order
from .support_bank import Bank
from .support_rules import apply_transform, embed_in_harness, functions_only, has_main, pick_lines
from .tasks import Task

# sp-2（2026-12-15）：問題バンクとルールによる組み立て、30 秒のスキップ、形だけの解答の印。
# sp-3（2026-12-15）：支援の画面に学習者の今のコード（public.context_code）を一緒に表示する
SUPPORT_SPEC_VERSION = "sp-3"
PREDICT_TYPES = ("predict_verify", "trace_predict")


@dataclass
class RuleContext:
    participant_id: str
    task: Task
    response_id: Optional[str]
    response_text: str
    learner_src: str = ""
    # 直前のサイクルで AI 由来と判定された文字を含む行（1 始まり）。None または空なら (1) は使わない
    learner_ai_lines: Optional[set[int]] = None
    shown: dict[str, list[str]] = field(default_factory=dict)   # 種類 → この学習者・この課題で出した問題の ID


def pick_bank_item(items: list[dict[str, Any]], seed: str, shown_ids: list[str]) -> tuple[Optional[dict], int]:
    """まだ出していないものをハッシュで決まった順に。一巡したら最初から（repeat_shown=1）。"""
    if not items:
        return None, 0
    order = stable_order(seed, [x["id"] for x in items])
    ordered = [items[i] for i in order]
    for it in ordered:
        if it["id"] not in shown_ids:
            return it, 0
    ids = {x["id"] for x in items}
    n = sum(1 for s in shown_ids if s in ids)
    return ordered[n % len(ordered)], 1


def _steps_text(steps: list[str]) -> str:
    return " → ".join(f"{i + 1}. {s}" for i, s in enumerate(steps))


def _check_runs(runs: list[dict[str, Any]], stdin: str) -> tuple[bool, str, str]:
    """同じ入力の繰り返し実行が sandbox の検査をすべて満たすか（verify_program と同じ条件）。"""
    outs = []
    for r in runs:
        if r.get("timed_out"):
            return False, "timeout", ""
        if r.get("sanitizer"):
            return False, "sanitizer_error", ""
        if r.get("truncated"):
            return False, "output_too_large", ""
        if r.get("exit_code") != 0:
            return False, "nonzero_exit", ""
        if output_has_address(r.get("stdout", "")):
            return False, "output_has_address", ""
        outs.append(r.get("stdout", ""))
    if not outs:
        return False, "no_run", ""
    if any(o != outs[0] for o in outs):
        return False, "nondeterministic_output", ""
    return True, "", outs[0]


class RuleSupportBuilder:
    def __init__(self, sandbox: DockerSandbox, cfg: dict, bank: Bank) -> None:
        self.sb = sandbox
        self.cfg = cfg          # server_config
        self.bank = bank

    @property
    def scfg(self) -> dict[str, Any]:
        return self.cfg["support"]

    def _meta(self, **kw) -> dict[str, Any]:
        return {"support_spec_version": SUPPORT_SPEC_VERSION, "generation": "rule", **kw}

    # ------------------------------------------------------------------ 入口
    def generate(self, support_type: str, opportunity_id: str, ctx: RuleContext) -> GenResult:
        t0 = time.monotonic()
        if support_type == "decompose":
            return self._from_bank_decompose(opportunity_id, ctx)
        if support_type == "apply_variation":
            return self._from_bank_apply(opportunity_id, ctx)
        if support_type in PREDICT_TYPES:
            return self._predict(support_type, opportunity_id, ctx, t0)
        if support_type == "self_explain":
            return self._self_explain(opportunity_id, ctx)
        raise ValueError(support_type)

    def _bank_pick(self, ctx: RuleContext, kind: str) -> tuple[Optional[dict], int]:
        items = self.bank.items(ctx.task.task_id, kind)
        return pick_bank_item(items, f"{ctx.participant_id}:{ctx.task.task_id}:{kind}", ctx.shown.get(kind, []))

    def _bank_meta(self, kind: str, item: dict, repeat: int, source: str, **kw) -> dict[str, Any]:
        return self._meta(source=source, bank_kind=kind, bank_item_id=item["id"], bank_status=item["status"],
                          repeat_shown=repeat, **kw)

    def _mis_feedback(self, mids: list[Optional[str]]) -> dict[str, str]:
        out = {}
        for m in mids:
            mm = self.bank.misconception(m) if m else None
            if mm:
                out[m] = mm["explanation"]
        return out

    # ------------------------------------------------------------------ 問題の分解・自力応用
    def _from_bank_decompose(self, opp: str, ctx: RuleContext) -> GenResult:
        item, rep = self._bank_pick(ctx, "decompose")
        if item is None:
            return GenResult(False, "no_bank_item", meta=self._meta(source="bank", bank_kind="decompose"))
        choices = [_steps_text(item["steps"])] + [_steps_text(d["steps"]) for d in item["distractors"]]
        mids = [None] + [d.get("misconception") for d in item["distractors"]]
        order = stable_order(opp, choices)
        public = {"kind": "choice", "question": item["question"], "choices": [choices[i] for i in order],
                  "support_type": "decompose"}
        key = {"answer_index": order.index(0), "hint": item["hint"], "explanation": item.get("explanation", ""),
               "choice_misconceptions": [mids[i] for i in order], "misconception_feedback": self._mis_feedback(mids)}
        meta = self._bank_meta("decompose", item, rep, "bank",
                               distractor_misconceptions=[{"choice_index": k, "misconception": mids[i]}
                                                          for k, i in enumerate(order) if i != 0])
        return GenResult(True, "", public, key, [Attempt(None, "")], None, meta)

    def _from_bank_apply(self, opp: str, ctx: RuleContext) -> GenResult:
        item, rep = self._bank_pick(ctx, "apply_variation")
        if item is None:
            return GenResult(False, "no_bank_item", meta=self._meta(source="bank", bank_kind="apply_variation"))
        expected = {t["stdin"]: t["expected"] for t in item["tests"]}
        public = {"kind": "code", "question": item["question"], "starter_code": item["starter_code"],
                  "tests": list(expected), "support_type": "apply_variation"}
        key = {"expected": expected, "reference_solution": item["reference_solution"], "hint": item["hint"]}
        return GenResult(True, "", public, key, [Attempt(None, "")], None,
                         self._bank_meta("apply_variation", item, rep, "bank"))

    # ------------------------------------------------------------------ 動作予測・検証（Trace-and-Predict も同じ）
    def _sources(self, ctx: RuleContext, for_predict: bool) -> list[tuple[str, str, Optional[str]]]:
        """(source, プログラム, 使った AI のブロック)。動作予測では実行できる形にしたもの。"""
        out: list[tuple[str, str, Optional[str]]] = []
        if ctx.learner_ai_lines:
            out.append(("learner_program", ctx.learner_src, None))
        pick = pick_ai_code(ctx.response_id or "", ctx.response_text) if ctx.response_text else None
        if pick:
            block_id, code = pick
            ref = f"{ctx.response_id}:{block_id}"
            if not for_predict:
                out.append(("ai_response", code, ref))
            elif has_main(code):
                out.append(("ai_response", code, ref))
            elif functions_only(code):
                harness = self.bank.task_part(ctx.task.task_id, "predict_harness")
                if harness is not None:
                    out.append(("ai_response", embed_in_harness(harness["program"], code), ref))
        return out

    def _predict(self, st: str, opp: str, ctx: RuleContext, t0: float) -> GenResult:
        budget = float(self.scfg["generation_timeout_s"])
        tried: list[dict[str, Any]] = []
        inputs_part = self.bank.task_part(ctx.task.task_id, "predict_inputs")
        if inputs_part is not None:
            inputs = inputs_part["inputs"]
            order = [inputs[i] for i in stable_order(f"{opp}:inputs", inputs)]
            for source, prog, ref in self._sources(ctx, True):
                if time.monotonic() - t0 > budget:
                    tried.append({"source": source, "reason": "generation_timeout"})
                    break
                r = self._construct_predict(st, opp, ctx, source, prog, ref, order, t0, budget)
                if isinstance(r, GenResult):
                    r.meta["construction_tried"] = tried
                    return r
                tried.append({"source": source, **r})
        else:
            tried.append({"source": None, "reason": "predict_inputs_unavailable"})
        item, rep = self._bank_pick(ctx, "predict_fallback")
        if item is None:
            return GenResult(False, "no_fallback_item",
                             meta=self._meta(source="fallback", construction_tried=tried))
        answer = norm_output(item["answer"])
        wrong, mids = [], []
        seen = {answer}
        for d in item["distractors"]:
            o = norm_output(d["output"])
            if o and o not in seen:
                seen.add(o)
                wrong.append(o)
                mids.append(d.get("misconception"))
        choices = [answer] + wrong[:3]
        mids = [None] + mids[:3]
        order = stable_order(opp, choices)
        public = {"kind": "choice", "question": item.get("question") or self.scfg["predict_question"],
                  "code": item["program"], "stdin": item["stdin"], "choices": [choices[i] for i in order],
                  "support_type": st}
        key = {"answer_index": order.index(0), "actual_output": item["answer"], "hint": item["hint"],
               "choice_misconceptions": [mids[i] for i in order], "misconception_feedback": self._mis_feedback(mids)}
        meta = self._bank_meta("predict_fallback", item, rep, "fallback", input=item["stdin"],
                               distractor_misconceptions=[{"choice_index": k, "misconception": mids[i]}
                                                          for k, i in enumerate(order) if i != 0],
                               construction_tried=tried)
        return GenResult(True, "", public, key, [Attempt(None, "")], None, meta)

    def _construct_predict(self, st, opp, ctx, source, prog, ref, inputs, t0, budget) -> Any:
        """組み立てられれば GenResult、だめなら理由の dict。"""
        if src_prints_address(prog):
            return {"reason": "prints_address"}
        repeats = int(self.scfg["verify_repeats"])
        res = self.sb.run(prog, [s for s in inputs for _ in range(repeats)])
        if not res.ok:
            return {"reason": "sandbox_error:" + res.error}
        if not res.compile.get("ok"):
            return {"reason": "compile_failed"}
        stdin = actual = None
        reasons = {}
        for k, s in enumerate(inputs):
            ok, why, out = _check_runs(res.runs[k * repeats:(k + 1) * repeats], s)
            if ok and not norm_output(out):
                ok, why = False, "empty_output"
            if ok and len(out.splitlines()) > int(self.scfg["predict_max_output_lines"]):
                ok, why = False, "output_too_long"
            if ok:
                stdin, actual = s, out
                break
            reasons[s] = why
        if stdin is None:
            return {"reason": "no_runnable_input", "inputs": reasons}
        correct = norm_output(actual)
        seen = {correct}
        wrong: list[str] = []
        dmeta: list[dict[str, Any]] = []
        checks: list[dict[str, Any]] = []
        max_d = int(self.scfg["max_distractors"])
        for mid, m in self.bank.misconceptions.items():
            if not self.bank.usable(m):
                continue
            for tr in m.get("transforms", []):
                if len(wrong) >= max_d:
                    break
                if time.monotonic() - t0 > budget:
                    checks.append({"misconception": mid, "transform": tr, "result": "generation_timeout"})
                    break
                mutated = apply_transform(tr, prog, list(ctx.task.target_functions))
                if mutated is None:
                    checks.append({"misconception": mid, "transform": tr, "result": "not_applicable"})
                    continue
                v = verify_program(self.sb, mutated, [stdin], repeats)
                if not v.ok:
                    checks.append({"misconception": mid, "transform": tr, "result": "verify:" + v.reason})
                    continue
                o = norm_output(v.outputs[stdin])
                if not o or o in seen or len(o.splitlines()) > int(self.scfg["predict_max_output_lines"]):
                    checks.append({"misconception": mid, "transform": tr,
                                   "result": "same_as_correct" if o == correct else
                                   ("duplicate" if o in seen else "unusable_output")})
                    continue
                seen.add(o)
                wrong.append(o)
                dmeta.append({"misconception": mid, "transform": tr})
                checks.append({"misconception": mid, "transform": tr, "result": "used"})
        if len(wrong) < int(self.scfg["min_distractors"]):
            return {"reason": "insufficient_distractors", "distractors": len(wrong), "checks": checks}
        choices = [correct] + wrong
        mids = [None] + [d["misconception"] for d in dmeta]
        trs = [None] + [d["transform"] for d in dmeta]
        order = stable_order(opp, choices)
        public = {"kind": "choice", "question": self.scfg["predict_question"], "code": prog, "stdin": stdin,
                  "choices": [choices[i] for i in order], "support_type": st}
        key = {"answer_index": order.index(0), "actual_output": actual, "hint": self.scfg["predict_hint"],
               "choice_misconceptions": [mids[i] for i in order], "misconception_feedback": self._mis_feedback(mids)}
        meta = self._meta(source=source, source_block=ref, bank_item_id=None, bank_status=None, repeat_shown=0,
                          input=stdin, verification={"correct": "ok", "transforms": checks},
                          distractor_misconceptions=[{"choice_index": k, "misconception": mids[i], "transform": trs[i]}
                                                     for k, i in enumerate(order) if i != 0])
        return GenResult(True, "", public, key, [Attempt(None, "", meta["verification"])], ref, meta)

    # ------------------------------------------------------------------ 自己説明
    def _self_explain(self, opp: str, ctx: RuleContext) -> GenResult:
        max_lines = int(self.scfg["self_explain_max_lines"])
        tried: list[dict[str, Any]] = []
        for source, code, ref in self._sources(ctx, False):
            allowed = ctx.learner_ai_lines if source == "learner_program" else None
            pick = pick_lines(code, list(ctx.task.target_functions), max_lines, allowed)
            if pick is None:
                tried.append({"source": source, "reason": "no_line_matched"})
                continue
            rub = self.bank.rubrics.get(pick.category)
            if not self.bank.usable(rub):
                tried.append({"source": source, "reason": f"rubric_unavailable:{pick.category}"})
                continue
            crit = rub["criteria"]
            public = {"kind": "text", "question": self.scfg["self_explain_question"], "code": code,
                      "highlight_lines": pick.lines, "support_type": "self_explain"}
            key = {"rubric": [c["text"] for c in crit], "rubric_ids": [c["id"] for c in crit],
                   "model_answer": "", "hint": rub["hint"]}
            meta = self._meta(source=source, source_block=ref, bank_item_id=None, bank_status=None, repeat_shown=0,
                              lines=pick.lines, line_reason=pick.category, rubric_ids=key["rubric_ids"],
                              construction_tried=tried)
            return GenResult(True, "", public, key, [Attempt(None, "")], ref, meta)
        item, rep = self._bank_pick(ctx, "self_explain_fallback")
        if item is None:
            return GenResult(False, "no_fallback_item", meta=self._meta(source="fallback", construction_tried=tried))
        crit = self.bank.rubric_criteria(item["rubric_ids"])
        public = {"kind": "text", "question": item.get("question") or self.scfg["self_explain_question"],
                  "code": item["code"], "highlight_lines": sorted(set(item["lines"])), "support_type": "self_explain"}
        key = {"rubric": [c["text"] for c in crit], "rubric_ids": [c["id"] for c in crit],
               "model_answer": item.get("model_answer", ""), "hint": item["hint"]}
        meta = self._bank_meta("self_explain_fallback", item, rep, "fallback", lines=public["highlight_lines"],
                               line_reason=item["concept"], rubric_ids=key["rubric_ids"], construction_tried=tried)
        return GenResult(True, "", public, key, [Attempt(None, "")], None, meta)
