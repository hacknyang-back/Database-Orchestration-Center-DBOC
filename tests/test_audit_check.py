"""python -m dboc.audit_check: which rows an earlier version stored with a value in them. It only reads, and it does not print the values."""
import hashlib
import json
import shutil

import pytest

from dboc import audit_check
from dboc.auth import NO_ACCOUNT, AuthService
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
    ("sql.read", "SELECT a, b FROM t", None, None),
    # these only look like a statement of which the end was left out
    ("sql.write", f"INSERT INTO t VALUES ('{PW}','… (a)'),(1,'2 … (b)')", None, "문자열"),
    ("sql.write", f"UPDATE t SET memo='{PW}… (메모)' WHERE id IN (1)", None, "문자열"),
    ("sql.write", f"UPDATE t SET memo='{PW}' WHERE id=1 -- 확인 … (임시)", None, "문자열"),
    ("sql.write", f"UPDATE t SET memo='{PW}' -- … (나머지는 적지 않음)", None, "문자열")]
FOUND = f"{sum(1 for x in OLD if x[3])}건"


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
    assert FOUND in out and "비밀번호를 바꾸" in out and "pre-reset-" in out and "pre-restore-" in out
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
    assert FOUND in capsys.readouterr().out and [f.name for f in b.iterdir()] == ["controller.sqlite3"]
    assert audit_check.main(["--db", str(b / "missing.sqlite3")]) == 1


def test_a_copy_with_rows_only_in_its_wal_file_is_read_and_keeps_its_content(data, tmp_path, capsys):
    b = tmp_path / "copy"
    b.mkdir()
    for f in ("dboc.sqlite3", "dboc.sqlite3-wal"):
        shutil.copy(data / f, b / f)
    before = {f: f.read_bytes() for f in b.iterdir()}
    assert audit_check.main(["--db", str(b / "dboc.sqlite3")]) == 0
    assert FOUND in capsys.readouterr().out and {f: f.read_bytes() for f in before} == before


def _sign_ins(tmp_path):
    """As 1.0 to 1.2.1 stored them, and as this version does."""
    db = Database(tmp_path / "dboc.sqlite3")
    auth = AuthService(db, 12)
    auth.create_user("kim", "correct horse battery", "operator")
    auth.create_user("gone", "correct horse battery", "operator")
    db.execute("UPDATE users SET disabled=1 WHERE username='gone'")
    for actor, action in ((PW, "auth.login-failed"), (PW, "auth.login-throttled"), ("kim", "auth.login-failed"), ("gone", "auth.login-failed"), (NO_ACCOUNT, "auth.login-failed"),
                          ("kim", "auth.login"), ("\x1b[2Jx\x9b", "auth.login-failed")):
        db.audit(actor, action, None, {"ip": "192.0.2.7"})
    return db


def test_it_names_the_failed_sign_ins_that_hold_something_else_than_an_account(tmp_path, capsys):
    _sign_ins(tmp_path)
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert [x.split()[0] for x in out.splitlines() if x.startswith("#")] == ["#1", "#2", "#7"] and "192.0.2.7" in out
    first, last = [x for x in out.splitlines() if x.startswith(("#1 ", "#7 "))]
    assert "같은 IP의 첫 로그인: kim 20" in first and last.endswith("없음"), "whose password it probably is; the screen shows only the last 200 rows"
    assert PW not in out and "\x1b" not in out and "로그인 실패 기록 6건 중 3건" in out and "비밀번호를 바꾸" in out


def test_broken_rows_do_not_hide_the_others(tmp_path, capsys):
    db = _sign_ins(tmp_path)
    db.insert("INSERT INTO audit_log(ts, actor, action, detail) VALUES ('x', 'a', 'auth.login-failed', NULL), (1e30, CAST(x'ff41' AS TEXT), 'auth.login-failed', '{\"ip\": \"\x9b31m\"}'), (1, 'adm', 'sql.write', '[1]')")
    db.audit("adm", "sql.write", "\x1b[2J", {"sql": f"UPDATE t SET a='{PW}'"})
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert [x.split()[0] for x in out.splitlines() if x.startswith("#")] == ["#10", "#11", "#1", "#2", "#7", "#8", "#9"] and not set(out) & {"\x1b", "\x9b"}
    assert audit_check.main(["--data-dir", str(tmp_path), "--show", "9"]) == 0


def test_a_failed_sign_in_without_an_address_points_at_nobody(tmp_path, capsys):
    db = _sign_ins(tmp_path)
    db.execute("INSERT INTO audit_log(ts, actor, action, detail) VALUES (1, 'typo', 'auth.login-failed', '{\"ip\": null}'), (2, 'kim', 'auth.login', '{\"ip\": null}')")
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    assert [x for x in capsys.readouterr().out.splitlines() if x.startswith("#8 ")][0].endswith("없음")


def test_a_damaged_copy_without_the_accounts_is_still_checked(tmp_path, capsys):
    db = _sign_ins(tmp_path)
    db.execute("PRAGMA foreign_keys=OFF")
    db.execute("DROP TABLE users")
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    assert "로그인 실패 기록 6건 중 5건" in capsys.readouterr().out


def test_the_name_of_a_failed_sign_in_can_be_shown_and_cannot_steer_the_terminal(tmp_path, capsys):
    _sign_ins(tmp_path)
    assert audit_check.main(["--data-dir", str(tmp_path), "--show", "1"]) == 0 and PW in capsys.readouterr().out
    assert audit_check.main(["--data-dir", str(tmp_path), "--show", "7"]) == 0
    assert not set(capsys.readouterr().out) & {"\x1b", "\x9b"}
    assert audit_check.main(["--data-dir", str(tmp_path), "--show", "6"]) == 1, "a sign-in that worked holds the name of an account"


def test_nothing_found_is_said(tmp_path, capsys):
    db = Database(tmp_path / "dboc.sqlite3")
    db.audit("adm", "sql.write", "h:1", {"sql": redact_sql(f"UPDATE t SET a='{PW}'"), "error": None})
    assert audit_check.main(["--data-dir", str(tmp_path)]) == 0
    assert "값이 남은 기록이 없습니다" in capsys.readouterr().out
    assert json.loads(db.one("SELECT detail FROM audit_log")["detail"])["sql"] == "UPDATE t SET a='******'"
