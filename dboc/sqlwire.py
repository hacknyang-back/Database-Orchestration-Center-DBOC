"""The one connection every SQL path uses: PyMySQL's, with an end to what a server can make it wait for and hold.

The driver's own time limit is about silence: a server that sends one byte now and then never reaches it, and a whole answer is put together in memory
before anybody can count it. Here the sign-in and every answer have a last moment and a size. The driver is pinned in requirements.txt; its internals used
here (_read_bytes, _read_packet, _read_query_result, _write_bytes, _execute_command, _rfile, _sock, _current_timeout) are covered by tests/test_sql_limits.py,
those of the sign-in (_request_authentication, _get_auth_plugin_handler, _auth_plugin_name, ctx) by tests/test_db_cert.py.

Who is at the other end: the driver takes any certificate and sends the password as it is when the server asks for that. Product code therefore connects
with dial(), which knows the certificate of each registered server (dbcert.py); a Wire that was not given one trusts nobody."""
from __future__ import annotations

import contextlib
import hashlib
import socket
import struct
import threading
import time
import weakref

import pymysql
from pymysql.connections import Connection
from pymysql.constants import CLIENT
from pymysql.protocol import FieldDescriptorPacket, MysqlPacket

from . import sqlmask

SIGN_IN_BYTES = 2 ** 20
# What an answer may cost: each packet, value and column counts for more than its bytes, as it does in memory. Still an estimate: a long text with
# characters outside the BMP needs six times its bytes for a moment.
ANSWER_BYTES = 32 * 2 ** 20
MOST_COLUMNS = 20_000           # MariaDB 11.8 answers a SELECT of 9,900 columns, about as many as fit in a statement of the console
MALFORMED = 2027                # the driver's code for it; like all of 2xxx it says nothing about the statement
NONSENSE = (ValueError, LookupError, TypeError, ArithmeticError, AttributeError, AssertionError, RuntimeError, struct.error)     # what the driver raises then
FOREVER = float("inf")
UNTRUSTED = 2026                # the driver's code for trouble with TLS. 2xxx again: it does not say that the server runs
# Sign-ins that never show the password, only an answer that is good for this one connection. Every other one ("" is a server that names none and means
# the first) shows it, or encrypts it with a key that comes from the server itself.
CHALLENGE = ("", "mysql_native_password", "client_ed25519")

trust = None                    # dbcert.Trust of the running Controller


class Untrusted(pymysql.err.OperationalError):
    """Not connected, or not sent, because nobody vouches for the server."""
    def __init__(self, why: str):
        super().__init__(UNTRUSTED, why)


class OtherCertificate(Untrusted):
    """The server shows another certificate than the pinned one (seen), or none. Nothing about the account was sent."""
    def __init__(self, seen: str | None):
        super().__init__("서버의 인증서가 고정한 것과 다릅니다")
        self.seen = seen


class PasswordKept(Untrusted):
    """The statement can carry a password and the server is not verified: not sent."""
    def __init__(self, word: str):
        super().__init__(f"이 문장을 보내지 않았습니다. 문장에 비밀번호를 뜻하는 말이나 로그인 주소가 있는데(걸린 말: {word}), 접속한 곳이 진짜 이 서버인지 아직 확인하지 못했습니다. "
                         "가짜 서버라면 비밀번호를 그대로 보게 됩니다. DBOC는 이런 말이 있는지만 보고, 비밀번호가 실제로 들어 있는지는 따지지 않습니다. "
                         "할 일: 서버 화면의 'DB 접속 인증서'에 적힌 대로 고쳐 '확인됨'이 되면 다시 실행하세요. 급하면 그 서버에 SSH로 들어가 직접 실행하세요")


def password_in(sql, own: bool = False) -> str | None:
    """The word for which an unverified server does not get this statement. own: DBOC itself has put it together."""
    text = sql.decode("utf-8", "replace") if isinstance(sql, (bytes, bytearray)) else sql
    return sqlmask.own_password(text) if own else sqlmask.password_word(text)


def fingerprint(der: bytes) -> str:
    """As `openssl x509 -fingerprint -sha256` writes it, so that people can compare."""
    return ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())


def listens(host: str, port: int) -> bool:
    """Something takes connections there."""
    try:
        socket.create_connection((host, port), 3).close()
        return True
    except OSError:
        return False


def dial(*, host, port, until=None, **kw) -> "Wire":
    """The way to connect: with the certificate that is pinned for this server."""
    if trust is None:
        return Wire(host=host, port=port, until=until, **kw)
    return trust.connect(lambda pin, met: Wire(host=host, port=port, until=until, pin=pin, met=met, **kw), host, port, until)


class Wire(Connection):
    """until: the last moment (time.monotonic) for everything on this connection. Without one each statement gets twice the time the server may be silent.
    most: how much an answer may cost; None when the caller keeps no rows and counts by itself. together: the caller keeps all answers, so they share `most`.
    patience: how long the server may be silent.
    pin: the fingerprint of the certificate the server has to show before it learns anything. seen: the one it showed. met: called when it is that one.
    own: set by code that sends only statements DBOC has put together. Without it every statement counts as one that a person typed."""
    until = most = pin = seen = None
    together = own = False
    patience = _end = _left = _names = FOREVER
    _signed_in, _busy, _describing, _columns, _timed, _plain, _gone = False, False, False, 0, None, None, False

    def __init__(self, *, connect_timeout, read_timeout, until=None, pin=None, met=None, **kw):
        self._handle = threading.Lock()         # one for each: a collection of garbage closes connections in any thread, also in one that somebody with a common lock waits for
        self.until, self.patience, self.pin, self._met = until, read_timeout, pin or None, met
        now = time.monotonic()
        self._end, self._left = now + connect_timeout + read_timeout, SIGN_IN_BYTES
        if until is not None:
            connect_timeout = max(.1, min(connect_timeout, until - now))
        _watch(self)
        with _understood(signing_in=True):
            super().__init__(connect_timeout=connect_timeout, read_timeout=read_timeout, write_timeout=read_timeout, **kw)
        self._signed_in, self.most, self._left = True, ANSWER_BYTES, ANSWER_BYTES
        self._end = FOREVER             # until the first statement

    def _remaining(self) -> float:
        return min(self._end, FOREVER if self.until is None else self.until) - time.monotonic()

    def _give_up(self, why: str):
        self._force_close()
        raise pymysql.err.OperationalError(2013, why)       # the driver's own code for a lost connection: no verdict on the statement

    def _cost(self, n: int):
        self._left -= n
        if self._describing:
            self._names -= n
        if self._left < 0 or self._names < 0:
            self._give_up("서버의 답이 너무 커서 읽기를 멈추고 연결을 끊었습니다")

    def overdue(self) -> bool:
        """The reader is past its last moment and has not noticed: inside TLS, the change to it included, a server can keep the library busy in one call
        without a byte for us."""
        return (self._busy or not self._signed_in) and self._remaining() < -1

    def cut(self):
        """From any thread: a read that waits ends. By way of a second handle of the connection: the first belongs to the TLS library from the moment
        the change to TLS begins."""
        with self._handle, contextlib.suppress(OSError, AttributeError):
            self._plain.shutdown(socket.SHUT_RDWR)

    # ---- what the driver calls ----
    def _create_ssl_ctx(self, sslp):
        return _Showing(super()._create_ssl_ctx(sslp), self)

    def _request_authentication(self):
        if self.pin and not self.server_capabilities & CLIENT.SSL:
            raise OtherCertificate(None)
        if not self._may_show() and self._auth_plugin_name not in CHALLENGE:
            self._auth_plugin_name = "mysql_native_password"        # what we begin with; a server that wants something else has to ask
        super()._request_authentication()

    def _ours(self) -> bool:
        user = self.user.decode("utf-8", "replace") if isinstance(self.user, bytes) else str(self.user)
        return user == "dboc" or user.startswith("dboc_")

    def _may_show(self) -> bool:
        """The accounts that DBOC makes never need it, not even from a verified server: on that machine somebody else can listen while MariaDB is down."""
        return bool(self.pin) and not self._ours()

    def _get_auth_plugin_handler(self, plugin_name):
        name = plugin_name.decode("ascii", "replace") if isinstance(plugin_name, bytes) else plugin_name
        if name not in CHALLENGE and not self._may_show():
            raise Untrusted(f"서버가 비밀번호를 그대로 보내라고 요구해({name[:64]}) 보내지 않고 접속을 끊었습니다. 할 일: 이 주소에 다른 서버가 있는지 확인하고, "
                            "맞는 서버라면 이 계정의 인증 방식을 mysql_native_password로 바꾸세요"
                            + ("" if self.pin or self._ours() else ". 다른 방식이 필요하면 먼저 서버 화면의 'DB 접속 인증서'가 '확인됨'이 되게 하세요"))
        return super()._get_auth_plugin_handler(plugin_name)

    def _execute_command(self, command, sql):
        if not self.pin and (word := password_in(sql, self.own)):
            raise PasswordKept(word)
        super()._execute_command(command, sql)      # the rest of an earlier answer is read under the limits of that one
        if self._signed_in:
            self._end = time.monotonic() + 2 * self.patience
            if not self.together:
                self._left = FOREVER if self.most is None else self.most

    def _read_query_result(self, unbuffered=False):
        self._columns, self._names = 0, ANSWER_BYTES        # the driver keeps the columns also when nobody keeps the rows
        with _understood():
            return super()._read_query_result(unbuffered=unbuffered)

    def _read_packet(self, packet_type=MysqlPacket):
        self._describing = packet_type is FieldDescriptorPacket
        if self._describing:
            self._columns += 1
            if self._columns > MOST_COLUMNS:
                self._give_up(f"서버의 답에 열이 {MOST_COLUMNS:,}개보다 많아 연결을 끊었습니다")
            self._cost(1024)
        elif self._left != FOREVER:
            self._cost(64 * (1 + self._columns))
        return super()._read_packet(packet_type)

    def _read_bytes(self, n):
        if self._describing or self._left != FOREVER:
            self._cost(n)
        if self._plain is None:
            self._plain = self._sock.dup()
        if self._rfile is not self._timed:          # a new one after the change to TLS
            self._timed, raw = self._rfile, self._rfile.raw
            raw.readinto = self._in_time(raw.readinto)
        return super()._read_bytes(n)

    def _in_time(self, readinto):
        """Each time the driver waits for the network, it waits no longer than to the end of the whole answer."""
        def read(buf):
            if (left := self._remaining()) <= 0:
                raise TimeoutError("서버의 답이 제한 시간 안에 끝나지 않았습니다")
            wait = min(self.patience, left)
            if wait != self._current_timeout:
                self._sock.settimeout(wait)
                self._current_timeout = self._read_timeout = wait
            self._busy = True
            try:
                return readinto(buf)
            finally:
                self._busy = False
        return read

    def _write_bytes(self, data):
        """The socket's limit is one for all of the data. The change to TLS that follows a write of the sign-in gets the same limit."""
        left = self._remaining() if not self._signed_in or self.until is not None else FOREVER      # _end is about the statement before this one
        self._write_timeout = max(.001, min(self.patience, left))
        super()._write_bytes(data)

    def _force_close(self):
        super()._force_close()
        self._timed, self._gone = None, True
        with self._handle:          # not while cut() uses it
            plain, self._plain = self._plain, None
            if plain:
                plain.close()

    __del__ = _force_close

    def close(self):
        self.patience = min(self.patience, 1)       # for the goodbye
        super().close()


class _Showing:
    """The TLS settings of one connection: looks at the certificate as soon as there is one. The driver sends the name of the account after that."""
    def __init__(self, ctx, wire):
        self._ctx, self._wire = ctx, weakref.proxy(wire)

    def wrap_socket(self, sock, **kw):
        tls = self._ctx.wrap_socket(sock, **kw)
        wire, der = self._wire, tls.getpeercert(binary_form=True)
        wire.seen = fingerprint(der) if der else None
        if wire.pin and wire.seen != wire.pin:
            tls.close()
            raise OtherCertificate(wire.seen)
        if wire.pin and wire._met:
            wire._met()
        return tls


@contextlib.contextmanager
def _understood(signing_in=False):
    """What the driver raises when an answer makes no sense to it becomes one of its own errors."""
    try:
        yield
    except NONSENSE as e:
        if isinstance(e, UnicodeError) and not isinstance(e, UnicodeDecodeError) and signing_in:
            raise pymysql.err.OperationalError(MALFORMED, "주소, 계정이나 비밀번호에 접속에 쓸 수 없는 글자가 있거나 주소가 너무 깁니다") from None
        if isinstance(e, RuntimeError):         # an authentication that needs a package that is not installed
            raise pymysql.err.OperationalError(MALFORMED, str(e)) from e
        raise pymysql.err.OperationalError(MALFORMED, f"서버의 답을 해석하지 못했습니다({type(e).__name__})") from e


# ---- one thread that ends the reads that do not notice their own end ----
_open, _lock, _watcher = weakref.WeakSet(), threading.Lock(), None


def _watch(wire: Wire):
    global _watcher
    with _lock:
        _open.add(wire)
        if _watcher is None or not _watcher.is_alive():
            _watcher = threading.Thread(target=_look, name="sql-watch", daemon=True)
            _watcher.start()


def _look():
    global _watcher
    while True:
        time.sleep(.5)
        with _lock:
            wires = [w for w in _open if not w._gone]
            _open.clear()
            _open.update(wires)
            if not wires:
                _watcher = None         # the next connection starts another one
                return
        for w in wires:
            if w.overdue():
                w.cut()
        del wires
        w = None
