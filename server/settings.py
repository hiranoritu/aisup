"""サーバ設定（判定規則以外）。

判定規則・閾値は engine/config.py。ここは LLM・サンドボックス・支援UI・運用の設定で、
内容のハッシュを SESSION_START に記録する（本実験前に凍結する）。
秘密情報（API キー・管理トークン）は環境変数からのみ読み、ハッシュにも含めない。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_SERVER_CONFIG: dict[str, Any] = {
    "server_config_version": "s1",
    # "openai" | "fake"（fake は開発・テスト用の決定的な応答。本実験では使わない）
    "llm_provider": "openai",
    # §13-6：モデルは役割ごとに固定。model が空のまま openai で起動するとエラーにする。
    # params は API にそのまま渡す（例 {"reasoning_effort": "low"}）。temperature を受け付けないモデルがあるので
    # 既定では入れない。response_format は JSON を返させる役割で使う（null にすると送らない）。
    "llm": {
        "chat":     {"model": "", "params": {}, "timeout_s": 60},   # 学習者用AI（両群で固定）
        "features": {"model": "", "params": {}, "timeout_s": 8, "response_format": {"type": "json_object"}},
        "support":  {"model": "", "params": {}, "timeout_s": 12, "response_format": {"type": "json_object"}},
        "grade":    {"model": "", "params": {}, "timeout_s": 12, "response_format": {"type": "json_object"}},
        # 任意：features_shadow を置くと、同じ質問特徴の抽出をこのモデルでも裏で行い PROMPT_FEATURES_SHADOW に記録する
        # （判定には使わない。予備実験でモデルを比べるため。2026-11-24 決定）
    },
    "openai_base_url": "https://api.openai.com/v1",
    "prompts": {
        "learner_system": "prompts/learner_system.md",
        "features": "prompts/prompt_features.md",
        "support_dir": "prompts/support",
        "grade": "prompts/grade_rubric.md",
    },
    # §6：支援問題の生成と検証
    "support": {
        "generation_timeout_s": 15,     # 1回の生成（LLM＋サンドボックス検証）の上限
        "regenerate_on_failure": 1,     # 失敗時の再生成回数
        "verify_repeats": 3,            # 同一入力での実行回数（出力完全一致）
        "max_duration_s": 300,          # 支援UIの最大所要時間（両群共通）
        "allow_skip": True,             # §13-5 既定：許す
        "block_copy_during_support": True,   # §13-4 既定：支援終了まで AI 回答からのコピー禁止
        "freeform_feedback": "rubric_llm",   # §13-3 案A "rubric_llm" / 案B "self_assess"
        # ---- sp-2（2026-12-15）：支援問題の作り方とスキップの扱い。値は暫定（予備実験で見直す） ----
        # "rule"：問題バンク（supports/）とルールで組み立てる（既定）／"llm"：従来どおり LLM が問題を作る
        "support_generation": "rule",
        "supports_dir": "supports",
        # 問題バンクのどの status を使うか。"pilot"：draft と reviewed／"main"：reviewed だけ（評価実験）
        "support_bank_status": "pilot",
        # 支援を表示してからこの秒数たつまでスキップを受け付けない（質問の具体化は対象外）
        "skip_min_seconds": 30,
        # スキップの理由（必ず 1 つ選ぶ）
        "skip_reasons": ["もう分かっている", "時間を使いたくない", "問題の意味が分からない"],
        # 形だけの解答の印（low_engagement。記録だけ）
        "low_engagement": {"choice_min_s": 8, "text_min_chars": 10, "text_min_s": 15, "code_min_changed_tokens": 5},
        # 動作予測：誤りの選択肢の数（これより少なければ予備問題）と、出力の行数の上限
        "min_distractors": 2,
        "max_distractors": 3,
        "predict_max_output_lines": 5,
        "predict_question": "このプログラムを実行すると何が出力されますか。",
        # v3-same-cycle（2026-12-24）：質問の具体化（振り返り）の問いと、問題の分解の問いかけ
        "reflect_question": "何が分からなかったのかが伝わるように書き直すとしたら、どのような質問になりますか？",
        # 問題の分解：共通の導入文の後に、問題バンクの問題ごとの元の問いを続けて出す（2026-12-24 研究者の決定）
        "decompose_intro": "今使ったコードを振り返って考えましょう。",
        "predict_hint": "1 行ずつたどり、それぞれの変数の値がどう変わるかを書き出してみてください。",
        # 自己説明：選ぶ行の数の上限と問題文
        "self_explain_max_lines": 3,
        "self_explain_question": "色の付いた行は何をしていますか。この行がないと結果がどう変わるかも含めて説明してください。",
        # 支援ごとの必要性の評価（2026-12-01 決定）：支援のフィードバックの後に 1 問だけ、両群同じ文面・必須。
        # 学習者が完了した支援（reason=completed）で尋ねる。スキップ・時間切れ・P-A（送信前の具体化）では尋ねない。
        # None にすると尋ねない。rating は 1〜len(choices)（SUPPORT_RATING）
        "necessity_rating": {
            "prompt": "この問題は、いまのあなたにとって必要だったと思いますか。",
            "choices": ["全く必要なかった", "あまり必要なかった", "やや必要だった", "とても必要だった"],
        },
    },
    "chat": {
        "history_scope": "task",        # 学習者用AIに渡す会話履歴の範囲（課題ごとにリセット）
        "max_history_messages": 20,
        # 2026-12-14（learner-v2）：確認の質問への直し方の例は、この行数以内の断片にする（暫定。プロンプトに差し込む目安）
        "snippet_max_lines": 5,
    },
    "sandbox": {
        "image": "aisup-sandbox:1",
        "memory": "256m",
        "cpus": "1",
        "pids": 64,
        "wall_s": 3.0,
        "cpu_s": 2,
        "output_bytes": 65536,
        "max_concurrent": 2,       # サーバの CPU 数に合わせる（Azure B2s は 2 vCPU）。負荷試験で見直す
        "queue_timeout_s": 60,
    },
    "tasks_dir": "tasks",
    # 実験の流れ（仕様 v1.2 §15.1）。time_limit_s は実時間（中断中も減る。§15.4 既定。ただし一時停止中は減らない：session.pause）。null は上限なし。
    # tasks フェーズの課題は順番に進み、提出して自動採点に合格するまで次へ進めない。課題ごとの上限はない。
    # 上限の値は予備実験の後で固定する（§15.3）。ここの値は仮。
    "phases": [
        {"id": "consent", "kind": "consent", "time_limit_s": None, "doc": "instruments/consent.md"},
        {"id": "envcheck", "kind": "envcheck", "time_limit_s": None},
        # 履修状況（2026-12-01 決定）。対象条件に合わなくても参加は続けられる（ELIGIBILITY に記録し、分析で除外する）
        {"id": "background", "kind": "questionnaire", "time_limit_s": None, "instrument": "instruments/background.json"},
        # 2026-12-15：事前テストを前提知識テスト（pre-3、8 問）にし、制限時間を 10 分から 7 分にした。
        # 介入前の力を測るため、導入の練習（intro_sum）の前に置く（練習課題と P2・P6 の内容が近いため。研究者の決定）
        {"id": "pretest", "kind": "test", "time_limit_s": 420, "instrument": "instruments/pretest.json"},
        # 2026-12-16：練習 10 分→8 分、主課題 45 分→50 分（研究者の決定）
        {"id": "intro", "kind": "tasks", "time_limit_s": 480, "tasks": ["intro_sum"]},
        {"id": "main", "kind": "tasks", "time_limit_s": 3000, "tasks": ["main_swap", "main_minmax", "main_sumavg", "main_scale"]},
        {"id": "post", "kind": "tasks", "time_limit_s": 1500, "tasks": ["post_reverse", "post_sign"]},
        {"id": "posttest", "kind": "test", "time_limit_s": 600, "instrument": "instruments/posttest.json"},
        {"id": "questionnaire", "kind": "questionnaire", "time_limit_s": 600,
         "instrument": "instruments/questionnaire.json"},
    ],
    # 参加者アカウント（2026-12-16）：入口は 1 つの URL。ログイン ID は学籍番号（研究者の決定。同日、自分で決める ID から変更）。
    # 参加登録コードなし。記録・書き出しは開始時の仮の参加者 ID（P001 など）だけで、学籍番号はアカウントの表と管理画面の CSV にだけある。
    # reject_id_pattern：断る ID の正規表現（空なら使わない）。mapping_form_url / mapping_message：登録後に募集のフォームへ
    # ID を書いてもらう案内（学籍番号をログイン ID にしたので、既定では出さない）
    # フェーズの時間上限に足す秒数（{フェーズ ID: 秒}。2026-12-17。テスト用。本番では空）
    "phase_time_extra_s": {},
    # 由来の記録（rec-2。判定規則ではない）：貼り付けのうち AI の回答のコードブロックと一致したとみなす長さの下限（空白を除く文字数）。
    # 画面でまとめた入力（bulk）とみなす長さ（1 回の insertText で空白を除いた文字数）
    "provenance": {"paste_ai_match_min_chars": 20, "bulk_min_chars": 20},
    "account": {
        "self_registration": True,
        "reject_id_pattern": "",
        "mapping_form_url": "",
        "mapping_message": "",
    },
    "session": {
        "expiry_s": 86400,           # 最初に開いてからこの秒数で無効（§13-10）
        "resume_notice_s": 1800,     # これを超える中断は over_limit として記録（再開は認める。§13-10）
        "gap_timeout_s": 30,         # 連番の欠落がこの秒数埋まらなければ CLIENT_GAP（§2）
        "tick_s": 2,                 # 時間上限・期限の確認間隔
        # 参加者の一時停止（2026-12-13 研究者の決定。§13-10 を変更）。時間上限のあるフェーズ（導入・テスト・課題・
        # 質問紙）で押せる。停止中はフェーズの残り時間を減らさない。停止の合計が max_total_s に達したら自動で再開する。
        # 支援の表示中・AI の回答待ちなどの処理中は押せない。開始から 24 時間の期限（expiry_s）は停止中も進む。
        "pause": {"enabled": True, "max_total_s": 1800},
        # 長い離席（2026-12-17 研究者の決定。研究室メンバーの動作テスト用。本番では false にする）。enabled のとき：
        # - 画面の「中断してログアウト」で自動的に一時停止し、ログインして開き直すと自動で再開する（by=logout）
        # - 画面からの通信が idle_pause_s 途切れたら自動で一時停止する（by=idle。タブを閉じた・PC がスリープした）
        # - 一時停止の合計の上限（pause.max_total_s）をなくし、期限（expiry_s）の代わりに long_break.expiry_s を使う
        # - 支援の表示中に停止したら、支援は打ち切り（SUPPORT_END aborted、by=break_logout / break_idle）
        "long_break": {"enabled": False, "idle_pause_s": 300, "expiry_s": 14 * 86400},
    },
    # 参加者ごとの LLM 利用上限（§15.6。2026-11-24 決定）。質問回数・費用（全役割の合計の見積もり）のどちらかが
    # notify に達したら実験者に通知、block に達したら学習者用 AI への質問を止める（参加者に block_message を表示）。
    "llm_limits": {
        "notify": {"max_questions": 80, "max_cost_usd": 2.0},
        "block": {"max_questions": 240, "max_cost_usd": 6.0},
        "block_message": "AI への質問の利用上限に達したため、この後は AI に質問できません。"
                         "課題はこのまま自分で進めてください（実験はこのまま続けられます）。",
    },
    # 料金（USD / 100万トークン：[入力, 出力]）。費用の見積もりに使う
    "llm_prices": {"gpt-6.2-sol": [2.0, 10.0], "gpt-6.1-terra": [1.0, 5.0], "gpt-6-luna": [0.1, 0.5],
                   "gpt-6.2-astra": [8.0, 40.0]},
    # ブロック無作為化の割付表（§15.5）。python -m server.allocation で作り、凍結する
    "allocation_file": "data/allocation.csv",
    "completion_message": "すべてのフェーズが終わりました。ご協力ありがとうございました。このページを閉じてかまいません。",
    "snapshot_interval_s": 10,
    # 教材（画面上部の教材バーに並ぶ順）。file は Markdown（materials/ 以下）。
    # phases を指定するとそのフェーズの課題中だけ表示する（省略時は常に表示）。
    "materials": [
        {"id": "howto", "title": "この学習環境の使い方", "file": "materials/howto.md"},
        {"id": "array_function_review", "title": "配列と関数の復習", "file": "materials/array_function_review.md"},
        # highlight：教材バーで色を変えて目立たせる（2026-12-17。あるのに気づかない参加者がいたため）
        {"id": "pointer_basics", "title": "ポインタの基本", "file": "materials/pointer_basics.md",
         "phases": ["main", "post"], "highlight": True},
        {"id": "errors", "title": "エラーメッセージの読み方", "file": "materials/errors.md"},
    ],
}


def make_server_config(overrides: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cfg = copy.deepcopy(DEFAULT_SERVER_CONFIG)
    if overrides:
        _deep_update(cfg, overrides)
    return cfg


def load_server_config(path: Optional[str]) -> dict[str, Any]:
    if not path:
        return make_server_config()
    with open(path, encoding="utf-8") as f:
        return make_server_config(json.load(f))


def _deep_update(base: dict, upd: dict) -> None:
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v


def server_config_hash(cfg: dict[str, Any]) -> str:
    blob = json.dumps(cfg, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:16]


def validate_server_config(cfg: dict[str, Any]) -> list[str]:
    errs = []
    lim = cfg.get("llm_limits", {})
    for tier in ("notify", "block"):
        t = lim.get(tier)
        if not isinstance(t, dict) or not {"max_questions", "max_cost_usd"} <= set(t):
            errs.append(f"llm_limits.{tier} needs max_questions and max_cost_usd")
    if not lim.get("block_message"):
        errs.append("llm_limits.block_message is required")
    if cfg["llm_provider"] not in ("openai", "fake"):
        errs.append(f"llm_provider must be openai|fake: {cfg['llm_provider']}")
    if cfg["llm_provider"] == "openai":
        for role, c in cfg["llm"].items():
            if not c.get("model"):
                errs.append(f"llm.{role}.model is not set（§13-6 で決めたモデル名を設定する）")
        if not os.environ.get("OPENAI_API_KEY"):
            errs.append("環境変数 OPENAI_API_KEY がない")
    if cfg["support"]["freeform_feedback"] not in ("rubric_llm", "self_assess"):
        errs.append("support.freeform_feedback must be rubric_llm|self_assess")
    if cfg["support"]["support_generation"] not in ("rule", "llm"):
        errs.append("support.support_generation must be rule|llm")
    if cfg["support"]["support_bank_status"] not in ("pilot", "main"):
        errs.append("support.support_bank_status must be pilot|main")
    return errs


def abspath(rel: str) -> str:
    return rel if os.path.isabs(rel) else os.path.join(ROOT, rel)
