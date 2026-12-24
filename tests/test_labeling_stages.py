"""2026-12-24：評定用の資料を 2 段階に（第1段階：質問の種類、第2段階：HS と RU）と、集計の追加。"""
import csv
import json

import pytest

from engine import make_config
from server.labeling import make, score
from server.labeling_stage1 import make_stage1, score_stage1, stage1_complete

from server_helpers import PROG_A, F, FakeSandbox, Script, code_block, make_app, start
from test_server_v12 import paste_items, raw

V3 = make_config()


def _run(app, script, group, tag):
    s = start(app, group)
    qs = [(f"{tag}-全部書いて", F(h1=1)), (f"{tag}-なぜ a[0]？", F(followup=1, asks=1)),
          (f"{tag}-別の疑問", F(h2=1)), (f"{tag}-昼ごはん", F(off=1))]
    for q, feats in qs:
        script.features[q] = feats
        s.check_synced(s.next_seq - 1)
        r = s.submit_prompt(q)
        if (r.get("state") or {}).get("support"):
            sup = r["state"]["support"]
            s.support_end(sup["opportunity_id"], "skipped", skip_reason=0)
            if r.get("stage") == "held_for_support":
                s.submit_prompt(q)                    # 保留した質問を送り直す
        base = s.next_seq
        s.client_events(paste_items(s, base) + [raw(s, base + 2, "CODE_EDIT", {
            "offset": 0, "delete_len": 0, "insert_text": "// 追記\n", "kind": "typed"})], s.page_id)
        s.run_code(s.engine.doc.text, "1 2\n")
    s.task_submit(s.engine.doc.text)
    s.force_next_phase()
    return s


@pytest.fixture()
def v3zip(tmp_path):
    script = Script()
    script.chat = lambda q: "回答です。\n\n" + code_block(PROG_A)
    app = make_app(tmp_path / "data", script, sandbox=FakeSandbox({"1 2\n": "3\n"}), engine_cfg=V3,
                   server_overrides={"support": {"support_generation": "rule", "skip_min_seconds": 0}})
    sa = _run(app, script, "adaptive", "a")
    su = _run(app, script, "uniform", "u")
    z = tmp_path / "export.zip"
    z.write_bytes(app.export_zip())
    return z, (sa, su)


def test_stage1_one_page_per_question_without_its_answer_and_without_identity(tmp_path, v3zip):
    z, (sa, su) = v3zip
    out = tmp_path / "s1"
    info = make_stage1(str(z), str(out), 5, ["main"], V3, "tasks")
    assert info["stage"] == 1 and info["units"] >= 2
    key = list(csv.DictReader(open(out / "_key" / "key.csv", encoding="utf-8-sig")))
    assert {r["sys_role"] for r in key} <= {"new", "followup", "off_task", "unknown"}
    assert any(r["sys_role"] == "off_task" for r in key) and any(r["sys_role"] == "followup" for r in key)
    for r in key:
        page = (out / "for_raters" / "items" / f"{r['item_id']}.html").read_text(encoding="utf-8")
        for secret in (sa.pid, su.pid, "adaptive", "uniform", "Passive", "cycle", "支援", "followup", "off_task"):
            assert secret not in page, (r["item_id"], secret)
        assert "▶ 判定する質問" in page
        # 判定する質問より後の記録（その質問への回答を含む）は出さない
        tail = page.split("▶ 判定する質問")[1]
        assert "class='ev a'" not in tail
    # 同じ単位の 2 問目のページには 1 問目の回答が出る（その質問に答えが返る前までの記録）
    u = [r for r in key if r["unit"] == key[0]["unit"]]
    if len(u) > 1:
        p2 = (out / "for_raters" / "items" / f"{u[1]['item_id']}.html").read_text(encoding="utf-8")
        assert "class='ev a'" in p2.split("▶ 判定する質問")[0]
    sheet = list(csv.reader(open(out / "for_raters" / "label_sheet.csv", encoding="utf-8-sig")))
    assert sheet[0] == ["item_id", "type", "note"] and len(sheet) == len(key) + 1


def _fill(path, src, value_of):
    rows = list(csv.DictReader(open(src, encoding="utf-8-sig")))
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(list(rows[0]))
        for r in rows:
            w.writerow([r["item_id"]] + value_of(r["item_id"]) + [""] * (len(rows[0]) - 1 - len(value_of(r["item_id"]))))


def test_stage1_score_and_stage2_gate(tmp_path, v3zip):
    z, _ = v3zip
    s1 = tmp_path / "s1"
    make_stage1(str(z), str(s1), 5, ["main"], V3, "tasks")
    key = {r["item_id"]: r for r in csv.DictReader(open(s1 / "_key" / "key.csv", encoding="utf-8-sig"))}
    sheet = s1 / "for_raters" / "label_sheet.csv"
    a, b, half = tmp_path / "rater_a.csv", tmp_path / "rater_b.csv", tmp_path / "rater_half.csv"
    _fill(a, sheet, lambda i: [key[i]["sys_role"] if key[i]["sys_role"] != "unknown" else "new"])
    _fill(b, sheet, lambda i: ["followup"])
    ids = list(key)
    _fill(half, sheet, lambda i: ["new"] if i == ids[0] else [""])
    res = score_stage1(str(s1), [str(a), str(b)])
    assert res["inter_rater"]["n"] == len(key) and "cohen_kappa" in res["inter_rater"]
    assert res["judgeable_rate_by_rater"]["rater_a"] == 1.0
    res = score_stage1(str(s1), [str(a), str(b)], gold_path=str(a))
    assert res["system_vs_gold"]["accuracy"] == 1.0 and "confusion_gold_by_system" in res["system_vs_gold"]
    # 第2段階は、第1段階の記入が終わってから
    assert stage1_complete(str(s1), [str(half)])["rater_half.csv"] == len(key) - 1
    with pytest.raises(ValueError, match="第1段階"):
        make(str(z), str(tmp_path / "s2x"), 7, ["main"], V3, "tasks", stage1=(str(s1), [str(half)]))
    info = make(str(z), str(tmp_path / "s2"), 7, ["main"], V3, "tasks", stage1=(str(s1), [str(a), str(b)]))
    assert info["items"] >= 2


def test_stage2_uses_cycle_hs_and_reports_judgeable_rates(tmp_path, v3zip):
    z, _ = v3zip
    out = tmp_path / "s2"
    make(str(z), str(out), 7, ["main"], V3, "tasks")
    key = list(csv.DictReader(open(out / "_key" / "key.csv", encoding="utf-8-sig")))
    from engine import replay
    from server.labeling import read_zip
    _, logs = read_zip(str(z))
    cyc = {(pid, c.cycle_id): c for pid, evs in logs.items() for c in replay(evs, V3).cycles}
    for r in key:
        c = cyc[(r["participant_id"], r["cycle_id"])]
        assert r["sys_hs"] == (c.hs_cycle or "Unknown") and r["sys_hs_first"] == (c.hs or "Unknown")
    sheet = out / "for_raters" / "label_sheet.csv"
    a, b = tmp_path / "ra.csv", tmp_path / "rb.csv"
    _fill(a, sheet, lambda i: ["Passive", "Undeterminable"])
    _fill(b, sheet, lambda i: ["Passive", "Passive"])
    res = score(str(out), [str(a), str(b)])
    jr = res["judgeable_rate"]
    assert jr["raters"]["ra"] == {"HS": 1.0, "RU": 0.0, "both": 0.0}
    assert jr["raters"]["rb"]["both"] == 1.0 and set(jr["system"]) == {"HS", "RU", "both"}
    assert "cohen_kappa_gold_vs_system" in res["HS_all"]


def test_cli_requires_stage1_or_explicit_skip(tmp_path, v3zip):
    from server.labeling import main
    z, _ = v3zip
    ec = tmp_path / "cfg.json"
    ec.write_text(json.dumps(V3, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["make", "--zip", str(z), "--out", str(tmp_path / "o"), "--seed", "1", "--engine-config", str(ec)])
    main(["make-stage1", "--zip", str(z), "--out", str(tmp_path / "s1"), "--seed", "1", "--engine-config", str(ec)])
    assert (tmp_path / "s1" / "for_raters" / "guide.md").exists()
