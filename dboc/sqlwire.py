"""The one connection every SQL path uses: PyMySQL's, with an end to what a server can make it wait for and hold.

The driver's own time limit is about silence: a server that sends one byte now and then never reaches it, and a whole answer is put together in memory
before anybody can count it. Here the sign-in and every answer have a last moment and a size. The driver is pinned in requirements.txt; its internals used
here (_read_bytes, _read_packet, _read_query_result, _write_bytes, _execute_command, _rfile, _current_timeout) are covered by tests/test_sql_limits.py."""
from __future__ import annotations

import time

import pymysql
from pymysql.connections import Connection
from pymysql.protocol import FieldDescriptorPacket, MysqlPacket

SIGN_IN_BYTES = 2 ** 20
ANSWER_BYTES = 64 * 2 ** 20     # what an answer costs in memory, not on the wire: a short value costs 64 bytes and a column 1 KiB
MOST_COLUMNS = 20_000           # MariaDB 11.8 answers a SELECT of 9,900 columns, about as many as fit in a statement of the console


class Wire(Connection):
    """until: the last moment (time.monotonic) for everything on this connection. Without one each statement gets twice the time the server may be silent.
    most: how much an answer may cost; None when the caller keeps nothing of it and counts by itself. patience: how long the server may be silent."""
    until = most = None
    patience = _end = _left = float("inf")
    _signed_in, _columns, _timed = False, 0, None

    def __init__(self, *, connect_timeout, read_timeout, until=None, **kw):
        self.until, self.patience = until, read_timeout
        now = time.monotonic()
        self._end, self._left = now + connect_timeout + read_timeout, SIGN_IN_BYTES
        if until is not None:
            connect_timeout = max(.1, min(connect_timeout, until - now))
        super().__init__(connect_timeout=connect_timeout, read_timeout=read_timeout, write_timeout=read_timeout, **kw)
        self._signed_in, self.most = True, ANSWER_BYTES
        self._next_answer()

    def _next_answer(self):
        self._end, self._left = time.monotonic() + 2 * self.patience, float("inf") if self.most is None else self.most

    def _remaining(self) -> float:
        return min(self._end, float("inf") if self.until is None else self.until) - time.monotonic()

    def _give_up(self, why: str):
        self._force_close()
        raise pymysql.err.OperationalError(2013, why)       # the driver's own code for a lost connection: no verdict on the statement

    def _cost(self, n: int):
        self._left -= n
        if self._left < 0:
            self._give_up("서버의 답이 너무 커서 읽기를 멈추고 연결을 끊었습니다")

    # ---- what the driver calls ----
    def _execute_command(self, command, sql):
        super()._execute_command(command, sql)      # the rest of an earlier answer is read under the limits of that one
        if self._signed_in:
            self._next_answer()

    def _read_query_result(self, unbuffered=False):
        self._columns = 0
        return super()._read_query_result(unbuffered=unbuffered)

    def _read_packet(self, packet_type=MysqlPacket):
        if packet_type is FieldDescriptorPacket:
            self._columns += 1
            if self._columns > MOST_COLUMNS:
                self._give_up(f"서버의 답에 열이 {MOST_COLUMNS:,}개보다 많아 연결을 끊었습니다")
            self._cost(1024)
        else:
            self._cost(64 * (1 + self._columns))
        return super()._read_packet(packet_type)

    def _read_bytes(self, n):
        self._cost(n)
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
            return readinto(buf)
        return read

    def _write_bytes(self, data):
        self._write_timeout = max(.001, min(self.patience, self._remaining()))       # the change to TLS that follows a write gets this time, too
        super()._write_bytes(data)
