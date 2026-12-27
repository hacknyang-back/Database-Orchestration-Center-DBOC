"""One look at a server: one connection for all it reads, and one commit for all it stores."""
import pymysql
import pytest

from dboc import sqlexec
from dboc.db import jloads

from fakes import Lab


@pytest.fixture
def lab(tmp_path, monkeypatch):
    x = Lab(tmp_path, monkeypatch, light=True)
    x.cluster()
    x.collect()
    yield x
    x.close()


def seen(lab, name="db-02"):
    return jloads(lab.svc.db.one("SELECT observed_json FROM services WHERE id=?", (lab.sid[name],))["observed_json"], {})


def test_a_round_takes_one_connection_per_server(lab):
    before = lab.w._conn
    lab.collect()
    assert lab.w._conn - before == 3
    assert all(seen(lab, n)["sql_ok"] and lab.svc.collector._hb[lab.sid[n]]["error"] is None for n in ("db-01", "db-02", "db-03"))


def test_and_one_commit_per_server(lab):
    db, ends = lab.svc.db, []
    db._conn.set_trace_callback(lambda s: ends.append(s) if s.startswith(("COMMIT", "INSERT", "UPDATE")) else None)
    lab.run(lab.svc.collector.collect_sql(db.one("SELECT s.*, h.address, h.state AS host_state FROM services s JOIN hosts h ON h.id=s.host_id WHERE s.id=?", (lab.sid["db-02"],))))
    db._conn.set_trace_callback(None)
    assert ends.count("COMMIT") == 1 and ends[-1] == "COMMIT" and len(ends) >= 5


def test_a_failed_heartbeat_does_not_hide_the_rest(lab):
    lab.w.fault("refused", node=lab.n["db-02"], match="heartbeat")
    lab.collect()
    assert seen(lab)["sql_ok"] and seen(lab)["replica_channels"] and lab.svc.collector._hb[lab.sid["db-02"]]["error"]


@pytest.mark.parametrize("what", ["GLOBAL_VARIABLES", "GLOBAL_STATUS"])
def test_without_the_basic_readings_nothing_old_is_shown_as_current(lab, what):
    lab.w.fault("refused", node=lab.n["db-02"], match=what)
    lab.collect()
    assert seen(lab)["sql_ok"] is False and lab.sid["db-02"] not in lab.svc.collector._db_obs and lab.sid["db-02"] not in lab.svc.collector._hb


def test_an_error_of_one_statement_is_its_own_and_a_lost_connection_ends_the_rest(monkeypatch):
    class Conn:
        own = together = False
        pin = "x"

        def __init__(self, lose):
            self.lose, self.sent = lose, []

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, sql, params=None):
            self.sent.append(sql)
            if sql == "bad":
                raise pymysql.err.OperationalError(*((2013, "Lost connection") if self.lose else (1146, "no such table")))
            self.description, self.rowcount = [("a",)], 1

        def fetchall(self):
            return [(self.sent[-1],)]

        def mogrify(self, sql, params=None):
            return sql

        def close(self):
            pass
    for lose in (False, True):
        conn = Conn(lose)
        monkeypatch.setattr(sqlexec, "_connect", lambda *a, **k: conn)
        out = sqlexec._looks("h", 1, "u", "p", ["one", "bad", lambda got: None, lambda got: f"after {got[0].rows[0][0]}"], 4)
        assert out[0].rows == [["one"]] and isinstance(out[1], sqlexec.SQLError) and out[2] is None
        assert conn.sent == (["one", "bad"] if lose else ["one", "bad", "after one"])
        assert isinstance(out[3], sqlexec.SQLError) if lose else out[3].rows == [["after one"]]
