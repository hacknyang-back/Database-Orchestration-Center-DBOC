"""Account recovery for a Controller whose administrator password is lost (local terminal only).

    python -m dboc.recovery reset-password [--user admin] [--data-dir DIR]

Whoever can run this already owns the Controller's data folder, so it needs no old password: it asks for the new one twice
with getpass (never an argument, never echoed, never printed or logged) and refuses to run without a terminal.

What it does, in this order:
  1. integrity_check of the live SQLite file, and the account must exist;
  2. a consistent online copy (sqlite backup API) in <data>/recovery/pre-reset-<time>/ (0700/0600), integrity-checked;
  3. ONE write transaction (BEGIN IMMEDIATE, so the running Controller cannot write meanwhile) that sets that account's
     pw_hash with the same hash function the web login uses, ends that account's sessions and appends one audit row;
     inside it, a fingerprint of every other table (except the collector's measurements) must be unchanged, otherwise the
     transaction is rolled back;
  4. after the commit, the new password is verified against the stored hash with the login's own verify function.

It opens the file with plain sqlite3, not Database: no schema step runs, so nothing but the rows above can change.
Servers, clusters, ProxySQL layers, SSH credentials, encrypted secrets, the master key and the job history are not touched.
The running Controller needs no restart; its in-memory sign-in throttle (a lockout after repeated failures) clears on
restart or after the window."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

from .auth import hash_password, validate_new_password, verify_password

# Not compared: what the reset may change (sessions, one appended audit row; the target's pw_hash is masked) and the collector's
# measurements, which grow without limit — hashing them would keep the running Controller locked out for the whole time.
_ALLOWED_TABLES = {"sessions", "audit_log", "metrics", "observations"}


class RecoveryError(Exception):
    pass


def _connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    c.execute("PRAGMA busy_timeout=30000")
    return c


def _tables(c: sqlite3.Connection) -> list[str]:
    return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def fingerprint(c: sqlite3.Connection, mask_user_id: int | None = None) -> dict[str, str]:
    """sha256 of every row of every table (users: the target's pw_hash masked) except _ALLOWED_TABLES."""
    out = {}
    for t in _tables(c):
        if t in _ALLOWED_TABLES:
            continue
        h = hashlib.sha256()
        cols = [r[1] for r in c.execute(f'PRAGMA table_info("{t}")')]
        for row in c.execute(f'SELECT * FROM "{t}" ORDER BY rowid'):
            vals = list(row)
            if t == "users" and mask_user_id is not None and row["id"] == mask_user_id:
                vals[cols.index("pw_hash")] = "<masked>"
            h.update(json.dumps(vals, default=repr, ensure_ascii=False).encode())
            h.update(b"\n")
        out[t] = h.hexdigest()
    return out


def _integrity(c: sqlite3.Connection) -> str:
    try:
        return c.execute("PRAGMA integrity_check").fetchone()[0]
    except sqlite3.DatabaseError as e:          # "database disk image is malformed" and the like
        return f"error: {e}"


def backup_database(db_path: Path, data_dir: Path, stamp: str | None = None) -> Path:
    """Consistent online copy next to the data, owner-only; returns the copy's path. Raises when either file is damaged."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    old = os.umask(0o077)
    try:
        rec = data_dir / "recovery"
        rec.mkdir(mode=0o700, exist_ok=True)
        out = rec / f"pre-reset-{stamp}"
        out.mkdir(mode=0o700)
        dest = out / "dboc.sqlite3"
        src, dst = _connect(db_path), sqlite3.connect(str(dest))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        os.chmod(dest, 0o600)
        chk = _connect(dest)
        try:
            if _integrity(chk) != "ok":
                raise RecoveryError("백업 파일의 무결성 검사가 실패했습니다. 아무것도 변경하지 않았습니다.")
        finally:
            chk.close()
        return dest
    finally:
        os.umask(old)


def reset_password(db_path: Path, username: str, new_password: str, actor: str, data_dir: Path | None = None) -> dict:
    """Core of the tool (the prompts live in main). Returns a summary without secrets."""
    if not db_path.is_file():
        raise RecoveryError(f"Controller 데이터베이스가 없습니다: {db_path}")
    err = validate_new_password(new_password)
    if err:
        raise RecoveryError(err)
    data_dir = data_dir or db_path.parent
    probe = _connect(db_path)
    try:
        if _integrity(probe) != "ok":
            raise RecoveryError("Controller 데이터베이스의 무결성 검사가 실패했습니다. 복구하지 않았습니다.")
        user = probe.execute("SELECT id, username, role, disabled FROM users WHERE username=?", (username,)).fetchone()
        if not user:
            raise RecoveryError(f"계정 '{username}'이(가) 없습니다.")
    finally:
        probe.close()
    backup = backup_database(db_path, data_dir)
    new_hash = hash_password(new_password)            # the web login's own function (scrypt)
    c = _connect(db_path)
    try:
        c.execute("BEGIN IMMEDIATE")
        try:
            before = fingerprint(c, user["id"])
            n = c.execute("UPDATE users SET pw_hash=? WHERE id=?", (new_hash, user["id"])).rowcount
            ended = c.execute("DELETE FROM sessions WHERE user_id=?", (user["id"],)).rowcount
            c.execute("INSERT INTO audit_log(ts, actor, action, target, detail) VALUES (?,?,?,?,?)",
                      (time.time(), actor, "user.password-reset", username,
                       "로컬 터미널의 복구 CLI로 비밀번호 해시만 교체(비밀번호는 기록하지 않음)"))
            if n != 1 or fingerprint(c, user["id"]) != before:
                raise RecoveryError("비밀번호 해시 외의 데이터가 달라져 변경을 취소했습니다.")
            c.execute("COMMIT")
        except BaseException:
            c.execute("ROLLBACK")
            raise
    finally:
        c.close()
    chk = _connect(db_path)
    try:
        stored = chk.execute("SELECT pw_hash FROM users WHERE id=?", (user["id"],)).fetchone()[0]
        ok = verify_password(new_password, stored)
        integ = _integrity(chk)
    finally:
        chk.close()
    if not ok or integ != "ok":
        raise RecoveryError("변경 뒤 검증이 실패했습니다. 백업에서 복원하세요: " + str(backup))
    return {"user": username, "role": user["role"], "disabled": bool(user["disabled"]), "backup": str(backup),
            "sessions_ended": ended, "integrity": integ}


def _prompt_password() -> str:
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise RecoveryError("터미널이 필요합니다. 비밀번호는 인수·파이프로 받지 않습니다. Controller의 로컬 터미널에서 직접 실행하세요.")
    p1 = getpass.getpass("새 비밀번호(10자 이상): ")
    p2 = getpass.getpass("새 비밀번호 다시 입력: ")
    if p1 != p2:
        raise RecoveryError("두 입력이 서로 다릅니다. 아무것도 변경하지 않았습니다.")
    return p1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dboc.recovery", description="DBOC Controller 계정 복구(로컬 터미널 전용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    rp = sub.add_parser("reset-password", help="계정의 비밀번호를 새로 설정합니다(기존 비밀번호 불필요, 로컬 터미널에서만)")
    rp.add_argument("--user", default="admin", help="대상 계정(기본 admin)")
    rp.add_argument("--data-dir", help="Controller 데이터 폴더(기본: DBOC_DATA_DIR 또는 소스의 var/)")
    a = ap.parse_args(argv)
    from .config import load_settings
    data_dir = Path(a.data_dir) if a.data_dir else load_settings().data_dir
    db_path = data_dir / "dboc.sqlite3"
    try:
        # fail early, before asking for a password, when the file or the account is unusable
        if not db_path.is_file():
            raise RecoveryError(f"Controller 데이터베이스가 없습니다: {db_path}")
        pw = _prompt_password()
        res = reset_password(db_path, a.user, pw, "local:" + getpass.getuser(), data_dir)
    except RecoveryError as e:
        print("오류:", e, file=sys.stderr)
        return 1
    except sqlite3.Error as e:      # locked for too long, unreadable file, ...: nothing was committed
        print(f"오류: SQLite 오류로 중단했습니다({type(e).__name__}). 변경은 커밋되지 않았습니다.", file=sys.stderr)
        return 1
    print(f"계정 '{res['user']}'({res['role']})의 비밀번호를 재설정했습니다.")
    print(f"- 변경 전 백업(무결성 확인됨): {res['backup']}")
    print(f"- 그 계정의 로그인 세션 {res['sessions_ended']}개를 종료했고, 감사 로그에 1건을 남겼습니다.")
    print("- 다른 데이터(서버·클러스터·ProxySQL·SSH 자격 증명·비밀·마스터 키·작업 이력)는 변경하지 않았습니다.")
    if res["disabled"]:
        print("- 주의: 이 계정은 비활성 상태라 로그인되지 않습니다(비활성 여부는 바꾸지 않았습니다).")
    print("- 반복 실패로 로그인이 잠겨 있다면 잠금은 시간이 지나거나 Controller를 재시작하면 풀립니다.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
