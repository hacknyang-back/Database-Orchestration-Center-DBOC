"""The SQL console says what really happened: refused, failed, done, or not known. A stand-in connection answers instead of a server."""
import contextlib
import gc
import json
import random
import re
import socket
import struct
import sys
import threading
import time
from itertools import count
from pathlib import Path

import pymysql
import pytest

from dboc import sqlexec, sqlmask, sqlwire
from tests.fakes import _no_way_round
from tests.test_security_api import W, _as, ctl  # noqa: F401 (fixture)

pytestmark = pytest.mark.usefixtures("verified")
LOST = pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query (timed out)")


class Conn:
    """One connection. `on`: statement prefix -> rows (list of tuples) or an exception to raise."""
    pin = "of a verified server"

    def __init__(self, log, on):
        self.log, self.on, self.warning_count, self.rowcount, self.description, self.rows = log, on, 0, 0, None, iter(())

    def cursor(self, kind=None):
        self.kind = kind
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass

    def nextset(self):
        return None

    def _read_bytes(self, n):
        raise AssertionError("nothing is read from a network here")

    def execute(self, sql, params=None):
        self.log.append(sql)
        r = next((v for k, v in self.on.items() if sql.startswith(k)), [])
        r = r() if callable(r) else r
        if isinstance(r, Exception):
            raise r
        self.warning_count, self.rowcount = 1 if sql.startswith("UPDATE") else 0, 1
        if self.kind is not pymysql.cursors.SSCursor and r != []:       # the driver's ordinary cursor holds a whole result
            r = list(r)
            self.on["held"] = max(self.on.get("held", 0), len(r))
        self.rows, self.description = iter(r), None if r == [] else [("c",)]

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def fetchmany(self, n):
        return [r for r, _ in zip(self.rows, range(n))]


@pytest.fixture
def console(ctl, monkeypatch):  # noqa: F811
    app, c, _ = ctl
    _as(c, app, "adm", "admin")
    svc, log, on = app.state.svc, [], {"SELECT @@read_only": [(0,)], "SHOW GRANTS": [("GRANT ALL PRIVILEGES ON *.* TO `dboc_admin`@`192.0.2.10` WITH GRANT OPTION",)]}
    hid = svc.db.insert("INSERT INTO hosts(name, address, ssh_port, ssh_user, site, state, created_at) VALUES ('syn-1','192.0.2.21',22,'dboc','default','registered',0)")
    sid = svc.db.insert("INSERT INTO services(host_id, kind, port, mode, admin_user, admin_secret_ref, monitor_user, monitor_secret_ref, created_at) "
                        "VALUES (?,'mariadb',3306,'managed','dboc_admin','svc:1:admin','dboc_monitor','svc:1:monitor',0)", (hid,))
    monkeypatch.setattr(svc.secrets, "get", lambda ref: "pw")
    refuse = []

    def connect(*a, **k):
        if refuse and len([x for x in log if x == "connect"]) >= refuse[0]:
            raise pymysql.err.OperationalError(2003, "Can't connect to MySQL server")
        log.append("connect")
        return Conn(log, on)
    monkeypatch.setattr(sqlwire, "Wire", connect)
    monkeypatch.setattr(pymysql, "connect", _no_way_round)

    def post(sql, **more):
        return c.post("/api/sql", headers=W, json={"service_id": sid, "sql": sql, **more})

    def run(sql, write=False):
        return post(sql, write=write)
    run.post = post
    run.log, run.on, run.refuse = log, on, refuse
    run.audit = lambda: [(r["action"], json.loads(r["detail"])) for r in svc.db.all("SELECT action, detail FROM audit_log WHERE action LIKE 'sql.%' ORDER BY id")]
    return run


@pytest.mark.parametrize("err", [LOST, pymysql.err.OperationalError(2006, "MySQL server has gone away"), pymysql.err.InterfaceError(0, ""),
                                 pymysql.err.OperationalError(1927, "Connection was killed"), pymysql.err.OperationalError(1053, "Server shutdown in progress"),
                                 pymysql.err.OperationalError(1180, "Got error during COMMIT"),
                                 pymysql.err.InternalError("Packet sequence number wrong - got 45 expected 1")], ids=lambda e: str(e.args[0]))
def test_a_write_without_an_answer_is_reported_as_unknown(console, err):
    console.on["UPDATE"] = err
    r = console("UPDATE t SET a=a+1", write=True)
    assert r.status_code == 504 and r.json()["detail"]["unknown"] is True
    [(action, d)] = console.audit()
    assert action == "sql.write" and d["result"].startswith("모름") and d["error"]


def test_a_write_that_ended_with_an_error_of_the_server_is_not_said_to_have_changed_nothing(console):
    """DROP TABLE a, missing: 1051, and a is gone. A CALL that fails halfway and a table without transactions keep what was done, too."""
    console.on["DROP"] = pymysql.err.OperationalError(1051, "Unknown table 'd.missing'")
    r = console("DROP TABLE a, missing", write=True)
    assert r.status_code == 400 and "1051" in r.json()["detail"]["message"] and r.json()["detail"]["sent"] is True
    assert "result" not in console.audit()[0][1]


def test_a_connection_that_is_lost_before_the_write_is_no_unknown_write(console):
    console.on["SELECT @@read_only"] = LOST
    r = console("UPDATE t SET a=1", write=True)
    assert r.status_code == 400 and "2013" in r.json()["detail"] and not any(s.startswith("UPDATE") for s in console.log)
    assert [a for a, _ in console.audit()] == ["sql.write"]


@pytest.mark.parametrize("connections", [0, 1])
def test_a_write_that_never_reached_the_server_is_not_unknown(console, connections):
    console.refuse.append(connections)              # no connection for the check, or none for the statement
    r = console("UPDATE t SET a=1", write=True)
    assert r.status_code == 400 and not any(s.startswith("UPDATE") for s in console.log)


def test_a_write_that_succeeded_stays_a_success_when_its_warnings_cannot_be_read(console):
    console.on["SHOW WARNINGS"] = LOST
    r = console("UPDATE t SET a=1", write=True)
    assert r.status_code == 200 and console.audit()[0][1]["error"] is None


@pytest.mark.parametrize("at", ["SELECT a", "SET SESSION", "START TRANSACTION"])
def test_a_read_that_lost_its_connection_is_an_ordinary_error(console, at):
    console.on[at] = LOST
    r = console("SELECT a FROM t")
    assert r.status_code == 400 and "2013" in r.json()["detail"]


def test_integers_a_browser_cannot_hold_arrive_unchanged(console):
    console.on["SELECT a"] = [(9007199254740993, -9007199254740993, 9007199254740991, 7, True, None)]
    assert console("SELECT a FROM t").json()["rows"] == [["9007199254740993", "-9007199254740993", 9007199254740991, 7, True, None]]


def test_the_server_is_asked_for_no_more_rows_than_the_screen_shows(console):
    console.on["SELECT a"] = [(i,) for i in range(1001)]
    r = console("SELECT a FROM t").json()
    assert len(r["rows"]) == 1000 and r["truncated"] is True
    assert any(re.search(r"sql_select_limit\s*=\s*1001", s) for s in console.log)


@pytest.mark.parametrize("value, most", [("x", 1001), ("x" * 2 ** 20, 20)], ids=["many rows", "large values"])
def test_a_select_with_a_large_limit_of_its_own_is_not_read_whole(console, value, most):
    read = count()
    console.on["SELECT a"] = lambda: ((value,) for _ in read)            # without an end
    r = console("SELECT a FROM t LIMIT 99999999").json()
    assert r["truncated"] is True and 0 < len(r["rows"]) <= 1000 and next(read) <= most + 1


def test_a_select_in_write_mode_runs_to_its_end_without_being_held(console):
    """It may call a function that writes: cutting it off would undo that."""
    read = count()
    console.on["SELECT f"] = lambda: ((n,) for n in iter(lambda: next(read), 5000))
    r = console("SELECT f(a) FROM t", write=True).json()
    assert len(r["rows"]) == 1000 and r["truncated"] is True and r["rowcount"] == 1000
    assert next(read) == 5001 and console.on.get("held", 0) <= 1


def test_a_select_in_write_mode_that_fails_later_is_no_success(console):
    def rows():
        yield from ((n,) for n in range(1500))
        raise LOST
    console.on["SELECT f"] = rows
    r = console("SELECT f(a) FROM t", write=True)
    assert r.status_code == 504 and r.json()["detail"]["unknown"] is True


def test_reads_of_the_console_wait_for_each_other_and_not_the_controller_for_them(console):
    """They run in threads of their own, and one user gets two at a time: everything else, a switchover included, shares the default ones."""
    go, inside, names, codes = threading.Event(), threading.Semaphore(0), [], []

    def slow():
        names.append(threading.current_thread().name)
        inside.release()
        assert go.wait(20)
        return [(1,)]
    console.on["SELECT a"] = slow
    ts = [threading.Thread(target=lambda: codes.append(console("SELECT a FROM t").status_code)) for _ in range(2)]
    [t.start() for t in ts]
    try:
        assert inside.acquire(timeout=10) and inside.acquire(timeout=10)
        r = console("SELECT b FROM t")
        assert r.status_code == 429 and "2개" in r.json()["detail"]
    finally:
        go.set()
        [t.join() for t in ts]
    assert codes == [200, 200]
    console.on["UPDATE"] = lambda: names.append(threading.current_thread().name) or []
    console("UPDATE t SET a=1", write=True)
    assert len(names) == 3 and all(n.startswith("sql-console") for n in names)
    assert console("SELECT b FROM t").status_code == 200, "a finished one gives its place back"


PW = "Hunter2xq"        # no word in it that the masking looks for


@pytest.mark.parametrize("sql, err", [
    (f"CREATE USER 'bob'@'%' IDENTIFED BY '{PW}'", (1064, f"You have an error in your SQL syntax; ... near 'IDENTIFED BY '{PW}'' at line 1")),
    (f"CRAETE LOGIN bob '{PW}'", (1064, f"You have an error in your SQL syntax; ... near '{PW}'' at line 1")),
    (f"ALTER USER bob IDENTIFIED BY '{PW}", (1064, f"You have an error in your SQL syntax; ... near ''{PW}' at line 1")),
    (f"CREATE OR REPLACE USER bob IDENTIFIED WITH x AS '{PW}'", None),
    (f"CREATE SERVER s FOREIGN DATA WRAPPER mysql OPTIONS (HOST '192.0.2.9', PASSWORD '{PW}')", None),
    (f"ALTER USER bob IDENTIFIED BY 'it's {PW}'", (1064, "You have an error in your SQL syntax; ... near 's ' at line 1")),
    (f"ALTER USER bob IDENTIFIED BY {PW}", (1064, f"You have an error in your SQL syntax; ... near '{PW}' at line 1")),
    (f"CREATE SERVER s -- don't\n FOREIGN DATA WRAPPER mysql OPTIONS (PASSWORD '{PW}')", None),
    (f"CREATE TABLE f (a int) ENGINE=FEDERATED CONNECTION='mysql://bob:{PW}@192.0.2.9/d/t'", None),
    (f"SET @p = '{PW}'", None),
    (f"EXECUTE IMMEDIATE 'ALTER USER bob IDENTIFIED BY \"{PW}\"'", None),
    (f"PASSWORD('{PW}')", (1064, f"... near 'PASSWORD('{PW}')' at line 1")),
    (PW, (1064, f"... near '{PW}' at line 1")),
    (f"PASSWORD {PW}", (1064, f"... near '{PW}' at line 1")),
    (f"CREATE USER 'bob IDENTIFIED BY '{PW}'", LOST.args),
    (f"SET PASSWORD FOR bob = {PW}", LOST.args),
    (f"UPDATE t SET a=AES_DECRYPT(ssn,'{PW}')", None),
    (f"UPDATE t SET a=PASWORD('{PW}')", (1305, "FUNCTION PASWORD does not exist")),
    (f"UPDATE users SET pwd='{PW}'", None),
    (f"CALL create_login('bob','{PW}')", None),
    (f"PREPARE s FROM 'ALTER USER bob IDENTIFIED BY \"{PW}\"'", None),
    (f"SET GLOBAL wsrep_sst_auth='sst:{PW}'", None),
    (f"SET GLOBAL wsrep_sst_atuh='sst:{PW}'", (1193, "Unknown system variable 'wsrep_sst_atuh'")),
    (f"SET GLOBAL wsrep_sst_atuh=sst:{PW}", (1064, f"... near ':{PW}' at line 1")),
    (f"CREATE USER 'bob IDENTIFIED BY '{PW}'", (1470, f"String '{PW}' is too long")),
    (f"UPDATE member SET pw_hash=SHA2('{PW}',256)", None),
    (f"UPDATE member SET h=MD5('{PW}')", None),
    (f"UPDATE member SET 비밀번호='{PW}'", None),
    (f"UPDATE member SET 암호='{PW}'", None),
    (f"UPDATE t SET authkey='{PW}'", None),
    (f"INSERT INTO t(access_key) VALUES ('{PW}')", None),
    (f"CREATE TABLE x (a int) ENGINE=CONNECT TABLE_TYPE=MYSQL DBNAME='mysql://root:{PW}@192.0.2.9/d'", None),
    (f"GRANT ALL ON *.* TO bob IDENTIFIED BY '{PW}'", (2003, None)),
    (f"GRANT ALL ON *.* TO bob IDENTIFIED BY '{PW}'", (1133, f"no user for '{PW}'"))])
def test_no_password_reaches_the_audit_log(console, sql, err):
    if err and err[0] == 2013:
        console.on[sql[:6]] = LOST
    elif err and err[0] == 2003:
        console.refuse.append(0)
    elif err:
        console.on[sql[:6]] = pymysql.err.ProgrammingError(*err)
    r = console(sql, write=True)
    assert r.status_code == (504 if err and err[0] == 2013 else 400 if err else 200)
    [(_, d)] = console.audit()
    assert "unter" not in json.dumps(d), d
    assert not err or str(err[0]) in d["error"]


def test_a_refused_write_keeps_its_password_out_of_the_audit_log_too(console):
    console.on["SELECT @@read_only"] = [(1,)]
    assert console(f"ALTER USER bob IDENTIFIED BY 'it's {PW}'", write=True).status_code == 409
    [(action, d)] = console.audit()
    assert action == "sql.write-refused" and PW not in json.dumps(d) and "ALTER USER" in d["sql"]


def test_the_audit_log_still_says_what_was_changed(console):
    console("UPDATE t SET name='kim' WHERE id=1", write=True)
    console(f"CREATE USER 'bob'@'192.0.2.%' IDENTIFIED BY '{PW}'", write=True)
    a, b = [d["sql"] for _, d in console.audit()]
    assert a == "UPDATE t SET name='******' WHERE ?=?" and "'bob'@'192.0.2.%'" in b and PW not in b


@pytest.mark.parametrize("sql", ["GRANT ALL PRIVILEGES ON *.* TO 'bob' WITH GRANT OPTION", "DROP USER 'bob'", "DROP USER IF EXISTS 'bob'", "REVOKE ALL ON d.* FROM 'bob'", "KILL USER 'bob'", "GRANT 'app_ro' TO 'kim'@'%'", "REVOKE 'app_ro' FROM 'kim'@'%'", "DROP USER 'a', 'b'", "DROP ROLE IF EXISTS 'a', 'b'",
                                 "CREATE ROLE 'bob'", "SET GLOBAL read_only=ON", "DROP TABLE a, d.b", "CALL d.pay_all()", "TRUNCATE TABLE d.t", "RENAME TABLE a TO b", "DROP INDEX i ON d.t"])
def test_the_audit_log_says_whose_rights_and_which_object_changed(console, sql):
    assert console(sql, write=True).status_code == 200 and console.audit()[0][1]["sql"] == sql


@pytest.mark.parametrize("sql, kept", [
    ("SET GLOBAL max_connections=500", "SET GLOBAL max_connections=?"),
    ("SET GLOBAL sql_mode='STRICT_TRANS_TABLES'", "SET GLOBAL sql_mode='******'"),
    ("SET GLOBAL init_connect='SET NAMES utf8mb4'", "SET GLOBAL init_connect='******'"),
    ("UPDATE books SET author='kim', year=2026 WHERE id IN (1, 2)", "UPDATE books SET author='******', year=? WHERE ? IN (?, ?)"),
    ("INSERT INTO d.t (a, b) VALUES (1, 'x')", "INSERT INTO d.t (?, ?) VALUES (?, '******')"),
    ("DELETE FROM `d`.`t` WHERE a = 0x41 -- note", "DELETE FROM `d`.`t` WHERE ? = ?"),
    ("ALTER USER 'a'@'h' IDENTIFIED BY 'p1', 'b'@'h' IDENTIFIED BY 'p2'", "ALTER USER 'a'@'h' IDENTIFIED BY '******', 'b'@'h' IDENTIFIED BY '******'")])
def test_the_audit_log_keeps_the_shape_and_the_target_and_no_value(console, sql, kept):
    assert console(sql, write=True).status_code == 200 and console.audit()[0][1]["sql"] == kept


@pytest.mark.parametrize("sql", [
    f"UPDATE t SET note='{PW}'", f'UPDATE t SET note="{PW}"', f"UPDATE t SET note=N'{PW}', b=_utf8mb4'{PW}'", f"UPDATE t SET note={PW}", f"UPDATE t SET note=`{PW}`",
    "UPDATE t SET pin=739154", "UPDATE t SET pin=-7391.54e2", "UPDATE t SET note=0x739154", "UPDATE t SET note=X'739154'", "UPDATE t SET note=.739154",
    f"UPDATE t SET a=1 /* {PW} */", f"UPDATE t SET a=1 -- {PW}", f"UPDATE t SET a=1 # {PW}", f"UPDATE t /* {PW} */ SET a=1", f"UPDATE t SET a=1 --\x01{PW}", f"UPDATE t SET a=1 /* {PW}",
    f"SET GLOBAL init_file={PW}", f"SET GLOBAL init_file=({PW})", f"SET GLOBAL a=1, init_file={PW}", f"SET GLOBAL init_file={PW}.cnf", f"SET GLOBAL init_file:={PW}", "SET GLOBAL wsrep_sst_auth=MASTER_739154",
    f"INSERT INTO t VALUES ('a', '{PW}')", f"INSERT INTO t SELECT '{PW}'", f"REPLACE INTO t SET a='{PW}'", f"DELETE FROM t WHERE a='{PW}'", f"DO f('{PW}')", f"CALL p('{PW}', 739154)",
    f"CREATE TABLE f (a int) ENGINE=CONNECT PASSWD={PW}", f"CREATE TABLE f (a int COMMENT '{PW}')", f"ALTER TABLE t COMMENT='{PW}'", f"CREATE VIEW v AS SELECT '{PW}' AS a", f"CREATE PROCEDURE p() SET GLOBAL init_file={PW}",
    f"UPDATE t SET a='x\\' , b='{PW}'", f"UPDATE t SET a='x\\\\' , b='{PW}'", f"UPDATE t SET a='it''s', b='{PW}'", f"UPDATE t SET a=\"it's\", b='{PW}'", f"UPDATE t SET a='\"', b='{PW}'",
    f"UPDATE t SET a='x\n{PW}'", f"UPDATE t SET a=1\u3000{PW}", f"XYZZY {PW}", f"HELP {PW}", f"UPDATE t SET a=1 {PW}", f"GRANT ALL ON *.* TO bob IDENTIFIED BY '{PW}'", f"SELECT 1 {PW}",
    f"SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='{PW}'", f"LOAD DATA INFILE '/{PW}' INTO TABLE t", f"PREPARE s FROM '{PW}'", f"XA START '{PW}'"])
@pytest.mark.parametrize("err", [None, (1062, f"Duplicate entry '{PW}-739154' for key 'PRIMARY'")], ids=["done", "failed"])
def test_no_value_reaches_the_audit_log_wherever_it_stands(console, sql, err):
    """Whether it is a password cannot be told from the names around it."""
    if err:
        console.on[sql[:6]] = pymysql.err.IntegrityError(*err)
    console(sql, write=True)
    kept = json.dumps(console.audit())
    assert "unter" not in kept and "7391" not in kept, kept


@pytest.mark.parametrize("sql", [f"SELECT * FROM t WHERE ssn='{PW}'", f"SELECT TRIM(LEADING 'x' FROM '{PW}')", "SELECT * FROM t WHERE ssn=739154", f"SELECT {PW} FROM t", f"SHOW TABLES LIKE '{PW}'"])
@pytest.mark.parametrize("err", [None, (1054, f"Unknown column '{PW}' in 'SELECT'")], ids=["done", "failed"])
def test_no_value_of_a_read_reaches_the_audit_log(console, sql, err):
    if err:
        console.on[sql[:6]] = pymysql.err.ProgrammingError(*err)
    r = console(sql)
    assert r.status_code == (400 if err else 200)
    [(action, d)] = console.audit()
    assert action == "sql.read" and "unter" not in json.dumps(d) and "7391" not in json.dumps(d), d
    assert not err or d["error"] == "SQL 오류 1054"


def test_an_error_of_the_server_is_logged_as_its_number_only(console):
    """A statement without a value in it can still be answered with data of the table."""
    console.on["UPDATE"] = pymysql.err.IntegrityError(1062, f"Duplicate entry '{PW}' for key 'PRIMARY'")
    r = console("UPDATE t SET a=b", write=True)
    assert PW in r.json()["detail"]["message"], "the person who ran it still reads the whole error"
    assert console.audit()[0][1]["error"] == "SQL 오류 1062"


def test_a_statement_without_an_answer_still_names_its_table(console):
    console.on["UPDATE"] = LOST
    console(f"UPDATE d.accounts SET note='{PW}'", write=True)
    kept = console.audit()[0][1]["sql"]
    assert kept.startswith("UPDATE d.accounts …") and PW not in kept


def test_only_known_words_and_targets_are_kept():
    """Random pieces in any order: every word that stays is a keyword or stands where a name of an object does."""
    rnd, pieces = random.Random(7), ["UPDATE", "SET", "WHERE", "FROM", "TO", "USER", "GRANT", "SELECT", "INTO", "VALUES", "TABLE", "IDENTIFIED BY", "GLOBAL", "ON", "FOR", "AS", "=", ",", "(", ")", ".", "@", "+", "*", "''", "'zq1'", '"zq2"', "`zq3`", "zq4", "0xabc", "12.5",
                                     "/*zq5*/", "-- zq6\n", "#zq7\n", "'", '"', "`", "\\", "/*", "*/", "\x00", "\u3000", "가나", "N'zq8'", "x'99'"]
    for _ in range(20000):
        sql = " ".join(rnd.choice(pieces) for _ in range(rnd.randint(1, 12)))
        for done in (True, False):
            kept = sqlmask.redact_sql(sql, done)
            assert not re.search(r"zq[125678]|abc|12|99", re.sub("'zq1'|\"zq2\"", "", kept) if re.match(r"\s*GRANT\b", sql) else kept), (sql, kept)
            assert done or not re.search("zq3|zq4|가나", re.sub(r"^UPDATE \S+", "", kept)), (sql, kept)


def test_masking_a_long_statement_takes_no_time():
    """It runs where every other request waits for it."""
    for sql in ("(" * 20000, "'" * 19999, "a " * 10000, "/*" * 10000, "UPDATE t SET a=" + "'x'," * 4900, "." * 20000, "UPDATE " + "a." * 9900, "SET " + "(" * 19000, "\\'" * 10000, "SELECT " * 2800, "-- " * 6000):
        for done in (True, False):
            t0 = time.process_time()
            sqlmask.redact_sql(sql, done)
            assert time.process_time() - t0 < .5, sql[:20]


@pytest.mark.parametrize("sql, done, kept", [
    ("CREATE TABLE d.c (a INT) xopt=MASTER (SELECT 1 AS a)", True, "CREATE TABLE d.c (? INT) ?=? (SELECT ? AS ?)"),
    ("SET GLOBAL init_file=MASTER", True, "SET GLOBAL init_file=?"),
    ("SET PASSWORD MASTER", False, "SET PASSWORD … (나머지는 적지 않음)"),
    ("SELECT TRIM(LEADING 'x' FROM @zq)", True, "SELECT TRIM(LEADING '******' FROM @?)")])
def test_a_value_that_is_spelled_like_a_keyword_is_a_value(sql, done, kept):
    """Found with a disposable MariaDB 11.8 that said which of 40,000 statements it accepts."""
    assert sqlmask.redact_sql(sql, done) == kept


def test_a_refused_setting_is_named_in_the_audit_log(console):
    console.on["SELECT @@read_only"] = [(1,)]
    console("SET GLOBAL read_only=OFF", write=True)
    assert console.audit()[0][1]["sql"] == "SET GLOBAL read_only=OFF"


@pytest.mark.parametrize("sql", ["SELECT 'a;b'", 'SELECT "a;b"', "SELECT `a;b` FROM t", "SELECT 1 -- a;b", "SELECT 1 /* a;b */ + 1", "SELECT 'it''s;'", "SELECT 1 --'a;b'", "SELECT 1;"])
def test_a_semicolon_inside_text_or_a_comment_is_no_second_statement(console, sql):
    assert console(sql).status_code == 200
    assert console.log[-2] == sql.rstrip(";")


@pytest.mark.parametrize("sql", ["SELECT 1; DROP TABLE t", "SELECT 'a'; DROP TABLE t -- '", "SELECT 1; -- x\nDROP TABLE t", "SELECT 'a\\'; DROP TABLE t; -- '';x", "SELECT `a\\`; DROP TABLE t",
                                 "SELECT 1 -- '\n; DROP TABLE t -- '", "SELECT 1 # \"\n; DROP TABLE t # \"", "SELECT 1 /* ' */; DROP TABLE t /* ' */"])
@pytest.mark.parametrize("write", [False, True])
def test_two_statements_stay_refused(console, sql, write):
    assert console(sql, write=write).status_code == 400
    assert console.log == [] and console.audit() == []


def test_the_driver_never_offers_several_statements_per_call(monkeypatch):
    """The server is the second line: without this flag it refuses a second statement whatever the console let through."""
    seen = {}
    monkeypatch.setattr(sqlwire, "Wire", lambda **k: seen.update(k))
    sqlexec._connect("192.0.2.21", 3306, "u", "p", None, 5)
    from pymysql.constants import CLIENT
    assert not (seen["client_flag"] | CLIENT.CAPABILITIES) & CLIENT.MULTI_STATEMENTS


def who(send, host, up=1000):
    """The answer to: how long is this server up, and which client has this connection id? No host: nobody, or nobody this account may see."""
    row = bytes([len(str(up))]) + str(up).encode() + (bytes([len(host)]) + host if host else b"\xfb")
    for k, body in enumerate([b"\2", HEAD[1], HEAD[1], b"\xfe\0\0\2\0", row, b"\xfe\0\0\2\0"]):
        send(1 + k, body)


@contextlib.contextmanager
def wire(row, rows=None, cols=1, then=()):
    """A server that speaks the protocol, for what only the real driver shows: endless rows, or some and then a lost connection. Yields its address
    and an event: the client closed the connection. then: what a procedure sends, a moment later, after its first result."""
    srv, gone, end = socket.create_server(("127.0.0.1", 0)), threading.Event(), time.monotonic() + 15       # an end: a client that reads on must fail, not hang
    srv.settimeout(10)

    def session(s):
        def send(n, body):
            while len(body) >= 0xFFFFFF:            # a packet holds no more: the rest follows in the next one
                s.sendall(b"\xff\xff\xff" + bytes([n % 256]) + body[:0xFFFFFF])
                n, body = n + 1, body[0xFFFFFF:]
            s.sendall(struct.pack("<I", len(body))[:3] + bytes([n % 256]) + body)

        def command():
            size = int.from_bytes(s.recv(4, socket.MSG_WAITALL)[:3], "little")
            return s.recv(size, socket.MSG_WAITALL)
        ok = b"\0\0\0\2\0\0\0"
        send(0, b"\x0a5.5.5-stand-in\0" + b"\1\0\0\0" + b"a" * 8 + b"\0" + struct.pack("<HBHH", 0xF7FF, 45, 2, 0x81FF) + bytes([21]) + bytes(10) + b"b" * 12 + b"\0mysql_native_password\0")
        command()
        send(2, ok)
        while b"PROCESSLIST" in (c := command()) or not c.startswith((b"\3SELECT", b"\3CALL")):
            who(send, b"10.1.1.1:5") if b"PROCESSLIST" in c else send(1, ok)
        send(1, b"\xfc" + struct.pack("<H", cols))
        for n in range(cols):
            send(2 + n, b"\3def\0\0\0\1c\0\x0c" + struct.pack("<HIBHB", 45, 100, 253, 0, 0) + b"\0\0")
        send(2 + cols, b"\xfe\0\0\2\0")
        for n in count(3 + cols) if rows is None else range(3 + cols, 3 + cols + rows):
            if time.monotonic() > end:
                return
            send(n, row * cols)
        if then:
            send(n + 1, b"\xfe\0\0\x0a\0")          # the end of the rows; more results follow
            time.sleep(.3)
            for k, body in enumerate(then, n + 2):
                send(k, body)
            command()

    def serve():
        with contextlib.suppress(OSError):
            s, _ = srv.accept()
            with s:
                s.settimeout(10)
                try:
                    session(s)
                except OSError:
                    gone.set()
    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield srv.getsockname(), gone
    t.join(20)
    srv.close()


@pytest.fixture
def quiet(monkeypatch):
    """Nothing may fail unseen while the driver's objects are thrown away."""
    seen = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: seen.append(repr(u.exc_value)))
    yield
    gc.collect()
    assert seen == []


X = bytes([100]) + b"x" * 100


def test_the_rest_of_a_large_result_is_not_waited_for(quiet):
    """The driver reads a result to its end when its cursor closes."""
    with wire(X) as (at, gone):
        r = sqlexec.read_only(*at, "u", "p", "SELECT c FROM t LIMIT 99999999")
        assert r.truncated is True and len(r.rows) == 1000 and r.rows[0] == ["x" * 100] and r.rowcount == 1000
        assert gone.wait(10), "the connection was not closed"


def test_a_connection_lost_in_the_middle_of_a_result_is_an_ordinary_error_of_a_read_and_an_unknown_write(quiet):
    with wire(X, rows=3) as (at, _), pytest.raises(sqlexec.SQLError, match="2013"):
        sqlexec.read_only(*at, "u", "p", "SELECT c FROM t")
    with wire(X, rows=3) as (at, _), pytest.raises(sqlexec.ResultUnknown):
        sqlexec._query(*at, "u", "p", "SELECT f(c) FROM t", None, None, 5, 1000, hold=False)


MORE = [b"\1", b"\3def\0\0\0\1c\0\x0c" + struct.pack("<HIBHB", 45, 100, 253, 0, 0) + b"\0\0", b"\xfe\0\0\x0a\0", X, X, b"\xfe\0\0\x0a\0"]        # a second result, and more follows


@pytest.mark.parametrize("more", [[], MORE], ids=["one result", "two results"])
@pytest.mark.parametrize("rows", [1, 1500])
def test_a_procedure_is_waited_for_until_it_ends(quiet, more, rows):
    """It answers with a result, works on, and only then says how it ended."""
    def call(last):
        with wire(X, rows=rows, then=more + last) as (at, _):
            return sqlexec._query(*at, "u", "p", "CALL p()", None, None, 5, 1000, hold=False)
    r = call([b"\0\0\0\2\0\0\0"])
    assert r.columns == ["c"] and len(r.rows) == r.rowcount == min(rows, 1000) and r.truncated is (rows > 1000)
    with pytest.raises(sqlexec.StatementError, match="1213"):
        call([b"\xff" + struct.pack("<H", 1213) + b"#40001Deadlock found"])
    if more:
        with pytest.raises(sqlexec.ResultUnknown):
            call([])


def test_the_limit_counts_bytes_and_cuts_a_result_of_ordinary_rows(quiet):
    text = "가" * 6000
    with wire(b"\xfd" + len(text.encode()).to_bytes(3, "little") + text.encode()) as (at, _):
        r = sqlexec.read_only(*at, "u", "p", "SELECT c FROM t")
    assert r.truncated is True and 400 < len(r.rows) < 1000 and r.rows[-1] == [text]


def test_many_small_values_count_too(quiet):
    """Each costs far more in the Controller than on the wire."""
    with wire(b"\x011", cols=2000) as (at, _):
        r = sqlexec.read_only(*at, "u", "p", "SELECT 1,1,1 FROM t")
    assert r.truncated is True and 0 < len(r.rows) * 2000 <= 200_000


def test_one_row_that_is_too_large_is_refused_before_it_is_read_whole(quiet):
    size = 8 * 2 ** 20
    with wire(b"\xfd" + size.to_bytes(3, "little") + b"x" * size, rows=1, cols=3) as (at, gone):
        with pytest.raises(sqlexec.SQLError, match="너무 큽니다"):
            sqlexec.read_only(*at, "u", "p", "SELECT c, c, c FROM t")
        assert gone.wait(10), "it was read to its end"


def test_an_error_nobody_foresaw_is_logged_and_does_not_quote_the_statement(console, caplog):
    """The write may have been applied: a record of it has to exist."""
    console.on["UPDATE"] = RuntimeError(f"near '{PW}'")
    r = console(f"UPDATE t SET a='{PW}'", write=True)
    assert r.status_code == 504 and r.json()["detail"]["unknown"] is True and PW not in r.text and PW not in caplog.text
    [(action, d)] = console.audit()
    assert action == "sql.write" and d["result"].startswith("모름") and PW not in json.dumps(d)
    assert console("SELECT 1").status_code == 200, "its place was given back"


# ---- a write that does not end by itself ----
INTERRUPTED = b"\xff" + struct.pack("<H", 1317) + b"#70100Query execution was interrupted"
OK = b"\0\0\0\2\0\0\0"


@contextlib.contextmanager
def busy(flow, obeys=("QUERY", "CONNECTION"), answer=INTERRUPTED, killable=True, holder=b"10.1.1.1:5", up=1000):
    """A server with a statement that goes on for ever. flow(send, n): sends its next piece, n is the number of the packet; returns the next number.
    obeys: which KILLs end it; answer: its last word then; holder, up: who has the id of that connection and how long the server is up when somebody asks later. Yields the address, the statements of the other connections, and an event: its client is gone."""
    srv, heard, kill, gone, end = socket.create_server(("127.0.0.1", 0)), [], {k: threading.Event() for k in ("QUERY", "CONNECTION")}, threading.Event(), time.monotonic() + 12
    srv.settimeout(12)

    def session(s, first):
        def send(n, body):
            s.sendall(struct.pack("<I", len(body))[:3] + bytes([n % 256]) + body)

        def command():
            size = int.from_bytes(s.recv(4, socket.MSG_WAITALL)[:3], "little")
            return s.recv(size, socket.MSG_WAITALL)
        if not first and not killable:
            return
        send(0, b"\x0a5.5.5-stand-in\0" + struct.pack("<I", 7) + b"a" * 8 + b"\0" + struct.pack("<HBHH", 0xF7FF, 45, 2, 0x81FF) + bytes([21]) + bytes(10) + b"b" * 12 + b"\0mysql_native_password\0")
        command()
        send(2, OK)
        while first and not (c := command()).startswith((b"\3CALL", b"\3UPDATE")):
            who(send, b"10.1.1.1:5") if b"PROCESSLIST" in c else send(1, OK)
        if not first:
            while (c := command())[:1] == b"\3":
                heard.append(c[1:].decode())
                if "PROCESSLIST" in heard[-1]:
                    who(send, holder, up)
                    continue
                if "KILL" in heard[-1]:
                    kill["QUERY" if "QUERY" in heard[-1] else "CONNECTION"].set()
                send(1, OK)
            return
        n = 1
        while time.monotonic() < end:
            if any(kill[k].is_set() for k in obeys):
                if kill["QUERY"].is_set() and "QUERY" in obeys:
                    send(n, answer)
                    command()
                return
            n = flow(send, n) or n
            if n == 1:                  # silent: notice a client that leaves
                s.settimeout(.02)
                with contextlib.suppress(TimeoutError):
                    if not s.recv(1):
                        raise ConnectionResetError
                s.settimeout(10)

    def one(s, first):
        with s:
            s.settimeout(10)
            try:
                session(s, first)
            except OSError:
                if first:
                    gone.set()

    def serve():
        with contextlib.suppress(OSError):
            for i in count():
                s, _ = srv.accept()
                threading.Thread(target=one, args=(s, i == 0), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    try:
        yield srv.getsockname(), heard, gone
    finally:
        srv.shutdown(socket.SHUT_RDWR)
        srv.close()


HEAD = [b"\1", b"\3def\0\0\0\1c\0\x0c" + struct.pack("<HIBHB", 45, 100, 253, 0, 0) + b"\0\0"]


def silent(send, n):
    return n


def result_sets(send, n):               # a loop in a procedure: a result of one row, and another, ...
    for k, body in enumerate([*HEAD, b"\xfe\0\0\x0a\0", X, b"\xfe\0\0\x0a\0"]):
        send(n + k, body)
    return n + 5


def rows_of(size):
    def flow(send, n):
        if n == 1:
            for k, body in enumerate([*HEAD, b"\xfe\0\0\2\0"]):
                send(1 + k, body)
            return 4
        send(n, b"\xfd" + size.to_bytes(3, "little") + b"x" * size)
        return n + 1
    return flow


@pytest.fixture
def small(monkeypatch):
    for k, v in {"WRITE_ROWS": 2000, "WRITE_BYTES": 4 * 2 ** 20, "GRACE_S": 1}.items():
        monkeypatch.setattr(sqlexec, k, v)


def write(at, seconds=30):
    t0 = time.monotonic()
    try:
        return sqlexec._query(*at, "u", "p", "CALL p()", None, None, seconds, 1000, hold=False), time.monotonic() - t0
    except sqlexec.SQLError as e:
        return e, time.monotonic() - t0


@pytest.mark.parametrize("flow, seconds, why", [(silent, 1, "실행 시간이 1초를 넘어"), (result_sets, 30, "결과가 2,000행을 넘어"), (rows_of(10), 30, "결과가 2,000행을 넘어"), (rows_of(100_000), 30, "결과가 4MiB를 넘어")],
                         ids=["says nothing", "results without end", "rows without end", "large rows without end"])
def test_a_write_that_does_not_end_is_cancelled_on_the_server(quiet, small, flow, seconds, why):
    with busy(flow) as (at, heard, _):
        e, took = write(at, seconds)
        assert isinstance(e, sqlexec.Cancelled) and why in str(e) and e.code == 1317, e
        assert took < seconds + 5 if seconds == 1 else took < 8
        assert [h for h in heard if "KILL" in h] == ["KILL SOFT QUERY 7"]


def test_a_procedure_that_swallows_the_cancel_loses_its_session(quiet, small, monkeypatch):
    """KILL QUERY is an error like others to a procedure with a handler for them (seen on MariaDB 11.8): it goes on."""
    monkeypatch.setattr(sqlexec, "WRITE_ROWS", 10 ** 9)         # a fast machine reads 2,000 results, or 4 MiB, in a second
    monkeypatch.setattr(sqlexec, "WRITE_BYTES", 2 ** 40)
    with busy(result_sets, obeys=("CONNECTION",)) as (at, heard, _):
        e, took = write(at, 1)
        assert isinstance(e, sqlexec.ResultUnknown) and "1초" in str(e) and took < 6, (e, took)
        assert [h for h in heard if "KILL" in h] == ["KILL SOFT QUERY 7", "KILL SOFT CONNECTION 7"]


@pytest.mark.parametrize("flow", [silent, result_sets], ids=["says nothing", "results without end"])
@pytest.mark.parametrize("killable", [True, False], ids=["deaf server", "no second connection"])
def test_the_thread_comes_back_whatever_the_server_does(quiet, small, monkeypatch, flow, killable):
    monkeypatch.setattr(sqlexec, "WRITE_ROWS", 10 ** 9)
    monkeypatch.setattr(sqlexec, "WRITE_BYTES", 2 ** 40)
    with busy(flow, obeys=(), killable=killable) as (at, _, gone):
        e, took = write(at, 1)
        assert isinstance(e, sqlexec.ResultUnknown) and "1초" in str(e) and took < 6, (e, took)
        assert gone.wait(5), "the connection was not closed"


def test_one_row_without_end_does_not_fill_the_memory(quiet, small):
    """The driver puts a whole row together before anybody can count it."""
    sent = []

    def flow(send, n):
        if n == 1:
            return rows_of(1)(send, n)
        sent.append(n)
        send(n, (b"\xfe" + (2 ** 40).to_bytes(8, "little") if len(sent) == 1 else b"") + b"x" * (0xFFFFFF - 9 * (len(sent) == 1)))
        return n + 1
    with busy(flow, obeys=()) as (at, _, _):
        e, _ = write(at)
        assert isinstance(e, sqlexec.ResultUnknown) and "4MiB" in str(e) and len(sent) <= 2, (e, len(sent))


def test_a_long_limit_does_not_mean_a_long_wait_for_the_connection(console, monkeypatch):
    seen, real = [], sqlwire.Wire
    monkeypatch.setattr(sqlwire, "Wire", lambda **k: seen.append((k["connect_timeout"], k["read_timeout"])) or real(**k))
    console("UPDATE t SET a=1", write=True)
    assert seen == [(10, 30), (10, 30)]


def test_a_write_that_ends_well_after_a_cancel_is_not_called_a_success(quiet, small):
    """MariaDB 11.8: a procedure whose handler rolls back when it is cancelled answers OK, and nothing has changed."""
    with busy(silent, answer=OK) as (at, _, _):
        e, _ = write(at, 1)
        assert isinstance(e, sqlexec.ResultUnknown) and "1초" in str(e) and "일부만" in str(e), e


@pytest.mark.parametrize("holder, up", [(b"10.1.1.1:6", 1000), (b"10.1.1.1:6", 0), (b"10.1.1.1:5", 0), (b"", 0), (b"", 9000), (b"", "?")],
                         ids=["somebody else", "somebody else after a restart", "the same port after a restart", "nobody we may see after a restart", "nobody we may see on a server that is older", "an answer that makes no sense"])
def test_a_cancel_never_hits_the_connection_of_somebody_else(quiet, small, holder, up):
    """A server that restarts counts its connections from the beginning: the id can belong to another client by then."""
    with busy(silent, holder=holder, up=up) as (at, heard, gone):
        e, took = write(at, 1)
        assert isinstance(e, sqlexec.ResultUnknown) and took < 6 and gone.wait(5), (e, took)
        assert heard and not [h for h in heard if "KILL" in h], heard


@pytest.mark.parametrize("holder", [b"%:5", b"app-%:5", b""], ids=["any host", "a pattern", "hidden from this account"])
def test_a_procedure_of_another_definer_is_cancelled(quiet, small, holder):
    """MariaDB 11.8: inside a procedure the server shows the user and host of its definer for the connection, and without PROCESS nothing at all."""
    with busy(silent, holder=holder) as (at, heard, _):
        e, _ = write(at, 1)
        assert isinstance(e, sqlexec.Cancelled), e
        assert [h for h in heard if "KILL" in h] == ["KILL SOFT QUERY 7"]


def test_an_answer_that_takes_long_does_not_look_like_a_restart(monkeypatch):
    """The cancel would be given up."""
    clock = [100.0]
    monkeypatch.setattr(sqlexec.time, "monotonic", lambda: clock[0])

    class Slow:
        def __init__(self, seconds):
            self.seconds = seconds

        def execute(self, sql):
            self.up, clock[0] = clock[0] - 50, clock[0] + self.seconds     # the server started at 50

        def fetchone(self):
            return str(int(self.up)), None
    before = sqlexec._identity(Slow(8), 7)
    clock[0] += 60
    assert sqlexec._same(before, sqlexec._identity(Slow(8), 7))
    clock[0] += 60
    assert not sqlexec._same(before, (170.0, 171.0, None))


TIMED_OUT = b"\xff" + struct.pack("<H", 1969) + b"#70100Query execution was interrupted (max_statement_time exceeded)"


def after(seconds, body):
    t0 = time.monotonic()

    def flow(send, n):
        if time.monotonic() - t0 > seconds:
            send(n, body)
            time.sleep(1)
        return n
    return flow


@pytest.mark.parametrize("timer", [True, False], ids=["", "the timer here came too late"])
def test_the_clock_of_the_server_ends_what_the_console_cannot_cancel(quiet, small, monkeypatch, timer):
    if not timer:
        monkeypatch.setattr(threading.Timer, "run", lambda self: None)
    with busy(after(1.3, TIMED_OUT), killable=False) as (at, _, _):
        e, took = write(at, 1)
        assert isinstance(e, sqlexec.Cancelled) and "1초" in str(e) and e.code == 1969 and took < 3, (e, took)


def test_an_end_after_the_limit_is_no_success_even_when_the_timer_came_too_late(quiet, small, monkeypatch):
    """A handler in a procedure turns the end of its time into a normal end, too."""
    monkeypatch.setattr(threading.Timer, "run", lambda self: None)
    with busy(after(1.3, OK), killable=False) as (at, _, _):
        e, _ = write(at, 1)
        assert isinstance(e, sqlexec.ResultUnknown) and "일부만" in str(e), e


def test_a_shorter_limit_of_the_statement_itself_is_an_ordinary_error(quiet, small):
    with busy(after(.2, TIMED_OUT)) as (at, _, _):
        e, _ = write(at, 20)
        assert isinstance(e, sqlexec.StatementError) and not isinstance(e, sqlexec.Cancelled) and e.code == 1969, e


def test_the_server_is_told_the_limit_before_the_write(console):
    console("UPDATE t SET a=1", write=True)
    [limit] = [n for n, s in enumerate(console.log) if "max_statement_time" in s]
    assert str(sqlexec.WRITE_S + sqlexec.GRACE_S) in console.log[limit] and "LEAST(@@max_statement_time" in console.log[limit], "a shorter limit of the server stays"
    assert limit < console.log.index("UPDATE t SET a=1")


def test_a_galera_node_is_not_given_a_limit_of_its_own(console):
    """It would end an ALTER TABLE there while the other nodes carry it out: two tables that differ (seen on MariaDB 11.8)."""
    console.on["SHOW GLOBAL VARIABLES LIKE 'wsrep_on'"] = [("wsrep_on", "ON")]
    console("ALTER TABLE t ADD b INT", write=True)
    assert "ALTER TABLE t ADD b INT" in console.log and not [s for s in console.log if "max_statement_time" in s]


MAY = ["GRANT ALL PRIVILEGES ON *.* TO `a`@`h` IDENTIFIED BY PASSWORD '*0' WITH GRANT OPTION", "GRANT PROCESS, CONNECTION ADMIN, READ_ONLY ADMIN ON *.* TO `a`@`h`", "GRANT CONNECTION ADMIN ON *.* TO `r1`"]
MAY_NOT = ["GRANT PROCESS, SUPER ON *.* TO `a`@`h`", "GRANT ALL PRIVILEGES ON `d`.* TO `a`@`h`", "GRANT USAGE ON *.* TO `CONNECTION ADMIN`@`h`", "GRANT `CONNECTION ADMIN` TO `a`@`h`",
           "GRANT ALL PRIVILEGES ON `t`.* TO `x, CONNECTION ADMIN, ON *.* TO y`@`%`"]


@pytest.mark.parametrize("grants, asks", [([g], False) for g in MAY] + [(MAY_NOT[1:] + MAY[2:], False), (MAY_NOT, True), ([], True)])
def test_a_write_that_could_not_be_cancelled_is_not_run_before_the_person_knows(console, grants, asks):
    console.on["SHOW GRANTS"] = [(g,) for g in grants]
    r = console("CALL d.p()", write=True)
    if not asks:
        assert r.status_code == 200 and "no_cancel_ok" not in console.audit()[0][1]
        return
    d = r.json()["detail"]
    assert r.status_code == 409 and d["no_cancel"] is True and "CONNECTION ADMIN" in d["message"] and "dboc_admin" in d["message"]
    assert "CALL d.p()" not in console.log and console.audit() == [], "nothing was run"
    r = console.post("CALL d.p()", write=True, no_cancel_ok=True)
    assert r.status_code == 200 and console.log.count("CALL d.p()") == 1
    [(action, d)] = console.audit()
    assert action == "sql.write" and d["no_cancel_ok"] is True


def test_the_screen_asks_before_it_runs_a_write_that_could_not_be_cancelled():
    js = (Path(sqlexec.__file__).parent / "static" / "app.js").read_text()
    ask = js[js.index("const ask = (e)"):js.index("send().catch(ask)")]
    assert "!e.detail?.no_cancel" in ask and "confirm(" in ask and ask.index("throw e") < ask.index("no_cancel_ok: true")
    assert "|| !v.isConnected || !confirm(" in ask, "a no throws, and nothing is sent"
    assert js[js.index("const run = async"):].split("\n")[1].strip().startswith('if ($("#run", v).disabled) return;'), "Ctrl+Enter twice"
    assert "#svc" not in ask[:ask.index("confirm(")] and "service_id" in js[js.index("const send = (more)"):js.index("const ask = (e)")]
    assert "#svc" not in js[js.index("const send = (more)"):js.index("const ask = (e)")], "the list of servers can be changed while the question is open"
    assert all(w in ask for w in ("아직 실행하지 않았습니다", "CONNECTION ADMIN", "e.message"))


def test_a_replica_is_refused_whatever_was_answered_about_cancelling(console):
    console.on["SELECT @@read_only"], console.on["SHOW GRANTS"] = [(1,)], []
    assert console.post("UPDATE t SET a=1", write=True, no_cancel_ok=True).status_code == 409
    assert "UPDATE t SET a=1" not in console.log and console.audit()[0][0] == "sql.write-refused"


def test_a_read_is_not_asked_about(console):
    console.on["SHOW GRANTS"] = []
    assert console("SELECT a FROM t").status_code == 200


@pytest.mark.parametrize("rows, over", [(2000, False), (2001, True)])
def test_the_limit_of_rows_is_the_number_on_the_screen(quiet, small, rows, over):
    with wire(X, rows=rows, then=[OK]) as (at, _):
        assert isinstance(write(at, 30)[0], sqlexec.ResultUnknown if over else sqlexec.SQLResult)


def test_a_write_within_its_limits_is_left_alone(quiet, small):
    with wire(X, rows=1500, then=[OK]) as (at, _):
        r, _ = write(at, 30)
        assert r.truncated is True and len(r.rows) == 1000
    assert threading.active_count() < 20 and not [t for t in threading.enumerate() if isinstance(t, threading.Timer) and not t.finished.is_set()]


def test_the_console_says_that_it_cancelled_a_write(console, monkeypatch):
    def cancelled(*a, **k):
        raise sqlexec.Cancelled("60초를 넘어 문장을 취소했습니다", 1317)
    monkeypatch.setattr(sqlexec, "_query", cancelled)
    r = console("CALL p()", write=True)
    assert r.status_code == 400 and r.json()["detail"] == {"message": "60초를 넘어 문장을 취소했습니다", "sent": True, "cancelled": True}
    assert console.audit()[0][1]["result"] == "한도를 넘어 취소함 (일부가 남아 있을 수 있음)"


def test_a_write_of_the_console_gets_its_own_time_limit(console, monkeypatch):
    seen = {}
    monkeypatch.setattr(sqlexec, "_query", lambda *a, **k: seen.update(timeout=a[7], hold=k["hold"]) or sqlexec.SQLResult([], [], 1, 0.1))
    assert console("UPDATE t SET a=1", write=True).status_code == 200
    assert seen == {"timeout": sqlexec.WRITE_S, "hold": False} and sqlexec.WRITE_S >= 30


def test_the_screen_says_the_limits_of_a_write_and_what_a_cancel_leaves_behind():
    js = (Path(sqlexec.__file__).parent / "static" / "app.js").read_text()
    assert f"{sqlexec.WRITE_S}초, 결과 {sqlexec.WRITE_ROWS:,}행이나 {sqlexec.WRITE_BYTES // 2 ** 20}MiB" in js
    told = js[js.index("e.detail?.cancelled"):]
    assert all(w in told for w in ("InnoDB", "Aria", "MyISAM", "CALL", "Replica"))
    assert "INSERT, UPDATE, DELETE가 바꾼 행은 되돌려졌습니다" in told and "CREATE OR REPLACE TABLE은 원래 테이블이 없어졌을 수 있습니다" in told     # seen on MariaDB 11.8
    assert "비밀 값은 기록하지 않습니다" not in js and "값은 가립니다" in js
