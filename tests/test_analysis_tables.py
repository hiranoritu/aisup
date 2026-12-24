"""分析用の表の書き出し（server/analysis.py。2026-12-01）。"""
import csv
import io
import json
import zipfile

from server.analysis import SUPPORT_COLS, TABLES, TEST_COLS
from server_helpers import PC_INFO, QUALITY_ANSWERS, TEST_PHASES, F, Script, make_app
from test_server import SELF_EXPLAIN, events_of, passive_cycle

PHASES = TEST_PHASES[:2] + [{"id": "background", "kind": "questionnaire", "time_limit_s": None,
                             "instrument": "instruments/background.json"}] + TEST_PHASES[2:]
GRADE_ALL = json.dumps({"criteria": [{"index": 0, "met": 1, "evidence": "a"}, {"index": 1, "met": 1, "evidence": "b"}],
                        "feedback": ""})


def shown_index(app, pid, item_id, choice):
    """pre-3 の設問で、instrument の並びの番号（または "dont_know"）を、その参加者に表示した並びの番号にする。"""
    from server.instruments import shown_choices
    inst = app.instruments["instruments/pretest.json"]
    it = next(i for i in inst["items"] if i["id"] == item_id)
    return shown_choices(it, pid)[1].index(choice)


def run_participant(app, script, group, bg, pre, post, rate=True):
    p = app.create_participant(None, group)
    s = app.session(p["participant_id"])
    pre = {k: shown_index(app, s.pid, k, v) for k, v in pre.items()}
    s.hello("page1", PC_INFO)
    s.consent(True)
    s.env_check(PC_INFO)
    s.save_answers(bg, final=True)
    s.task_submit(s.engine.doc.text)                       # 練習
    s.task_next()
    s.save_answers(pre, final=True, timing={k: {"first_input_client_t": 2000 + i * 1000, "last_input_client_t": 2500 + i * 1000,
                                                "changes": 1, "focus_ms": 400} for i, k in enumerate(pre)},
                   shown_client_t=1000, page_id="page1")
    # 主課題（v1.5 の判定）：q1 はフェーズ最初 → q2 で判定状態 A-P（HS(q2)=A × RU(q1)=P）→ 支援
    # （適応群は自己説明、一律群は動作予測〔台本は自己説明と同じ形を返す〕）→ q3 は直前に介入したので判定機会なし
    passive_cycle(s, "q1", F(h2=1), script)
    script.features["q2"] = F(h2=1)
    r = s.submit_prompt("q2")
    sup = r["state"]["support"]
    if sup is not None and sup["support_type"] == "self_explain":
        s.support_answer(sup["opportunity_id"], "p は a のアドレス、*p で値")
        if rate:
            s.support_end(sup["opportunity_id"], "completed", 1, 2000)
        else:
            s.support_end(sup["opportunity_id"], "completed", 0)
    elif sup is not None:
        s.support_end(sup["opportunity_id"], "skipped", skip_reason=0)
    passive_cycle(s, "q3", F(h2=1), script)
    s.force_next_phase()                                   # 主課題 → 後続課題
    s.force_next_phase()                                   # 後続課題 → 事後テスト
    s.save_answers(post, final=True)
    s.save_answers({"q_mental": 3, "q_frustration": 2, "q_support_burden": 1, "q_support_need": 4,
                    "q_external_ai": 0, **QUALITY_ANSWERS, "q_attention": 2 if group == "uniform" else 3}, final=True)
    return s


def build(tmp_path):
    script = Script()
    script.support = lambda sysmsg, msgs: SELF_EXPLAIN
    script.grade = lambda u: GRADE_ALL
    app = make_app(tmp_path, script, server_overrides={"phases": PHASES})
    s1 = run_participant(app, script, "adaptive", {"bg1": 0, "bg2": 0, "bg3": 1},
                         {"P1": 0, "P2": 1, "P3": 0}, {"post1": 1, "post2": 2, "post3": 2, "post4": 3})
    s2 = run_participant(app, script, "uniform", {"bg1": 0, "bg2": 2, "bg3": 2},
                         {"P1": "dont_know", "Q1": 0, "Q2": 0}, {})
    lt = app.create_participant(None, "adaptive", note="loadtest")
    app.session(lt["participant_id"]).hello("page1", PC_INFO)
    return app, s1, s2, lt


def test_tables_rows_and_units(tmp_path):
    app, s1, s2, lt = build(tmp_path)
    t = app.analysis_tables()
    assert set(t) == set(TABLES)
    parts = {r["participant_id"]: r for r in t["participants"][1]}
    assert set(parts) == {s1.pid, s2.pid}                                  # 負荷試験の参加者は除く
    # サイクル表・介入の機会の表は再生した判定（保存済みの DECISION と同じ）
    for s in (s1, s2):
        cyc = [r for r in t["cycles"][1] if r["participant_id"] == s.pid]
        assert [r["cycle_id"] for r in cyc] == [c.cycle_id for c in s.engine.cycles]
        opp = [r for r in t["opportunities"][1] if r["participant_id"] == s.pid]
        dec = [e.payload for e in events_of(app, s, "DECISION")]
        assert [r["opportunity_id"] for r in opp] == [d["opportunity_id"] for d in dec]
        assert [r["support_type"] or None for r in opp] == [d["support_type"] for d in dec]
        assert all(r["task_id"] == "main_swap" for r in opp)
        if s is s1:
            # v1.5-dev.5：同じ課題で支援を 1 回出した後は cap_reached（dev.4 までは prev_intervened）
            assert [r["reason"] for r in opp] == ["first_in_phase", "candidate", "cap_reached"]
            assert opp[1]["final_outcome"] == "support" and opp[1]["shown"] is True
        else:
            # 一律群：状態に関係なく毎回（判定状態が Pending でも）。台本の支援は検証に通らず実施不能 → 介入していないので次も機会がある
            assert [r["reason"] for r in opp] == ["first_in_phase", "uniform", "uniform"]
            assert [r["final_outcome"] for r in opp[1:]] == ["infeasible", "infeasible"]
        assert [r["decision_cell"] for r in opp] == [None, "A-P", "Pending"]
        assert opp[1]["ru_finalize_ms"] is not None                     # サーバが測った値を DECISION から取る
        assert opp[1]["shadow_support_type"] == (None if s is s1 else "self_explain")


def test_participant_table_values(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    parts = {r["participant_id"]: r for r in app.analysis_tables()["participants"][1]}
    a, u = parts[s1.pid], parts[s2.pid]
    assert (a["group"], u["group"]) == ("adaptive", "uniform")
    assert a["eligible"] is True and u["eligible"] is False                  # u はポインタを学んだことがある
    assert a["status"] == "completed" and a["phases_reached"].startswith("[")
    # 事前テスト pre-3：a は P1・P3 が正解、P2 が誤答 → 前提知識得点 2。ポインタの確認は 0 点
    assert a["prereq_score"] == 2 and a["pointer_check_score"] == 0 and a["pointer_prior_flag"] == 0
    assert a["pretest_score"] is None and a["pretest_choice_items"] == 8 and a["pretest_answered"] == 3
    assert a["pretest_version"] == "pre-3"
    # u は Q1・Q2 とも正解 → ポインタ既習の疑い。P1 は「分からない」
    assert u["prereq_score"] == 0 and u["pointer_check_score"] == 2 and u["pointer_prior_flag"] == 1
    assert u["dont_know_count"] == 1
    # 事後 B2 版（2026-12-24）の正解：post1=1, post2=2, post3=2, post4=3 → 4 問正解
    assert a["posttest_score"] == 4 and u["posttest_score"] == 0 and u["posttest_answered"] == 0
    assert a["attention_pass"] is True and u["attention_pass"] is False
    assert a["q_effort"] == 4 and a["q_data_use"] == 0
    assert a["intro_sum_passed"] is True and a["intro_tasks_passed"] == 1
    assert a["main_swap_reached"] is True and a["main_swap_passed"] is False and a["main_minmax_reached"] is False
    assert a["main_end_reason"] == "admin" and a["questions_main"] == 3
    assert a["supports_shown"] == 1 and a["necessity_ratings_n"] == 1 and a["necessity_rating_mean"] == 2
    # 判定の集計（v1.5）：新しい質問 3・判定機会 1・介入 1・理由別の件数
    assert a["decision_rule"] == "hs_now_ru_prev" and a["new_questions"] == 3
    assert a["opportunities_eligible"] == 1 and a["interventions"] == 1
    assert (a["reason_first_in_phase"], a["reason_candidate"], a["reason_cap_reached"], a["reason_uniform"]) == (1, 1, 1, 0)
    assert "reason_prev_intervened" not in a and a["reason_other"] == 0      # v1.5-dev.5 で列から外した
    assert u["reason_uniform"] == 2 and u["reason_other"] == 0 and u["interventions"] == 0
    assert "token" not in a and all(p["token"] not in json.dumps(a, ensure_ascii=False)
                                    for p in app.store.participants())


def test_support_table_excludes_rating_time(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    cols, rows = app.analysis_tables()["supports"]
    assert cols == SUPPORT_COLS
    r = next(x for x in rows if x["participant_id"] == s1.pid)
    assert r["support_type"] == "self_explain" and r["end_reason"] == "completed" and r["rating"] == 2
    assert r["rating_s"] == 2.0 and r["duration_excl_rating_s"] == round(max(0.0, r["duration_s"] - 2.0), 3)
    assert r["answers"] == 1 and r["retried"] is False and r["skipped"] is False and r["correct"] is True
    assert r["decision_to_shown_s"] is not None and r["generation_attempts"] >= 1


def test_test_table(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    cols, rows = app.analysis_tables()["tests"]
    assert cols == TEST_COLS
    mine = [r for r in rows if r["participant_id"] == s1.pid]
    assert len(mine) == 15                                                 # 事前 8 問 ＋ 事後 7 問
    pre = {r["item_id"]: r for r in mine if r["phase"] == "pretest"}
    assert pre["P1"]["form"] == "pre-3" and pre["P1"]["category"] == "prereq" and pre["P1"]["correct"] is True
    assert pre["P1"]["result"] == "correct" and pre["P1"]["choice"] == 0 and pre["P1"]["choice_text"] == "12"
    assert pre["P2"]["correct"] is False and pre["P2"]["result"] == "wrong" and pre["P2"]["choice"] == 1
    assert pre["P4"]["answered"] is False and pre["P4"]["correct"] is False and pre["P4"]["result"] is None
    assert pre["Q1"]["category"] == "pointer_check"
    assert pre["P2"]["time_to_first_input_ms"] == 2000 and pre["P1"]["focus_ms"] == 400
    assert pre["P1"]["submitted"] is True and pre["P1"]["instrument_version"] and pre["P1"]["pretest_version"] == "pre-3"
    assert pre["P1"]["answer_first_s"] is not None and pre["P1"]["answer_first_s"] >= 0
    post = {r["item_id"]: r for r in mine if r["phase"] == "posttest"}
    assert post["post1"]["form"] == "B2" and post["post1"]["correct"] is True and post["post1"]["result"] is None
    assert post["post7"]["type"] == "code" and post["post7"]["correct"] is None   # 記述は人手で採点（manual_score）


def test_analysis_zip_from_admin_and_export(tmp_path):
    app, s1, s2, _ = build(tmp_path)
    for data in (app.analysis_zip(), app.export_zip()):
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        assert {f"analysis/{k}.csv" for k in TABLES} <= names
        text = "".join(z.read(n).decode("utf-8-sig") for n in names if n.startswith("analysis/"))
        for p in app.store.participants():
            assert p["token"] not in text                                  # 参加コードは出さない
        rows = list(csv.DictReader(io.StringIO(z.read("analysis/participants.csv").decode("utf-8-sig"))))
        assert {r["participant_id"] for r in rows} == {s1.pid, s2.pid}
