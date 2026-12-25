"""Which rows of the audit log still hold something that was typed and can be a password (local terminal, read only).

    python -m dboc.audit_check [--data-dir DIR | --db FILE] [--show ID]

Up to 1.2.0 the log kept the values of many SQL statements, and up to 1.2.1 whatever was typed as the user name of a sign-in that failed: a password among
them if somebody typed one there. The log cannot be changed, and this does not try to: it opens the file read-only and says which rows to look at. --show
prints one of them, only with control characters as escapes."""
from __future__ import annotations

import argparse
import bisect
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

from .auth import NO_ACCOUNT
from .sqlmask import redact_sql, values_left


# what 1.2.0 and later write after the beginning of a statement when they leave out the rest
_MARK_RE = re.compile(r" ?… \((비밀번호가 있을 수 있어 나머지는 적지 않음|나머지는 적지 않음|해석하지 못한 문장이라 적지 않음)\)\Z")


def _left(action: str, d: dict) -> list[str]:
    sql, err = str(d.get("sql") or ""), str(d.get("error") or "")
    known = _MARK_RE.sub("", sql)
    if known != sql:
        found = values_left(known)
    elif action in ("sql.write-refused", "sql.read-refused") or err:
        found = [] if redact_sql(sql, False) == sql else ["성공하지 않은 문장"]
    else:
        found = values_left(sql)
    return found + (["오류 문구"] if re.search(r"['\"]", err) else [])


def _names(c: sqlite3.Connection) -> tuple[int, int]:
    """Failed sign-ins: their number, and how many hold a name that no account has. The name itself is not printed. A damaged copy without the table of
    accounts: every name counts."""
    accounts = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
    known = {r[0] for r in (c.execute("SELECT username FROM users") if accounts else ())} | {NO_ACCOUNT}
    came = {}           # address -> the sign-ins from there
    for id_, ts, actor, detail in c.execute("SELECT id, ts, actor, detail FROM audit_log WHERE action='auth.login' ORDER BY id"):
        came.setdefault(_ip(detail), []).append((id_, ts, actor))
    seen = found = 0
    for id_, ts, actor, detail in c.execute("SELECT id, ts, actor, detail FROM audit_log WHERE action IN ('auth.login-failed', 'auth.login-throttled') ORDER BY id"):
        seen += 1
        if actor not in known:
            found += 1
            there = came.get(ip, []) if (ip := _ip(detail)) else []
            after = there[n][1:] if (n := bisect.bisect(there, id_, key=lambda x: x[0])) < len(there) else None
            print(_plain(f"#{id_} {_when(ts)} 로그인 실패: 계정에 없는 이름 | {detail or ''} | 그 뒤 같은 IP의 첫 로그인: " + (f"{after[1]} {_when(after[0])}" if after else "없음")))
    return seen, found


def _ip(detail):
    try:
        ip = json.loads(detail or "{}").get("ip")
    except (ValueError, AttributeError):
        return None
    return ip if isinstance(ip, str) else None


def _when(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (TypeError, ValueError, OverflowError, OSError):
        return "시각 모름"


def _plain(text) -> str:
    """For the terminal: what cannot be seen, control characters among them, as an escape. Other people typed some of it."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode() for ch in str(text))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dboc.audit_check", description="감사 로그에 SQL 문장의 값이나, 로그인 이름 칸에 잘못 넣은 값이 남아 있는지 확인합니다(읽기 전용)")
    ap.add_argument("--data-dir", help="Controller 데이터 폴더(기본: DBOC_DATA_DIR 또는 소스의 var/)")
    ap.add_argument("--db", help="확인할 SQLite 파일(백업 사본 등)")
    ap.add_argument("--show", type=int, metavar="ID", help="이 번호의 기록을 가리지 않고 출력합니다. 비밀번호가 화면에 보일 수 있습니다")
    a = ap.parse_args(argv)
    if a.db:
        path = Path(a.db)
    else:
        from .config import load_settings
        path = (Path(a.data_dir) if a.data_dir else load_settings().data_dir) / "dboc.sqlite3"
    if not path.is_file():
        print(f"오류: 파일이 없습니다: {path}", file=sys.stderr)
        return 1
    # a copy without its -wal file is complete by itself; opened as immutable, nothing is created next to it. With one, SQLite may add its -shm index
    alone = "" if Path(f"{path}-wal").exists() else "&immutable=1"
    c = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro{alone}", uri=True, timeout=30)
    c.text_factory = lambda b: b.decode("utf-8", "backslashreplace")        # one broken row must not hide the others
    try:
        if a.show is not None:
            row = c.execute("SELECT action, actor, detail FROM audit_log WHERE id=? AND (action LIKE 'sql.%' OR action IN ('auth.login-failed', 'auth.login-throttled'))",
                            (a.show,)).fetchone()
            if not row:
                print(f"#{a.show}: SQL 콘솔이나 로그인 실패의 기록이 아닙니다", file=sys.stderr)
                return 1
            print(_plain(row[2] if row[0].startswith("sql.") else f"입력한 이름: {row[1]}"))
            return 0
        seen = found = 0
        for id_, ts, actor, action, target, detail in c.execute("SELECT id, ts, actor, action, target, detail FROM audit_log WHERE action LIKE 'sql.%' ORDER BY id"):
            seen += 1
            try:
                d = json.loads(detail or "{}")
            except ValueError:
                d = {"sql": detail}
            d = d if isinstance(d, dict) else {"sql": detail}
            if left := _left(action, d):
                found += 1
                print(_plain(f"#{id_} {_when(ts)} {actor} {target}: {', '.join(left)} | {redact_sql(str(d.get('sql') or ''), False)}"))
        logins, names = _names(c)
    except sqlite3.Error as e:
        print(f"오류: 읽지 못했습니다({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    finally:
        c.close()
    if found or names:
        print()
    print(f"SQL 콘솔 기록 {seen}건 중 " + (f"{found}건에 값이 남아 있습니다. 대부분은 비밀번호가 아닌 값입니다." if found else "값이 남은 기록이 없습니다."))
    print(f"로그인 실패 기록 {logins}건 중 " + (f"{names}건에 계정에 없는 이름이 남아 있습니다. 대부분은 오타지만, 이름 칸에 잘못 넣은 비밀번호일 수 있습니다." if names else "계정에 없는 이름이 남은 기록이 없습니다."))
    if not found and not names:
        return 0
    print("--show <번호>로 내용을 확인하고, 비밀번호가 보이면 그 비밀번호를 바꾸세요. 기록은 지우거나 고치지 않습니다.")
    if names:
        print("이름만으로는 누구의 비밀번호인지 알 수 없습니다. 바로 뒤에 같은 IP에서 로그인한 계정을 먼저 확인하세요.")
    print("같은 기록이 Controller 백업과 recovery/pre-reset-*, pre-restore-* 사본에도 있습니다(--db <파일>로 확인).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
