"""2026-12-24：本検証の開始前の確認（テスト用の設定と各段階の制限時間）。"""
import json

import pytest

from server.preflight import check, main, phase_limits
from server.settings import load_server_config, make_server_config
from server_helpers import Script, make_app


def test_current_server_config_has_test_only_settings_and_main_flag_fails(capsys):
    cfg = load_server_config("server_config.json")
    res = check(cfg)
    assert any("phase_time_extra_s" in w for w in res["warnings"])
    main_ = next(p for p in res["phases"] if p["phase"] == "main")
    assert (main_["time_limit_s"], main_["extra_s"], main_["effective_s"]) == (3000, 1800, 4800)
    with pytest.raises(SystemExit):
        main(["--config", "server_config.json", "--main"])
    assert "phase_time_extra_s が 0 ではありません" in capsys.readouterr().out


def test_clean_config_passes(tmp_path):
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps({"phase_time_extra_s": {}, "session": {"long_break": {"enabled": False}},
                             "support": {"support_bank_status": "main"}}), encoding="utf-8")
    res = check(load_server_config(str(p)))
    assert res["ok"] and all(x["extra_s"] == 0 for x in res["phases"])
    main(["--config", str(p), "--main"])                 # 終了コード 0（例外なし）


def test_phase_limits_lists_all_phases():
    cfg = make_server_config()
    rows = phase_limits(cfg)
    assert [r["phase"] for r in rows] == [p["id"] for p in cfg["phases"]]
    assert next(r for r in rows if r["phase"] == "consent")["effective_s"] is None


def test_admin_overview_includes_preflight(tmp_path):
    app = make_app(tmp_path, Script(), server_overrides={"phase_time_extra_s": {"main": 1800}})
    import threading
    from server.app import make_server
    from test_server import _req
    srv = make_server(app, "127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        app.sandbox.running = app.sandbox.waiting = 0
        ov = json.loads(_req(f"http://127.0.0.1:{srv.server_address[1]}/api/admin/overview",
                             headers={"X-Admin-Token": "admintoken"})[1])
        assert not ov["preflight"]["ok"] and ov["preflight"]["phase_time_extra_s"] == {"main": 1800}
    finally:
        srv.shutdown()
        srv.server_close()
