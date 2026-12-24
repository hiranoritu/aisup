# 開発メモ（Claude Code 用）

- 仕様の正は `docs/spec_v1.5.md`（v1.1・v1.2・v1.4 は履歴として残す。v1.3 は v1.4 に含まれる）。仕様と実装が食い違ったら、勝手に直さず質問する。
- 研究用の判定ロジックなので、**閾値・規則・状態の定義を変える変更は必ず `config.py` の値か `rule_version` の変更として行い**、黙ってコード内に埋め込まない。
- Unknown を Passive や 0 に置き換えない。欠損は None のまま運び、理由を `unknown_reasons` に残す。
- `engine/` は LLM・ネットワーク・時計・乱数に依存させない（再生可能性）。外部呼び出しの結果はイベントとして保存してから渡す。
- 介入判定は v1.5 の「判定状態＝HS(質問 n)×RU(直前の完了サイクル n−1)」（`policy.decision_rule="hs_now_ru_prev"`）。2サイクル窓・クールダウンの旧規則（`"window2_cooldown"`）は再生比較用にだけ残す。サイクル状態（1サイクル内の HS×RU）の計算と規則は介入判定と別物で、判定の変更で触らない。旧規則に依存するテストは `OLD_RULE`（tests/builder.py）を明示する。説明は `docs/state_estimation.md`。
- **研究者が確認したことを示す状態（支援問題バンクの `status` の reviewed など）は、研究者の指示があるまで変えない**（2026-12-24 研究者の指示）。draft に戻す・新しい問題を reviewed で足す・`supports/bank_lock.json` を記録し直す（`support_review lock`）も同じ。テストで状態を変えたいときは、写したバンクで行う。支援問題は 2026-12-24 に版 `sb-1` で確定した。
- 変更したら `python -m pytest` を通す。受け入れ条件は `tests/test_acceptance.py`。
- 次の作業と既知の解釈は `README.md` の「実装時に置いた解釈」「未実装・未検証」を参照。
