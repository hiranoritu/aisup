"""事前テスト pre-2（前提知識テスト。2026-12-15。pre-3）。

P1〜P6（prereq：配列・関数・値渡し）と Q1〜Q2（pointer_check：ポインタが未習かの確認）の 8 問。すべて選択式で、
選択肢は参加者と設問ごとのハッシュで並べ替え、「分からない」は常に最後。
"""
import json

import pytest

from server.analysis import summarize_pretest
from server.instruments import DONT_KNOW, pretest_scores, result_of, shown_choices, to_choice
from server.sandbox import DockerSandbox, verify_program
from server.session import BadRequest
from server.settings import DEFAULT_SERVER_CONFIG, load_server_config
from server.support import norm_output
from server_helpers import Script, cev, make_app, start
from test_server import events_of

SB = DockerSandbox()
needs_docker = pytest.mark.skipif(not SB.available(), reason="Docker か sandbox イメージ（aisup-sandbox:1）がない")
INST = json.load(open("instruments/pretest.json", encoding="utf-8"))
ITEMS = {it["id"]: it for it in INST["items"]}


class ManualClock:
    def __init__(self, t: float = 1000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def at_pretest(tmp_path, clock=None):
    app = make_app(tmp_path, Script(), clock=clock)
    return app, start(app, "adaptive", phase="pretest")


def idx(s, item_id, choice):
    """instrument の並びの番号（または dont_know）→ その参加者に表示した並びの番号。"""
    return shown_choices(ITEMS[item_id], s.pid)[1].index(choice)


# ---------------------------------------------------------------------- 正答の検証
@needs_docker
@pytest.mark.parametrize("item_id", list(ITEMS))
def test_answer_matches_execution_and_distractors_do_not(item_id):
    it = ITEMS[item_id]
    v = verify_program(SB, it["code"], [""], repeats=3)      # 警告オプション・ASan/UBSan・3 回の実行で一致
    assert v.ok, v.reason
    diag = (v.outcome or {}).get("compile", {}).get("diagnostics", "")
    assert "warning" not in diag and "error" not in diag, diag
    out = norm_output(v.outputs[""])
    assert out == it["choices"][it["answer"]]
    assert all(norm_output(c) != out for i, c in enumerate(it["choices"]) if i != it["answer"])


def test_items_and_metadata():
    assert INST["pretest_version"] == "pre-3"
    assert [(i, ITEMS[i]["category"]) for i in ITEMS] == [(f"P{k}", "prereq") for k in range(1, 7)] + \
        [("Q1", "pointer_check"), ("Q2", "pointer_check")]
    for it in ITEMS.values():
        assert it["prompt"] == "次のプログラムを実行したとき、表示されるものを選んでください。"
        assert len(it["choices"]) == 4 and it["dont_know"] == "分からない" and it["answer"] == 0


# ---------------------------------------------------------------------- 並べ替えと「分からない」
def test_shuffled_choices_keep_dont_know_last_and_are_stable():
    for it in ITEMS.values():
        for pid in ("p0001", "p0002", "p0003"):
            texts, mapping = shown_choices(it, pid)
            assert texts[-1] == "分からない" and mapping[-1] == DONT_KNOW
            assert sorted(texts[:-1]) == sorted(it["choices"]) and sorted(mapping[:-1]) == [0, 1, 2, 3]
            assert shown_choices(it, pid) == (texts, mapping)                   # 同じ参加者なら同じ並び
    orders = {tuple(shown_choices(ITEMS["P1"], f"p{k:04d}")[0]) for k in range(20)}
    assert len(orders) > 1                                                        # 参加者によって並びが変わる


def test_state_sends_shown_choices_without_answer_keys(tmp_path):
    _, s = at_pretest(tmp_path)
    items = {it["id"]: it for it in s.state()["instrument"]["items"]}
    for iid, it in items.items():
        assert it["choices"] == shown_choices(ITEMS[iid], s.pid)[0]
        for k in ("answer", "distractor_reasons", "category", "topic", "dont_know", "shuffle"):
            assert k not in it


# ---------------------------------------------------------------------- 採点と記録
def test_answers_are_recorded_as_correct_wrong_dont_know(tmp_path):
    app, s = at_pretest(tmp_path)
    s.save_answers({"P1": idx(s, "P1", 0), "P2": idx(s, "P2", 2), "P3": idx(s, "P3", DONT_KNOW)}, final=False)
    ev = {e.payload["item_id"]: e.payload for e in events_of(app, s, "TEST_ANSWER")}
    assert (ev["P1"]["choice"], ev["P1"]["result"], ev["P1"]["choice_text"]) == (0, "correct", "12")
    assert (ev["P2"]["choice"], ev["P2"]["result"], ev["P2"]["choice_text"]) == (2, "wrong", "7 1")
    assert (ev["P3"]["choice"], ev["P3"]["result"], ev["P3"]["choice_text"]) == (DONT_KNOW, "dont_know", "分からない")
    assert ev["P1"]["category"] == "prereq" and ev["P1"]["pretest_version"] == "pre-3"
    with pytest.raises(BadRequest):
        s.save_answers({"P4": 5}, final=False)                                    # 表示は 5 個（0〜4）


def test_scores_and_pointer_prior_flag_on_submit(tmp_path):
    app, s = at_pretest(tmp_path)
    ans = {f"P{k}": idx(s, f"P{k}", 0) for k in range(1, 5)}
    ans.update({"P5": idx(s, "P5", 1), "P6": idx(s, "P6", DONT_KNOW), "Q1": idx(s, "Q1", 0), "Q2": idx(s, "Q2", 0)})
    s.save_answers(ans, final=True)
    sub = events_of(app, s, "FORM_SUBMIT")[-1].payload
    assert (sub["prereq_score"], sub["pointer_check_score"], sub["pointer_prior_flag"]) == (4, 2, 1)
    assert sub["pretest_version"] == "pre-3" and sub["dont_know_count"] == 1
    start_ev = [e.payload for e in events_of(app, s, "PHASE_START") if e.payload["phase"] == "pretest"][-1]
    assert start_ev["pretest_version"] == "pre-3"


def test_pretest_scores_function():
    res = {"P1": "correct", "P2": "wrong", "P3": "dont_know", "Q1": "correct", "Q2": "wrong"}
    sc = pretest_scores(INST, res)
    assert (sc["prereq_score"], sc["pointer_check_score"], sc["pointer_prior_flag"], sc["dont_know_count"]) == (1, 1, 0, 1)
    assert result_of(ITEMS["P1"], to_choice(ITEMS["P1"], "x", None)) is None


def test_answer_time_uses_server_time_minus_hidden_tab(tmp_path):
    clock = ManualClock()
    app, s = at_pretest(tmp_path, clock)
    t0 = [e.t for e in events_of(app, s, "PHASE_START") if e.payload["phase"] == "pretest"][-1]
    clock.t = t0 + 5
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": True, "reason": "hidden"}}])
    clock.t = t0 + 25
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": False, "reason": "visible"}}])
    clock.t = t0 + 40
    s.save_answers({"P1": idx(s, "P1", 0)}, final=False)
    clock.t = t0 + 50
    s.save_answers({"P1": idx(s, "P1", 1)}, final=False)                         # 選び直し
    rows = [r for r in app.analysis_tables()["tests"][1] if r["participant_id"] == s.pid and r["item_id"] == "P1"]
    r = rows[0]
    assert r["answer_first_s"] == pytest.approx(20, abs=0.05)                     # 40 秒 − 非表示 20 秒
    assert r["answer_last_s"] == pytest.approx(30, abs=0.05)
    assert r["result"] == "wrong" and r["choice"] == 1


def test_pretest_summary_by_group_and_without_pointer_prior():
    rows = [{"group": "adaptive", "prereq_score": 6, "pointer_check_score": 2, "pointer_prior_flag": 1},
            {"group": "adaptive", "prereq_score": 2, "pointer_check_score": 0, "pointer_prior_flag": 0},
            {"group": "uniform", "prereq_score": 4, "pointer_check_score": 1, "pointer_prior_flag": 0},
            {"group": "uniform", "prereq_score": None, "pointer_check_score": None, "pointer_prior_flag": None}]
    out = {(r["subset"], r["group"]): r for r in summarize_pretest(rows)}
    assert out[("all", "adaptive")]["n"] == 2 and out[("all", "adaptive")]["prereq_mean"] == 4.0
    assert out[("all", "adaptive")]["pointer_prior_n"] == 1
    assert json.loads(out[("all", "adaptive")]["prereq_distribution"])["6"] == 1
    assert out[("excl_pointer_prior", "adaptive")]["n"] == 1 and out[("excl_pointer_prior", "adaptive")]["prereq_mean"] == 2
    assert out[("all", "uniform")]["n"] == 1 and out[("all", "ALL")]["n"] == 3


def test_pretest_summary_in_analysis_zip(tmp_path):
    import io
    import zipfile
    app, s = at_pretest(tmp_path)
    s.save_answers({"P1": idx(s, "P1", 0)}, final=True)
    with zipfile.ZipFile(io.BytesIO(app.analysis_zip())) as z:
        text = z.read("analysis/pretest_summary.csv").decode("utf-8-sig")
        parts = z.read("analysis/participants.csv").decode("utf-8-sig")
    assert "excl_pointer_prior" in text and "prereq_score" in parts and "pointer_prior_flag" in parts


# ---------------------------------------------------------------------- 事前テスト中の制限と時間
def test_ai_run_and_materials_are_not_available_during_pretest(tmp_path):
    app, s = at_pretest(tmp_path)
    with pytest.raises(BadRequest):
        s.submit_prompt("ポインタとは")
    with pytest.raises(BadRequest):
        s.run_code("int main(void){return 0;}", "")
    st = s.state()
    assert "materials" not in st and "chat" not in st
    cev(s, [{"type": "MATERIAL_VIEW", "payload": {"material_id": "pointer_basics", "action": "open"}}])
    assert not events_of(app, s, "MATERIAL_VIEW")


def test_pretest_time_limit_is_7_minutes_and_main_is_unchanged(tmp_path):
    limits = {p["id"]: p["time_limit_s"] for p in DEFAULT_SERVER_CONFIG["phases"]}
    assert limits["pretest"] == 420 and limits["main"] == 2700
    # 主演習の時間は設定ファイルで変えられる
    phases = [dict(p) for p in DEFAULT_SERVER_CONFIG["phases"]]
    next(p for p in phases if p["id"] == "main")["time_limit_s"] = 2880
    path = tmp_path / "cfg.json"
    path.write_text(json.dumps({"phases": phases}), encoding="utf-8")
    cfg = load_server_config(str(path))
    assert {p["id"]: p["time_limit_s"] for p in cfg["phases"]}["main"] == 2880


# ---------------------------------------------------------------------- pre-3：実験の順番と問ごとの時間
def test_pre3_replaced_items():
    assert INST["pretest_version"] == "pre-3"
    assert ITEMS["P4"]["choices"] == ["6 3", "6 6", "3 3", "3 6"]
    assert ITEMS["Q1"]["choices"][0] == "5 6" and ITEMS["Q2"]["choices"] == ["1 9", "9 2", "9 9", "1 2"]
    assert "twice" in ITEMS["P4"]["code"] and "p = &b;" in ITEMS["Q2"]["code"]


def test_pretest_comes_before_intro_and_resume_keeps_phase(tmp_path):
    """本番の順番（同意・環境確認・履修状況 → 事前テスト → 練習 → 主演習 …）で、再開とフェーズの記録が崩れない。"""
    from server_helpers import PC_INFO
    phases = [dict(p) for p in DEFAULT_SERVER_CONFIG["phases"]]
    app = make_app(tmp_path, Script(), server_overrides={"phases": phases})
    p = app.create_participant(None, "adaptive")
    s = app.session(p["participant_id"])
    s.hello("page1", PC_INFO)
    s.consent(True)
    s.env_check(PC_INFO)
    s.save_answers({"bg1": 0, "bg2": 0, "bg3": 1}, final=True)
    assert s.phase()["id"] == "pretest" and s.task is None
    s.save_answers({"P1": idx(s, "P1", 0)}, final=False)
    # 事前テストの途中で開き直す → 同じフェーズで再開し、回答も残る
    s2 = app.session(s.pid)
    s2.hello("page2", PC_INFO)
    res = events_of(app, s2, "SESSION_RESUME")[-1].payload
    assert res["phase"] == "pretest" and res["text"] is None
    assert s2.state()["instrument"]["answers"]["P1"] == idx(s2, "P1", 0)
    s2.save_answers({}, final=True)
    assert s2.phase()["id"] == "intro" and s2.task.task_id == "intro_sum"
    # 練習の途中で開き直す → 練習の課題で再開する
    s2.hello("page3", PC_INFO)
    res = events_of(app, s2, "SESSION_RESUME")[-1].payload
    assert res["phase"] == "intro" and res["text"] == s2.engine.doc.text
    starts = [e.payload["phase"] for e in events_of(app, s2, "PHASE_START")]
    ends = [(e.payload["phase"], e.payload["reason"]) for e in events_of(app, s2, "PHASE_END")]
    assert starts == ["consent", "envcheck", "background", "pretest", "intro"]
    assert ends == [("consent", "completed"), ("envcheck", "completed"), ("background", "completed"),
                    ("pretest", "completed")]
    row = [r for r in app.analysis_tables()["participants"][1] if r["participant_id"] == s2.pid][0]
    assert row["pretest_time_s"] is not None and row["pretest_end_reason"] == "completed"
    assert row["prereq_score"] == 1 and row["pretest_version"] == "pre-3"


def test_item_time_since_previous_answer(tmp_path):
    clock = ManualClock()
    app, s = at_pretest(tmp_path, clock)
    t0 = [e.t for e in events_of(app, s, "PHASE_START") if e.payload["phase"] == "pretest"][-1]
    clock.t = t0 + 10
    s.save_answers({"P1": idx(s, "P1", 0)}, final=False)                         # 最初の回答：開始から 10 秒
    clock.t = t0 + 18
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": True, "reason": "hidden"}}])
    clock.t = t0 + 23
    cev(s, [{"type": "FOCUS_CHANGE", "payload": {"away": False, "reason": "visible"}}])
    clock.t = t0 + 30
    s.save_answers({"P2": idx(s, "P2", 0)}, final=False)                         # P1 から 20 秒、うち 5 秒は非表示
    clock.t = t0 + 40
    s.save_answers({"P1": idx(s, "P1", 1)}, final=False)                         # P1 を選び直す
    clock.t = t0 + 44
    s.save_answers({"P3": idx(s, "P3", DONT_KNOW)}, final=False)                 # 直前の回答（P1 の選び直し）から 4 秒
    rows = {r["item_id"]: r for r in app.analysis_tables()["tests"][1] if r["participant_id"] == s.pid}
    assert rows["P1"]["item_s"] == pytest.approx(10, abs=0.05)
    assert rows["P2"]["item_s"] == pytest.approx(15, abs=0.05)
    assert rows["P3"]["item_s"] == pytest.approx(4, abs=0.05)
    assert rows["P4"]["item_s"] is None
    assert rows["P3"]["answer_first_s"] == pytest.approx(39, abs=0.05)          # 開始から 44 秒 − 非表示 5 秒
