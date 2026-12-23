"""The SQL console says what really happened: refused, failed, done, or not known. A stand-in connection answers instead of a server."""
import contextlib
import gc
import json
import re
import socket
import struct
import sys
import threading
import time
from itertools import count

import pymysql
import pytest

from dboc import sqlexec
from tests.test_security_api import W, _as, ctl  # noqa: F401 (fixture)

LOST = pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query (timed out)")


class Conn:
    """One connection. `on`: statement prefix -> rows (list of tuples) or an exception to raise."""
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
    svc, log, on = app.state.svc, [], {"SELECT @@read_only": [(0,)]}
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
    monkeypatch.setattr(sqlexec.pymysql, "connect", connect)

    def run(sql, write=False):
        return c.post("/api/sql", headers=W, json={"service_id": sid, "sql": sql, "write": write})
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
    assert "'kim'" in a and "'bob'@'192.0.2.%'" in b and PW not in b


@pytest.mark.parametrize("sql", ["GRANT ALL PRIVILEGES ON *.* TO 'bob' WITH GRANT OPTION", "DROP USER 'bob'", "DROP USER IF EXISTS 'bob'", "REVOKE ALL ON d.* FROM 'bob'", "KILL USER 'bob'", "GRANT 'app_ro' TO 'kim'@'%'", "REVOKE 'app_ro' FROM 'kim'@'%'", "DROP USER 'a', 'b'", "DROP ROLE IF EXISTS 'a', 'b'", "SET GLOBAL max_connections=500",
                                 "CREATE ROLE 'bob'", "SET GLOBAL sql_mode='STRICT_TRANS_TABLES'", "SET GLOBAL init_connect='SET NAMES utf8mb4'", "UPDATE books SET author='kim'"])
def test_the_audit_log_says_whose_rights_and_which_setting_changed(console, sql):
    assert console(sql, write=True).status_code == 200 and console.audit()[0][1]["sql"] == sql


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
    monkeypatch.setattr(sqlexec.pymysql, "connect", lambda **k: seen.update(k))
    sqlexec._connect("192.0.2.21", 3306, "u", "p", None, 5)
    from pymysql.constants import CLIENT
    assert not (seen["client_flag"] | CLIENT.CAPABILITIES) & CLIENT.MULTI_STATEMENTS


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
        while not command().startswith((b"\3SELECT", b"\3CALL")):
            send(1, ok)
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
