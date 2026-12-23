"""The SQL console says what really happened: refused, failed, done, or not known. A stand-in connection answers instead of a server."""
import json
import re
import threading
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
    assert codes == [200, 200] and all(n.startswith("sql-console") for n in names)
    assert console("SELECT b FROM t").status_code == 200, "a finished one gives its place back"


PW = "hunter2secret"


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
    (f"GRANT ALL ON *.* TO bob IDENTIFIED BY '{PW}'", (2003, None)),
    (f"GRANT ALL ON *.* TO bob IDENTIFIED BY '{PW}'", (1133, f"no user for '{PW}'"))])
def test_no_password_reaches_the_audit_log(console, sql, err):
    if err and err[0] == 2003:
        console.refuse.append(0)
    elif err:
        console.on[sql[:6]] = pymysql.err.ProgrammingError(*err)
    r = console(sql, write=True)
    assert r.status_code == (400 if err else 200)
    [(_, d)] = console.audit()
    assert PW not in json.dumps(d) and "secret" not in json.dumps(d), d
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


def test_the_rest_of_a_large_result_is_not_waited_for():
    """The driver reads a result to its end when its cursor closes. This server speaks the protocol and never ends one."""
    import asyncio
    import socket
    import struct

    from dboc.app import _read_only_query
    srv = socket.create_server(("127.0.0.1", 0))
    srv.settimeout(10)
    gone = threading.Event()

    def serve():
        s, _ = srv.accept()
        s.settimeout(10)

        def send(n, body):
            s.sendall(struct.pack("<I", len(body))[:3] + bytes([n % 256]) + body)

        def command():
            size = int.from_bytes(s.recv(4, socket.MSG_WAITALL)[:3], "little")
            return s.recv(size, socket.MSG_WAITALL)
        ok = b"\0\0\0\2\0\0\0"
        send(0, b"\x0a5.5.5-stand-in\0" + b"\1\0\0\0" + b"a" * 8 + b"\0" + struct.pack("<HBHH", 0xF7FF, 45, 2, 0x81FF) + bytes([21]) + bytes(10) + b"b" * 12 + b"\0mysql_native_password\0")
        command()
        send(2, ok)
        while not command().startswith(b"\3SELECT"):
            send(1, ok)
        send(1, b"\1")
        send(2, b"\3def\0\0\0\1c\0\x0c" + struct.pack("<HIBHB", 45, 100, 253, 0, 0) + b"\0\0")
        send(3, b"\xfe\0\0\2\0")
        with pytest.raises(OSError):
            for n in count(4):
                send(n, bytes([100]) + b"x" * 100)
        gone.set()
    t = threading.Thread(target=serve, daemon=True)
    t.start()

    async def ask():
        return await asyncio.wait_for(_read_only_query(*srv.getsockname(), "u", "p", "SELECT c FROM t LIMIT 99999999"), 8)
    r = asyncio.run(ask())
    assert r.truncated is True and len(r.rows) == 1000 and r.rows[0] == ["x" * 100] and r.rowcount == 1000
    assert gone.wait(10), "the connection was not closed"
    srv.close()
