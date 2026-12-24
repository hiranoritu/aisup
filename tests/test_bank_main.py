"""2026-12-24：本検証の設定（support_bank_status="main"。確認済みの問題だけ）で問題バンクが使えるか、と版・ハッシュの記録。

- 本検証の設定（server_config.json）を読み、下書きが 0 問で警告がないこと
- 確認済みの全問の正答をサンドボックスで実行して確かめる（Docker がない環境では飛ばす）
- 4 つの演習問題 × 5 種類の支援（問題の分解・自力応用・動作予測・自己説明・質問の具体化）が組み立てられること
  （一律群の Trace-and-Predict も）
- 中身が記録した版から変わったら、起動時・preflight で警告し、SESSION_START に版とハッシュが残ること
"""
import json
import os
import shutil

import pytest

from server.preflight import check
from server.sandbox import DockerSandbox, verify_program
from server.settings import abspath, load_server_config
from server.support import norm_output
from server.support_bank import LOCK_FILE, bank_fingerprint, load_bank, lock_status
from server.support_build import RuleContext, RuleSupportBuilder
from server.support_rules import embed_in_harness
from server.tasks import load_task
from server_helpers import Script, make_app, start

TASKS = ["main_swap", "main_minmax", "main_sumavg", "main_scale"]
SB = DockerSandbox()
needs_docker = pytest.mark.skipif(not SB.available(), reason="Docker か sandbox イメージ（aisup-sandbox:1）がない")
MAIN = load_server_config(abspath("server_config.json"))
RULE_MAIN = {"support": {"support_generation": "rule", "support_bank_status": "main"}}


def main_bank():
    sc = MAIN["support"]
    return load_bank(abspath(sc["supports_dir"]), TASKS, sc["support_bank_status"])


def test_server_config_is_main_and_no_drafts_left():
    assert MAIN["support"]["support_bank_status"] == "main"
    b = main_bank()
    assert b.warnings == [] and b.lock["problem"] is None and b.lock["bank_version"] == "sb-1"
    statuses = []
    for t in b.tasks.values():
        for k in ("decompose", "apply_variation", "predict_fallback", "self_explain_fallback"):
            statuses += [x["status"] for x in t[k]]
        statuses += [t["predict_inputs"]["status"], t["predict_harness"]["status"]]
    statuses += [m["status"] for m in b.misconceptions.values()] + [r["status"] for r in b.rubrics.values()]
    assert statuses and set(statuses) == {"reviewed"}


@needs_docker
def test_all_answers_verified_in_sandbox_with_main_bank():
    b = main_bank()
    for tid in TASKS:
        t = b.tasks[tid]
        for a in b.items(tid, "apply_variation"):
            v = verify_program(SB, a["reference_solution"], [x["stdin"] for x in a["tests"]])
            assert v.ok, (a["id"], v.reason)
            for x in a["tests"]:
                assert norm_output(v.outputs[x["stdin"]]) == norm_output(x["expected"]), (a["id"], x)
        for p in b.items(tid, "predict_fallback"):
            v = verify_program(SB, p["program"], [p["stdin"]])
            assert v.ok and norm_output(v.outputs[p["stdin"]]) == norm_output(p["answer"]), p["id"]
            assert all(norm_output(d["output"]) != norm_output(p["answer"]) for d in p["distractors"]), p["id"]
        for s in b.items(tid, "self_explain_fallback"):
            assert SB.run(s["code"], []).compile.get("ok"), s["id"]
        ref = load_task(abspath(f"tasks/{tid}.json")).reference_solution
        v = verify_program(SB, embed_in_harness(t["predict_harness"]["program"], ref[:ref.index("int main(void)")]),
                           t["predict_inputs"]["inputs"])
        assert v.ok, (tid, v.reason)


def _ctx(tid, text):
    return RuleContext("p1", load_task(abspath(f"tasks/{tid}.json")), "r1", text, "", None, {})


@needs_docker
@pytest.mark.parametrize("tid", TASKS)
def test_five_support_types_build_for_each_task(tid, tmp_path):
    rb = RuleSupportBuilder(SB, MAIN, main_bank())
    ref = load_task(abspath(f"tasks/{tid}.json")).reference_solution
    with_code = _ctx(tid, f"回答です。\n```c\n{ref}\n```\n")
    for st in ("decompose", "apply_variation", "predict_verify", "self_explain", "trace_predict"):
        g = rb.generate(st, f"o-{st}", with_code)
        assert g.ok, (tid, st, g.reason, g.meta)
        assert g.meta.get("bank_status") in (None, "reviewed"), (tid, st)
    # AI の回答にコードがないとき：動作予測・自己説明は確認済みの予備問題で組み立てる
    for st in ("predict_verify", "self_explain", "trace_predict"):
        g = rb.generate(st, f"f-{st}", _ctx(tid, "説明だけです。"))
        assert g.ok and g.meta["source"] == "fallback" and g.meta["bank_status"] == "reviewed", (tid, st)
    # 質問の具体化（振り返り）：決まった形式（問題バンクを使わない）
    app = make_app(tmp_path, Script(), server_overrides=RULE_MAIN)
    s = start(app, "adaptive")
    s.task = load_task(abspath(f"tasks/{tid}.json"))
    r = s._build_cycle_support({"support_type": "clarify_question", "cycle_id": "none"})
    assert r["ok"] and r["public"]["kind"] == "reflect"


# ---------------------------------------------------------------- 版とハッシュ
def _copy(tmp_path):
    d = tmp_path / "supports"
    shutil.copytree(abspath("supports"), d)
    return d


def test_lock_matches_now_and_hash_ignores_formatting(tmp_path):
    d = _copy(tmp_path)
    assert lock_status(str(d))["problem"] is None
    f = d / "rubrics.json"
    f.write_text(json.dumps(json.loads(f.read_text(encoding="utf-8")), ensure_ascii=False), encoding="utf-8")
    assert lock_status(str(d))["problem"] is None                     # 書式（改行・字下げ）だけの違い


def test_content_change_warns_in_preflight_and_startup(tmp_path, capsys):
    d = _copy(tmp_path)
    f = d / "main_swap.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    data["decompose"][0]["hint"] += "（変更）"
    f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    st = lock_status(str(d))
    assert st["changed_files"] == ["main_swap.json"] and "sb-1" in st["problem"]
    cfg = json.loads(json.dumps(MAIN))
    cfg["support"]["supports_dir"] = str(d)
    res = check(cfg)
    assert any("支援問題バンクの中身" in w for w in res["warnings"])
    app = make_app(tmp_path / "app", Script(), server_overrides={"support": {**RULE_MAIN["support"],
                                                                             "supports_dir": str(d)}})
    assert "支援問題バンクの中身" in capsys.readouterr().err
    assert app.support_bank_record()["support_bank_lock_ok"] is False


def test_missing_lock_warns(tmp_path):
    d = _copy(tmp_path)
    os.remove(d / LOCK_FILE)
    assert "ありません" in lock_status(str(d))["problem"]


def test_preflight_with_main_config_keeps_only_two_test_warnings():
    res = check(MAIN)
    assert not any("support_bank_status" in w or "支援問題バンク" in w for w in res["warnings"])
    assert res["support_bank_version"] == "sb-1" and res["support_bank_hash"] == bank_fingerprint(
        abspath("supports"))["content_hash"]


def test_version_and_hash_recorded_in_server_run_and_session_start(tmp_path):
    from test_server import events_of
    app = make_app(tmp_path, Script(), server_overrides=RULE_MAIN)
    info = app.record_server_run()
    assert info["support_bank_version"] == "sb-1" and info["support_bank_lock_ok"] is True
    s = start(app, "adaptive")
    p = events_of(app, s, "SESSION_START")[0].payload
    assert p["support_bank_version"] == "sb-1" and p["support_bank_hash"] == info["support_bank_hash"]
    assert p["support_bank_status"] == "main"
