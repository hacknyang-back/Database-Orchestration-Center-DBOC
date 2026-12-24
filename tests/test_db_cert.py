"""Who answers on the SQL port. A server that DBOC cannot verify never gets a password in the clear, whatever it asks for, and one that shows another
certificate than its own server confirms over SSH gets nothing at all. Real sockets and TLS with a stand-in server; SSH is a function."""
import contextlib
import datetime
import socket
import sqlite3
import ssl
import struct
import threading
import time

import pytest

from dboc import dbcert, sqlexec, sqlwire
from dboc.db import Database
from dboc.proxysql import jobs as proxy_jobs
from dboc.ssh import CommandResult, SSHError
from fakes import lab  # noqa: F401

PW = "NotARealPassword-0123456789"
CLEAR = ["mysql_clear_password", "dialog", "sha256_password", "caching_sha2_password", "mysql_old_password", "something_new"]


def packet(body, n):
    return struct.pack("<I", len(body))[:3] + bytes([n % 256]) + body


@pytest.fixture(scope="module")
def certs(tmp_path_factory):
    """Two servers: (TLS settings, fingerprint)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    out = []
    for i in range(2):
        key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "MariaDB Server")])
        now = datetime.datetime(2026, 1, 1)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1 + i)
                .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=36500)).sign(key, hashes.SHA256()))
        f = tmp_path_factory.mktemp("tls") / "both.pem"
        f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(f)
        out.append((ctx, ":".join(f"{b:02X}" for b in cert.fingerprint(hashes.SHA256()))))
    return out


class Server:
    """first: the sign-in it names in its greeting. then: the one it asks for after that. Everything it hears is in `heard`."""
    def __init__(self, tls=None, first="mysql_native_password", then=None):
        self.tls, self.first, self.then, self.heard, self.signed_in, self.met = tls, first, then, [], 0, 0
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.at = self.srv.getsockname()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                s, _ = self.srv.accept()
                threading.Thread(target=self._one, args=(s,), daemon=True).start()

    def _one(self, s):
        self.met += 1

        def read():
            head = b""
            while len(head) < 4:
                head += s.recv(4 - len(head)) or self._gone()
            body = b""
            while len(body) < int.from_bytes(head[:3], "little"):
                body += s.recv(int.from_bytes(head[:3], "little") - len(body)) or self._gone()
            self.heard.append(body)
            return body, head[3] + 1
        with contextlib.suppress(OSError):
            s.settimeout(3)
            s.sendall(packet(b"\x0a11.8.10-MariaDB\0" + struct.pack("<I", 7) + b"a" * 8 + b"\0" + struct.pack("<HBHH", 0xFFFF if self.tls else 0xF7FF, 45, 2, 0x81FF)
                             + bytes([21]) + bytes(10) + b"b" * 12 + b"\0" + self.first.encode() + b"\0", 0))
            _, n = read()
            if self.tls and len(self.heard[-1]) == 32:
                s = self.tls.wrap_socket(s, server_side=True)
                _, n = read()
            if self.then:
                s.sendall(packet(b"\xfe" + self.then.encode() + b"\0" + (b"\4Password: " if self.then == "dialog" else b"c" * 20 + b"\0"), n))
                _, n = read()
                if self.then == "caching_sha2_password":
                    s.sendall(packet(b"\1\4", n))                   # "the whole password, please"
                    _, n = read()
            s.sendall(packet(b"\0\0\0\2\0\0\0", n))
            self.signed_in += 1
            while read()[0][:1] == b"\3":
                s.sendall(packet(b"\0\0\0\2\0\0\0", 1))
        s.close()

    @staticmethod
    def _gone():
        raise OSError

    @property
    def got_password(self):
        return any(PW.encode() in x for x in self.heard)


@pytest.fixture
def server():
    made = []

    def make(*a, **k):
        made.append(Server(*a, **k))
        return made[-1]
    yield make
    for m in made:
        m.srv.shutdown(socket.SHUT_RDWR)        # close() alone leaves the thread in accept()
        m.srv.close()


class Ssh:
    """What the server says over SSH: answer is a fingerprint, '' (no TLS), or an exception."""
    def __init__(self):
        self.answer, self.asked = "", 0

    async def connect(self, host):
        self.asked += 1
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def run(self, command, **_):
        return CommandResult(command, 0, f"sha256 Fingerprint={self.answer}\n" if self.answer else "no-tls\n", "", 0)


@pytest.fixture
def ctl(tmp_path, monkeypatch):
    """A Controller that knows one server at 127.0.0.1."""
    db = Database(tmp_path / "c.sqlite3")
    db.insert("INSERT INTO hosts(name, address, ssh_user, created_at) VALUES ('db-01', '127.0.0.1', 'dboc', 1)")
    t = dbcert.Trust(db, None)
    t.ssh = Ssh()
    t.ssh_connect = t.ssh.connect
    monkeypatch.setattr(sqlwire, "trust", t)
    clock = [time.time()]
    monkeypatch.setattr(dbcert, "time", type("T", (), {"time": staticmethod(lambda: clock[0]), "monotonic": staticmethod(time.monotonic)}))
    t.later = lambda s: clock.__setitem__(0, clock[0] + s)
    t.view = lambda: dbcert.view(db, 1)
    row = t._row

    def registered(address, port):          # each stand-in server has a port of its own
        if not db.one("SELECT 1 AS x FROM services UNION SELECT 1 FROM proxy_instances"):
            db.insert("INSERT INTO services(host_id, kind, port, mode, created_at) VALUES (1, 'mariadb', ?, 'managed', 1)", (port,))
        return row(address, port)
    t._row = registered
    t.events = lambda: [(e["severity"], e["title"], e["detail"]) for e in db.all("SELECT * FROM events ORDER BY id")]
    yield t
    db._conn.close()


def sign_in(srv, user="dboc_admin", sql="SELECT 1"):
    return sqlexec._session(*srv.at, user, PW, [sql], 3)


# ---- the password in the clear ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("tls", [False, True], ids=["plain", "tls"])
@pytest.mark.parametrize("first, then", [(None, x) for x in CLEAR] + [("sha256_password", None), ("caching_sha2_password", None), ("sha256_password", "sha256_password")])
@pytest.mark.parametrize("user", ["dboc_admin", "observer"])
def test_an_unverified_server_never_gets_the_password(server, certs, tls, first, then, user):
    srv = server(certs[0][0] if tls else None, first or "mysql_native_password", then)
    for path in (lambda: sign_in(srv, user), lambda: sqlexec.read_only(*srv.at, user, PW, "SELECT 1"), lambda: proxy_jobs._conn(*srv.at, user, PW),
                 lambda: sqlexec._guarded_write(*srv.at, user, PW, "DELETE FROM t", 2, 10, None, None), lambda: sqlexec._query(*srv.at, user, PW, "SELECT 1", None, None, 2, 10)):
        with contextlib.suppress(Exception):
            path()
    assert srv.heard and not srv.got_password
    if then:
        with pytest.raises(sqlexec.SQLError, match="비밀번호를 그대로 보내라고 요구해.*할 일") as e:
            sign_in(srv, user)
        assert e.value.code == sqlwire.UNTRUSTED and PW not in str(e.value)


def test_an_account_of_dboc_never_shows_its_password_and_an_observer_only_to_a_verified_server(server, certs, ctl):
    """While MariaDB is down, somebody else on the same machine can listen on its port and be 'confirmed'. The accounts DBOC makes need no such sign-in."""
    srv = server(certs[0][0], then="mysql_clear_password")
    ctl.ssh.answer = certs[0][1]
    with pytest.raises(sqlexec.SQLError, match="요구해"):
        sign_in(srv)
    assert not srv.got_password
    sign_in(srv, "observer")            # an imported server with PAM goes on working
    assert srv.got_password


# ---- the certificate ----------------------------------------------------------------------------------------------------

def test_the_certificate_is_read_over_ssh_once_and_then_pinned(server, certs, ctl):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    for _ in range(3):
        sign_in(srv)
    assert ctl.ssh.asked == 1 and srv.signed_in == 3
    assert [(c["state"], c["fingerprint"]) for c in ctl.view()] == [("ok", certs[0][1])]


def test_a_new_certificate_after_a_restart_is_taken_when_ssh_confirms_it_and_the_screen_says_so(server, certs, ctl):
    a, b = server(certs[0][0]), certs[1]
    ctl.ssh.answer = certs[0][1]
    sign_in(a)
    a.tls, ctl.ssh.answer = b[0], b[1]
    sign_in(a)
    (c,), (e,) = ctl.view(), ctl.events()
    assert (c["state"], c["fingerprint"], c["previous"]) == ("ok", b[1], certs[0][1]) and ctl.ssh.asked == 2
    assert e[0] == "info" and certs[0][1] in e[2] and b[1] in e[2] and "확인하세요" in e[2]
    assert ctl.db.one("SELECT count(*) n FROM audit_log WHERE action='db-cert.changed'")["n"] == 1


@pytest.mark.parametrize("stranger", ["other certificate", "no TLS"])
@pytest.mark.parametrize("before", ["pinned", "first contact"])
def test_somebody_else_in_the_place_of_the_server_learns_nothing(server, certs, ctl, stranger, before):
    ctl.ssh.answer = certs[0][1]
    srv = server(certs[0][0])
    if before == "pinned":
        sign_in(srv)
    srv.heard.clear()
    srv.tls, met = (certs[1][0] if stranger == "other certificate" else None), srv.met
    with pytest.raises(sqlexec.SQLError, match="다른 서버나 중간에 낀.*할 일") as e:
        sign_in(srv)
    assert e.value.code == sqlwire.UNTRUSTED
    assert not [x for x in srv.heard if len(x) != 32 and x != b"\1"], "nothing but the wish for TLS: no account, no password"
    (c,) = ctl.view()
    assert (c["state"], c["level"], c["fingerprint"]) == ("refused", "bad", certs[0][1]) and "할 일" in c["text"]
    assert ctl.events()[-1][0] == "bad"
    # left alone for a while: MariaDB blocks an address after too many broken sign-ins
    asked, met = ctl.ssh.asked, srv.met
    for _ in range(5):
        with pytest.raises(sqlexec.SQLError):
            sign_in(srv)
    assert (ctl.ssh.asked, srv.met) == (asked, met)
    # the right one is back
    srv.tls = certs[0][0]
    ctl.later(dbcert.REFUSED_S + 1)
    sign_in(srv)
    assert ctl.view()[0]["state"] == "ok" and ctl.events()[-1][0] == "good"


def test_a_new_certificate_that_ssh_cannot_confirm_is_refused_until_it_can(server, certs, ctl):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1][0], SSHError("unreachable", "10.0.0.1:22 연결 불가")
    with pytest.raises(sqlexec.SQLError, match="연결 불가.*할 일: 이 서버의 SSH 연결을 고치세요"):
        sign_in(srv)
    met = srv.met
    ctl.later(dbcert.REFUSED_S + 1)
    with pytest.raises(sqlexec.SQLError):
        sign_in(srv)
    assert srv.met == met and srv.signed_in == 1 and len(ctl.events()) == 1, "asked over SSH again, the SQL port was left alone, one event"
    ctl.ssh.answer = certs[1][1]
    ctl.later(dbcert.REFUSED_S + 1)
    sign_in(srv)
    assert ctl.view()[0]["state"] == "ok"


# ---- nobody is cut off by the update ------------------------------------------------------------------------------------

def test_a_server_without_tls_still_works_and_the_screen_warns(server, ctl):
    srv = server()
    for _ in range(3):
        sign_in(srv)
    (c,) = ctl.view()
    assert srv.signed_in == 3 and ctl.ssh.asked == 1 and (c["state"], c["level"]) == ("no-tls", "warn") and "할 일" in c["text"]
    assert ctl.events()[0][0] == "warn"


@pytest.mark.parametrize("tls", [False, True])
def test_a_server_that_ssh_cannot_reach_still_works_and_the_screen_warns(server, certs, ctl, tls):
    srv = server(certs[0][0] if tls else None)
    ctl.ssh.answer = SSHError("auth", "SSH 인증 실패")
    for _ in range(3):
        sign_in(srv)
    (c,) = ctl.view()
    assert srv.signed_in == 3 and ctl.ssh.asked == 1 and (c["state"], c["level"]) == ("unread", "warn") and "SSH 인증 실패" in c["text"] and "할 일" in c["text"]
    ctl.ssh.answer = certs[0][1] if tls else ""
    ctl.later(dbcert.UNREAD_S + 1)
    sign_in(srv)                # does not wait for it
    for _ in range(100):
        if ctl.view()[0]["state"] != "unread":
            break
        time.sleep(.02)
    assert ctl.view()[0]["state"] == ("ok" if tls else "no-tls")


def test_tls_that_is_switched_on_later_is_noticed_and_one_that_is_switched_off_is_said(server, certs, ctl):
    srv = server()
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[0][0], certs[0][1]
    ctl.later(dbcert.NO_TLS_S + 1)
    sign_in(srv)
    for _ in range(100):
        if ctl.view()[0]["state"] == "ok":
            break
        time.sleep(.02)
    assert ctl.view()[0]["state"] == "ok"
    srv.tls, ctl.ssh.answer = None, ""
    sign_in(srv)
    assert ctl.view()[0]["state"] == "no-tls" and ctl.events()[-1][0] == "warn" and "전에는 있었습니다" in ctl.events()[-1][2]


def test_many_connections_at_once_ask_one_time(server, certs, ctl):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    ts = [threading.Thread(target=sign_in, args=(srv,)) for _ in range(8)]
    [t.start() for t in ts], [t.join() for t in ts]
    assert srv.signed_in == 8 and ctl.ssh.asked == 1


def test_a_full_disk_does_not_cut_off_a_server_that_ssh_confirms(server, certs, ctl, monkeypatch):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    real = ctl.db.execute

    def full(sql, *a):
        if sql.startswith("INSERT"):
            raise sqlite3.OperationalError("database or disk is full")
        return real(sql, *a)
    monkeypatch.setattr(ctl.db, "execute", full)
    sign_in(srv)
    assert srv.signed_in == 1


def test_a_slow_ssh_does_not_hold_a_connection_past_its_time(server, certs, ctl):
    srv = server(certs[0][0])

    async def never(host):
        import asyncio
        await asyncio.sleep(60)
    ctl.ssh_connect = never
    t0 = time.monotonic()
    sqlexec._session(*srv.at, "dboc_monitor", PW, ["SELECT 1"], 3, time.monotonic() + 2)
    assert time.monotonic() - t0 < 4


def test_what_the_server_prints_is_only_taken_when_it_is_a_fingerprint(ctl):
    r = ctl._row("127.0.0.1", 3306)
    for text in ("", "no-openssl", "unread 10.0.0.1: connect:errno=111", "sha256 Fingerprint=AB:CD", "bash: openssl: command not found"):
        async def run(host, text=text):
            s = Ssh()

            async def out(command, **_):
                return CommandResult(command, 0, text, "", 0)
            s.run = out
            return s
        ctl.ssh_connect = run
        with pytest.raises(dbcert.Unread):
            ctl._read(r, 5)


# ---- passwords inside statements ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("sql", ["CHANGE MASTER TO MASTER_HOST='192.0.2.1', MASTER_PASSWORD='x'",
                                 "CREATE USER clerk IDENTIFIED BY 'x'", "alter user clerk identified  by 'x'", "SET PASSWORD FOR clerk = PASSWORD('x')",
                                 "CREATE USER clerk IDENTIFIED VIA ed25519 USING PASSWORD('x')", "CREATE SERVER s FOREIGN DATA WRAPPER mysql OPTIONS (USER 'u', PASSWORD 'x')",
                                 ("UPDATE global_variables SET variable_value=%s WHERE variable_name='mysql-monitor_password'", ("x",))])
def test_a_statement_with_a_password_is_not_sent_to_an_unverified_server(server, certs, ctl, sql):
    srv = server(certs[0][0])
    ctl.ssh.answer = SSHError("auth", "no")
    with pytest.raises(sqlexec.PasswordKept):
        sqlexec._session(*srv.at, "dboc_admin", PW, ["STOP ALL SLAVES", sql], 3)
    assert not [x for x in srv.heard if b"STOP ALL" in x or b"PASSWORD" in x.upper()[:200] and x[:1] == b"\3"], "none of them, not only the last"
    text = sql if isinstance(sql, str) else sql[0] % "'x'"
    for hold in (True, False):
        with pytest.raises(sqlexec.PasswordKept, match="보내지 않았습니다.*할 일"):         # not ResultUnknown: "it may have been applied"
            sqlexec._query(*srv.at, "dboc_admin", PW, text, None, None, 3, 10, hold=hold)
    with pytest.raises(sqlexec.SQLError, match="보내지 않았습니다"):
        sqlexec.read_only(*srv.at, "dboc_admin", PW, text)
    assert not [x for x in srv.heard if x[:1] == b"\3" and sqlwire.carries_password(x)]


@pytest.mark.parametrize("sql", [
    "CREATE USER c IDENTIFIED BY'pw'", 'CREATE USER c IDENTIFIED BY"pw"', "GRANT SELECT ON *.* TO c IDENTIFIED BY'pw'", "CREATE USER c IDENTIFIED/**/BY 'pw'",
    "CREATE USER c IDENTIFIED BY/**/'pw'", "CREATE USER c /*!50000 IDENTIFIED BY 'pw' */", "SET PASSWORD FOR c = PASSWORD/**/('pw')", "SELECT OLD_PASSWORD('pw')",
    "SET PASSWORD FOR c = 'pw'", "SET PASSWORD FOR 'c'@'192.0.2.%' = 'pw'", "SET PASSWORD='pw'", "SET GLOBAL wsrep_sst_auth='u:pw'", "SET GLOBAL wsrep_sst_auth = \"u:pw\"",
    "CREATE TABLE f (a int) ENGINE=FEDERATED CONNECTION='mysql://u:pw@192.0.2.9/d/t'", "EXECUTE IMMEDIATE 'ALTER USER c IDENTIFIED BY \"pw\"'",
    "ALTER USER c IDENTIFIED BY 'it\\'s'", "CHANGE MASTER TO master_password = 'pw'", "CHANGE MASTER TO MASTER_PASSWORD=%s", "ALTER USER a IDENTIFIED BY PASSWORD '*0123456789012345678901234567890123456789', b IDENTIFIED BY 'pw'",
    "UPDATE members SET password='pw'", "SET admin-admin_credentials='a:pw'", "CREATE USER c IDENTIFIED BY PASSWORD 'pw'"])
def test_a_password_is_found_however_it_is_written(sql):
    assert sqlwire.carries_password(sql) and sqlwire.carries_password(sql.encode()) and sqlwire.carries_password("  " + sql.lower())


def test_a_long_statement_is_looked_through_quickly():
    t0 = time.monotonic()
    for part in ("PASSWORD FOR ", "PASSWORD = ", "PASSWORD(", "'password' ", "IDENTIFIED ", "'\"password\"' ", "passw://a:"):
        sqlwire.carries_password("SET " + part * (2 ** 20 // len(part)))
    assert time.monotonic() - t0 < 40


def test_a_hash_is_not_a_password_and_the_ordinary_statements_go_through(server, ctl):
    srv = server()
    for sql in ("CREATE USER 'a'@'b' IDENTIFIED BY PASSWORD '*0123456789012345678901234567890123456789'", "CREATE USER 'mysql'@'localhost' IDENTIFIED VIA unix_socket",
                "ALTER USER a IDENTIFIED BY  PASSWORD '*0123456789012345678901234567890123456789'", "SET PASSWORD FOR a = '*0123456789012345678901234567890123456789'",
                "CREATE TABLE m (id INT, password VARCHAR(80), KEY password (password))", "INSERT INTO m (id, password) SELECT 1, 2", "SHOW VARIABLES LIKE '%password%'",
                "SET GLOBAL strict_password_validation=OFF", "SELECT 'http://192.0.2.1/a'",
                "SELECT password FROM members", "UPDATE t SET options = (1)"):
        assert not sqlwire.carries_password(sql)
        sqlexec._session(*srv.at, "dboc_admin", PW, [sql], 3)


def test_replication_of_a_server_without_tls_gets_its_password_over_ssh(lab):  # noqa: F811
    lab.cluster()
    for n in lab.n.values():
        n.tls = False
    lab.w.trace.clear()
    j = lab.switchover()
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.w.writers() == ["db-02"] == [lab.primary()]
    sent = [t for _, t, *_ in lab.w.trace if "MASTER_PASSWORD" in t]
    assert sent and all(t.startswith("ssh: ") for t in sent) and "synthetic-repl" not in j["log"]


def test_a_restart_by_dboc_goes_on_with_the_new_certificate(lab):  # noqa: F811
    lab.cluster()
    before = lab.svc.db.one("SELECT fingerprint f FROM server_certs WHERE host_id=?", (lab.hid["db-02"],))["f"]
    j = lab.go("service-control", service_id=lab.sid["db-02"], host_id=lab.hid["db-02"], action="restart")
    assert j["status"] == "succeeded", (j["error"], j["log"])
    assert lab.svc.db.one("SELECT fingerprint f FROM server_certs WHERE host_id=?", (lab.hid["db-02"],))["f"] == lab.n["db-02"].cert != before
    assert lab.events("DB 접속 인증서가 바뀜") and lab.alerts() == []


def test_a_primary_with_an_unknown_certificate_still_counts_as_running(lab):  # noqa: F811
    """It started again while SSH was away: DBOC does not go in, but that is no reason to promote another one."""
    lab.cluster()
    prim = lab.n["db-01"]
    prim.restart()
    prim.ssh_up = False
    lab.collect()
    h = lab.api("GET", f"/api/hosts/{lab.hid['db-01']}").json()
    assert h["db_certs"][0]["state"] == "refused" and "할 일" in h["db_certs"][0]["text"]
    assert "인증서" in lab.svc.db.one("SELECT json_extract(observed_json, '$.sql_error') e FROM services WHERE id=?", (lab.sid["db-01"],))["e"]
    for n in ("db-02", "db-03"):
        lab.n[n].channel["blocked"] = True
    r = lab.api("POST", f"/api/clusters/{lab.cid}/failover", {})
    assert r.status_code == 409, r.text
    prim.up = False                     # now it is really down
    r = lab.api("POST", f"/api/clusters/{lab.cid}/failover", {})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("kind", ["switchover", "failover"])
def test_a_replica_that_was_never_verified_and_has_no_ssh_still_follows_the_new_primary(lab, kind):  # noqa: F811
    """Registered before the update, and its SSH is down: it has the account of replication already, so its source can change without the password."""
    lab.cluster(("db-01", "db-02", "db-03", "db-04"))
    lab.svc.db.execute("DELETE FROM server_certs")
    lab.n["db-03"].ssh_up = False
    if kind == "failover":
        lab.n["db-01"].up = False
    lab.collect()
    lab.w.trace.clear()
    j = lab.switchover() if kind == "switchover" else lab.go("failover", cluster_id=lab.cid)
    assert j["status"] == "succeeded", (j["error"], j["log"])
    new = lab.n[lab.primary()]
    assert all(lab.n[n].channel["master"] == new.addr for n in ("db-03", "db-04"))
    sent = [str(x) for x in lab.w.trace if "CHANGE MASTER" in str(x)]
    assert any("db-03" in x and "MASTER_PASSWORD" not in x for x in sent), sent


def test_one_question_leaves_time_for_the_connection(server, certs, ctl):
    """Every place is taken for a while, and then SSH hangs."""
    srv = server(certs[0][0])

    async def never(host):
        import asyncio
        await asyncio.sleep(60)
    ctl.ssh_connect = never
    for _ in range(dbcert.AT_ONCE):
        ctl._slots.acquire()
    threading.Timer(1.4, ctl._slots.release).start()
    t0 = time.monotonic()
    sqlexec._session(*srv.at, "dboc_monitor", PW, ["SELECT 1"], 3, t0 + 3)
    assert time.monotonic() - t0 < 2.5


def test_a_heartbeat_does_not_wait_for_a_server_that_is_asked_about(lab, monkeypatch):  # noqa: F811
    from dboc import collector
    seen = []

    async def query(*a, until=None, **k):
        seen.append(until - time.monotonic())
    lab.cluster()
    monkeypatch.setattr(collector, "query", query)
    lab.run(lab.svc.collector.write_heartbeats())
    assert seen and all(0 < x <= collector.HB_S for x in seen)


def test_the_warning_goes_when_the_certificate_fits_whatever_the_sign_in_says(server, certs, ctl, monkeypatch):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls, ctl.ssh.answer = certs[1][0], SSHError("unreachable", "연결 불가")
    with pytest.raises(sqlexec.SQLError):
        sign_in(srv)
    ctl.ssh.answer = certs[1][1]
    ctl.later(dbcert.REFUSED_S + 1)
    srv.then = "mysql_clear_password"           # the certificate is right, the sign-in still fails
    asked = ctl.ssh.asked
    for _ in range(4):
        with pytest.raises(sqlexec.SQLError, match="요구해"):
            sign_in(srv)
    assert ctl.ssh.asked == asked + 1 and ctl.view()[0]["state"] == "ok"


def test_the_text_says_what_is_wrong_and_not_always_ssh(server, certs, ctl):
    srv = server(certs[0][0])
    ctl.ssh.answer = certs[0][1]
    sign_in(srv)
    srv.tls = certs[1][0]

    async def run(command, **_):
        return CommandResult(command, 0, "unread 127.0.0.1: connect:errno=111\n", "", 0)
    ctl.ssh.run = run
    with pytest.raises(sqlexec.SQLError, match="errno=111.*DB 서비스가 실행 중") as e:
        sign_in(srv)
    assert "SSH 연결을 고치세요" not in str(e.value)
    ctl.db.execute("DELETE FROM services")
    ctl.db.insert("INSERT INTO clusters(id, name, topology, origin, mode, automation_level, created_at) VALUES (1, 'c', 'replication', 'deployed', 'managed', 'L1', 1)")
    ctl.db.insert("INSERT INTO proxy_layers(id, cluster_id, name, desired_json, created_at) VALUES (1, 1, 'p', '{}', 1)")
    ctl.db.insert("INSERT INTO proxy_instances(layer_id, host_id, port, admin_port, created_at) VALUES (1, 1, ?, 1, 1)", (srv.at[1],))
    assert "ProxySQL 점검" in ctl.view()[0]["text"]
    ctl.db.execute("UPDATE server_certs SET fingerprint='', error=NULL")
    assert "mysql-have_ssl" in ctl.view()[0]["text"] and "skip_ssl" not in ctl.view()[0]["text"]


def test_nothing_is_said_about_a_service_that_is_not_registered(ctl):
    """An answer that comes after the service was unregistered, or an import that failed."""
    r = ctl._row("127.0.0.1", 3306)
    ctl._refuse(r, "why")
    assert len(ctl.view()) == 1
    ctl.db.execute("DELETE FROM services")
    assert ctl.view() == []


def test_every_connection_of_the_product_goes_through_dial():
    import pathlib
    import re
    for f in pathlib.Path(sqlwire.__file__).parent.rglob("*.py"):
        if f.name != "sqlwire.py":
            assert not re.search(r"\bWire\(|pymysql\.connect|Connection\(host", f.read_text()), f
