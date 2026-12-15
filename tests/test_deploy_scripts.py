"""本番の運用スクリプト（2026-12-15）：暗号化したバックアップと外部への保存・失敗の通知、DuckDNS の更新。

age・rclone・curl は偽物（引数を記録するだけ）に置き換えて、スクリプトの流れを確かめる。
暗号化そのもの（age）と外部への送信（rclone）の動作は、サーバで README の手順で確かめる。
"""
import os
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE_AGE = """#!/bin/sh
# age -R <受信者> -o <出力> <入力>：入力の前に印を付けて出力に書く
while [ $# -gt 0 ]; do
  case "$1" in -R) R="$2"; shift 2;; -o) O="$2"; shift 2;; *) I="$1"; shift;; esac
done
{ echo "FAKE-AGE recipients=$(cat "$R")"; cat "$I"; } > "$O"
echo "age $R" >> "$LOG"
"""
FAKE_RCLONE = """#!/bin/sh
# rclone copy --no-traverse <ファイル> <リモート>
echo "rclone $*" >> "$LOG"
case "$4" in *"$RCLONE_FAIL"*) [ -n "$RCLONE_FAIL" ] && exit 1;; esac
exit 0
"""
FAKE_CURL = """#!/bin/sh
for a in "$@"; do last="$a"; done
case "$last" in
  https://www.duckdns.org/*) echo "curl duckdns" >> "$LOG"; printf '%s' "${DUCKDNS_REPLY:-OK}";;
  *) echo "curl webhook $*" >> "$LOG";;
esac
"""


def _bin(tmp: Path) -> Path:
    b = tmp / "bin"
    b.mkdir()
    for name, body in (("age", FAKE_AGE), ("rclone", FAKE_RCLONE), ("curl", FAKE_CURL)):
        p = b / name
        p.write_text(body)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return b


def _appdir(tmp: Path, recipients: bool = True) -> Path:
    app = tmp / "app"
    (app / "data").mkdir(parents=True)
    (app / "deploy").mkdir()
    db = sqlite3.connect(app / "data" / "events.sqlite3")
    db.execute("create table events (x int)")
    db.executemany("insert into events values (?)", [(i,) for i in range(5)])
    db.commit()
    db.close()
    (app / "data" / "allocation.csv").write_text("slot,block,group\n1,1,adaptive\n")
    if recipients:
        (app / "deploy" / "age_recipients.txt").write_text("age1examplepublickey\n")
    (app / "deploy" / ".env").write_text(
        f"AGE_RECIPIENTS_FILE={app}/deploy/age_recipients.txt\nRCLONE_PRIMARY=univ:aisup\n"
        "ALERT_WEBHOOK_URL=https://hooks.example/x\n"
        "DUCKDNS_SUBDOMAIN=aisup-test\nDUCKDNS_TOKEN=tok123\n")
    return app


def _run(script: str, tmp: Path, app: Path, **env):
    log = tmp / "calls.log"
    e = {**os.environ, "PATH": f"{_bin(tmp) if not (tmp / 'bin').exists() else tmp / 'bin'}:{os.environ['PATH']}",
         "APP_DIR": str(app), "LOG": str(log), **env}
    r = subprocess.run(["bash", str(ROOT / "deploy" / script)], env=e, capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines() if log.exists() else []
    return r, calls


def test_backup_encrypts_and_sends_to_university_cloud(tmp_path):
    app = _appdir(tmp_path)
    r, calls = _run("backup_daily.sh", tmp_path, app)
    assert r.returncode == 0, r.stderr
    outs = list((app / "data" / "backups").glob("daily_*.tar.gz.age"))
    assert len(outs) == 1
    assert outs[0].read_bytes().startswith(b"FAKE-AGE recipients=age1examplepublickey")
    # サーバには暗号化していない日次の複製を残さない
    assert not list((app / "data" / "backups").glob("daily_*.sqlite3*"))
    assert [c for c in calls if c.startswith("rclone")] == [c for c in calls if c.endswith("univ:aisup")]
    assert len([c for c in calls if c.startswith("rclone copy --no-traverse")]) == 1   # 送り先は大学のクラウドだけ
    assert not any(c.startswith("curl webhook") for c in calls)
    assert "events=5" in r.stdout


def test_backup_without_public_key_fails_and_notifies(tmp_path):
    app = _appdir(tmp_path, recipients=False)
    r, calls = _run("backup_daily.sh", tmp_path, app)
    assert r.returncode != 0
    assert any(c.startswith("curl webhook") and "失敗" in c for c in calls)
    assert not list((app / "data" / "backups").glob("*")) if (app / "data" / "backups").exists() else True


def test_backup_upload_failure_is_an_error(tmp_path):
    app = _appdir(tmp_path)
    r, calls = _run("backup_daily.sh", tmp_path, app, RCLONE_FAIL="univ")
    assert r.returncode != 0
    assert any(c.startswith("curl webhook") and "大学のクラウド" in c for c in calls)


def test_duckdns_update_ok_and_notifies_after_three_failures(tmp_path):
    app = _appdir(tmp_path)
    r, calls = _run("duckdns_update.sh", tmp_path, app)
    assert r.returncode == 0 and calls == ["curl duckdns"]
    assert "tok123" not in r.stdout + r.stderr                      # トークンをログに出さない
    for k in range(3):
        r, calls = _run("duckdns_update.sh", tmp_path, app, DUCKDNS_REPLY="KO")
        assert r.returncode == 1
    assert sum(c.startswith("curl webhook") for c in calls) == 1     # 3 回目で 1 度だけ通知
    assert "tok123" not in r.stdout + r.stderr


@pytest.mark.parametrize("name", ["backup_daily.sh", "duckdns_update.sh", "pull_backup.sh", "restore_backup.sh",
                                  "setup_server.sh"])
def test_scripts_parse(name):
    assert subprocess.run(["bash", "-n", str(ROOT / "deploy" / name)]).returncode == 0


def test_compose_and_env_have_no_registration_code_and_dockerfile_copies_supports():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    env = (ROOT / "deploy" / "env.example").read_text(encoding="utf-8")
    docker = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "REGISTRATION_CODE" not in compose and "REGISTRATION_CODE" not in env
    assert "COPY supports supports" in docker and "ARG APP_COMMIT" in docker
    assert "PUBLIC_BASE_URL" in compose and "APP_COMMIT" in compose
    # 2026-12-15：Azure。DuckDNS は既定で使わない・Oracle Object Storage は使わない
    assert "DUCKDNS_ENABLED=false" in env and "RCLONE_SECONDARY" not in env
    caddy = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "(/s/)" in caddy                                           # 参加トークンをアクセスログに残さない


def test_support_review_list_runs():
    r = subprocess.run([str(ROOT / ".venv" / "bin" / "python") if (ROOT / ".venv").exists() else "python",
                        "-m", "server.support_review", "list"], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "main_swap" in r.stdout


def test_setup_script_for_azure():
    s = (ROOT / "deploy" / "setup_server.sh").read_text(encoding="utf-8")
    # ufw：22 を許可してから有効にする。受信は 22・80・443 だけ
    allows = [l.strip() for l in s.splitlines() if l.strip().startswith("ufw allow")]
    assert allows == ["ufw allow 22/tcp", "ufw allow 80/tcp", "ufw allow 443/tcp"]
    assert s.index("ufw allow 22/tcp") < s.index("ufw --force enable")
    assert "ufw default deny incoming" in s
    assert "iptables" not in s                                        # Oracle 用の処理は入れない
    # DuckDNS は DUCKDNS_ENABLED=true のときだけ。false なら cron を消す
    assert 'if [ "$DUCKDNS_ENABLED" = "true" ]' in s and "rm -f /etc/cron.d/aisup-duckdns" in s
    assert "server.verify_content" in s                               # サーバの CPU で正答を確かめる
    # Ubuntu 24.04 で ASan が動くよう、イメージを作る前に vm.mmap_rnd_bits=28 にして保つ
    assert "vm.mmap_rnd_bits=28" in s and s.index("mmap_rnd_bits") < s.index("docker compose --env-file deploy/.env up")
