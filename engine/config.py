"""規則・閾値の設定。

本実験前に凍結し、config_hash() を全判定に記録する（仕様 §1, §14）。
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "rule_version": "v3.2-same-cycle",
    "thresholds": {
        # RU（仕様 §4）
        "D_active": 0.10,          # D（v1.4 では D_adapt）>= これで Active の根拠
        "S_dist": 0.10,            # 正規化構造差分 >= これ かつ構造変更ありで S=1
        "C_passive": 0.80,         # C >= これ かつ D < D_active で Passive
        "I_handtyped": 0.80,       # 手入力由来トークン比率
        "I_struct_sim_max": 0.70,  # AIコードとの構造類似度がこれ未満
        "I_new_creation_min": 0.80,
        # v3.1：E の仮説型の「手入力の編集」から写しを除く。このサイクルで手で打って残っているトークンのうち、写し
        # （ai_transcribed）と判定された割合がこれ以上なら、その打鍵は写し（削除だけの編集は手入力に数える）
        "E_transcribed_ratio_max": 0.80,  # v3.1：I の新規作成（範囲の対応付けで、このサイクルで入力したトークンの割合）の下限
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
        # v1.5（2026-12-03）：介入判定の規則
        #   "hs_now_ru_prev"  ：判定状態＝HS(質問 n)×RU(直前の完了サイクル n−1)（v1.5。本番はこれだけ）
        #   "window2_cooldown"：介入していない直近2サイクルの窓＋クールダウン（v1.4 までの規則。再生比較用）
        # v3.1：条件付き支援（P-A・C-A）の条件。"DS_and_I0"＝(D_adapt≥0.10 または S=1) かつ I=0（E は見ない）。
        # キーがない設定（v3-same-cycle）は (D_adapt≥0.10 または S=1) かつ E=0 かつ I=0
        "conditional_rule": "DS_and_I0",
        #   "same_cycle"      ：判定状態＝同じサイクルの HS × RU。サイクルが終わるとき（次の新しい質問・提出・課題の終了・
        #                       時間切れ）に判定する（v3-same-cycle。2026-12-24。本番はこれ）
        "decision_rule": "same_cycle",
        # 1課題あたりの支援の提示回数（SUPPORT_SHOWN。質問の明確化を含み、実施不能は含まない）の上限。None＝無効。
        # 両群に同じ上限をかける。v1.5-dev.5（2026-12-17）で 1 にした（dev.4 までは None）
        "max_supports_per_task": 1,
        # v1.5-dev.5：n−1 で支援を提示したときに判定しない（prev_intervened）か。False＝除外しない（連続して介入できる）。
        # キーがない設定（dev.4 まで）は True として動く
        "exclude_prev_intervened": False,
        # v1.5-dev.5：同じフェーズに完了サイクルがないとき、n−1 として最後のサイクルを使う前のフェーズ
        # （{判定するフェーズ: 引き継ぐフェーズ}）。キーがない設定（dev.4 まで）は引き継がない。
        # v1.5-dev.7（2026-12-22）：空にした（引き継がない）。練習は既習の内容で操作に慣れる段階なので、その RU が
        # 主課題での支援の必要性を表すとは限らないため。dev.5・dev.6 は {"main": "intro"}（再生用）
        "prev_cycle_carryover": {},
        # v1.5-dev.2（2026-12-08）：学習目標外（off_task）の質問の扱い
        #   "not_eligible" ：両群で判定の機会にしない（手順1。reason=off_task。一律群でも支援を出さない）
        #   "hold_adaptive"：手順2で適応群だけ介入しない（v1.5-dev.1。キーがない設定もこれ）
        "off_task_rule": "not_eligible",
    },
    # v1.5-dev.2：off_task=1 にも原文の根拠の箇所（spans.off_task）を必須にする。根拠がなければ off_task は不明（None）
    # として記録し、判定では off_task ではないとして扱う。キーがない設定（v1.5-dev.1 まで）は根拠を求めない
    "off_task_span_required": True,
    # v1.5-dev.3（2026-12-14）：写し入力の検出（engine/transcribe.py）。手入力でも、表示された AI 回答のコードを
    # 写した並びは由来 ai_transcribed として C に含める。値は暫定（予備実験で見直す）。キーがない設定（dev.2 まで）は行わない
    "transcribe": {
        "enabled": True,
        "min_run": 8,        # 連続して一致するトークン数の下限（候補）
        "min_total": 20,     # 1つのコードブロックで候補の合計がこのトークン数以上のときだけ写しとする
        "cycles_back": 2,    # 比べる回答の範囲：このサイクルと直前の何サイクルか
    },
    # v1.5-dev.4（2026-12-14）：C の分母。"changed_this_cycle"＝対象範囲のうちこのサイクルで入力・変更され、
    # 終了時点で残っているトークン／"range"＝対象範囲全体（dev.3 まで。キーがない設定もこれ）。旧定義は C_range に記録
    "C_rule": "changed_this_cycle",
    # v1.5-dev.4：AI 由来のトークン数（C の分子）がこれ未満のサイクルには、C による規則3（Passive）を当てはめず
    # Unknown（ai_tokens_below_min）とする。値は transcribe.min_total と同じ（貼り付けと写しで最小量をそろえる）
    "c_min_ai_tokens": 20,
    # v1.5-dev.6（2026-12-22）：HS の規則。"v2"＝h3=1 かつ h1=0 → C、h2・h3・h4 のいずれか → A、それ以外 → P
    # （h4 だけ、h3 と h1 が同時は A。論文の操作的定義に合わせた）／"v1"＝h3 か h4 → C、h2 → A（dev.5 まで。キーがない設定もこれ）
    "hs_rule": "v2",
    # ---- v3.1-same-cycle（2026-12-24）。キーがない設定（v3-same-cycle まで）は従来どおり ----
    # E の仮説型：①'＝h3=1 の質問 → 手入力の編集（貼り付け・写しは除く）→ その後、異なる入力 2 種類以上で実行。
    # 再テスト型（②）は変えない。課題ごとの E（後続課題）も同じ定義
    "E_hyp_rule": "typed_edit_then_2_inputs",
    # RU の規則1：E=1 → Constructive（E が不明なら保留）。キーがない設定は「E=1 かつ（T_test≥2 または I=1）」
    "ru_rule1": "E_only",
    # 関数単位の対応付けにも重なり map_min_overlap を当てる（貼り付け・写しの記録で特定したブロックは除く）
    "map_overlap_function": True,
    # 構文解析に失敗した断片は、仮の関数で囲んで再解析する（S の構造の差）
    "structure_wrap_fragments": True,
    # ---- v3.2-same-cycle（2026-12-24）。キーがない設定（v3.1 まで）は従来どおり ----
    # D_adapt・S：(1) 貼り付け・写しで入った AI 由来のトークンによる置換・挿入は変更に数えない、(2) サイクルの終わりのコードに
    # 残っていない（貼り付け・写しで入れたが上書きされた）AI のブロックは対象外、(3) 手入力の変更（削除だけの打鍵を含む）が
    # なければ S=0、AI のコードを取り込んだサイクルで手入力の変更がなければ D_adapt=0・S=0
    "D_S_rule": "hand_changes_only",
    # E の再テスト型：異なる入力 2 種類以上で実行 → 手入力の編集（貼り付け・写し・bulk は除く。削除だけの打鍵は含む）→
    # 前に使った入力で再実行。写しの扱いは仮説型と同じ。課題ごとの E も同じ定義
    "E_retest_rule": "hand_edit",
    # v1.5-dev.8（2026-12-22）：サイクル中に編集（貼り付け・打鍵など）が 1 つもなければ、D・D_adapt・S を Unknown にする
    # （AI の回答のコードを使っていないのに、説明の例と自分のコードの違いで Active にしない）。キーがない設定（dev.7 まで）は従来どおり
    "D_requires_edit": True,
    # v1.5：RU(n−1) の確定にかける時間の上限（ミリ秒。仮の値）。送信は止めない。
    # 今の構造では送信時に LLM を待たない（Q の材料は追加の質問の送信時に保存済み）ため、実際の待ちは生じない。
    # 確定にかかった時間（ru_finalize_ms）はサーバが測って DECISION に記録する。
    "ru_finalize_timeout_ms": 3000,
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
RULE_VERSION_ALIASES = {"v1.3": "v1.2-dev.2", "v1.4": "v1.4-dev.1", "v1.5": "v1.5-dev.8", "v3": "v3.2-same-cycle"}
_V14_ONLY_KEYS = ("D_rule", "T_rule", "E_run_rule")
_V15_DEV2_POLICY_KEYS = ("off_task_rule",)
_V15_DEV2_KEYS = ("off_task_span_required",)
_V15_DEV3_KEYS = ("transcribe",)
_V15_DEV4_KEYS = ("C_rule", "c_min_ai_tokens")
_V15_DEV5_POLICY_KEYS = ("exclude_prev_intervened", "prev_cycle_carryover")
_V15_DEV6_KEYS = ("hs_rule",)
_V15_DEV8_KEYS = ("D_requires_edit",)
_V31_KEYS = ("E_hyp_rule", "ru_rule1", "map_overlap_function", "structure_wrap_fragments")
_V32_KEYS = ("D_S_rule", "E_retest_rule")


def config_for_rule_version(version: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """指定した規則の版の設定（仕様 v1.4 §10：v1.3 の規則でも同じログを再生できること）。"""
    v = RULE_VERSION_ALIASES.get(version, version)
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if v.startswith("v1.") or v in ("v3-same-cycle", "v3.1-same-cycle"):
        # v3.2 で足した D_adapt・S と E の再テスト型の設定を外す（v3.1-same-cycle 以前の config_hash と一致する）
        for k in _V32_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v.startswith("v1.") or v == "v3-same-cycle":
        # v3.1 で足した E の仮説型・規則1・条件付き支援の条件・関数の対応付けの重なり・断片の再解析・I の新規作成の
        # 設定を外す（v3-same-cycle 以前の config_hash と一致する。I の新規作成は従来どおり 0.80 で動く）
        for k in _V31_KEYS:
            cfg.pop(k)
        cfg["policy"].pop("conditional_rule")
        cfg["thresholds"].pop("I_new_creation_min")
        cfg["thresholds"].pop("E_transcribed_ratio_max")
        cfg["rule_version"] = v
    if v.startswith("v1."):
        # v3-same-cycle で変えた判定の方式を戻す（v1.5-dev.8 の config_hash と一致する）
        cfg["policy"]["decision_rule"] = "hs_now_ru_prev"
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1", "v1.5-dev.2", "v1.5-dev.3", "v1.5-dev.4", "v1.5-dev.5",
             "v1.5-dev.6", "v1.5-dev.7"):
        # v1.5-dev.8 で足した「編集がなければ D・S を Unknown」を外す（dev.7 以前の config_hash と一致する）
        for k in _V15_DEV8_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v in ("v1.5-dev.5", "v1.5-dev.6"):
        # v1.5-dev.7 でやめた練習からの引き継ぎを戻す（v1.5-dev.6・dev.5 の config_hash と一致する）
        cfg["policy"]["prev_cycle_carryover"] = {"main": "intro"}
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1", "v1.5-dev.2", "v1.5-dev.3", "v1.5-dev.4", "v1.5-dev.5"):
        # v1.5-dev.6 で足した HS の規則 v2 を外す（v1.5-dev.5 の config_hash と一致する）
        for k in _V15_DEV6_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1", "v1.5-dev.2", "v1.5-dev.3", "v1.5-dev.4"):
        # v1.5-dev.5 で変えた判定の機会（支援の直後を除外しない・課題ごとの上限 1・練習からの引き継ぎ）を戻す
        # （v1.5-dev.4 の config_hash と一致する）
        for k in _V15_DEV5_POLICY_KEYS:
            cfg["policy"].pop(k)
        cfg["policy"]["max_supports_per_task"] = None
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1", "v1.5-dev.2", "v1.5-dev.3"):
        # v1.5-dev.4 で足した C の分母と最小量を外す（v1.5-dev.3 の config_hash と一致する）
        for k in _V15_DEV4_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1", "v1.5-dev.2"):
        # v1.5-dev.3 で足した写し入力の検出を外す（v1.5-dev.2 の config_hash と一致する）
        for k in _V15_DEV3_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1", "v1.5-dev.1"):
        # v1.5-dev.2 で足した off_task の項目を外す（v1.5-dev.1 の config_hash と一致する）
        for k in _V15_DEV2_POLICY_KEYS:
            cfg["policy"].pop(k)
        for k in _V15_DEV2_KEYS:
            cfg.pop(k)
        cfg["rule_version"] = v
    if v in ("v1.2-dev.2", "v1.4-dev.1"):
        # v1.4 までの介入判定（2サイクル窓＋クールダウン）。サイクル状態の規則は v1.5 でも v1.4 と同じ。
        # decision_rule のない設定は "window2_cooldown" として動く（v1.4 までの設定と config_hash が一致する）
        cfg["policy"].pop("decision_rule")
        cfg["policy"].pop("max_supports_per_task")
        cfg.pop("ru_finalize_timeout_ms")
        cfg["rule_version"] = v
        if v == "v1.2-dev.2":
            for k in _V14_ONLY_KEYS:
                cfg.pop(k)
    elif v not in (DEFAULT_CONFIG["rule_version"], "v1.5-dev.1", "v1.5-dev.2", "v1.5-dev.3", "v1.5-dev.4",
                   "v1.5-dev.5", "v1.5-dev.6", "v1.5-dev.7", "v1.5-dev.8", "v3-same-cycle",
                   "v3.1-same-cycle"):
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
    """設定ファイルを読む。rule_version があれば、その版の設定に重ねる（2026-12-24：古い版の設定ファイルに、
    後の版で足したキーが既定値で紛れ込まないように。config_hash が実験時と一致する）。"""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    rv = data.get("rule_version") if isinstance(data, dict) else None
    if rv and rv != DEFAULT_CONFIG["rule_version"]:
        return config_for_rule_version(rv, data)
    return make_config(data)
