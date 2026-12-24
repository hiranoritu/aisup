"""エンジン内部のデータ構造。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Optional

from .document import OriginDoc
from .hs import PromptFeatures


@dataclass
class PromptRec:
    event_id: str
    t: float
    text: str
    features: Optional[PromptFeatures]
    parse_error: str
    is_new: bool
    review: list[str] = field(default_factory=list)


@dataclass
class RunRec:
    t: float
    stdin: str
    code_hash: str
    exit_code: Any
    executed: bool = True    # v1.4：コンパイルに成功して実際に動いた実行か（T_test・E に数える）


@dataclass
class EditRec:
    t: float
    kind: str
    origin: "str | list[str]"
    changed: bool = True     # コードの中身が変わったか（同じ文字列での置き換えは False）
    ins_len: int = -1        # 挿入した文字数（v3.1：削除だけの手入力の編集を見分ける。-1＝記録なし）


@dataclass
class OpenCycle:
    cycle_id: str
    task_id: str
    phase: str
    start_t: float
    start_doc: OriginDoc
    prompts: list[PromptRec] = field(default_factory=list)
    responses: list[tuple[str, str]] = field(default_factory=list)   # (response_id, text)
    edits: list[EditRec] = field(default_factory=list)
    runs: list[RunRec] = field(default_factory=list)
    adopt_unchanged: int = 0
    gap: bool = False
    gap_reasons: list[str] = field(default_factory=list)
    intervened: bool = False
    support_types: list[str] = field(default_factory=list)
    last_activity_t: float = 0.0
    idle_gaps: int = 0
    review: list[str] = field(default_factory=list)
    event_ids: list[str] = field(default_factory=list)
    revised_prompt: Optional[str] = None
    # v1.2：外部AI利用の疑いの補助特徴・中断
    blocked_pastes: int = 0
    away_count: int = 0
    away_s: float = 0.0
    away_unknown: int = 0          # 離脱中にページが読み直されて長さが分からない離脱
    burst_typed_max: int = 0       # 離脱から戻った直後の打鍵（挿入文字数）の最大
    interruptions: int = 0
    interruption_s: float = 0.0
    # v1.4：T_fix とコンパイル結果
    compile_failures: int = 0
    # v1.4：回答を読んだ時間（補助特徴。判定には使わない）
    lat_start_t: Optional[float] = None    # 回答が編集可能になった時刻
    lat_wait_support: bool = False         # 回答後型の支援の終了待ち
    lat_away_s: float = 0.0                # 計測中にタブを離れていた秒数
    lat_away_unknown: bool = False         # 計測中の離脱の長さが分からない（ページの読み直し）
    lat_response_chars: int = 0
    response_latency: Optional[float] = None
    response_latency_reason: str = "no_response"


@dataclass
class CycleResult:
    cycle_id: str
    task_id: str
    phase: str
    start_t: float
    end_t: float
    close_reason: str
    prompt_event_ids: list[str]
    hs: Optional[str]
    hs_reason: str
    hs_conflict: bool
    hs_features: Optional[dict]
    ru: str                       # Passive|Active|Constructive|Unknown
    ru_reason: str
    ru_basis: list[str]           # 規則を満たした特徴（例: ["D"]）
    features: dict[str, Any]      # D,S,C,T,T_runs,E,I,Q,text_similarity,D_norm,...
    unknown_reasons: list[str]
    state: str                    # "A-P" など、または "Pending"
    intervened: bool
    support_types: list[str]
    off_task: Optional[bool]
    idle_gaps: int
    review: list[str]
    event_ids: list[str]
    rule_version: str
    config_hash: str
    # ---- v3-same-cycle（2026-12-24）
    prompts_detail: list = field(default_factory=list)   # 質問ごとの役割（new/followup）・h1〜h4・HS・根拠
    response_ids: list = field(default_factory=list)     # このサイクルの AI 回答（off_task の質問への回答は除く）
    hs_first: Optional[str] = None                       # 最初の質問の HS（v1.5 までのサイクルの HS。hs と同じ）
    # v3-same-cycle：サイクルの HS（すべての質問のうち最も深い段階）。判定状態（decision_cell）はこれ × RU。
    # hs・hs_reason・state の意味は v1.5 と同じ（最初の質問の HS、それ × RU）
    hs_cycle: Optional[str] = None
    hs_cycle_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Decision:
    opportunity_id: str
    prompt_event_id: str
    cycle_id: str
    t: float
    group: str
    phase_name: str               # 実験フェーズ（intro/main/post）
    eligible: bool                # 両群共通の適格性（判定窓が揃っている）
    cooldown: bool
    window_cycle_ids: list[str]
    window_states: list[str]
    support_type: Optional[str]   # None なら非介入
    timing: Optional[str]         # "pre_send" | "post_response"
    reason: str
    candidate_cells: list[Optional[str]]
    rule_version: str
    config_hash: str
    # ---- v1.5（仕様 v1.5 §5）：判定状態＝HS(n)×RU(n−1)。旧規則（window2_cooldown）でも outcome は埋める
    decision_rule: str = "window2_cooldown"
    task_id: str = ""
    prev_cycle_id: Optional[str] = None      # 直前の完了サイクル n−1（同じフェーズ内。dev.5 では練習から引き継いだサイクルもある）
    hs_now: Optional[str] = None             # HS(n)：P|A|C|Unknown
    ru_prev: Optional[str] = None            # RU(n−1)：P|A|C|Unknown
    decision_cell: Optional[str] = None      # 判定状態（例 "P-A"）。どちらかが Unknown なら "Pending"
    prev_cycle_cell: Optional[str] = None    # n−1 のサイクル状態（分析用。判定には使わない）
    outcome: str = ""                        # support|no_intervention|not_eligible|infeasible
    shadow_support_type: Optional[str] = None   # 一律群：適応群ならこの機会に選ばれた支援
    infeasible_support_type: Optional[str] = None   # 条件付き支援の条件を満たさず実施不能にした支援
    infeasible_reason: Optional[str] = None
    ru_finalize_ms: Optional[float] = None   # RU(n−1) の確定にかかった時間（サーバが測る。再生では None）
    # ---- v1.5-dev.5（2026-12-17）
    prev_cycle_source: Optional[str] = None  # n−1 の出どころ：same_phase（dev.7 では常にこれ）|practice_carryover（dev.5・dev.6）。n−1 がなければ None
    prev_supported: Optional[int] = None     # n−1 で支援を提示したか 0/1（分析用。判定には使わない。n−1 がなければ None）
    # ---- v1.5-dev.6（2026-12-22）：HS(n) の根拠
    hs_reason: str = ""                      # 当てはまった HS の規則（v2：rule2_h3_without_h1 など）
    hs_rule_no: Optional[int] = None         # その番号（1 保留・2 C・3 A・4 P）
    hs_features: Optional[dict] = None       # 質問 n の h1〜h4（特徴が読めなければ None）
    # ---- v3-same-cycle（2026-12-24）：判定したサイクルの HS × RU（decision_rule="same_cycle"）
    trigger: Optional[str] = None            # new_question／submission／task_end／timeout／aborted
    trigger_event_id: Optional[str] = None   # 判定のきっかけのイベント（新しい質問の下書き・提出の要求など）
    hs_cycle: Optional[str] = None           # サイクルの HS（質問のうち最も深い段階）：P|A|C|Unknown
    ru_cycle: Optional[str] = None           # サイクルの RU：P|A|C|Unknown
    legacy_shadow: Optional[dict] = None     # 旧方式（HS(新しい質問)×RU(このサイクル)）ならどうしたか。比較用で判定に使わない

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
