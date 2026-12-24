"""本検証の開始前の確認（2026-12-24）：テスト用の設定が残っていないか、各段階の制限時間。

    python -m server.preflight --config server_config.json          # 一覧と警告を出す
    python -m server.preflight --config server_config.json --main   # 本検証用：警告があれば終了コード 1

サーバ（Docker）では：
    sudo docker compose --env-file deploy/.env exec app python -m server.preflight --config server_config.json --main
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Optional

from engine.config import make_config

from .settings import abspath, load_server_config
from .support_bank import lock_status


def phase_limits(server_cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """段階ごとの制限時間（設定の値・テスト用の延長・実際に使う値）。上限なしは None。"""
    extra = server_cfg.get("phase_time_extra_s") or {}
    out = []
    for p in server_cfg["phases"]:
        base = p.get("time_limit_s")
        add = int(extra.get(p["id"], 0) or 0)
        eff = None if not base else base + add
        out.append({"phase": p["id"], "kind": p["kind"], "time_limit_s": base, "extra_s": add, "effective_s": eff,
                    "effective_min": None if eff is None else round(eff / 60, 1)})
    return out


def check(server_cfg: dict[str, Any], engine_cfg: Optional[dict] = None) -> dict[str, Any]:
    """本検証の前に戻すべきテスト用の設定（warnings）と、確かめる値（info）。"""
    engine_cfg = engine_cfg or make_config()
    warnings: list[str] = []
    extra = {k: v for k, v in (server_cfg.get("phase_time_extra_s") or {}).items() if v}
    if extra:
        warnings.append(f"phase_time_extra_s が 0 ではありません（テスト用の延長）：{extra}。本検証では {{}} にしてください")
    lb = (server_cfg.get("session") or {}).get("long_break") or {}
    if lb.get("enabled"):
        warnings.append("session.long_break.enabled が true です（テスト用の長い離席）。本検証では false にしてください")
    if server_cfg["support"].get("support_bank_status") != "main":
        warnings.append(f"support.support_bank_status が {server_cfg['support'].get('support_bank_status')!r} です"
                        "（下書きの問題も使う）。本検証で確認済みの問題だけを使うなら \"main\"")
    bank = None
    if server_cfg["support"].get("support_generation") == "rule":
        bank = lock_status(abspath(server_cfg["support"]["supports_dir"]))
        if bank["problem"]:
            warnings.append(bank["problem"] + "。中身を確かめ直したら python -m server.support_review lock --version <版>")
    if not server_cfg.get("allocation_file"):
        warnings.append("allocation_file（割付表）が設定されていません")
    return {
        "rule_version": engine_cfg["rule_version"], "decision_rule": engine_cfg["policy"].get("decision_rule"),
        "phase_time_extra_s": server_cfg.get("phase_time_extra_s") or {},
        "long_break_enabled": bool(lb.get("enabled")),
        "support_bank_status": server_cfg["support"].get("support_bank_status"),
        "support_max_duration_s": server_cfg["support"].get("max_duration_s"),
        "support_bank_version": None if bank is None else bank["bank_version"],
        "support_bank_hash": None if bank is None else bank["content_hash"],
        "phases": phase_limits(server_cfg), "warnings": warnings, "ok": not warnings,
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="本検証の開始前の確認")
    ap.add_argument("--config", default="server_config.json")
    ap.add_argument("--main", action="store_true", help="警告があれば終了コード 1")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    res = check(load_server_config(a.config))
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"判定の規則：{res['rule_version']}（{res['decision_rule']}）")
        print("段階ごとの制限時間：")
        for p in res["phases"]:
            lim = "上限なし" if p["effective_s"] is None else f"{p['effective_s']} 秒（{p['effective_min']} 分）"
            add = f"　うちテスト用の延長 {p['extra_s']} 秒" if p["extra_s"] else ""
            print(f"  {p['phase']:<14} {lim}{add}")
        print(f"支援 1 回の上限：{res['support_max_duration_s']} 秒（段階の制限時間に含まれる）")
        print(f"支援問題バンク：{res['support_bank_status']}・版 {res['support_bank_version']}（{res['support_bank_hash']}）")
        print("警告：" + ("なし" if res["ok"] else ""))
        for w in res["warnings"]:
            print(f"  ・{w}")
    if a.main and not res["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
