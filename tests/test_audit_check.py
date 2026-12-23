"""python -m dboc.audit_check: which rows an earlier version stored with a value in them. It only reads, and it does not print the values."""
import hashlib
import json
import shutil

import pytest

from dboc import audit_check
from dboc.db import Database
from dboc.sqlmask import redact_sql

PW = "Hunter2xq"
OLD = [     # as 1.0 to 1.2.0 stored them -> what is said about them, or None
    ("sql.write", f"UPDATE member SET memo='{PW}'", None, "문자열"),
    ("sql.write", "UPDATE member SET pin=739154", None, "숫자"),
    ("sql.write", f"SET GLOBAL init_file={PW}", None, "등호 뒤의 단어"),
    ("sql.read", f"SELECT 1 /* {PW} */", None, "주석"),
    ("sql.write", f"ALTER USER bob IDENTIFED BY {PW}", "SQL 오류 1064: You have an error", "성공하지 않은 문장"),
    ("sql.write-refused", f"UPDATE t SET a={PW}", None, "성공하지 않은 문장"),
    ("sql.write", "DROP USER bob", f"SQL 오류 1396: Operation DROP USER failed for '{PW}'@'%'", "오류 문구"),
    ("sql.write", f"UPDATE t SET a='{PW}", None, "해석하지 못한 문장"),
    ("sql.write", "CREATE USER 'bob'@'%' IDENTIFIED BY '******'", None, None),
    ("sql.write", "ALTER USER … (비밀번호가 있을 수 있어 나머지는 적지 않음)", "SQL 오류 1064 (문장을 인용할 수 있어 내용은 적지 않음)", None),
    ("sql.read", "SELECT a, b FROM t", None, None)]


@pytest.fixture
def data(tmp_path):
    d = tmp_path / "var"
    d.mkdir()
    db = Database(d / "dboc.sqlite3")
    db.audit("adm", "login", None, {"note": PW})
    for action, sql, err, _ in OLD:
        db.audit("adm", action, "db1:3306", {"sql": sql, "reason": "x"} if action == "sql.write-refused" else {"sql": sql, "as": "dboc_admin", "error": err, "ms": 1})
    for sql in (f"UPDATE t SET a='{PW}' WHERE id=1", "GRANT ALL ON *.* TO 'bob'@'%'", "DROP TABLE a"):
        for done in (True, False):
            db.audit("adm", "sql.write", "db1:3306", {"sql": redact_sql(sql, done), "as": "dboc_admin", "error": None if done else "SQL 오류 1064", "ms": 1})
    yield d
    db._conn.close()


def _hash(d):
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in d.iterdir() if f.name.endswith(".sqlite3")}


def test_it_names_the_rows_with_a_value_and_not_the_value(data, capsys):
    before = _hash(data)
    assert audit_check.main(["--data-dir", str(data)]) == 0
    out = capsys.readouterr().out
    assert PW not in out and "739154" not in out
    for n, (_, _, _, said) in enumerate(OLD, 2):
        line = next((x for x in out.splitlines() if x.startswith(f"#{n} ")), None)
        assert (line is None) if said is None else (line and said in line), (n, said, line)
    assert not [x for x in out.splitlines() if x.startswith("#") and int(x.split()[0][1:]) > len(OLD) + 1], "rows of this version are clean"
    assert "8건" in out and "비밀번호를 바꾸" in out
    assert _hash(data) == before


def test_one_row_can_be_read_in_full(data, capsys):
    assert audit_check.main(["--data-dir", str(data), "--show", "2"]) == 0
    assert PW in capsys.readouterr().out
    assert audit_check.main(["--data-dir", str(data), "--show", "999"]) == 1


def test_a_copy_in_a_backup_folder_can_be_checked_and_stays_as_it_is(data, tmp_path, capsys):
    b = tmp_path / "backup"
    b.mkdir()
    db = Database(data / "dboc.sqlite3")
    db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    shutil.copy(data / "dboc.sqlite3", b / "controller.sqlite3")
    assert audit_check.main(["--db", str(b / "controller.sqlite3")]) == 0
    assert "8건" in capsys.readouterr().out and [f.name for f in b.iterdir()] == ["controller.sqlite3"]
    assert audit_check.main(["--db", str(b / "missing.sqlite3")]) == 1


def test_nothing_found_is_said(tmp_path, capsys):
    db = Database(tmp_path / "dboc.sqlite3")
    db.audit("adm", "sql.write", "h:1", {"sql": redact_sql(f"UPDATE t SET a='{PW}'"), "error": None})
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    assert "값이 남은 기록이 없습니다" in capsys.readouterr().out
    assert json.loads(db.one("SELECT detail FROM audit_log")["detail"])["sql"] == "UPDATE t SET a='******'"
