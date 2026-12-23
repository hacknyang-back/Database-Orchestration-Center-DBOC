"""The SQL console says what really happened: refused, failed, done, or not known. A stand-in connection answers instead of a server."""
import json
import re

import pymysql
import pytest

from dboc import sqlexec
from tests.test_security_api import W, _as, ctl  # noqa: F401 (fixture)

LOST = pymysql.err.OperationalError(2013, "Lost connection to MySQL server during query (timed out)")


class Conn:
    """One connection. `on`: statement prefix -> rows (list of tuples) or an exception to raise."""
    def __init__(self, log, on):
        self.log, self.on, self.warning_count, self.rowcount, self.description, self.rows = log, on, 0, 0, None, []

    def cursor(self):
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
        if isinstance(r, Exception):
            raise r
        self.warning_count = 1 if sql.startswith("UPDATE") else 0
        self.rows, self.rowcount = list(r), len(r) or 1
        self.description = [("c",)] if r else None

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows

    def fetchmany(self, n):
        return self.rows[:n]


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
                                 pymysql.err.OperationalError(1180, "Got error during COMMIT")], ids=lambda e: str(e.args[0]))
def test_a_write_without_an_answer_is_reported_as_unknown(console, err):
    console.on["UPDATE"] = err
    r = console("UPDATE t SET a=a+1", write=True)
    assert r.status_code == 504 and r.json()["detail"]["unknown"] is True
    [(action, d)] = console.audit()
    assert action == "sql.write" and d["result"].startswith("모름") and d["error"]


def test_a_write_that_the_server_refused_is_an_error_and_not_unknown(console):
    console.on["UPDATE"] = pymysql.err.IntegrityError(1062, "Duplicate entry")
    r = console("UPDATE t SET a=1", write=True)
    assert r.status_code == 400 and "1062" in r.json()["detail"] and "result" not in console.audit()[0][1]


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
