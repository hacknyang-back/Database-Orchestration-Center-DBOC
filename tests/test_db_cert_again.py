"""More about the certificate check: connections with little time, which statements carry a password, and jobs on a server that is not verified.
The stand-ins are those of test_db_cert.py."""
import asyncio
import re
import sqlite3
import threading
import time
import unicodedata
from types import SimpleNamespace

import pytest

from dboc import dbcert, sqlexec, sqlwire
from dboc.mariadb import replication
from dboc.ssh import CommandResult, SSHError
from test_db_cert import PW, certs, ctl, server, sign_in  # noqa: F401

# ---- what a person typed: refused for the word alone ------------------------------------------------------------------------
# Reviews of this check found, one after the other, what each finer rule let through or held up. All of it stays here.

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
    "written so that the word is not whole": "SET @s='ALTER USER u IDENT\\ified BY \"x\"'\nUPDATE t SET " + unicodedata.normalize("NFD", "비밀번호") + "='x'",
}


@pytest.mark.parametrize("sql", [s for part in FOUND.values() for s in part.strip().split("\n")])
def test_a_typed_statement_with_a_word_for_a_password_or_an_address_with_a_sign_in_is_refused(sql):
    assert all(map(sqlwire.password_in, (sql, sql.lower(), sql.upper(), sql.encode())))


@pytest.mark.parametrize("sql", [
    "SELECT * FROM t", "SELECT User, Host FROM mysql.user", "UPDATE users SET name='kim' WHERE id=3", "INSERT INTO pages(body) VALUES('https://example.com/a')", "SHOW GRANTS",
    "SELECT * FROM books WHERE author='kim' AND author_id=3", "SELECT * FROM t WHERE mail='a@example.com'", "SELECT 'a@example.com https://example.com'", "SHOW ALL REPLICAS STATUS",
    "CREATE TABLE credits (id INT)", "INSERT INTO servers VALUES(1,'web-01')", "SELECT VERSION(), @@hostname, @@server_id, @@gtid_binlog_pos, NOW(6)"])
def test_ordinary_statements_go_through(sql):
    assert sqlwire.password_in(sql) is None


def test_no_statement_holds_the_controller_up():
    """The third review: SELECT password_at_at_at…x, 20 thousand characters, took seven seconds, and nothing else runs meanwhile."""
    parts = ("_at", "password", "pas", "cred", "auth", "author", "://", "://a:", ":", "@", "mysql", "mysql ", "mysql . ", "mysql.`", "\\", "'", "/*", "비", "비밀", "\u0301\u0316", "ﷺ", " ", "IDENTIFIED BY ",
             "IDENTIFIED BY PASSWORD '*", "0", "p", "s")
    for own in (False, True):
        for part in parts:
            for head, tail in (("", ""), ("SELECT ", "x"), ("SELECT password", "x"), ("UPDATE t SET a=", "\n")):
                sql = head + part * (300_000 // len(part)) + tail
                t0 = time.process_time()
                sqlwire.password_in(sql, own)
                assert time.process_time() - t0 < 1, (own, part, head)


@pytest.mark.parametrize("sql", ["SELECT id, password FROM users", "UPDATE t SET dbpass='geheim'"])
def test_the_console_sends_nothing_of_it_and_says_why_and_what_to_do(server, certs, ctl, sql):  # noqa: F811
    srv = server(certs[0][0])
    ctl.ssh.answer = SSHError("auth", "no")
    for run in (lambda: sqlexec.read_only(*srv.at, "dboc_admin", PW, sql), lambda: sqlexec._guarded_write(*srv.at, "dboc_admin", PW, sql, 3, 10, None, None)):
        srv.heard.clear()
        with pytest.raises(sqlexec.PasswordKept, match="보내지 않았습니다.*걸린 말: pass.*가짜 서버.*할 일: 서버 화면의 'DB 접속 인증서'.*SSH"):
            run()
        assert not [x for x in srv.heard if x[:1] == b"\3" and re.search(rb"@@read_only|START TRANS|users|dbpass", x)]
    ctl.ssh.answer = certs[0][1]
    ctl.later(dbcert.UNREAD_S + 1)
    sign_in(srv)
    assert _becomes(ctl, "ok")
    sqlexec._query(*srv.at, "dboc_admin", PW, sql, None, None, 3, 10)              # verified: it may


def test_a_connection_that_says_nothing_about_itself_counts_as_typed(server, ctl):  # noqa: F811
    c = sqlwire.dial(host=server().at[0], port=server().at[1], user="dboc_admin", password=PW, connect_timeout=3, read_timeout=3)
    with pytest.raises(sqlwire.PasswordKept):
        c.cursor().execute("SELECT password FROM users")
    c.close()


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
