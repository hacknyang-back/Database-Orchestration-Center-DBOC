"""SQL executor: TCP path from the Controller to MariaDB (separate from the SSH path, design §7.8)."""
from __future__ import annotations

import asyncio
import contextlib
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import pymysql
import pymysql.cursors

from . import sqlmask, sqlwire


class SQLError(Exception):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class ResultUnknown(SQLError):
    """The statement was sent, and no answer says whether it was applied."""


class StatementError(SQLError):
    """The server answered the statement with an error. What it had done before that can stay (DROP TABLE a, b; CALL)."""


class NotVerified(SQLError):
    """Nothing was sent: a person typed the statement and the certificate of the server is not verified."""


class PasswordKept(SQLError):
    """Nothing was sent: a statement of DBOC itself sets a password and the certificate of the server is not verified."""


class Cancelled(StatementError):
    """It went past a limit of the console, the console had it cancelled, and the server says that it stopped."""


# A write of the console ends at the first of these: its thread, one of the few below, must come back.
WRITE_S, WRITE_ROWS, WRITE_BYTES = 60, 100_000, 64 * 2 ** 20
GRACE_S = 5             # how long the server has to answer a cancel
# The whole of what the console waits for besides that, sign-in included: a server that keeps sending a little never counts as silent.
READ_S = 60             # one read; the server itself ends its statement after 30
CHECK_S = 30            # everything before a write is sent
LOOK_S = 30             # one look of the collector at one server: the others wait for it

# Statements people type run here: slow ones take these threads, not the default ones that jobs and the collector share.
CONSOLE = ThreadPoolExecutor(8, thread_name_prefix="sql-console")

_TOO_LONG = "실행 시간이 {:g}초를"
_INTERRUPTED = (1317, 1969)        # by a KILL, by max_statement_time
_CUT_SHORT = (1053, 1180, 1927)     # from the server, but no verdict on the statement: shutdown, error during COMMIT, connection killed


@dataclass
class SQLResult:
    columns: list[str]
    rows: list[list]
    rowcount: int
    duration: float
    truncated: bool = False
    warnings: list | None = None


def _connect(host: str, port: int, user: str, password: str, database: str | None, timeout: float, until: float | None = None):
    """until: see sqlwire.Wire."""
    try:
        return sqlwire.dial(host=host, port=port, user=user, password=password, database=database,
                            connect_timeout=min(timeout, 10), read_timeout=timeout * 3, until=until,
                            charset="utf8mb4", autocommit=True, cursorclass=pymysql.cursors.Cursor,
                            client_flag=0)  # no CLIENT.MULTI_STATEMENTS: one statement per call
    except pymysql.err.MySQLError as e:
        code = e.args[0] if e.args and isinstance(e.args[0], int) else None
        raise SQLError(f"MariaDB 접속 실패 {user}@{host}:{port} — {_text(e)}", code) from e


def _text(e: Exception) -> str:
    return str(e.args[1] if len(e.args) > 1 else e)[:1000]      # MariaDB's own texts have at most 512 bytes; this one is stored and shown


def _failed(e: Exception, kind=SQLError) -> SQLError:
    code = e.args[0] if e.args else None
    return kind(f"SQL 오류 {code}: {_text(e)}", code)


# from the driver, when a value of a row makes no sense to it (in the rest of an answer Wire sees to that)
_NONSENSE = sqlwire.NONSENSE


def _limit_on_the_server(cur, seconds: float):
    """The server's own clock, for the case that no cancel reaches it: it needs no second connection and no privilege. A shorter limit that is already set
    stays. Not on a Galera node: there it would end an ALTER TABLE on this node only, while the others carry it out (seen on MariaDB 11.8)."""
    cur.execute("SHOW GLOBAL VARIABLES LIKE 'wsrep_on'")
    if str((cur.fetchone() or ("", ""))[1]).upper() != "ON":
        cur.execute(f"SET SESSION max_statement_time=IF(@@max_statement_time > 0, LEAST(@@max_statement_time, {seconds:g}), {seconds:g})")


def _keep_passwords(conn, *statements) -> None:
    """For statements of DBOC itself, before the first of them is sent. A statement can be (text, values)."""
    conn.own = True
    if not conn.pin and any(sqlmask.own_password(conn.cursor().mogrify(*(st if isinstance(st, tuple) else (st, None)))) for st in statements):
        raise PasswordKept("비밀번호가 든 문장이라 보내지 않았습니다. 접속한 곳이 진짜 이 서버인지 아직 확인하지 못했습니다. "
                           "할 일: 서버 화면의 'DB 접속 인증서'에 적힌 대로 고친 뒤 다시 실행하세요", sqlwire.UNTRUSTED)


def _verified(conn) -> None:
    """For what a person typed, before anything is sent, so that nobody has to wonder whether a part of it was run."""
    if not conn.pin:
        raise NotVerified(sqlwire.NotVerified().args[1], sqlwire.UNTRUSTED)


def _query(host, port, user, password, sql, params, database, timeout, max_rows, hold=True, until=None) -> SQLResult:
    """hold: a statement of DBOC itself. hold=False, a write of the console: rows past max_rows and further results are read, so that the statement ends, but not kept; after `timeout`
    seconds, WRITE_ROWS or WRITE_BYTES it is cancelled. until: the last moment to send it; for hold, the last moment for all of it."""
    t0 = time.monotonic()
    conn = _connect(host, port, user, password, database, timeout if hold else 10, until)
    over: list[str] = []            # the limit it went past
    known_as = sent = None

    def late():         # the clock of the server can end the statement before the timer here gets its turn
        if not hold and not over and time.monotonic() - sent >= timeout:
            over.append(_TOO_LONG.format(timeout))
        return over
    try:
        if hold:
            _keep_passwords(conn, (sql, params))
        else:
            _verified(conn)
            with conn.cursor() as cur:
                _limit_on_the_server(cur, timeout + GRACE_S)
                known_as = _identity(cur, "CONNECTION_ID()")
            conn.patience = timeout + 3 * GRACE_S       # silence is not the end of it: the cancel comes first
            conn.until, conn.most = time.monotonic() + timeout + 3 * GRACE_S, None
        with (conn.cursor() if hold else _row_by_row(conn)) as cur, (contextlib.nullcontext() if hold else _cancelled_past(conn, known_as, (host, port, user, password), timeout, over)) as stop:
            sent = time.monotonic()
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
                if late():                  # a handler can turn the cancel into a normal end: rolled back, or a part of the work left out (seen on MariaDB 11.8)
                    raise ResultUnknown(f"{over[0]} 넘어 취소를 요청했는데, 서버는 문장이 끝났다고 답했습니다. 모두 적용됐거나, 일부만 적용됐거나, 되돌려졌을 수 있습니다")
            except pymysql.err.MySQLError as e:
                code = e.args[0] if e.args else None        # 2xxx: the driver's own codes; some of its errors have only a text
                if late() and code in _INTERRUPTED:
                    raise Cancelled(f"{over[0]} 넘어 문장을 취소했습니다", code) from e
                answered = isinstance(code, int) and code and not 2000 <= code < 3000 and code not in _CUT_SHORT
                if over and not answered:
                    raise ResultUnknown(f"{over[0]} 넘어 취소를 요청했지만, 문장이 끝났는지 서버의 답을 받지 못했습니다. 서버에서 아직 실행 중일 수 있습니다", code) from e
                raise _failed(e, StatementError if answered else ResultUnknown) from e
            warnings = None
            if cur.warning_count if hasattr(cur, "warning_count") else False:
                conn.most, conn.until = 2 ** 20, time.monotonic() + GRACE_S
                with contextlib.suppress(pymysql.err.MySQLError, *_NONSENSE):       # the statement itself is done
                    cur.execute("SHOW WARNINGS")
                    warnings = [list(r) for r in cur.fetchall()]
            return SQLResult(cols, rows, len(rows) if cols and not hold else done, time.monotonic() - t0, truncated, warnings)
    except pymysql.err.MySQLError as e:         # before it was sent, or in a further result that the cursor reads when it closes
        raise _failed(e, SQLError if sent is None else ResultUnknown) from e
    except _NONSENSE as e:
        raise (SQLError if sent is None else ResultUnknown)(f"서버의 답을 해석하지 못했습니다({type(e).__name__})", sqlwire.MALFORMED) from e
    finally:
        conn.close()


def _identity(cur, id_) -> tuple[float, float, str | None]:
    """When this run of the server began, on the clock of the Controller (not before, not after: an answer can take long), and the port of the client that
    has this connection id. No port: there is none, or this account may not see it (without PROCESS, a connection that is inside a procedure of another
    definer). The address is left out: inside such a procedure the server shows the host of the definer in its place."""
    before = time.monotonic()
    cur.execute(f"SELECT VARIABLE_VALUE, (SELECT HOST FROM information_schema.PROCESSLIST WHERE ID={id_}) FROM information_schema.GLOBAL_STATUS WHERE VARIABLE_NAME='UPTIME'")
    row = cur.fetchone()
    try:
        return before - float(row[0]), time.monotonic() - float(row[0]), row[1] and str(row[1]).rpartition(":")[2]
    except (TypeError, ValueError, IndexError):
        return float("nan"), float("nan"), None       # equal to nothing


def _same(before, now) -> bool:
    """Is the connection id still ours? A server gives an id to one connection only, until it restarts and counts from the beginning. Without the port, a
    server that began earlier is another one, too: the address can have moved to it."""
    slack = 5       # seconds: its uptime is a whole number and a clock can be corrected
    return now[0] - before[1] < slack and (now[2] == before[2] is not None or now[2] is None and before[0] - now[1] < slack)


@contextlib.contextmanager
def _cancelled_past(conn, known_as, login, seconds: float, over: list[str]):
    """Within it the statement of conn is cancelled after `seconds` or WRITE_BYTES, or by the function it yields; `over` then says why. Whoever reads
    from conn goes on reading and hears from the server how the statement ended, or loses the connection: 2 * GRACE_S after the cancel at the latest."""
    done, first = threading.Event(), threading.Lock()

    def kill(what):
        with contextlib.suppress(SQLError, pymysql.err.MySQLError, OSError):
            other = _connect(*login, None, GRACE_S, time.monotonic() + 2 * GRACE_S)
            other.own = True
            try:
                with other.cursor() as cur:
                    if not _same(known_as, _identity(cur, conn.thread_id())):
                        return              # the server restarted and gave the id to somebody else
                    cur.execute(f"KILL SOFT {what} {conn.thread_id()}")      # SOFT: leaves the building of an Aria or MyISAM index whole
            finally:
                other.close()

    def end():
        for what in ("QUERY", "CONNECTION"):        # a procedure can handle the first like any error, and go on
            threading.Thread(target=kill, args=(what,), daemon=True).start()
            if done.wait(GRACE_S):
                return
        conn.cut()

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
    timer = threading.Timer(seconds, stop, (_TOO_LONG.format(seconds),))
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
    conn = _connect(host, port, user, password, None, 10, t0 + READ_S)
    try:
        _verified(conn)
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
    except _NONSENSE as e:
        raise SQLError(f"서버의 답을 해석하지 못했습니다({type(e).__name__})", sqlwire.MALFORMED) from e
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
                database: str | None = None, timeout: float = 5.0, max_rows: int = 1000, until: float | None = None) -> SQLResult:
    return await asyncio.to_thread(_query, host, port, user, password, sql, params, database, timeout, max_rows, True, until)


async def query_kv(host, port, user, password, sql, **kw) -> dict:
    r = await query(host, port, user, password, sql, **kw)
    return {str(row[0]).lower(): row[1] for row in r.rows}


def _session(host, port, user, password, statements, timeout, until=None) -> list[SQLResult]:
    conn = _connect(host, port, user, password, None, timeout, until)
    conn.together = True
    out = []
    try:
        _keep_passwords(conn, *statements)       # before the first of them
        with conn.cursor() as cur:
            for st in statements:
                sql, params = (st if isinstance(st, tuple) else (st, None))
                t0 = time.monotonic()
                cur.execute(sql, params)
                cols = [d[0] for d in cur.description] if cur.description else []
                rows = [list(_jsonable(v) for v in r) for r in cur.fetchall()] if cur.description else []
                out.append(SQLResult(cols, rows, cur.rowcount, time.monotonic() - t0))
        return out
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    finally:
        conn.close()


async def session(host: str, port: int, user: str, password: str, statements: list, *, timeout: float = 10.0, until: float | None = None) -> list[SQLResult]:
    """Several statements on ONE connection (session variables such as sql_log_bin=0 carry over). until: the last moment for all of them."""
    return await asyncio.to_thread(_session, host, port, user, password, statements, timeout, until)


def _looks(host, port, user, password, statements, timeout, until=None) -> list:
    conn = _connect(host, port, user, password, None, timeout, until)
    conn.together = True
    _keep_passwords(conn)
    out, gone = [], None
    try:
        with conn.cursor() as cur:
            for sql in statements:
                sql = sql if isinstance(sql, str) else sql(out)
                if sql is None or gone:
                    out.append(sql and gone)
                    continue
                t0 = time.monotonic()
                try:
                    cur.execute(sql)
                    out.append(SQLResult([d[0] for d in cur.description or []], [[_jsonable(v) for v in r] for r in cur.fetchall()], cur.rowcount, time.monotonic() - t0))
                except pymysql.err.MySQLError as e:
                    out.append(_failed(e))
                    if (out[-1].code or 0) in range(2000, 3000) or out[-1].code in _CUT_SHORT:       # not a verdict of the server on this statement: the connection is over
                        gone = out[-1]
        return out
    finally:
        conn.close()


async def looks(host: str, port: int, user: str, password: str, statements: list, *, timeout: float = 5.0, until: float | None = None) -> list:
    """Independent readings on ONE connection: for each statement its SQLResult, or the SQLError it met. A statement can be a function of the answers so far
    that returns the text, or None to leave it out. Raises SQLError only when there is no connection."""
    return await asyncio.to_thread(_looks, host, port, user, password, statements, timeout, until)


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


def _may_cancel(cur) -> bool | None:
    """None: the server does not say (it runs with --skip-grant-tables, for example). May this account stop a statement that runs in the name of somebody else, as a procedure does by default? Seen on MariaDB 11.8: CONNECTION ADMIN
    decides, SUPER does not contain it, and PROCESS only shows the connection. Privileges of the roles in use are in the list, too."""
    try:
        cur.execute("SHOW GRANTS")
    except pymysql.err.MySQLError as e:
        if not isinstance(e.args[0], int) or 2000 <= e.args[0] < 3000:
            raise
        return None
    given = [m[1] for g, in cur.fetchall() if (m := re.match(r"GRANT ([A-Z_ ,]+) ON \*\.\* TO ", str(g)))]
    return any(p.strip() in ("ALL PRIVILEGES", "CONNECTION ADMIN") for g in given for p in g.split(","))


def _guarded_write(host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary, no_cancel_ok=False) -> SQLResult:
    until = time.monotonic() + CHECK_S
    conn = _connect(host, port, user, password, None, 10, until)
    try:
        _verified(conn)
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
            if not no_cancel_ok and not (may := _may_cancel(cur)):
                raise CannotCancel((f"{user} 계정에는 CONNECTION ADMIN 권한이 없습니다" if may is False else f"{user} 계정에 CONNECTION ADMIN 권한이 있는지 서버가 알려 주지 않습니다") + ". 다른 사용자가 정의자(DEFINER)인 프로시저, 함수, 트리거가 이 문장에서 실행되면 "
                                   f"한도({timeout:g}초, 결과 {WRITE_ROWS:,}행이나 {WRITE_BYTES // 2 ** 20}MiB)를 넘어도 DBOC가 취소하지 못할 수 있고, 그러면 문장이 서버에서 계속 실행됩니다")
    except pymysql.err.MySQLError as e:
        raise _failed(e) from e
    except _NONSENSE as e:
        raise SQLError(f"서버의 답을 해석하지 못했습니다({type(e).__name__})", sqlwire.MALFORMED) from e
    finally:
        conn.close()
    return _query(host, port, user, password, sql, None, None, timeout, max_rows, hold=False, until=until)


class WriteRefused(SQLError):
    pass


class CannotCancel(SQLError):
    """Nothing was sent: whoever runs the write has to know first that the console could not stop it."""


async def guarded_write(host, port, user, password, sql, *, model_role=None, is_model_primary=None,
                        no_cancel_ok: bool = False, timeout: float = WRITE_S, max_rows: int = 1000) -> SQLResult:
    return await asyncio.get_running_loop().run_in_executor(CONSOLE, _guarded_write, host, port, user, password, sql, timeout, max_rows, model_role, is_model_primary, no_cancel_ok)
