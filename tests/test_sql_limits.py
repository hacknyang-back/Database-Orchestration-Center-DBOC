"""What a server can make the Controller wait for and hold. A stand-in server speaks the protocol and never stops sending, or sends a byte now and then:
a limit on silence sees neither. Every wait here ends by itself after a few seconds, so that a missing limit fails and does not hang."""
import contextlib
import datetime
import re
import socket
import ssl
import struct
import threading
import time

import pytest

from dboc import sqlexec

pytestmark = pytest.mark.usefixtures("verified")
HELLO = b"\x0a5.5.5-stand-in\0" + struct.pack("<I", 7) + b"a" * 8 + b"\0" + struct.pack("<HBHH", 0xF7FF, 45, 2, 0x81FF) + bytes([21]) + bytes(10) + b"b" * 12 + b"\0mysql_native_password\0"
TLS_HELLO = HELLO.replace(struct.pack("<HBHH", 0xF7FF, 45, 2, 0x81FF), struct.pack("<HBHH", 0xFFFF, 45, 2, 0x81FF))       # offers TLS
OK, END = b"\0\0\0\2\0\0\0", b"\xfe\0\0\2\0"
COLUMN = b"\3def\0\0\0\1c\0\x0c" + struct.pack("<HIBHB", 45, 100, 253, 0, 0) + b"\0\0"
SECONDS = 6         # how long the server goes on
MIB = 2 ** 20


def packets(bodies, first=1):
    return b"".join(struct.pack("<I", len(b))[:3] + bytes([n % 256]) + b for n, b in enumerate(bodies, first))


def result(*rows, cols=1):
    return packets([b"\xfc" + struct.pack("<H", cols), *[COLUMN] * cols, END, *rows, END])


class Server:
    """answers: beginning of a statement -> bytes, or a function(server, socket) that sends them; 'hello' is the sign-in. Counts what it could send."""
    def __init__(self, answers, tls=None):
        self.answers, self.tls, self.sent, self.heard, self.until = answers, tls, 0, [], time.monotonic() + SECONDS
        self.srv = socket.create_server(("127.0.0.1", 0))
        self.at = self.srv.getsockname()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                s, _ = self.srv.accept()
                threading.Thread(target=self._one, args=(s,), daemon=True).start()

    def send(self, s, data):
        if time.monotonic() > self.until:
            raise OSError("enough")
        s.sendall(data)
        self.sent += len(data)

    def drip(self, s, data, gap=.15):
        for b in data:
            self.send(s, bytes([b]))
            time.sleep(gap)

    def _one(self, s):
        def command():
            head = s.recv(4, socket.MSG_WAITALL) if not self.tls else s.read(4)
            size = int.from_bytes(head[:3], "little")
            body = b""
            while size and len(body) < size:
                body += s.recv(size - len(body)) or b"\1" * size
            return body
        with contextlib.suppress(OSError, struct.error):
            s.settimeout(SECONDS)
            if "hello" in self.answers:
                self.answers["hello"](self, s)
            s.sendall(packets([TLS_HELLO if self.tls else HELLO], 0))
            if self.tls:
                s.recv(36, socket.MSG_WAITALL)
                s = self.tls.wrap_socket(s, server_side=True)
            command()
            s.sendall(packets([OK], 3 if self.tls else 2))
            while (c := command())[:1] == b"\3":
                sql = c[1:].decode()
                self.heard.append(sql)
                a = next((v for k, v in self.answers.items() if sql.startswith(k)), None)
                if a is None and "PROCESSLIST" in sql:
                    a = result(b"\x041000\x0a10.1.1.1:5", cols=2)
                if callable(a):
                    a(self, s)
                else:
                    s.sendall(a or packets([OK]))
        s.close()


@pytest.fixture
def server():
    made = []

    def make(answers, **k):
        made.append(Server(answers, **k))
        return made[-1]
    yield make
    for m in made:
        m.until = 0
        m.srv.shutdown(socket.SHUT_RDWR)         # ends the thread that waits for the next client
        m.srv.close()


@pytest.fixture
def short(monkeypatch):
    for k, v in {"READ_S": 1, "CHECK_S": 1, "GRACE_S": .5}.items():
        monkeypatch.setattr(sqlexec, k, v, raising=False)


def timed(fn, *a, **k):
    t0 = time.monotonic()
    try:
        r = fn(*a, **k)
    except Exception as e:
        r = e
    return r, time.monotonic() - t0


def read(srv):
    return timed(sqlexec.read_only, *srv.at, "u", "p", "SELECT c")


def ask(srv, timeout=.2):
    return timed(sqlexec._query, *srv.at, "u", "p", "SELECT c", None, None, timeout, 1000)


def write(srv, timeout=1):
    return timed(sqlexec._guarded_write, *srv.at, "u", "p", "CALL p()", timeout, 1000, None, None)


ROWS = packets([b"\1", COLUMN, END])
MAY = {"SELECT @@read_only": result(b"\x010"), "SHOW ALL REPLICAS": packets([OK]), "SHOW GRANTS": result(bytes([34]) + b"GRANT ALL PRIVILEGES ON *.* TO `u` ")}


# ---- slowly ----
def slow_rows(srv, s):
    srv.send(s, ROWS)
    srv.drip(s, packets([b"\2xy"] * 200, 4))


@pytest.mark.parametrize("answers", [{"hello": lambda v, s: v.drip(s, packets([HELLO], 0) * 9)}, {"SET SESSION": lambda v, s: v.drip(s, b"\7\0\0\1" + OK * 9)}, {"SELECT c": slow_rows},
                                     {"SELECT c": lambda v, s: v.drip(s, packets([b"\1", COLUMN * 9]))}], ids=["sign-in", "first answer", "rows", "columns"])
@pytest.mark.parametrize("path", [read, ask], ids=["console", "collector and jobs"])
def test_a_server_that_sends_a_byte_now_and_then_does_not_keep_the_thread(server, short, path, answers):
    if path is ask and "SET SESSION" in answers:
        answers = {"SELECT c": answers["SET SESSION"]}
    r, took = path(server(answers))
    assert isinstance(r, sqlexec.SQLError) and r.code in (2003, 2013) and took < 3, (r, took)


@pytest.mark.parametrize("at", ["hello", "SELECT @@read_only", "SHOW ALL REPLICAS", "SHOW GRANTS", "SELECT VARIABLE_VALUE", "SET SESSION"])
def test_everything_before_a_write_has_one_limit_and_the_write_is_not_sent(server, short, at):
    srv = server({**MAY, at: lambda v, s: v.drip(s, packets([HELLO], 0) if at == "hello" else packets([b"\1", b"x" * 200]))})
    r, took = write(srv, 3)
    assert isinstance(r, sqlexec.SQLError) and not isinstance(r, (sqlexec.ResultUnknown, sqlexec.StatementError)) and .9 < took < 2, (r, took)
    assert not [h for h in srv.heard if h.startswith("CALL")]


@pytest.mark.parametrize("at", ["hello", "SELECT VARIABLE_VALUE"])
def test_the_connections_that_cancel_a_write_end_too(server, short, at):
    """They run in threads of their own: nobody waits for them, and nobody would miss that they never come back."""
    first = threading.Event()

    def slowly(v, s):
        if first.is_set():
            v.drip(s, packets([HELLO], 0) if at == "hello" else packets([b"\1", b"x" * 200]))
        elif at != "hello":
            v.send(s, result(b"\x011", b"\x011"))
    before = set(threading.enumerate())
    srv = server({**MAY, "CALL": lambda v, s: first.set() or time.sleep(3), at: slowly})
    r, took = write(srv, .5)
    assert isinstance(r, sqlexec.ResultUnknown) and took < 4, (r, took)
    end = time.monotonic() + 2

    def left():
        return [t for t in set(threading.enumerate()) - before if "kill" in t.name or "end" in t.name]
    while left() and time.monotonic() < end:
        time.sleep(.05)
    assert not left()


def test_each_statement_of_a_session_gets_its_own_time(server):
    """A job works through many statements on one connection; together they may take longer than one."""
    def later(v, s):
        time.sleep(.5)
        v.send(s, result(b"\1x"))
    r, took = timed(sqlexec._session, *server({"SELECT": later}).at, "u", "p", ["SELECT 1"] * 4, .25)
    assert [x.rows for x in r] == [[["x"]]] * 4 and took > 1.9


def test_a_server_that_thinks_for_long_and_then_answers_is_waited_for(server):
    def later(v, s):
        time.sleep(.5)
        v.send(s, ROWS)
        time.sleep(.4)
        v.send(s, packets([b"\1x", END], 4))
    r, _ = ask(server({"SELECT c": later}))         # .6 of silence are allowed
    assert r.rows == [["x"]]


# ---- without end ----
def flood(piece, *before):
    def go(v, s):
        v.send(s, packets(before))
        n = 1 + len(before)
        while True:
            v.send(s, packets([piece] * 64, n))
            n += 64
    return go


FULL = b"\xff\xff\xff"


def one_packet(kind):
    """A packet that goes on in the next one, and the next one."""
    def go(v, s):
        for n in range(10 ** 6):
            v.send(s, FULL + bytes([(n + (kind != b"\x0a")) % 256]) + kind + b"x" * 0xFFFFFE)
    return go


COLUMNS = flood(COLUMN, b"\xfe" + (2 ** 40).to_bytes(8, "little"))


@pytest.mark.parametrize("answers, most", [({"hello": one_packet(b"\x0a")}, 40), ({"SELECT c": COLUMNS}, 8), ({"SELECT c": one_packet(b"\xff")}, 100), ({"SELECT c": one_packet(b"\1")}, 100)],
                         ids=["sign-in", "columns", "error", "packet"])
@pytest.mark.parametrize("path", [read, ask], ids=["console", "collector and jobs"])
def test_an_answer_without_end_does_not_fill_the_memory(server, path, answers, most):
    srv = server(answers)
    r, took = path(srv) if path is read else path(srv, 5)
    assert isinstance(r, sqlexec.SQLError) and srv.sent < most * MIB and took < 5, (r, srv.sent / MIB, took)
    assert re.search("너무 [커큽]|열이 20,000개보다", str(r)), "the reason is told"


def test_rows_without_end_do_not_fill_the_memory_of_the_collector(server):
    """The driver holds a whole result, and a short value costs many times more there than on the wire."""
    srv = server({"SELECT c": flood(b"\2xy", b"\1", COLUMN, END)})
    r, _ = ask(srv, 5)
    assert isinstance(r, sqlexec.SQLError) and r.code == 2013 and srv.sent < 8 * MIB, (r, srv.sent / MIB)


def test_long_names_of_columns_do_not_fill_the_memory_of_a_write(server):
    """Its rows are thrown away, but the driver keeps every column."""
    def names(v, s):
        v.send(s, packets([b"\xfc\x20\x4e"]))
        column = b"\3def\0\0\0\xfd" + (15 * MIB).to_bytes(3, "little") + b"n" * 15 * MIB + b"\0" + COLUMN[-13:]
        for n in range(2, 300):
            v.send(s, packets([column], n))
    srv = server({**MAY, "CALL": names})
    r, _ = write(srv, 5)
    assert isinstance(r, sqlexec.ResultUnknown) and srv.sent < 64 * MIB, (r, srv.sent / MIB)


def test_the_answers_of_one_session_share_their_size_and_can_share_their_time(server):
    """A look of the collector at ProxySQL is eleven statements, and all of their results are kept."""
    big = result(*[b"\xfd" + (MIB).to_bytes(3, "little") + b"x" * MIB] * 9)
    srv = server({"SELECT": big})
    r, _ = timed(sqlexec._session, *srv.at, "u", "p", ["SELECT 1"] * 11, 5)
    assert isinstance(r, sqlexec.SQLError) and r.code == 2013 and len(srv.heard) <= 5, (r, len(srv.heard))

    def later(v, s):
        time.sleep(.4)
        v.send(s, result(b"\1x"))
    r, took = timed(sqlexec._session, *server({"SELECT": later}).at, "u", "p", ["SELECT 1"] * 11, 5, time.monotonic() + 1)
    assert isinstance(r, sqlexec.SQLError) and took < 2, (r, took)


def test_a_read_that_does_not_notice_its_end_is_ended_from_outside(server, short, monkeypatch):
    """TLS 1.3: a server can send new tickets for ever, and the library reads them all in one call that never comes back to us."""
    from dboc import sqlwire

    def deaf(self, readinto):
        def read(buf):
            self._sock.settimeout(60)
            self._busy = True
            return readinto(buf)
        return read
    monkeypatch.setattr(sqlwire.Wire, "_in_time", deaf)
    r, took = read(server({"SELECT c": lambda v, s: time.sleep(SECONDS)}))
    assert isinstance(r, sqlexec.SQLError) and took < 4, (r, took)


INT = COLUMN[:-6] + b"\3" + COLUMN[-5:]         # a column of whole numbers


@pytest.mark.parametrize("answer", [packets([b"\1", INT, END, b"\3abc", END]), packets([b"\1", COLUMN, END, b"\2\xff\xfe", END]), packets([b""]), packets([b"\xfb/etc/passwd"]),
                                    packets([b"\1", COLUMN, END, b"\1x", b"\xfe\0\0\x0a\0", b"\xff" + struct.pack("<H", 1213) + b"#40001Deadlock"])],
                         ids=["no number", "no text", "nothing", "send me a file", "a second result that fails"])
def test_an_answer_that_makes_no_sense_is_an_ordinary_error(server, answer):
    srv = server({**MAY, "SELECT c": answer, "SELECT 1": answer, "CALL": answer})
    for r, _ in (ask(srv, 2), timed(sqlexec._session, *srv.at, "u", "p", ["SELECT 1"], 2), write(srv, 2)):
        assert isinstance(r, sqlexec.SQLError), repr(r)
    assert isinstance(r, sqlexec.ResultUnknown) or r.code == 1213, "the write was sent"


FAILED = b"\xff" + struct.pack("<H", 1146) + b"#42S02No such table"


@pytest.mark.parametrize("at, bad", [("hello", packets([b"\x0ax\0"], 0)), ("hello", packets([HELLO], 5)), ("hello", packets([FAILED], 0)), ("SELECT @@read_only", packets([OK])),
                                     ("SHOW GRANTS", result(b"\1x\1y", cols=2))] + [(at, packets([b"\1", INT, END, b"\3abc", END])) for at in ("SHOW GRANTS", "SELECT VARIABLE_VALUE")])
def test_nonsense_before_a_write_does_not_call_it_unknown(server, at, bad):
    bad = (lambda v, s, bad=bad: v.send(s, bad)) if at == "hello" else bad
    srv = server({**MAY, at: bad})
    r, _ = write(srv)
    assert isinstance(r, sqlexec.SQLError) and not isinstance(r, sqlexec.ResultUnknown) and not [h for h in srv.heard if h.startswith("CALL")], repr(r)


def test_a_server_without_accounts_still_takes_a_write_after_the_question(server):
    """MariaDB with --skip-grant-tables answers SHOW GRANTS with error 1290."""
    srv = server({**MAY, "SHOW GRANTS": packets([b"\xff" + struct.pack("<H", 1290) + b"#HY000running with --skip-grant-tables"]), "CALL": packets([OK])})
    assert isinstance(r := write(srv)[0], sqlexec.CannotCancel) and "알려 주지 않습니다" in str(r)
    assert isinstance(sqlexec._guarded_write(*srv.at, "u", "p", "CALL p()", 1, 9, None, None, True), sqlexec.SQLResult)


@pytest.mark.parametrize("host, password", [("127.0.0.1", "암호Q7"), ("a" * 70 + ".example", "Q7")])
def test_a_sign_in_that_cannot_be_written_is_not_blamed_on_the_server(host, password):
    r, _ = timed(sqlexec.read_only, host, 1, "u", password, "SELECT 1")
    assert isinstance(r, sqlexec.SQLError) and "쓸 수 없는 글자" in str(r) and "Q7" not in str(r), r


@pytest.mark.parametrize("warnings", [flood(b"\2xy", b"\1", COLUMN, END), COLUMNS, slow_rows], ids=["rows", "columns", "slowly"])
def test_the_warnings_of_a_write_do_not_keep_it(server, monkeypatch, warnings):
    """The write is done, and stays a success."""
    monkeypatch.setattr(sqlexec, "GRACE_S", .5 if warnings is slow_rows else 9)
    srv = server({**MAY, "CALL": packets([b"\0\1\0\2\0\1\0"]), "SHOW WARNINGS": warnings})
    r, took = write(srv, 5)
    assert isinstance(r, sqlexec.SQLResult) and took < 3 and srv.sent < 9 * MIB, (r, took, srv.sent / MIB)


def test_a_text_without_measure_in_an_error_is_cut(server):
    """It is stored with the observation and in the log of a job."""
    r, _ = ask(server({"SELECT c": packets([b"\xff" + struct.pack("<H", 1064) + b"#42000" + b"x" * 500_000])}))
    assert r.code == 1064 and len(str(r)) < 1100


# ---- large and honest ----
def test_a_result_of_very_many_columns_still_arrives(server):
    r, _ = read(server({"SELECT c": result(b"\x011" * 9900, cols=9900)}))
    assert len(r.columns) == len(r.rows[0]) == 9900


def test_a_long_list_still_arrives_at_a_job(server):
    r, _ = timed(sqlexec._session, *server({"SELECT": result(*[b"\x08database\x09table_123\x06InnoDB"] * 50_000, cols=3)}).at, "u", "p", ["SELECT 1"], 5)
    assert len(r[0].rows) == 50_000


def test_a_write_may_send_more_than_the_controller_would_hold(server):
    """Its rows are counted and thrown away: only the limits of a write apply."""
    r, _ = write(server({**MAY, "CALL": result(*[b"\x011" * 1000] * 1500, cols=1000)}), 30)
    assert isinstance(r, sqlexec.SQLResult) and r.truncated and len(r.rows) < 1000, r


# ---- the same after the change to TLS ----
@pytest.fixture(scope="module")
def tls(tmp_path_factory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "stand-in")])
    now = datetime.datetime(2026, 1, 1)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now).not_valid_after(now + datetime.timedelta(days=36500)).sign(key, hashes.SHA256()))
    f = tmp_path_factory.mktemp("tls") / "both.pem"
    f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + cert.public_bytes(serialization.Encoding.PEM))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(f)
    return ctx


@pytest.mark.parametrize("path", [read, lambda srv: timed(sqlexec._query, *srv.at, "u", "p", "SELECT c", None, None, 9, 9, True, time.monotonic() + 1)], ids=["console", "collector"])
def test_the_change_to_tls_ends_too(server, short, path):
    """HelloRequest: a message without a body that the TLS library passes over, one after the other, in a single call that does not come back."""
    def hello(v, s):
        v.send(s, packets([TLS_HELLO], 0))
        s.recv(36, socket.MSG_WAITALL)
        s.recv(4096)
        while time.monotonic() < v.until:
            s.sendall(b"\x16\3\3\0\4\0\0\0\0" * 2 ** 17)
    r, took = path(server({"hello": hello}))
    assert isinstance(r, sqlexec.SQLError) and took < 4, (r, took)


def test_a_connection_leaves_nothing_behind(server, tls):
    import gc
    import os
    from dboc import sqlwire
    gc.collect()
    gc.disable()
    try:
        before = len(os.listdir("/proc/self/fd"))
        for srv in (server({"SELECT c": result(b"\1x")}), server({"hello": lambda v, s: v.send(s, packets([FAILED], 0))}), server({"SELECT c": result(b"\1x")}, tls=tls)):
            for _ in range(5):
                read(srv)
        time.sleep(.3)          # the other side of them
        assert len(os.listdir("/proc/self/fd")) <= before + 3 and not [w for w in sqlwire._open if not w._gone or w._timed]
    finally:
        gc.enable()


def test_a_collection_of_garbage_never_stops_the_connections():
    """It closes forgotten connections in whatever thread it runs: here in the one that watches, while the thread that starts it waits for it."""
    code = """if 1:
        import gc, socket, threading
        from dboc import sqlwire
        gc.disable()
        def forget():
            w = sqlwire.Wire.__new__(sqlwire.Wire)
            w._handle, w.me = threading.Lock(), w
        ident = threading.Thread._set_ident
        def collect(self):
            ident(self)
            if self.name == "sql-watch":
                gc.collect()
        threading.Thread._set_ident = collect
        forget()
        srv = socket.create_server(("127.0.0.1", 0))
        srv.listen()
        threading.Thread(target=lambda: srv.accept()[0].close(), daemon=True).start()
        try:
            sqlwire.Wire(host="127.0.0.1", port=srv.getsockname()[1], user="u", password="p", connect_timeout=1, read_timeout=1)
        except Exception as e:
            print(type(e).__name__)
    """
    import subprocess
    import sys
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20)
    assert r.stdout == "OperationalError\n", r


def test_the_limits_hold_inside_tls(server, short, tls):
    ok = server({"SELECT c": result(b"\1x")}, tls=tls)
    assert read(ok)[0].rows == [["x"]]
    r, took = read(server({"SELECT c": slow_rows}, tls=tls))
    assert isinstance(r, sqlexec.SQLError) and r.code == 2013 and took < 3, (r, took)


def test_a_server_that_goes_silent_in_the_middle_of_the_change_to_tls_does_not_keep_the_thread(server, short):
    class Never:
        def wrap_socket(self, s, **_):
            time.sleep(SECONDS)
            raise OSError
    r, took = read(server({}, tls=Never()))
    assert isinstance(r, sqlexec.SQLError) and took < 3, (r, took)
