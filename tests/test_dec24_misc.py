"""2026-12-24：質問紙の「表示されなかった」、事後テスト B2、特徴の読み取りの注記、実行イメージの版の記録。"""
import json
import os
import shutil
import subprocess

import pytest

from server.prompts import load_prompt
from server.session import BadRequest, _validate_answer
from server_helpers import Script, make_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
Q = json.load(open(os.path.join(ROOT, "instruments", "questionnaire.json"), encoding="utf-8"))
ITEMS = {it["id"]: it for it in Q["items"]}


# ---------------------------------------------------------------- 質問紙
def test_support_items_have_not_shown_option_and_no_instruction():
    for k in ("q_support_burden", "q_support_need"):
        it = ITEMS[k]
        assert it["na"] == {"value": "not_shown", "label": "表示されなかった"}
        assert "出なかった場合" not in it["prompt"]
    assert ITEMS["q_support_burden"]["impute_if_no_support"] == 1


def test_validate_accepts_not_shown_and_numbers_only():
    it = ITEMS["q_support_burden"]
    _validate_answer(it, "not_shown")
    _validate_answer(it, 4)
    for bad in ("4", 0, 8, True, "表示されなかった"):
        with pytest.raises(BadRequest):
            _validate_answer(it, bad)
    with pytest.raises(BadRequest):
        _validate_answer(ITEMS["q_mental"], "not_shown")              # 「表示されなかった」のない設問


def test_screen_renders_not_shown_choice():
    js = open(os.path.join(ROOT, "web", "phases.js"), encoding="utf-8").read()
    assert "it.na" in js and "set(it.na.value)" in js


def _row(answers, shown):
    from server.analysis import participant_row
    from engine import make_config
    from engine.core import Engine
    from engine.events import Event
    evs = [Event("e1", "SESSION_START", 1.0, "P1", "", {"group": "adaptive"}, False)]
    t = 2.0
    for k in range(shown):
        evs.append(Event(f"s{k}", "SUPPORT_SHOWN", t, "P1", "main_swap", {"opportunity_id": f"o{k}"}, False))
        t += 1
    for k, v in answers.items():
        evs.append(Event(f"q{k}", "QUESTIONNAIRE_ANSWER", t, "P1", "", {"phase": "questionnaire", "item_id": k,
                                                                        "answer": v}, False))
        t += 1
    eng = Engine(make_config())
    for e in evs:
        eng.ingest(e)
    return participant_row({"participant_id": "P1", "group": "adaptive", "status": "completed"}, evs, eng,
                           {"instruments/questionnaire.json": Q}, {"questionnaire": "instruments/questionnaire.json"},
                           {}, lambda p: 0.0)


@pytest.mark.parametrize("answer,shown,imputed,mismatch", [
    ("not_shown", 0, 1, 0),        # 出なかった・「表示されなかった」→ 最低値 1、食い違いなし
    (5, 0, 1, 1),                  # 出なかったのに数値で答えた → 1 にする、食い違い
    ("not_shown", 2, None, 1),     # 出たのに「表示されなかった」→ 食い違い
    (3, 2, 3, 0),                  # 出た・数値で答えた
])
def test_export_columns_for_support_burden(answer, shown, imputed, mismatch):
    row = _row({"q_support_burden": answer}, shown)
    assert row["q_support_burden"] == answer                       # 元の回答
    assert row["supports_shown"] == shown                          # 実際の提示回数
    assert row["q_support_burden_imputed"] == imputed
    assert row["q_support_burden_mismatch"] == mismatch
    assert "q_support_need_imputed" not in row                     # 必要性は補わない（食い違いの印だけ）


# ---------------------------------------------------------------- 事後テスト B2
def test_posttest_b2_items_and_dont_know():
    post = json.load(open(os.path.join(ROOT, "instruments", "posttest.json"), encoding="utf-8"))
    assert post["form"] == "B2"
    items = {it["id"]: it for it in post["items"]}
    expect = {"post1": ("4 5", {"1 5", "4 9", "5 4"}), "post3": ("2 10", {"7 10", "2 3", "2 5"}),
              "post4": ("1 4 3", {"1 2 3", "2 4 6", "2 2 3"})}
    for k, (right, wrong) in expect.items():
        it = items[k]
        assert it["choices"][it["answer"]] == right and set(it["choices"]) - {right, "わからない"} == wrong
    for it in post["items"]:
        if it["type"] == "choice":
            assert it["choices"][-1] == "わからない"                # 全問に「分からない」


@pytest.mark.skipif(shutil.which("docker") is None or subprocess.run(
    ["docker", "image", "inspect", "aisup-sandbox:1"], capture_output=True).returncode != 0,
    reason="サンドボックスのイメージがない")
def test_posttest_answers_in_sandbox():
    from server.sandbox import DockerSandbox, SandboxConfig
    sb = DockerSandbox(SandboxConfig())
    post = json.load(open(os.path.join(ROOT, "instruments", "posttest.json"), encoding="utf-8"))
    for it in post["items"]:
        if it["type"] != "choice":
            continue
        r = sb.run(it["code"], [""])
        assert r.ok and r.compile["ok"] and r.runs[0]["exit_code"] == 0 and not r.runs[0]["sanitizer"]
        assert r.runs[0]["stdout"].strip() == it["choices"][it["answer"]], it["id"]


# ---------------------------------------------------------------- 特徴の読み取りの注記
def test_features_prompt_note_is_not_sent_and_matches_implementation():
    p = load_prompt(os.path.join(ROOT, "prompts", "prompt_features.md"))
    raw = open(os.path.join(ROOT, "prompts", "prompt_features.md"), encoding="utf-8").read()
    assert "temperature=0" not in raw and "temperature は送らない" in raw
    sent = "\n".join(m["content"] for m in p.messages(task_title="t", prev_response_excerpt="r", prompt_text="q"))
    assert "temperature" not in sent and "## 運用" not in sent            # 運用の節は LLM に送らない


# ---------------------------------------------------------------- 実行イメージの版の記録
def test_toolchain_is_recorded_at_startup_and_session_start(tmp_path):
    from test_server import events_of
    from server_helpers import start
    app = make_app(tmp_path, Script())
    app.sandbox.toolchain = lambda: {"image": "aisup-sandbox:1", "image_id": "sha256:x", "gcc": "gcc (Debian 12.2.0) 12.2.0"}
    info = app.record_server_run()
    assert info["sandbox_toolchain"]["gcc"].startswith("gcc")
    s = start(app, "adaptive")
    assert events_of(app, s, "SESSION_START")[0].payload["sandbox_toolchain"]["image_id"] == "sha256:x"


def test_setup_script_does_not_rebuild_sandbox_by_default():
    sh = open(os.path.join(ROOT, "deploy", "setup_server.sh"), encoding="utf-8").read()
    assert 'REBUILD_SANDBOX' in sh and "docker image inspect aisup-sandbox:1" in sh
