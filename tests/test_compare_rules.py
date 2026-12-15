"""規則の版の比較（server/compare_rules.py、仕様 v1.4 §9 RQ1(b)(c)）。"""
import json

from server.compare_rules import compare, main

from test_acceptance_v14 import compile_error_log, integration_log, rename_to_existing_log


def test_compare_lists_only_changed_cycles():
    res = compare({"wrap": integration_log().events, "rename": rename_to_existing_log().events,
                   "fix": compile_error_log(False).events})
    assert res["versions"] == {"v1.3": "v1.2-dev.2", "v1.4": "v1.4-dev.1"}
    assert res["cycles"] == 3 and res["changed_cycles"] == 2
    by = {r["source"]: r for r in res["changed"]}
    assert by["rename"]["ru_v1.3"] == "Active" and by["rename"]["ru_basis_v1.3"] == "D"
    assert by["rename"]["D_adapt"] < 0.10 <= by["rename"]["D"]
    assert "fix" not in by        # コンパイル失敗の繰り返しは v1.3 でも Constructive ではない


def test_cli_reads_jsonl(tmp_path, capsys):
    p = tmp_path / "ev.jsonl"
    with open(p, "w", encoding="utf-8") as f:
        for e in rename_to_existing_log().events:
            f.write(json.dumps({"event_id": e.event_id, "type": e.type, "t": e.t, "participant_id": e.participant_id,
                                "task_id": e.task_id, "payload": e.payload, "in_support": e.in_support},
                               ensure_ascii=False) + "\n")
    out = tmp_path / "changed.csv"
    main(["--jsonl", str(p), "--csv", str(out)])
    text = capsys.readouterr().out
    assert '"changed_cycles": 1' in text and "A-A（D）" in text
    assert out.read_text(encoding="utf-8-sig").splitlines()[0].startswith("source,")
