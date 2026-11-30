"""規則・閾値の設定。

本実験前に凍結し、config_hash() を全判定に記録する（仕様 §1, §14）。
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "rule_version": "v1.4-dev.1",
    "thresholds": {
        # RU（仕様 §4）
        "D_active": 0.10,          # D（v1.4 では D_adapt）>= これで Active の根拠
        "S_dist": 0.10,            # 正規化構造差分 >= これ かつ構造変更ありで S=1
        "C_passive": 0.80,         # C >= これ かつ D < D_active で Passive
        "I_handtyped": 0.80,       # 手入力由来トークン比率
        "I_struct_sim_max": 0.70,  # AIコードとの構造類似度がこれ未満
        "T_min": 2,                # Constructive 規則の T（v1.4 では T_test）下限
        # 対応付け・由来追跡
        "map_min_overlap": 0.30,           # AIコードのトークンのうち学習者コードと一致する割合の下限
        "max_unknown_origin_ratio": 0.20,  # 由来不明トークンがこれを超えたら C/I は Unknown
        # サイクル（仕様 §2, §13-1 案A）
        "followup_confidence_min": 0.70,
        "idle_seconds": 90,
        # 外部AI利用の疑い（仕様 v1.2 §15.2。基準は仕様に値がないため実装時の既定値。予備実験で見直す）
        "contam_blocked_pastes_min": 1,    # サイクル内の PASTE_BLOCKED がこの回数以上
        "contam_min_away_s": 10,           # この秒数以上のタブ離脱から戻った直後を見る
        "contam_burst_window_s": 60,       # 復帰からこの秒数以内の
        "contam_burst_chars": 150,         # 打鍵の挿入文字数がこれ以上
    },
    "policy": {
        "enable_PA": True,   # 予備実験で不成立なら False（非介入化）
        "enable_CA": True,
        # §13-2: "skip_intervened"（案A：介入サイクルのみ除外）
        #        "after_last_intervention"（案B：最後の介入より後のサイクルのみ）
        "window_rule": "skip_intervened",
        # 判定窓の範囲: "phase"（同じフェーズ内）/ "task"（同じ課題内）
        "window_scope": "phase",
        "support_enabled_phases": ["main"],
        # §13-9: "flag_only"（案A：記録のみ）/ "hold"（案B：疑いのあるサイクルは学習目標外として適応群の介入を保留）
        "contamination_policy": "flag_only",
    },
    # 本番は "tree_sitter_c"。"lexer_approx" は開発用の近似（仕様外）。
    "structure_analyzer": "tree_sitter_c",
    # Tree-sitter 本体と C 文法の版（requirements.txt と一致させる。違う版が入っていると判定エンジンが起動しない）
    "structure_analyzer_versions": {"tree-sitter": "0.27.0", "tree-sitter-c": "0.24.2"},
    # E の「修正」（§4）："content_changed"＝コードの中身が変わった編集だけ（v1.2-dev.2）／"any"＝すべての編集（v1.2-dev.1）
    "E_edit_rule": "content_changed",
    # ---- v1.4（仕様 §4）。これらのキーがない設定は v1.3 の規則（v1.2-dev.2）として動く ----
    # 規則 2・3 に使う変更率："D_adapt"＝組み込みのための変更を除く（v1.4）／"D"＝すべて（v1.3）
    "D_rule": "D_adapt",
    # 規則 1 の実行回数："T_test"＝コンパイルに成功して実際に動いた実行だけ（v1.4）／"T"＝すべての RUN（v1.3）
    "T_rule": "T_test",
    # E の「テスト」「再実行」「実行・確認」："executed"＝実際に動いた実行だけ（v1.4）／"any"＝すべての RUN（v1.3）
    "E_run_rule": "executed",
}

# 規則の版ごとの設定。v1.3 は判定規則を変えていないので v1.2-dev.2 と同じ（config_hash も同じになる）。
RULE_VERSION_ALIASES = {"v1.3": "v1.2-dev.2", "v1.4": "v1.4-dev.1"}
_V14_ONLY_KEYS = ("D_rule", "T_rule", "E_run_rule")


def config_for_rule_version(version: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """指定した規則の版の設定（仕様 v1.4 §10：v1.3 の規則でも同じログを再生できること）。"""
    v = RULE_VERSION_ALIASES.get(version, version)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if v == "v1.2-dev.2":
        for k in _V14_ONLY_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    elif v != DEFAULT_CONFIG["rule_version"]:
        raise ValueError(f"unknown rule_version: {version}（使えるもの: v1.3, v1.4, "
                         f"{', '.join(sorted(set(RULE_VERSION_ALIASES.values())))}）")
    if overrides:
        _deep_update(cfg, overrides)
    return cfg


def make_config(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if overrides:
        _deep_update(cfg, overrides)
    return cfg


def _deep_update(base: dict, upd: dict) -> None:
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v


def config_hash(cfg: dict[str, Any]) -> str:
    blob = json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def load_config(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return make_config(json.load(f))
