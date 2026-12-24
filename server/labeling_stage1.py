"""評定用の資料の第1段階（2026-12-24）：質問の種類（新規質問・追加の質問・off_task）。

    python -m server.labeling make-stage1 --zip export.zip --out labeling_s1/ --seed 20261224 --engine-config <実験時の設定>
    python -m server.labeling score-stage1 --dir labeling_s1/ --labels rater_a.csv rater_b.csv [--gold gold.csv]

- 単位は参加者 × 演習問題の連続した記録。システムが区切ったサイクルは見せない。
- 質問ごとに 1 ページ：その演習問題の始まりから、その質問を送った時点までの記録（質問の原文は見せ、その質問への AI の回答は
  見せない）。評価者は、その質問に答えが返る前までの記録で判定できる。
- 見せないもの：参加者 ID・群・システムの判定（質問の種類・HS・RU）・支援の内容（支援の表示中の操作を含む）・保留した質問
  （v3：前のサイクルの支援を先に出すため AI に送らなかった質問。送り直した質問は見せる）。
- 研究者だけが持つもの（_key/）：key.csv（項目・参加者・群・質問・システムの判定した質問の種類）、manifest.json。
"""
from __future__ import annotations

import csv
import json
import os
import random
from typing import Any, Iterable, Optional

from engine.config import config_hash
from engine.core import Engine
from engine.events import Event, ordered

ROLES = ("new", "followup", "off_task")
NA = "Undeterminable"
ALIASES = {"新規": "new", "新規質問": "new", "追加": "followup", "追加の質問": "followup", "学習と無関係": "off_task",
           "判定不能": NA, "不明": NA}
SHOWN = {"PROMPT_DRAFT_SUBMIT", "AI_RESPONSE", "CODE_EDIT", "COMPILE", "RUN", "TASK_SUBMIT", "CODE_SNAPSHOT"}

GUIDE1 = """# 記入の手引き（第1段階：質問の種類）

各ページは、ある学習者が 1 つの演習問題に取り組んだ記録を、演習問題の始まりから**その質問を送った時点まで**示したものです。
ページの最後の質問（「判定する質問」と表示）について、種類を 1 つ選んでください。その質問への AI の回答は表示しません。
同じ演習問題のページは、質問の順に並んでいます（index.html の順に開く）。前のページの内容を参考にしてかまいませんが、
先のページを見てから前のページの判定を変えないでください。

| 値 | 意味 |
|---|---|
| `new` | 新しい質問：それまでのやり取りの回答やコードについての質問ではなく、別の処理や別の疑問についての援助要請 |
| `followup` | 追加の質問：直前のやり取りの回答やコードについて、意味・理由・正しさ・実行結果・修正を尋ねる質問 |
| `off_task` | 学習と無関係：課題の学習内容と関係のない質問（雑談、エディタ・画面の操作方法だけの質問など） |
| `Undeterminable` | 判定不能 |

区別がはっきりしないときは `followup` とします（システムと同じ決まり）。「新規」「追加」「学習と無関係」「判定不能」と書いてもかまいません。
"""


def _role_of_system(eng: Engine) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for c in eng.cycles:
        for x in c.prompts_detail or []:
            out[x["prompt_event_id"]] = {"role": x["role"], "is_followup": x.get("is_followup"),
                                         "followup_confidence": x.get("followup_confidence"), "cycle_id": c.cycle_id}
        if not c.prompts_detail:      # v1.5 系の記録（質問ごとの内訳がない）：最初の質問が new、残りは followup
            for k, pid in enumerate(c.prompt_event_ids):
                out[pid] = {"role": "new" if k == 0 else "followup", "is_followup": None,
                            "followup_confidence": None, "cycle_id": c.cycle_id}
    for pid in getattr(eng, "_off_task_prompts", set()):
        out[pid] = {"role": "off_task", "is_followup": None, "followup_confidence": None, "cycle_id": None}
    return out


def build_units(pid: str, events: list[Event], cfg: dict, phases: Iterable[str]) -> list[dict[str, Any]]:
    """参加者の記録を演習問題ごとの単位にする。各単位：課題・初期コード・表示する記録・質問の一覧（システムの判定つき）。"""
    evs = ordered(events)
    eng = Engine(cfg)
    for ev in evs:
        eng.ingest(ev)
    eng.finish(evs[-1].t if evs else None)
    sys_role = _role_of_system(eng)
    held = {e.payload.get("prompt_event_id") for e in evs if e.type == "PROMPT_HELD"}
    phases = set(phases)
    units: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for e in evs:
        if e.type == "TASK_START":
            cur = None
            if e.payload.get("phase", "main") in phases:
                cur = {"participant_id": pid, "group": eng.group or "", "task_id": e.task_id,
                       "start_t": e.t, "starter": e.payload.get("starter_code", ""), "events": [], "questions": []}
                units.append(cur)
            continue
        if cur is None or e.task_id != cur["task_id"] or e.in_support or e.type not in SHOWN:
            continue
        if e.type == "PROMPT_DRAFT_SUBMIT":
            if e.event_id in held:
                continue
            r = sys_role.get(e.event_id, {"role": "unknown"})
            cur["questions"].append({"prompt_event_id": e.event_id, "index": len(cur["events"]), **r})
        cur["events"].append(e)
    return [u for u in units if u["questions"]]


def _page(item_id: str, unit: dict[str, Any], qi: int, task_text: str) -> str:
    from .labeling import CSS, _diff_html, _esc, _mmss
    q = unit["questions"][qi]
    shown = unit["events"][:q["index"] + 1]          # その質問を送った時点まで（その質問への回答は含まない）
    parts = [f"<title>{item_id}</title><style>{CSS}</style>", f"<h1>評価項目 {item_id}（第1段階：質問の種類）</h1>",
             "<h2>課題</h2>", f"<pre>{_esc(task_text)}</pre>", "<h2>演習問題の始まりのコード</h2>",
             f"<pre>{_esc(unit['starter']) or '（空）'}</pre>", "<h2>経過</h2>"]
    doc = unit["starter"]
    shown_code = doc
    nq = 0
    typed = [0, 0]

    def flush():
        if typed != [0, 0]:
            parts.append(f"<div class='ev e'><span class='k'>編集（キーボードなど）</span> 挿入 {typed[0]} 文字・削除 {typed[1]} 文字</div>")
            typed[:] = [0, 0]
    for e in shown:
        p = e.payload
        ts = f"<span class='t'>{_mmss(e.t - unit['start_t'])}</span>"
        if e.type == "CODE_SNAPSHOT":
            if isinstance(p.get("text"), str):
                doc = p["text"]
            continue
        if e.type == "CODE_EDIT":
            off, dl, ins = int(p.get("offset", -1)), int(p.get("delete_len", 0)), p.get("insert_text", "")
            if 0 <= off <= len(doc):
                doc = doc[:off] + ins + doc[off + dl:]
            if p.get("kind") == "paste":
                flush()
                parts.append(f"<div class='ev p'>{ts}<span class='k'>貼り付け</span>（{len(ins)} 文字）<pre>{_esc(ins)}</pre></div>")
            else:
                typed[0] += len(ins)
                typed[1] += dl
            continue
        flush()
        if e.type == "PROMPT_DRAFT_SUBMIT":
            nq += 1
            last = e.event_id == q["prompt_event_id"]
            parts.append(f"<div class='ev q'>{ts}<span class='k'>{'▶ 判定する質問' if last else '質問'}（{nq} 番目）</span>"
                         f"<pre>{_esc(p.get('text'))}</pre></div>")
        elif e.type == "AI_RESPONSE":
            parts.append(f"<div class='ev a'>{ts}<span class='k'>AI の回答</span><pre>{_esc(p.get('text'))}</pre></div>")
        elif e.type == "COMPILE" and not p.get("ok"):
            parts.append(f"<div class='ev x'>{ts}<span class='k'>コンパイルエラー</span>{_diff_html(shown_code, doc)}"
                         f"<pre>{_esc(p.get('diagnostics'))}</pre></div>")
            shown_code = doc
        elif e.type == "RUN":
            parts.append(f"<div class='ev r'>{ts}<span class='k'>実行</span>{_diff_html(shown_code, doc)}"
                         f"<table><tr><th>入力</th><th>出力</th></tr><tr><td><pre>{_esc(p.get('stdin'))}</pre></td>"
                         f"<td><pre>{_esc(p.get('stdout'))}</pre></td></tr></table></div>")
            shown_code = doc
        elif e.type == "TASK_SUBMIT":
            parts.append(f"<div class='ev r'>{ts}<span class='k'>提出して採点</span>：{'合格' if p.get('passed') else '不合格'}</div>")
    parts.append("<p class='note'>この質問への AI の回答は表示しません。この質問の種類を判定してください。</p>")
    return "<!doctype html><meta charset='utf-8'>" + "\n".join(parts)


def make_stage1(zip_path: str, out_dir: str, seed: int, phases: list[str], cfg: dict, tasks_dir: str,
                include_notes: bool = False, allow_config_mismatch: bool = False) -> dict:
    from .labeling import read_zip
    from .tasks import load_task
    manifest, logs = read_zip(zip_path)
    notes = {p["participant_id"]: p.get("note", "") for p in manifest.get("participants", [])}
    want = config_hash(cfg)
    used = {pid: next(((e.payload.get("rule_version"), e.payload.get("config_hash")) for e in evs
                       if e.type == "SESSION_START"), (None, None)) for pid, evs in logs.items()}
    mismatch = {pid: v for pid, v in used.items() if v[1] != want and (include_notes or notes.get(pid) != "loadtest")}
    if mismatch and not allow_config_mismatch:
        raise ValueError(f"判定エンジンの設定が実験時と違います（今: {cfg['rule_version']} {want}）: "
                         f"{dict(list(mismatch.items())[:5])}。実験時の設定を --engine-config で渡してください")
    units = []
    for pid in sorted(logs):
        if not include_notes and notes.get(pid) == "loadtest":
            continue
        units.extend(build_units(pid, logs[pid], cfg, phases))
    random.Random(seed).shuffle(units)                 # 単位（参加者×演習問題）の順を混ぜる。単位の中は質問の順
    rdir, kdir = os.path.join(out_dir, "for_raters"), os.path.join(out_dir, "_key")
    os.makedirs(os.path.join(rdir, "items"), exist_ok=True)
    os.makedirs(kdir, exist_ok=True)
    rows, index = [], []
    for k, u in enumerate(units, 1):
        try:
            t = load_task(os.path.join(tasks_dir, f"{u['task_id']}.json"))
            ttext = f"{t.title}\n\n{t.description}"
        except OSError:
            ttext = u["task_id"]
        links = []
        for qi, q in enumerate(u["questions"]):
            iid = f"U{k:03d}-Q{qi + 1:02d}"
            with open(os.path.join(rdir, "items", f"{iid}.html"), "w", encoding="utf-8") as f:
                f.write(_page(iid, u, qi, ttext))
            links.append(f"<a href='items/{iid}.html'>{iid}</a>")
            rows.append({"item_id": iid, "unit": f"U{k:03d}", "participant_id": u["participant_id"], "group": u["group"],
                         "task_id": u["task_id"], "prompt_event_id": q["prompt_event_id"], "question_no": qi + 1,
                         "sys_role": q.get("role", "unknown"), "sys_is_followup": q.get("is_followup"),
                         "sys_followup_confidence": q.get("followup_confidence"), "sys_cycle_id": q.get("cycle_id")})
        index.append(f"<li>U{k:03d}：{' → '.join(links)}</li>")
    from .labeling import CSS
    with open(os.path.join(rdir, "index.html"), "w", encoding="utf-8") as f:
        f.write(f"<!doctype html><meta charset='utf-8'><title>第1段階</title><style>{CSS}</style>"
                f"<h1>第1段階：質問の種類（{len(rows)} 問・{len(units)} 単位）</h1>"
                f"<p>記入は guide.md を読んでから。単位ごとに左から順に開く。</p><ol>{''.join(index)}</ol>")
    with open(os.path.join(rdir, "label_sheet.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item_id", "type", "note"])
        for r in rows:
            w.writerow([r["item_id"], "", ""])
    with open(os.path.join(rdir, "guide.md"), "w", encoding="utf-8") as f:
        f.write(GUIDE1)
    with open(os.path.join(kdir, "key.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["item_id"])
        w.writeheader()
        w.writerows(rows)
    info = {"stage": 1, "source_zip": os.path.basename(zip_path), "seed": seed, "phases": phases, "items": len(rows),
            "units": len(units), "participants": len({r["participant_id"] for r in rows}),
            "rule_version": cfg["rule_version"], "config_hash": want, "config_mismatch_participants": sorted(mismatch)}
    with open(os.path.join(kdir, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    return info


# ==================================================================== 集計
def read_type_labels(path: str) -> dict[str, str]:
    out = {}
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            iid = (row.get("item_id") or "").strip()
            v = (row.get("type") or "").strip()
            if iid:
                out[iid] = ALIASES.get(v, v)
    return out


def stage1_complete(dir_: str, label_paths: list[str]) -> dict[str, int]:
    """第1段階の記入が終わっているか（評価者ごとの未記入の数）。"""
    key = _read_key(dir_)
    return {os.path.basename(p): sum(1 for i in key if not read_type_labels(p).get(i)) for p in label_paths}


def _read_key(dir_: str) -> dict[str, dict]:
    with open(os.path.join(dir_, "_key", "key.csv"), encoding="utf-8-sig", newline="") as f:
        return {r["item_id"]: r for r in csv.DictReader(f)}


def score_stage1(dir_: str, label_paths: list[str], gold_path: Optional[str] = None) -> dict:
    from .labeling import cohen_kappa, confusion, fleiss_kappa
    key = _read_key(dir_)
    raters = {os.path.splitext(os.path.basename(p))[0]: read_type_labels(p) for p in label_paths}
    cats = (*ROLES, NA)
    ids = [i for i in key if all(r.get(i) for r in raters.values())]
    table = [[r[i] for r in raters.values()] for i in ids]
    res: dict[str, Any] = {"stage": 1, "items": len(key), "raters": list(raters)}
    ir: dict[str, Any] = {"n": len(ids), "percent_agreement": None if not ids else sum(len(set(t)) == 1 for t in table) / len(ids),
                          "fleiss_kappa": fleiss_kappa(table, cats)}
    if len(raters) == 2:
        ir["cohen_kappa"] = cohen_kappa([t[0] for t in table], [t[1] for t in table])
    res["inter_rater"] = ir
    res["judgeable_rate_by_rater"] = {n: (sum(1 for i in key if r.get(i) in ROLES) / len(key) if key else None)
                                      for n, r in raters.items()}
    if gold_path:
        gold, res["gold"] = read_type_labels(gold_path), "consensus_file"
    else:
        gold = {i: t[0] for i, t in zip(ids, table) if len(set(t)) == 1}
        res["gold"] = "unanimous_only"
    gid = [i for i in key if gold.get(i) in ROLES]
    g = [gold[i] for i in gid]
    s = [key[i]["sys_role"] for i in gid]
    res["system_vs_gold"] = {"n": len(gid), "accuracy": None if not gid else sum(a == b for a, b in zip(g, s)) / len(gid),
                             "cohen_kappa": cohen_kappa(g, s) if gid else None,
                             "confusion_gold_by_system": confusion(g, s, ROLES, (*ROLES, "unknown")),
                             "n_gold_undeterminable": sum(1 for i in key if gold.get(i) == NA)}
    return res
