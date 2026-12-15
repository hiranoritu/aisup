"""ログ再生 CLI。

    python -m engine events.jsonl --out out/ [--config config.json] [--rule-version v1.3]

--rule-version：その版の規則で再生する（v1.3／v1.4、または v1.2-dev.2 などの rule_version）。
--config と一緒に渡すと、その版の設定に --config の値を上書きする。
"""
from __future__ import annotations

import argparse

import json

from .config import config_for_rule_version, load_config, make_config
from .core import replay
from .events import load_jsonl
from .export import export


def main() -> None:
    ap = argparse.ArgumentParser(description="イベントログを再生して判定結果を出力する")
    ap.add_argument("events")
    ap.add_argument("--out", default="out")
    ap.add_argument("--config")
    ap.add_argument("--rule-version", help="規則の版（v1.3 / v1.4 など）")
    a = ap.parse_args()
    if a.rule_version:
        over = None
        if a.config:
            with open(a.config, encoding="utf-8") as f:
                over = json.load(f)
        cfg = config_for_rule_version(a.rule_version, over)
    else:
        cfg = load_config(a.config) if a.config else make_config()
    print(f"rule_version={cfg['rule_version']}")
    eng = replay(load_jsonl(a.events), cfg)
    paths = export(eng, a.out)
    print(f"cycles={len(eng.cycles)} decisions={len(eng.decisions)} anomalies={len(eng.anomalies)}")
    for k, p in paths.items():
        print(f"{k}: {p}")


if __name__ == "__main__":
    main()
