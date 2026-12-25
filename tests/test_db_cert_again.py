"""More about the certificate check: connections with little time, what a server that is not verified gets to see, and jobs on such a server.
The stand-ins are those of test_db_cert.py."""
import asyncio
import pathlib
import re
import sqlite3
import threading
import time
import unicodedata
from types import SimpleNamespace

import pymysql
import pytest

from dboc import dbcert, sqlexec, sqlmask, sqlwire
from dboc.mariadb import galera, replication
from dboc.proxysql import jobs as proxy_jobs
from dboc.ssh import CommandResult, SSHError
from fakes import lab  # noqa: F401
from test_db_cert import PW, certs, ctl, server, sign_in  # noqa: F401

# ---- what a person typed: an unverified server gets none of it ---------------------------------------------------------------
# DBOC used to look for passwords in these statements. Four reviews found, one after the other, what each rule let through or held up. All of it stays here.

FOUND = {
    "a function, a row, a statement within a text (first review)": r"""
UPDATE app.users SET password=SHA2('pw',256) WHERE id=1
SELECT * FROM users WHERE password=SHA1('pw')
UPDATE u SET password=_utf8'pw'
UPDATE u SET password=0x7077
UPDATE u SET a=1, password=CONCAT('a','b')
INSERT INTO app.users(name,password) VALUES('u',NULL),('v','pw')
INSERT INTO mysql_users(username,password) VALUES('u','pw')
INSERT INTO mysql.servers(Server_name,Password) VALUES('s','pw')
REPLACE INTO mysql.servers VALUES('s','h','d','u','pw',0,'','mysql','')
INSERT INTO `mysql` . `servers` VALUES('s','h','d','u','pw',0,'','mysql','')
SET GLOBAL wsrep_sst_auth=CONCAT('u:','pw')
SET GLOBAL wsrep_sst_auth=('u:pw')
SET mysql-monitor_password='pw'
EXECUTE IMMEDIATE CONCAT('ALTER USER u IDENTIFIED',' BY ''pw''')
EXECUTE IMMEDIATE CONCAT('ALTER USER u IDENT','IFIED BY ''pw''')
PREPARE s FROM 'ALTER USER u IDENTIFIED BY "pw"'
CREATE TABLE f (a int) ENGINE=CONNECT TABLE_TYPE=MYSQL OPTION_LIST='user=u,password=pw,host=h'
CREATE TABLE f (a int) ENGINE=FEDERATED CONNECTION='mysql://u:p/w@192.0.2.9/d/t'
CREATE TABLE f (a int) ENGINE=FEDERATED CONNECTION='mysql://u:p w@192.0.2.9/d/t'
CREATE USER u IDENTIFIED /*!BY*/ 'pw'
CREATE USER u IDENTIFIED /*M!100100 BY*/ 'pw'
CREATE USER u IDENTIFIED WITH mysql_native_password BY 'pw'
CREATE USER u IDENTIFIED VIA unix_socket OR mysql_native_password USING PASSWORD('pw')
CREATE SERVER s FOREIGN DATA WRAPPER mysql OPTIONS (USER 'u', `PASSWORD` 'pw')
CREATE USER u IDENTIFIED BY '*0123456789012345678901234567890123456789'
""",
    "other names and forms (second review)": r"""
UPDATE users SET userPassword='pw'
UPDATE wp_users SET user_pass=MD5('pw')
UPDATE users SET loginPwd='pw'
UPDATE users SET password_plain='pw'
UPDATE users SET pw='pw'
UPDATE users SET 비밀번호='pw'
UPDATE users SET 비번='pw'
UPDATE users SET 암호='pw'
UPDATE users SET 패스워드='pw'
UPDATE users SET password=12345678
UPDATE users SET password='password'
CALL app.reset_password('kim','pw')
SELECT app.check_password('kim','pw')
SET GLOBAL wsrep_sst_auth=`u:pw`
SET GLOBAL wsrep_sst_auth=secretpw
UPDATE users SET path='C:\', password='pw'
INSERT INTO global_variables VALUES('mysql-monitor_password','x')
UPDATE settings SET value='x' WHERE name='smtp_password'
ALTER USER u IDENTIFIED BY ‘x’
UPDATE u SET password=CASE id WHEN 1 THEN 'x' END
SELECT * FROM u WHERE password COLLATE utf8mb4_bin = 'x'
SELECT * FROM u WHERE 'x'=password
SELECT * FROM u WHERE (name,password)=('u','x')
INSERT INTO t PARTITION (p0) (name,password) VALUES('u','x')
INSERT INTO t(name,password) WITH x AS (SELECT 1) SELECT 'v','x' FROM x
INSERT INTO mysql_users VALUES('a','*0123456789012345678901234567890123456789',1),('b','x',1)
SET @s="ALTER USER u IDENTIFIED BY 'x'"
UPDATE t SET "password"='x'
INSERT INTO conf(url) VALUES('mysql://u:x@192.0.2.9/d')
START SLAVE USER='u' PASSWORD='x'
REPLACE INTO mysql.global_priv VALUES('%','u','{"plugin":"","x":"y"}')
""",
    "Spider, short names, words within a text (third review)": r"""
ALTER TABLE app.t COMMENT='srv "s1", user "u", password "x"'
ALTER TABLE app.t ADD PARTITION (PARTITION p1 VALUES LESS THAN (9) COMMENT='user "u", password "x"')
SELECT SPIDER_DIRECT_SQL('x','tmp','host "h", user "u", password "x"')
EXECUTE IMMEDIATE "UPDATE users SET pw='x'"
UPDATE t SET dbpass='x'
UPDATE t SET userpass='x'
UPDATE t SET smtppass='x'
UPDATE t SET userpw='x'
UPDATE t SET pswd='x'
UPDATE t SET passwd='x'
INSERT INTO t(attributes) VALUES('{"additional_password":"x"}')
SET @s="SET GLOBAL wsrep_sst_auth='u:x'"
""",
    "the word stands only in a comment, the name is spelled in another way, or nothing says that it is a password (fourth review)": r"""
/* new password for kim */ UPDATE settings SET value='x' WHERE id=7
-- smtp password{NL}INSERT INTO settings VALUES(7,'x')
# 비밀번호{NL}SELECT 'x'
UPDATE t SET 패스코드='x'
UPDATE t SET psswd='x'
UPDATE t SET ｐａｓｓｗｏｒｄ='x'
CALL mysql.add_user('kim','x')
INSERT INTO users VALUES(1,'kim','x')
""",
    "written so that the word is not whole": "SET @s='ALTER USER u IDENT\\ified BY \"x\"'\nUPDATE t SET " + unicodedata.normalize("NFD", "비밀번호") + "='x'",
}


TYPED = [s.replace("{NL}", "\n") for part in FOUND.values() for s in part.strip().split("\n")]
ORDINARY = ["SELECT 1", "SELECT * FROM t", "SHOW GRANTS", "UPDATE users SET name='kim' WHERE id=3", "SHOW ALL REPLICAS STATUS", "SELECT VERSION(), @@hostname"]


def _statements(srv):
    return [x[1:] for x in srv.heard if x[:1] == b"\3" and not re.match(rb"\x03SET (NAMES|AUTOCOMMIT)", x)]


def test_a_server_that_is_not_verified_gets_nothing_that_a_person_typed(server, certs, ctl):  # noqa: F811
    srv = server(certs[0][0])
    ctl.ssh.answer = SSHError("auth", "no")
    at = (*srv.at, "dboc_admin", PW)
    for sql in TYPED + ORDINARY:
        for run in (lambda: sqlexec.read_only(*at, sql), lambda: sqlexec._guarded_write(*at, sql, 3, 10, None, None), lambda: sqlexec._query(*at, sql, None, None, 3, 10, hold=False)):
            with pytest.raises(sqlexec.NotVerified, match="보내지 않았습니다.*가짜 서버.*내용과 상관없이.*할 일: 서버 화면의 'DB 접속 인증서'.*SSH") as e:
                run()
            assert e.value.code == sqlwire.UNTRUSTED and not isinstance(e.value, sqlexec.ResultUnknown)
    assert srv.signed_in and _statements(srv) == []
    ctl.ssh.answer = certs[0][1]
    ctl.later(dbcert.UNREAD_S + 1)
    sign_in(srv)
    assert _becomes(ctl, "ok")
    sqlexec._query(*at, TYPED[0], None, None, 3, 10, hold=False)                # verified: it may
    assert TYPED[0].encode() in _statements(srv)


def test_a_server_without_tls_gets_nothing_that_a_person_typed(server, ctl):  # noqa: F811
    srv = server()
    for sql in ("SELECT 1", "INSERT INTO users VALUES(1,'kim','x')"):
        with pytest.raises(sqlexec.NotVerified):
            sqlexec.read_only(*srv.at, "dboc_admin", PW, sql)
    assert ctl.view()[0]["state"] == "no-tls" and _statements(srv) == []


def test_a_connection_that_says_nothing_about_itself_counts_as_typed(server, ctl):  # noqa: F811
    srv = server()
    c = sqlwire.dial(host=srv.at[0], port=srv.at[1], user="dboc_admin", password=PW, connect_timeout=3, read_timeout=3)
    for sql in ("SELECT 1", TYPED[0]):
        with pytest.raises(sqlwire.NotVerified):
            c.cursor().execute(sql)
    for command in (lambda: c.select_db("mysql"), lambda: c.ping(reconnect=False), c.begin, c.commit):
        with pytest.raises(sqlwire.NotVerified):
            command()
    c.close()
    assert _statements(srv) == [] and not [x for x in srv.heard if x[:1] in (b"\2", b"\x0e")]


def test_only_these_places_may_call_a_statement_their_own():
    """Whoever adds one has to know that no person's text and no password goes there."""
    here = pathlib.Path(sqlexec.__file__).parent
    found = [(f.relative_to(here).as_posix(), line.strip()) for f in sorted(here.rglob("*.py")) for line in f.read_text().splitlines() if re.search(r"\bown\s*=(?!=)", line) and "Wire" not in line]
    assert [x for x in found if ".own" in x[1]] == [("mariadb/galera.py", "ca.own = cb.own = True"), ("proxysql/jobs.py", "c.own = True"),
                                                    ("sqlexec.py", "conn.own = True"), ("sqlexec.py", "other.own = True")]


@pytest.mark.parametrize("write", [False, True])
def test_the_console_says_why_and_what_to_do_and_the_audit_log_that_nothing_was_sent(lab, write):  # noqa: F811
    lab.cluster()
    lab.n["db-01"].tls = False
    lab.svc.db.execute("DELETE FROM server_certs")
    lab.w.trace.clear()
    sqls = ["-- smtp password\nSELECT 'geheim'", "/* 비밀번호 */ SHOW TABLES", "SELECT 1"] if not write else \
           ["-- smtp password\nINSERT INTO settings VALUES(7,'geheim')", "/* 비밀번호 */ UPDATE settings SET value='geheim' WHERE id=7", "# pw\nDELETE FROM t", "UPDATE t SET a=1"]
    for sql in sqls:
        r = lab.api("POST", "/api/sql", {"service_id": lab.sid["db-01"], "sql": sql, "write": write})
        d = r.json()["detail"]
        assert r.status_code == 400 and d["unverified"] == lab.hid["db-01"] and "할 일" in d["message"] and "geheim" not in r.text
    assert not [t for t in lab.w.trace if "geheim" in str(t) or "SHOW TABLES" in str(t) or "SELECT 1" == t[1] or "@@read_only" in str(t)]
    rows = lab.svc.db.all("SELECT action, detail FROM audit_log WHERE action LIKE 'sql.%'")
    assert [x["action"] for x in rows] == ["sql.write-refused" if write else "sql.read-refused"] * len(sqls)
    assert all("보내지 않음" in x["detail"] and "geheim" not in x["detail"] for x in rows)


@pytest.mark.parametrize("name", ["auth-db", "compass", "password-db"])
def test_a_host_may_be_called_what_it_likes(server, ctl, monkeypatch, name):  # noqa: F811
    """The conflict test of Galera writes the names of two servers; it ended with an exception for some."""
    a, b = server(), server()
    monkeypatch.setattr(pymysql.cursors.Cursor, "fetchone", lambda self: (1,))
    out = galera._conflict({"address": a.at[0], "port": a.at[1], "host_name": name}, PW, {"address": b.at[0], "port": b.at[1], "host_name": name}, PW)
    assert out["b_commit"] == "ok" and any(name.encode() in x for x in _statements(a))


def test_no_statement_of_dboc_holds_the_controller_up():
    """The third review: 20 thousand characters took seven seconds, and nothing else runs meanwhile."""
    for part in ("_at", "password", "pas", "cred", "://", "'", "/*", " ", "IDENTIFIED BY ", "p", "s", "sst_"):
        for head in ("", "SELECT ", "UPDATE t SET a="):
            t0 = time.process_time()
            sqlmask.own_password(head + part * (300_000 // len(part)) + "x")
            assert time.process_time() - t0 < 1, (part, head)


# ---- a question has its own time --------------------------------------------------------------------------------------------

def _slow(ctl, seconds):  # noqa: F811
    real = ctl.ssh.connect

    async def connect(host):
        await asyncio.sleep(seconds)
        return await real(host)
    ctl.ssh_connect = connect


def _soon(srv, seconds):
    return sqlexec._session(*srv.at, "dboc_admin", PW, ["SELECT 1"], 3, time.monotonic() + seconds)


def _becomes(ctl, state):  # noqa: F811
    for _ in range(150):
        if ctl.view()[0]["state"] == state:
            return True
        time.sleep(.02)


def test_a_connection_in_a_hurry_does_not_shut_out_the_others(server, certs, ctl):  # noqa: F811
    """The heartbeat has 6 seconds and leaves half of them to SSH. That it ran out of time says nothing about the server."""
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1]
    _slow(ctl, 1)
    with pytest.raises(sqlexec.SQLError, match="확인하는 중") as e:
        _soon(srv, .8)
    assert e.value.code == sqlwire.UNTRUSTED and ctl.view()[0]["state"] == "ok" and not [x for x in ctl.events() if x[0] == "bad"]
    sign_in(srv)                # joins the same question
    assert ctl.ssh.asked == 2 and ctl.view()[0]["fingerprint"] == certs[1][1]
    _soon(srv, .8)


def test_an_answer_from_before_the_change_does_not_count_against_the_server(server, certs, ctl):  # noqa: F811
    """A question was under way when the server started again. Whoever meets the new certificate gets the old answer from it, and has to ask again."""
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    real = ctl.ssh.connect

    async def connect(host):
        s = await real(host)
        old, s.run = s.answer, None
        await asyncio.sleep(.6)
        s.run = lambda command, **_: _said(old if ctl.ssh.asked == 2 else ctl.ssh.answer)
        return s

    async def _said(answer):
        return CommandResult("", 0, f"sha256 Fingerprint={answer}\n", "", 0)
    ctl.ssh_connect = connect
    ctl._later(ctl._row(*srv.at))
    time.sleep(.2)
    srv.tls, ctl.ssh.answer = certs[1]
    sign_in(srv)
    assert ctl.ssh.asked == 3 and [(c["state"], c["fingerprint"]) for c in ctl.view()] == [("ok", certs[1][1])] and not [x for x in ctl.events() if x[0] == "bad"]


@pytest.mark.parametrize("how", ["the database cannot be read", "cancelled"])
def test_a_question_that_ends_in_an_unexpected_way_opens_no_door(server, certs, ctl, monkeypatch, how):  # noqa: F811
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1][0], SSHError("unreachable", "연결 불가")         # somebody else, and nobody to ask
    srv.heard.clear()

    def broken(*_):
        raise sqlite3.OperationalError("disk I/O error") if how.startswith("the") else asyncio.CancelledError()
    monkeypatch.setattr(ctl, "_proxy" if how.startswith("the") else "_read", broken)
    monkeypatch.setattr(threading, "excepthook", lambda *_: None)
    with pytest.raises(sqlexec.SQLError, match="확인하지 못했습니다") as e:
        sign_in(srv)
    assert e.value.code == sqlwire.UNTRUSTED and not [x for x in srv.heard if len(x) != 32 and x != b"\1"]


def test_a_server_that_starts_twice_within_one_question_is_no_stranger(server, certs, ctl):  # noqa: F811
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1]
    real, ran = ctl._store, []

    def store(r, was, fp):
        real(r, was, fp)
        if not ran:                     # again, right after its certificate was read
            ran.append(1)
            srv.tls, ctl.ssh.answer = certs[0]
    ctl._store = store
    sign_in(srv)
    assert ctl.view()[0]["fingerprint"] == certs[0][1] and not [x for x in ctl.events() if x[0] == "bad"]


def test_a_server_whose_turn_does_not_come_is_not_refused_for_that(server, certs, ctl, monkeypatch):  # noqa: F811
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1]
    monkeypatch.setattr(dbcert, "TURN_S", .2, raising=False)
    for _ in range(dbcert.AT_ONCE):
        ctl._slots.acquire()
    with pytest.raises(sqlexec.SQLError, match="차례가 오지 않"):
        _soon(srv, 2)
    assert ctl.view()[0]["state"] == "ok" and not [x for x in ctl.events() if x[0] == "bad"]
    ctl._slots.release()
    sign_in(srv)
    assert ctl.view()[0]["fingerprint"] == certs[1][1]


def test_what_is_found_out_about_a_forgotten_service_is_not_kept(server, certs, ctl):  # noqa: F811
    srv = server(certs[0][0])
    ctl._row(*srv.at)                                   # registers it
    ctl._row = dbcert.Trust._row.__get__(ctl)
    ctl.ssh.answer = SSHError("auth", "OLD REASON")
    _slow(ctl, .5)
    t = threading.Thread(target=sign_in, args=(srv,))
    t.start()
    time.sleep(.2)
    ctl.db.execute("DELETE FROM services")
    ctl.db.execute("DELETE FROM server_certs")
    t.join()
    assert ctl.db.all("SELECT * FROM server_certs") == []
    ctl.db.insert("INSERT INTO services(host_id, kind, port, mode, created_at) VALUES (1, 'mariadb', ?, 'managed', 1)", (srv.at[1],))
    asked, ctl.ssh.answer = ctl.ssh.asked, certs[0][1]
    sign_in(srv)
    assert ctl.ssh.asked == asked + 1 and ctl.view()[0]["state"] == "ok"


def test_the_screen_says_when_nobody_could_ask_whether_tls_is_on_now(server, certs, ctl):  # noqa: F811
    srv = server()
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[0][0], SSHError("auth", "SSH 인증 실패")
    ctl.later(dbcert.NO_TLS_S + 1)
    sign_in(srv)
    assert _becomes(ctl, "unread")
    (c,) = ctl.view()
    assert "SSH 인증 실패" in c["text"] and "skip_ssl" not in c["text"]
    ctl.ssh.answer = certs[0][1]
    ctl.later(dbcert.UNREAD_S + 1)
    sign_in(srv)
    assert _becomes(ctl, "ok")


def test_what_ssh_has_found_out_since_the_refusal_is_used(server, certs, ctl):  # noqa: F811
    """SSH needs longer than the heartbeat waits: every one of them asked again, and none got in."""
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1][0], SSHError("unreachable", "연결 불가")
    with pytest.raises(sqlexec.SQLError):
        sign_in(srv)
    ctl.later(dbcert.REFUSED_S + 1)
    ctl.ssh.answer = certs[1][1]
    _slow(ctl, .8)
    with pytest.raises(sqlexec.SQLError, match="확인하는 중"):
        _soon(srv, 1)
    time.sleep(.8)
    asked = ctl.ssh.asked
    _soon(srv, 1)
    assert ctl.ssh.asked == asked and ctl.view()[0]["state"] == "ok"


# ---- jobs -------------------------------------------------------------------------------------------------------------------

def test_a_statement_that_reads_is_never_answered_with_nothing():
    """An empty answer ended the job with an IndexError, or looked like a table that is not there."""
    ctx = SimpleNamespace(log=lambda *_: None)
    for sql in ("CHECKSUM TABLE a.b", " select 1", "SHOW TABLES", ("SELECT %s", ("x",))):
        with pytest.raises(replication.StepFailed, match="SSH로 대신 실행하지 않습니다"):
            asyncio.run(replication._admin_over_ssh(ctx, {"host_name": "db-01"}, ["SET @a=1", sql]))


def test_how_the_client_is_started():
    """The copy of an account arrives as it was, a name in Korean included. Seen with the client of 11.8.10."""
    flags = replication.SOCKET.split()
    assert {"--binary-mode", "--local-infile=0", "--default-character-set=utf8mb4", "--host=localhost", "--protocol=socket"} <= set(flags)


@pytest.mark.parametrize("channel", [True, False])
def test_without_ssh_only_a_replica_that_has_the_account_already_changes_its_source(monkeypatch, channel):
    sent = []

    async def admin(ctx, m, sts, **_):
        if any("MASTER_PASSWORD" in s for s in sts if isinstance(s, str)):
            raise SSHError("unreachable", "연결 불가")
        sent.append(sts)

    async def status(ctx, m, *_):
        return {"channels": [{}] if channel else [], "io": "Yes", "sql": "Yes", "ssl": "Yes", "ssl_verify": "Yes", "server_id": 2, "read_only": 1, "gtid_binlog_pos": "", "gtid_slave_pos": "", "sbm": 0}

    async def guard(*_):
        pass
    monkeypatch.setattr(replication, "admin", admin)
    monkeypatch.setattr(replication, "node_status", status)
    monkeypatch.setattr(replication, "wait_threads", status)
    monkeypatch.setattr(replication.signins, "guard", guard)
    ctx = SimpleNamespace(log=lambda *_: None, redact=lambda *_: None, secrets=SimpleNamespace(get=lambda _: "pw"))
    go = replication.point_to(ctx, {"host_name": "db-02"}, {"cluster_id": 1, "address": "192.0.2.1", "port": 3306}, slave_pos=None)
    if channel:
        asyncio.run(go)
        assert len(sent) == 1 and "MASTER_USER" not in str(sent)
    else:
        with pytest.raises(replication.StepFailed, match="안전하게 보낼 길이 없습니다") as e:
            asyncio.run(go)
        assert "SSH" in e.value.hint and not sent


def test_hashes_of_passwords_go_over_ssh_too(server, ctl, monkeypatch):  # noqa: F811
    """Whoever has the hash of a native password and sees one sign-in can sign in as that account."""
    srv, said = server(), []

    class Shell:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def run(self, command, *, input, **_):
            assert command.endswith(replication.SOCKET) or "sql_log_bin" not in input
            said.append(input)
            return CommandResult(command, 0, "", "", 0)

    async def connect(host):
        return Shell()
    held = {}
    secrets = SimpleNamespace(exists=held.__contains__, get=lambda r: held.get(r, PW), put=lambda r, kind, v: held.__setitem__(r, v))
    ctx = SimpleNamespace(log=lambda *_: None, redact=lambda *_: None, db=ctl.db, secrets=secrets, engine=SimpleNamespace(ssh=SimpleNamespace(connect=connect)))
    m = {"id": 1, "host_id": 1, "host_name": "db-01", "address": srv.at[0], "port": srv.at[1], "admin_secret_ref": "a", "desired": {}}
    asyncio.run(replication.ensure_repl_accounts(ctx, 1, [m, {**m, "id": 2, "host_name": "db-02"}]))
    asyncio.run(proxy_jobs.ensure_backend_accounts(ctx, 1, {}, [m], ["192.0.2.9"]))
    assert len(said) >= 2 and all("IDENTIFIED BY PASSWORD '*" in x and x.startswith("SET SESSION sql_log_bin=0;") for x in said)
    assert not [x for x in srv.heard if b"IDENTIFIED" in x or b"'*" in x]
