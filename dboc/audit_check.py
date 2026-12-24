"""Which rows of the audit log still hold a value of an SQL statement (local terminal, read only).

    python -m dboc.audit_check [--data-dir DIR | --db FILE] [--show ID]

Up to 1.2.0 the log kept the values of many statements, a password among them if somebody typed one. The log cannot be changed, and this does not try to:
it opens the file read-only and says which rows to look at. --show prints one of them as it is stored."""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

from .sqlmask import redact_sql, values_left


# what 1.2.0 and later write after the beginning of a statement when they leave out the rest
_MARK_RE = re.compile(r" ?… \((비밀번호가 있을 수 있어 나머지는 적지 않음|나머지는 적지 않음|해석하지 못한 문장이라 적지 않음)\)\Z")


def _left(action: str, d: dict) -> list[str]:
    sql, err = str(d.get("sql") or ""), str(d.get("error") or "")
    known = _MARK_RE.sub("", sql)
    if known != sql:
        found = values_left(known)
    elif action == "sql.write-refused" or err:
        found = [] if redact_sql(sql, False) == sql else ["성공하지 않은 문장"]
    else:
        found = values_left(sql)
    return found + (["오류 문구"] if re.search(r"['\"]", err) else [])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m dboc.audit_check", description="감사 로그에 SQL 문장의 값이 남아 있는지 확인합니다(읽기 전용)")
    ap.add_argument("--data-dir", help="Controller 데이터 폴더(기본: DBOC_DATA_DIR 또는 소스의 var/)")
    ap.add_argument("--db", help="확인할 SQLite 파일(백업 사본 등)")
    ap.add_argument("--show", type=int, metavar="ID", help="이 번호의 기록을 저장된 그대로 출력합니다. 비밀번호가 화면에 보일 수 있습니다")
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
    try:
        if a.show is not None:
            row = c.execute("SELECT detail FROM audit_log WHERE id=? AND action LIKE 'sql.%'", (a.show,)).fetchone()
            print(row[0] if row else f"#{a.show}: SQL 콘솔의 기록이 아닙니다", file=sys.stdout if row else sys.stderr)
            return 0 if row else 1
        seen = found = 0
        for id_, ts, actor, action, target, detail in c.execute("SELECT id, ts, actor, action, target, detail FROM audit_log WHERE action LIKE 'sql.%' ORDER BY id"):
            seen += 1
            try:
                d = json.loads(detail or "{}")
            except ValueError:
                d = {"sql": detail}
            if left := _left(action, d):
                found += 1
                print(f"#{id_} {time.strftime('%Y-%m-%d %H:%M', time.localtime(ts))} {actor} {target}: {', '.join(left)} | {redact_sql(str(d.get('sql') or ''), False)}")
    except sqlite3.Error as e:
        print(f"오류: 읽지 못했습니다({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    finally:
        c.close()
    if not found:
        print(f"SQL 콘솔 기록 {seen}건 중 값이 남은 기록이 없습니다.")
        return 0
    print(f"\nSQL 콘솔 기록 {seen}건 중 {found}건에 값이 남아 있습니다. 대부분은 비밀번호가 아닌 값입니다.")
    print("--show <번호>로 내용을 확인하고, 비밀번호가 보이면 그 비밀번호를 바꾸세요. 기록은 지우거나 고치지 않습니다.")
    print("같은 기록이 Controller 백업과 recovery/pre-reset-*, pre-restore-* 사본에도 있습니다(--db <파일>로 확인).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
