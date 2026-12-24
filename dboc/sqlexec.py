"""SQL executor: TCP path from the Controller to MariaDB (separate from the SSH path, design §7.8)."""
from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pymysql
import pymysql.cursors


class SQLError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ResultUnknown(SQLError):
    """The statement was sent, and no answer says whether it was applied."""


class StatementError(SQLError):
    """The server answered the statement with an error. What it had done before that can stay (DROP TABLE a, b; CALL)."""


class Cancelled(StatementError):
    """It went past a limit of the console, the console had it cancelled, and the server says that it stopped."""


# A write of the console ends at the first of these: its thread, one of the few below, must come back.
WRITE_S, WRITE_ROWS, WRITE_BYTES = 60, 100_000, 64 * 2 ** 20
GRACE_S = 5             # how long the server has to answer a cancel

# Statements people type run here: slow ones take these threads, not the default ones that jobs and the collector share.
CONSOLE = ThreadPoolExecutor(8, thread_name_prefix="sql-console")

_CUT_SHORT = (1053, 1180, 1927)     # from the server, but no verdict on the statement: shutdown, error during COMMIT, connection killed


@dataclass
class SQLResult:
    columns: list[str]
    rows: list[list]
    rowcount: int
    duration: float
    truncated: bool = False
    warnings: list | None = None


def _connect(host: str, port: int, user: str, password: str, database: str | None, timeout: float):
    try:
        return pymysql.connect(host=host, port=port, user=user, password=password, database=database,
                               connect_timeout=min(timeout, 10), read_timeout=timeout * 3, write_timeout=timeout * 3,
                               charset="utf8mb4", autocommit=True, cursorclass=pymysql.cursors.Cursor,
                               client_flag=0)  # no CLIENT.MULTI_STATEMENTS: one statement per call
    except pymysql.err.OperationalError as e:
        code = e.args[0] if e.args else None
        raise SQLError(f"MariaDB 접속 실패 {user}@{host}:{port} — {e.args[1] if len(e.args) > 1 else e}", code) from e


def _failed(e: Exception, kind=SQLError) -> SQLError:
    code = e.args[0] if e.args else None
    return kind(f"SQL 오류 {code}: {e.args[1] if len(e.args) > 1 else e}", code)


def _query(host, port, user, password, sql, params, database, timeout, max_rows, hold=True) -> SQLResult:
    """hold=False, a write of the console: rows past max_rows and further results are read, so that the statement ends, but not kept; after `timeout`
    seconds, WRITE_ROWS or WRITE_BYTES it is cancelled."""
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, database, timeout if hold else 10)
    over: list[str] = []            # the limit it went past
    if not hold:
        try:
            with conn.cursor() as cur:
                seen_as = _holder(cur, "CONNECTION_ID()")
        except pymysql.err.MySQLError as e:         # the write was not sent yet
            conn.close()
            raise _failed(e) from e
        conn._read_timeout = timeout + 3 * GRACE_S          # silence is not the end of it: the cancel comes first
    try:
        with (conn.cursor() if hold else _row_by_row(conn)) as cur, (contextlib.nullcontext() if hold else _cancelled_past(conn, seen_as, (host, port, user, password), timeout, over)) as stop:
            try:
                cur.execute(sql, params)
                cols, done = [d[0] for d in cur.description or []], cur.rowcount
                rows, truncated = _first_rows(cur, max_rows, hold)
                seen, sets = len(rows) + truncated, 0
                while not hold:             # a procedure works on after its first result, and can still fail
                    if cur.description and cur.fetchone() is not None:
                        seen += 1
                    elif cur.nextset():
                        sets += 1
                    else:
                        break
                    if max(seen, sets) > WRITE_ROWS:
                        stop(f"결과가 {WRITE_ROWS:,}행을")
                if over:                    # a handler can turn the cancel into a normal end: rolled back, or a part of the work left out (seen on MariaDB 11.8)
                    raise ResultUnknown(f"{over[0]} 넘어 취소를 요청했는데, 서버는 문장이 끝났다고 답했습니다. 모두 적용됐거나, 일부만 적용됐거나, 되돌려졌을 수 있습니다")
            except pymysql.err.MySQLError as e:
                code = e.args[0] if e.args else None        # 2xxx: the driver's own codes; some of its errors have only a text
                if over and code == 1317:
                    raise Cancelled(f"{over[0]} 넘어 문장을 취소했습니다", code) from e
                answered = isinstance(code, int) and code and not 2000 <= code < 3000 and code not in _CUT_SHORT
                if over and not answered:
                    raise ResultUnknown(f"{over[0]} 넘어 취소를 요청했지만, 문장이 끝났는지 서버의 답을 받지 못했습니다", code) from e
                raise _failed(e, StatementError if answered else ResultUnknown) from e
            warnings = None
            if cur.warning_count if hasattr(cur, "warning_count") else False:
                with contextlib.suppress(pymysql.err.MySQLError):       # the statement itself is done
                    cur.execute("SHOW WARNINGS")
                    warnings = [list(r) for r in cur.fetchall()]
            return SQLResult(cols, rows, len(rows) if cols and not hold else done, time.monotonic() - t0, truncated, warnings)
    finally:
        conn.close()


def _holder(cur, id_) -> str | None:
    """The address and port of the client that has this connection id, as the server sees it."""
    cur.execute(f"SELECT HOST FROM information_schema.PROCESSLIST WHERE ID={id_}")
    row = cur.fetchone()
    return row and row[0]


@contextlib.contextmanager
def _cancelled_past(conn, seen_as, login, seconds: float, over: list[str]):
    """Within it the statement of conn is cancelled after `seconds` or WRITE_BYTES, or by the function it yields; `over` then says why. Whoever reads
    from conn goes on reading and hears from the server how the statement ended, or loses the connection: 2 * GRACE_S after the cancel at the latest."""
    done, first = threading.Event(), threading.Lock()

    def kill(what):
        with contextlib.suppress(SQLError, pymysql.err.MySQLError, OSError):
            other = _connect(*login, None, GRACE_S)
            try:
                with other.cursor() as cur:
                    if not seen_as or _holder(cur, conn.thread_id()) != seen_as:
                        return              # the server restarted and gave the id to somebody else
                    cur.execute(f"KILL SOFT {what} {conn.thread_id()}")      # SOFT: leaves the building of an Aria or MyISAM index whole
            finally:
                other.close()

    def end():
        for what in ("QUERY", "CONNECTION"):        # a procedure can handle the first like any error, and go on
            threading.Thread(target=kill, args=(what,), daemon=True).start()
            if done.wait(GRACE_S):
                return
        with contextlib.suppress(OSError, AttributeError):
            socket.socket.shutdown(conn._sock, socket.SHUT_RDWR)        # wakes a read that waits; not the method of a TLS socket, which another thread may be using

    def stop(why):
        if first.acquire(blocking=False) and not done.is_set():
            over.append(why)
            threading.Thread(target=end, daemon=True).start()

    read, left = conn._read_bytes, WRITE_BYTES

    def counted(n):
        nonlocal left
        left -= n
        if left < 0:
            stop(f"결과가 {WRITE_BYTES // 2 ** 20}MiB를")
            if n == 0xFFFFFF:           # a full packet, so the row goes on in the next one: the driver would hold all of it
                raise pymysql.err.OperationalError(2013, "too large")
        return read(n)
    conn._read_bytes = counted
    timer = threading.Timer(seconds, stop, (f"실행 시간이 {seconds:g}초를",))
    timer.daemon = True
    timer.start()
    try:
        yield stop
    finally:
        done.set()
        timer.cancel()


_MOST_BYTES = 8 * 2 ** 20       # of one result on the screen; a value costs far more here than on the wire, so each counts for at least 64


def _first_rows(cur, max_rows: int, hold: bool = False) -> tuple[list[list], bool]:
    """What the console shows of a result, and whether there is more."""
    rows, size = [], 0
    while cur.description and (row := cur.fetchone()) is not None:
        if len(rows) == max_rows or size > _MOST_BYTES and not hold:
            return rows, True
        rows.append([_jsonable(v) for v in row])
        size += sum(64 + (len(v.encode()) if isinstance(v, str) else 0) for v in rows[-1])
    return rows, False


@contextlib.contextmanager
def _row_by_row(conn):
    """A cursor that does not hold the result. The driver would read the rest when it is closed or thrown away, also from a connection that is gone:
    this one lets go of it, and the caller closes the connection."""
    cur = conn.cursor(pymysql.cursors.SSCursor)
    try:
        yield cur
    finally:
        cur.connection = None
        if result := getattr(cur, "_result", None):
            result.unbuffered_active = False


def _at_most(conn, left: int) -> None:
    """One row is only counted after it has arrived: stop before that when the whole answer is larger than this."""
    read = conn._read_bytes

    def limited(n):
        nonlocal left
        left -= n
        if left < 0:
            raise SQLError(f"결과가 너무 큽니다(한 행이 {_MOST_BYTES // 2 ** 20}MiB를 넘음). 열을 줄이거나 LEFT()로 잘라서 조회하세요")
        return read(n)
    conn._read_bytes = limited


def read_only(host, port, user, password, sql, max_rows=1000) -> SQLResult:
    """One read of the console. No more of the result is read than is shown: a LIMIT of its own can ask for a whole table."""
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, None, 10)
    try:
        _at_most(conn, 2 * _MOST_BYTES)
        with _row_by_row(conn) as cur:
            cur.execute("SET SESSION max_statement_time=30, sql_select_limit=1001")
            cur.execute("START TRANSACTION READ ONLY")
            cur.execute(sql)
            cols = [d[0] for d in cur.description or []]
            rows, more = _first_rows(cur, max_rows)
            rc = len(rows) if cols else cur.rowcount
            if not more:
                cur.execute("ROLLBACK")
            return SQLResult(cols, rows, rc, time.monotonic() - t0, more)
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    finally:
        conn.close()


def _jsonable(v):
    if isinstance(v, (bytes, bytearray)):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return "0x" + v.hex()
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


async def query(host: str, port: int, user: str, password: str, sql: str, params=None, *,
                database: str | None = None, timeout: float = 5.0, max_rows: int = 1000) -> SQLResult:
    return await asyncio.to_thread(_query, host, port, user, password, sql, params, database, timeout, max_rows)


async def query_kv(host, port, user, password, sql, **kw) -> dict:
    r = await query(host, port, user, password, sql, **kw)
    return {str(row[0]).lower(): row[1] for row in r.rows}


def _session(host, port, user, password, statements, timeout) -> list[SQLResult]:
    conn = _connect(host, port, user, password, None, timeout)
    out = []
    try:
        with conn.cursor() as cur:
            for st in statements:
                sql, params = (st if isinstance(st, tuple) else (st, None))
                t0 = time.monotonic()
                try:
                    cur.execute(sql, params)
                except pymysql.err.MySQLError as e:
                    raise _failed(e) from e
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [list(_jsonable(v) for v in r) for r in cur.fetchall()] if cur.description else []
                out.append(SQLResult(cols, rows, cur.rowcount, time.monotonic() - t0))
        return out
    finally:
        conn.close()


async def session(host: str, port: int, user: str, password: str, statements: list, *, timeout: float = 10.0) -> list[SQLResult]:
    """Several statements on ONE connection (session variables such as sql_log_bin=0 carry over)."""
    return await asyncio.to_thread(_session, host, port, user, password, statements, timeout)


def write_block_reason(*, model_role: str | None, is_model_primary: bool | None, read_only, channels: int) -> str | None:
    """Why a console write must NOT run on this node (None = allowed).
    The console writes as dboc_admin, which holds READ ONLY ADMIN and so bypasses read_only: on a replica
    the write would succeed, land in that node's own binlog as an errant GTID and break a later
    promotion/repoint. So writes go only to the node that is the write source in BOTH the model and live state."""
    if channels:
        return f"이 노드는 복제 채널 {channels}개가 있는 Replica입니다 — 쓰기는 Primary에서만 실행합니다 (errant GTID 방지)."
    if str(read_only).upper() in ("1", "ON"):
        return "이 노드는 read_only=ON입니다 — DBOC 관리 계정은 read_only를 우회하므로 콘솔 쓰기를 거부합니다."
    if model_role in ("replica", "fenced") or is_model_primary is False:
        return f"DBOC 모델에서 이 노드의 역할은 '{model_role}'입니다 (현재 Primary 아님) — 쓰기를 거부합니다."
    return None


def _guarded_write(host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary) -> SQLResult:
    conn = _connect(host, port, user, password, None, 10)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT @@read_only")
            ro = cur.fetchone()[0]
            cur.execute("SHOW ALL REPLICAS STATUS")
            n = len(cur.fetchall())
            why = write_block_reason(model_role=model_role, is_model_primary=is_model_primary, read_only=ro, channels=n)
            if not why and model_role == "galera":
                cur.execute("SHOW GLOBAL STATUS WHERE Variable_name IN ('wsrep_ready','wsrep_cluster_status','wsrep_local_state_comment')")
                ws = {str(k).lower(): v for k, v in cur.fetchall()}
                if ws.get("wsrep_ready") != "ON" or ws.get("wsrep_cluster_status") != "Primary":
                    why = (f"이 Galera 노드는 쓰기를 받을 수 없습니다 (cluster_status={ws.get('wsrep_cluster_status')}, "
                           f"ready={ws.get('wsrep_ready')}, {ws.get('wsrep_local_state_comment')}) — Primary Component의 Synced 노드에서 실행하세요.")
            if why:
                raise WriteRefused(why)
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    finally:
        conn.close()
    return _query(host, port, user, password, sql, None, None, timeout, max_rows, hold=False)


class WriteRefused(SQLError):
    pass


async def guarded_write(host, port, user, password, sql, *, model_role=None, is_model_primary=None,
                        timeout: float = WRITE_S, max_rows: int = 1000) -> SQLResult:
    return await asyncio.get_running_loop().run_in_executor(CONSOLE, _guarded_write, host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary)
