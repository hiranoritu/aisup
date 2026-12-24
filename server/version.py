"""動いているコードの版（2026-12-15）。論文に載せる版と一致させるため、起動時と記録に残す。

優先順：
  1. 環境変数 APP_COMMIT・APP_TAG（Docker のイメージを作るときに deploy/setup_server.sh が git から渡す）
  2. リポジトリの git（開発のとき）
どちらもなければ "unknown"。作業ツリーに未コミットの変更があれば dirty=True（git から分かるときだけ）。
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from typing import Any, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 記録の版（画面とサーバが残す記録の決まり）。判定規則の版（rule_version）とは別。
#   rec-1：2026-12-23 まで
#   rec-2：2026-12-24。まとめた入力（CODE_EDIT kind=bulk・bulk_len）、貼り付けのうち AI のコードブロックと一致した部分だけを
#          AI 由来にする（source.type=ai_partial・spans）
RECORD_VERSION = "rec-2"


def _git(*args: str) -> Optional[str]:
    try:
        r = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


@lru_cache(maxsize=1)
def app_version() -> dict[str, Any]:
    commit = os.environ.get("APP_COMMIT") or None
    tag = os.environ.get("APP_TAG") or None
    dirty: Optional[bool] = None
    source = "env" if commit else None
    if not commit:
        commit = _git("rev-parse", "HEAD")
        if commit:
            source = "git"
            tag = _git("describe", "--tags", "--exact-match", "HEAD")
            st = _git("status", "--porcelain", "--untracked-files=no")
            dirty = bool(st) if st is not None else None
    if os.environ.get("APP_DIRTY") in ("0", "1"):
        dirty = os.environ["APP_DIRTY"] == "1"
    return {"commit": commit or "unknown", "tag": tag or None, "dirty": dirty, "source": source or "unknown"}
